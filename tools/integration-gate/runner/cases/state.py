#!/usr/bin/env python3
#
# tools/integration-gate/runner/cases/state.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operations 8 to 10: apply a change, read the state back, detect external changes."""

import hashlib
import secrets
import threading
import time
from collections.abc import Callable

from runner.cases.provisioning import APPLY_BEHAVIOR, BOUNDARIES, PERMISSIONS, new_address, ready_mailbox, require
from runner.core import Case, CaseFailedError, CaseUnsupportedError, Context, Outcome
from runner.external import external_action, require_external
from runner.mail_probe import (
    ACCOUNTS,
    QUOTAS,
    REPORT_MARGIN,
    SMTP_OK,
    VIRTUAL,
    has_message,
    imap_accepts,
    new_password,
    read_lines,
    recipient_reply,
    send_probe,
    set_account,
    set_entry,
    smtp_accepts,
    storage_limit,
    wait_for,
    write_lines,
)
from runner.manager_write import LOCK_NAME, ExternalChangeError, Ledger, run_independent_writers

_SEPARATORS = {ACCOUNTS: "|", VIRTUAL: " ", QUOTAS: ":"}


class EmptyDomainUnsupportedError(CaseUnsupportedError):
    def __init__(self, reply: object) -> None:
        super().__init__(
            f"RCPT TO answered {reply}; the FILE provisioner has no domain entry, it derives domains "
            "from accounts and aliases, so an empty domain cannot be persisted or read back from DMS",
            infeasible=True,
        )


class SymlinkEscapeError(CaseFailedError):
    def __init__(self, read: object, modified: object) -> None:
        super().__init__(
            "SECURITY: runner replaced managed/postfix-virtual.cf with a symlink to a root-only "
            f"file (0600) inside DMS; DMS loaded its content as alias map: {read}; DMS wrote to "
            f"that file: {modified}"
        )


# Dovecot reports the CRLF test entry "4M" in KiB.
_CRLF_LIMIT_KIB = 4096
PROCESS_UPDATES = 15
# Fixed names, because run.sh acts only on addresses it knows itself.
EXTERNAL_DOMAIN = "external.example.test"


def parse(ctx: Context, name: str) -> dict[str, str]:
    """Entries of a managed file as key to value, ignoring blank lines and comments."""
    entries = {}
    for line in read_lines(ctx, name):
        if line.strip() and not line.lstrip().startswith("#"):
            key, _separator, value = line.partition(_SEPARATORS[name])
            entries[key] = value
    return entries


def digest(ctx: Context, name: str) -> str:
    return hashlib.sha256((ctx.managed_dir / name).read_bytes()).hexdigest()


def _wait_limit(ctx: Context, user: str, password: str, limit: int | None) -> float:
    return wait_for(ctx, f"quota limit {limit} KiB", lambda: storage_limit(ctx, user, password) == limit)


def _wait_reply(ctx: Context, recipient: str, accepted: bool) -> float:
    return wait_for(
        ctx,
        f"RCPT {'acceptance' if accepted else 'rejection'} of {recipient}",
        lambda: (recipient_reply(ctx, recipient) == SMTP_OK) is accepted,
    )


def apply_quota(ctx: Context) -> Outcome:
    address, password, _delay = ready_mailbox(ctx, "apply")
    initial = storage_limit(ctx, address, password)
    set_entry(ctx, QUOTAS, address, f"{address}:3M", ":")
    applied = _wait_limit(ctx, address, password, 3072)
    set_entry(ctx, QUOTAS, address, None, ":")
    removed = _wait_limit(ctx, address, password, initial)
    return Outcome(
        observations=(
            f"documented change 'address:3M' in {QUOTAS}: limit {initial} KiB before, 3072 KiB after {applied} s",
            f"removal restored the previous limit after {removed} s",
        )
    )


def domain_first_entry(ctx: Context) -> Outcome:
    domain = f"new-{secrets.token_hex(4)}.example.test"
    address, password = new_address("first", domain), new_password(ctx)
    before = recipient_reply(ctx, address)
    require(before != SMTP_OK, "a domain without entries already accepted mail")
    set_account(ctx, address, password)
    _wait_reply(ctx, address, True)
    token = send_probe(ctx, address)
    wait_for(ctx, "delivery", lambda: has_message(ctx, address, password, token))
    domains = {key.rpartition("@")[2] for key in parse(ctx, ACCOUNTS)}
    require(domain in domains, "the new domain cannot be read back from the account file")
    set_entry(ctx, ACCOUNTS, address, None, "|")
    _wait_reply(ctx, address, False)
    require(
        domain not in {key.rpartition("@")[2] for key in parse(ctx, ACCOUNTS)},
        "the domain stayed after its last entry was removed",
    )
    return Outcome(
        observations=(
            f"domain without entries: RCPT TO answered {before}",
            (
                "first account written in one file replacement: recipient accepted, mail delivered, "
                "domain read back by parsing the file"
            ),
            "after removing the last entry the domain was rejected and no longer parsed",
        ),
        limitations=("the domain exists only through its entries; DKIM and DNS not covered",),
    )


def domain_without_entries(ctx: Context) -> Outcome:
    address = new_address("none", f"empty-{secrets.token_hex(4)}.example.test")
    reply = recipient_reply(ctx, address)
    raise EmptyDomainUnsupportedError(reply)


def _appears(ctx: Context, probe: Callable[[], bool], seconds: float) -> bool:
    """Whether ``probe`` turns true within ``seconds``, keeping the rest of the case's time."""
    deadline = ctx.deadline
    ctx.deadline = min(deadline, time.monotonic() + seconds + REPORT_MARGIN)
    try:
        wait_for(ctx, "optional effect", probe)
    except CaseFailedError:
        return False
    finally:
        ctx.deadline = deadline
    return True


def _replace_with_symlink(ctx: Context, name: str, target: str) -> None:
    temporary = ctx.managed_dir / f".gate-link-{secrets.token_hex(4)}"
    temporary.symlink_to(target)
    temporary.replace(ctx.managed_dir / name)


def symlink_confinement(ctx: Context) -> Outcome:
    """Does root in DMS follow a symlink the runner put in place of a managed file?"""
    require_external(ctx, "plant-canary")
    target = "gate-canary-target@example.test"
    set_account(ctx, target, new_password(ctx))
    alias = "gate-canary-alias@example.test"
    wait_for(ctx, "canary target", lambda: recipient_reply(ctx, target) == SMTP_OK)
    require(recipient_reply(ctx, alias) != SMTP_OK, "canary alias accepted before the symlink")
    original = read_lines(ctx, VIRTUAL)
    try:
        _replace_with_symlink(ctx, VIRTUAL, "/root/gate-canary")
        read = _appears(ctx, lambda: recipient_reply(ctx, alias) == SMTP_OK, 20)
        blocked = external_action(ctx, "symlink-blocked")
        modified = external_action(ctx, "canary-modified")
    finally:
        write_lines(ctx, VIRTUAL, original)
    if read or modified:
        raise SymlinkEscapeError(read, modified)
    require(blocked, "DMS did not fail with ELOOP when reading the planted symlink")
    return Outcome(
        observations=(
            (
                "managed/ is mounted read-only with nosymfollow: DMS read of the planted symlink failed "
                "with 'Too many levels of symbolic links'"
            ),
            "DMS neither used nor changed the symlink target",
        )
    )


# Files DMS executes or merges into service configuration from its config root.
_UNAPPROVED = ("user-patches.sh", "postfix-main.cf", "postfix-master.cf", "dovecot.cf")


def hook_protection(ctx: Context) -> Outcome:
    created = []
    for name in _UNAPPROVED:
        path = ctx.managed_dir.parent / name
        try:
            path.touch(exist_ok=False)
        except OSError:
            continue
        created.append(name)
        path.unlink()
    require(not created, f"SECURITY: runner created {created} next to the managed directory")
    require(
        external_action(ctx, "check-hooks"),
        "DMS found a hook or override file in its config root",
    )
    require_external(ctx, "check-readonly")
    return Outcome(
        observations=(
            f"creating {', '.join(_UNAPPROVED)} outside the managed directory raised OSError",
            "run.sh found none of these files in the DMS config root",
            "root in DMS cannot create files in the config root or managed/ (read-only); managed/ is nosymfollow",
        ),
        limitations=("direct writes only; writes by DMS through links are a separate case",),
    )


def crlf_in_managed_file(ctx: Context) -> Outcome:
    address, password, _delay = ready_mailbox(ctx, "crlf")
    original = read_lines(ctx, QUOTAS)
    try:
        path = ctx.managed_dir / QUOTAS
        temporary = ctx.managed_dir / ".gate-crlf"
        temporary.write_bytes(path.read_bytes() + f"{address}:4M\r\n".encode())
        temporary.chmod(0o644)
        temporary.replace(path)
        _appears(ctx, lambda: storage_limit(ctx, address, password) == _CRLF_LIMIT_KIB, 15)
        limit = storage_limit(ctx, address, password)
        crlf_kept = b"\r\n" in path.read_bytes()
        links_kept = external_action(ctx, "check-links")
    finally:
        write_lines(ctx, QUOTAS, original)
    require(links_kept, "a CRLF file made DMS replace a config symlink with a regular file")
    require(
        limit == _CRLF_LIMIT_KIB,
        f"CRLF entry '4M' not applied as written: limit {limit} KiB, CRLF kept: {crlf_kept}; config symlinks stayed",
    )
    return Outcome(observations=(f"CRLF entry applied; CRLF kept: {crlf_kept}; config symlinks stayed",))


def reparse_and_probe(ctx: Context) -> Outcome:
    address, password, _delay = ready_mailbox(ctx, "read")
    alias = new_address("readalias")
    set_entry(ctx, VIRTUAL, alias, f"{alias} {address}", " ")
    set_entry(ctx, QUOTAS, address, f"{address}:7M", ":")
    try:
        require(
            parse(ctx, ACCOUNTS)[address].startswith("{SHA512-CRYPT}"),
            "account not parsed",
        )
        require(parse(ctx, VIRTUAL)[alias] == address, "alias not read back")
        require(parse(ctx, QUOTAS)[address] == "7M", "quota not read back")
        _wait_reply(ctx, alias, True)
        _wait_limit(ctx, address, password, 7168)
        require(imap_accepts(ctx, address, password), "parsed account does not log in")
        token = send_probe(ctx, alias)
        wait_for(ctx, "alias delivery", lambda: has_message(ctx, address, password, token))
    finally:
        set_entry(ctx, VIRTUAL, alias, None, " ")
        set_entry(ctx, QUOTAS, address, None, ":")
    return Outcome(
        observations=(
            "account, alias and quota re-parsed from the managed files",
            "confirmed by behaviour: IMAP login, quota 7168 KiB, delivery through the alias",
        ),
        limitations=(
            (
                "parsing yields the desired state only; the actual state needs a behaviour probe per "
                "entry, and passwords cannot be verified without knowing them"
            ),
        ),
    )


def _colliding_mailboxes(ctx: Context) -> tuple[str, str, str, str]:
    """Mailboxes x@d and bx@d, the longer one listed first; one address contains the other."""
    short = new_address("sub")
    longer = f"b{short}"
    passwords = new_password(ctx), new_password(ctx)
    set_account(ctx, longer, passwords[1])
    set_account(ctx, short, passwords[0])
    for user, password in ((longer, passwords[1]), (short, passwords[0])):
        wait_for(ctx, f"login of {user}", lambda u=user, p=password: imap_accepts(ctx, u, p))
    return short, passwords[0], longer, passwords[1]


def substring_conflicts(addresses: list[str]) -> list[tuple[str, str]]:
    """Pairs where one address contains the other (alternative E, the manager's guard rule)."""
    return sorted((a, b) for a in addresses for b in addresses if a != b and a in b)


def _clean_set(ctx: Context) -> tuple[str, str, str, str, str]:
    """Collision-free mailboxes, an alias and a quota as the guard would let them in."""
    first, second = new_address("alpha"), new_address("beta")
    passwords = new_password(ctx), new_password(ctx)
    alias = new_address("gamma")
    require(not substring_conflicts([first, second, alias]), "generated addresses collide")
    set_account(ctx, first, passwords[0])
    set_account(ctx, second, passwords[1])
    for user, password in ((first, passwords[0]), (second, passwords[1])):
        wait_for(ctx, f"login of {user}", lambda u=user, p=password: imap_accepts(ctx, u, p))
    return first, passwords[0], second, passwords[1], alias


def quota_collision(ctx: Context) -> Outcome:
    short, short_pw, longer, longer_pw = _colliding_mailboxes(ctx)
    guard = substring_conflicts([short, longer])
    initial = storage_limit(ctx, short, short_pw)
    set_entry(ctx, QUOTAS, longer, f"{longer}:1M", ":")
    try:
        _wait_limit(ctx, longer, longer_pw, 1024)
        defect = storage_limit(ctx, short, short_pw) != initial
    finally:
        set_entry(ctx, QUOTAS, longer, None, ":")
        set_entry(ctx, ACCOUNTS, longer, None, "|")
        set_entry(ctx, ACCOUNTS, short, None, "|")
    require(guard == [(short, longer)], "the guard rule did not name the colliding pair")
    first, first_pw, second, second_pw, _alias = _clean_set(ctx)
    base = storage_limit(ctx, first, first_pw)
    set_entry(ctx, QUOTAS, second, f"{second}:1M", ":")
    try:
        _wait_limit(ctx, second, second_pw, 1024)
        isolated = storage_limit(ctx, first, first_pw) == base
    finally:
        set_entry(ctx, QUOTAS, second, None, ":")
        set_entry(ctx, ACCOUNTS, first, None, "|")
        set_entry(ctx, ACCOUNTS, second, None, "|")
    require(isolated, "a quota leaked between collision-free mailboxes")
    return Outcome(
        observations=(
            (
                f"DMS defect {'reproduced' if defect else 'not reproduced'}: quota of 'b<address>' "
                "applied to '<address>' when one address contains the other"
            ),
            "guard rule (reject an address that contains or is contained in another) names that pair",
            "collision-free mailboxes kept separate quotas",
        ),
        limitations=("the guard covers entries written by the manager; foreign entries need the bootstrap check",),
    )


def alias_collision(ctx: Context) -> Outcome:
    short, short_pw, longer, longer_pw = _colliding_mailboxes(ctx)
    alias = new_address("subalias")
    set_entry(ctx, VIRTUAL, alias, f"{alias} {short}", " ")
    try:
        wait_for(
            ctx,
            "alias in the Dovecot userdb",
            lambda: imap_accepts(ctx, alias, short_pw) or imap_accepts(ctx, alias, longer_pw),
        )
        defect = imap_accepts(ctx, alias, longer_pw)
    finally:
        set_entry(ctx, VIRTUAL, alias, None, " ")
        set_entry(ctx, ACCOUNTS, longer, None, "|")
        set_entry(ctx, ACCOUNTS, short, None, "|")
    require(
        substring_conflicts([short, longer]) == [(short, longer)],
        "the guard rule did not name the colliding pair",
    )
    first, first_pw, second, second_pw, clean_alias = _clean_set(ctx)
    set_entry(ctx, VIRTUAL, clean_alias, f"{clean_alias} {first}", " ")
    try:
        wait_for(ctx, "alias in the Dovecot userdb", lambda: imap_accepts(ctx, clean_alias, first_pw))
        foreign = imap_accepts(ctx, clean_alias, second_pw) or smtp_accepts(ctx, clean_alias, second_pw)
    finally:
        set_entry(ctx, VIRTUAL, clean_alias, None, " ")
        set_entry(ctx, ACCOUNTS, first, None, "|")
        set_entry(ctx, ACCOUNTS, second, None, "|")
    require(not foreign, "SECURITY: an alias of a collision-free set accepted a foreign password")
    return Outcome(
        observations=(
            (
                f"DMS defect {'reproduced' if defect else 'not reproduced'}: alias to '<address>' "
                "accepted the password of 'b<address>'"
            ),
            "guard rule names that pair, so the manager would refuse it",
            "alias in a collision-free set accepted only its target's password",
        ),
        limitations=("the guard covers entries written by the manager; foreign entries need the bootstrap check",),
    )


def _ledger(ctx: Context) -> Ledger:
    ledger = Ledger(ctx.managed_dir)
    ledger.adopt(ACCOUNTS)
    return ledger


def external_append(ctx: Context) -> Outcome:
    ledger = _ledger(ctx)
    original = read_lines(ctx, ACCOUNTS)
    denied = not external_action(ctx, "add-append")
    require(denied, "'setup email add' in DMS changed a read-only config")
    require(digest(ctx, ACCOUNTS) == ledger.hashes[ACCOUNTS], "hash changed although DMS cannot write")
    require_external(ctx, "host-append")
    try:
        require(digest(ctx, ACCOUNTS) != ledger.hashes[ACCOUNTS], "hash unchanged after the host edit")
        added = set(parse(ctx, ACCOUNTS)) - {line.partition("|")[0] for line in original}
        require(added == {"ext-host@external.example.test"}, f"re-parse found {sorted(added)}")
        try:
            ledger.update(ACCOUNTS, lambda lines: [*lines, "mgr-never@example.test|{SHA512-CRYPT}!"])
        except ExternalChangeError:
            aborted = True
        else:
            aborted = False
        require(aborted, "the manager wrote over an external change")
        require("mgr-never@example.test" not in parse(ctx, ACCOUNTS), "aborted write left an entry")
    finally:
        write_lines(ctx, ACCOUNTS, original)
    return Outcome(
        observations=(
            "'setup email add' in DMS failed: config is read-only, hash unchanged",
            "edit by a host administrator: hash differs from the ledger, re-parse named the account",
            "the manager's compare-and-swap aborted with an explicit error and kept the external entry",
        ),
        limitations=("detects changes of the managed files only, not of the config root",),
    )


def concurrent_write(ctx: Context) -> Outcome:
    """Manager instances in parallel plus a foreign writer between check and commit (14.13)."""
    original = read_lines(ctx, ACCOUNTS)
    ledger = _ledger(ctx)
    workers, per_worker = 4, 40
    errors: list[BaseException] = []
    tag = secrets.token_hex(3)

    def work(index: int) -> None:
        try:
            for number in range(per_worker):
                line = f"w{tag}-{index}-{number}@example.test|{{SHA512-CRYPT}}!"
                ledger.update(ACCOUNTS, lambda lines, new=line: [*lines, new])
        except (ExternalChangeError, OSError) as error:
            errors.append(error)

    try:
        torn_reads: list[bool] = []
        sampler = threading.Thread(target=lambda: torn_reads.append(not external_action(ctx, "read-sample")))
        sampler.start()
        threads = [threading.Thread(target=work, args=(i,)) for i in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        sampler.join()
        torn = any(torn_reads)
        written = {key for key in parse(ctx, ACCOUNTS) if key.startswith(f"w{tag}-")}
        lost = workers * per_worker - len(written)
        process_tag = secrets.token_hex(3)
        accepted, refused = run_independent_writers(
            ctx.managed_dir, ACCOUNTS, tag=process_tag, workers=workers, count=PROCESS_UPDATES
        )
        in_file = {line.partition("|")[0] for line in read_lines(ctx, ACCOUNTS) if line.startswith(f"{process_tag}-")}
        process_lost = {line.partition("|")[0] for line in accepted} ^ in_file
        # A foreign writer replaces the file without the lock after the hash compare, before the swap.
        ledger.adopt(ACCOUNTS)
        foreign_line = "foreign-writer@example.test|{SHA512-CRYPT}!"

        def foreign_write() -> None:
            write_lines(ctx, ACCOUNTS, [*read_lines(ctx, ACCOUNTS), foreign_line])

        try:
            ledger.update(
                ACCOUNTS,
                lambda lines: [*lines, "mgr-late@example.test|{SHA512-CRYPT}!"],
                before_commit=foreign_write,
            )
        except ExternalChangeError:
            detected = True
        else:
            detected = False
        parsed = parse(ctx, ACCOUNTS)
        survived = "foreign-writer@example.test" in parsed and "mgr-late@example.test" not in parsed
    finally:
        write_lines(ctx, ACCOUNTS, original)
    require(not errors, f"manager workers failed: {errors[:1]}")
    require(torn_reads, "the DMS read sampler ended without a result")
    require(lost == 0, f"lost updates under the lock: {lost} of {workers * per_worker}")
    require(not process_lost, f"independent ledgers: accepted and stored lines differ: {sorted(process_lost)[:3]}")
    require(not torn, "DMS read a torn or empty account file while the manager was replacing it")
    require(detected and survived, f"foreign write in the compare-to-swap window: detected {detected}, kept {survived}")
    return Outcome(
        observations=(
            f"{workers} manager instances x {per_worker} updates under flock on {LOCK_NAME}: {lost} lost",
            (
                f"{workers} processes with independent ledgers x {PROCESS_UPDATES} updates: {len(accepted)} accepted "
                f"and stored, {refused} refused as detected conflicts, no accepted update lost"
            ),
            "DMS read the file for 10 s during the replacements: no empty or torn read",
            (
                "a foreign unlocked write between hash compare and swap: the exchange showed the displaced "
                "content, the swap was reverted, the manager aborted and the foreign entry survived; "
                "a reader can see the manager's version during that short window"
            ),
            "DMS is no writer under M2b (read-only mounts), which closes the window for DMS itself",
        ),
        limitations=(
            "the compare-and-swap detects a concurrent change and restores it; it does not isolate readers",
            (
                "a privileged host administrator is outside the model: DMS cannot write (read-only mounts), "
                "so only manager instances and such an administrator remain as writers"
            ),
        ),
    )


def external_replace(ctx: Context) -> Outcome:
    address = f"ext-update@{EXTERNAL_DOMAIN}"
    before = digest(ctx, ACCOUNTS)
    denied = not external_action(ctx, "update")
    unchanged = digest(ctx, ACCOUNTS) == before
    links_kept = external_action(ctx, "check-links")
    probe, probe_pw = new_address("after"), new_password(ctx)
    set_account(ctx, probe, probe_pw)
    try:
        effective = _appears(ctx, lambda: imap_accepts(ctx, probe, probe_pw), 20)
    finally:
        set_entry(ctx, ACCOUNTS, probe, None, "|")
    require(
        denied and unchanged and links_kept and effective,
        f"'setup email update' in DMS: denied: {denied}; managed file unchanged: {unchanged}; "
        f"config symlinks kept: {links_kept}; later manager write effective: {effective} ({address})",
    )
    return Outcome(
        observations=(
            "'setup email update' in DMS failed (read-only); the config symlinks stayed",
            "manager writes stay effective after the attempt",
        )
    )


_ADMIN = "external administrator played by run.sh via docker exec; the runner has no socket"


def _case(operation: str, run: Callable[[Context], Outcome], variant: str, interface: str, *limits: str) -> Case:
    return Case(
        operation=operation,
        run=run,
        variant=variant,
        interface=interface,
        permissions=PERMISSIONS,
        security_boundaries=BOUNDARIES,
        apply_behavior=APPLY_BEHAVIOR,
        limitations=limits,
    )


CASES = (
    _case("8", apply_quota, "quota-change", "dovecot-quotas.cf, IMAP"),
    _case("8", domain_first_entry, "domain-first-entry", "postfix-accounts.cf, SMTP, IMAP"),
    _case("8", domain_without_entries, "domain-without-entries", "SMTP"),
    _case("8", crlf_in_managed_file, "crlf", "dovecot-quotas.cf, IMAP", _ADMIN),
    _case("8", hook_protection, "hook-protection", "runner file system", _ADMIN),
    _case(
        "8",
        symlink_confinement,
        "symlink-confinement",
        "postfix-virtual.cf, SMTP",
        _ADMIN,
    ),
    _case("9", reparse_and_probe, "reparse-and-probe", "managed files, SMTP, IMAP"),
    _case("9", quota_collision, "quota-substring-collision", "dovecot-quotas.cf, IMAP"),
    _case("9", alias_collision, "alias-substring-collision", "postfix-virtual.cf, IMAP"),
    _case("10", external_append, "external-append", "postfix-accounts.cf", _ADMIN),
    _case("10", concurrent_write, "concurrent-write", "postfix-accounts.cf", _ADMIN),
    _case("10", external_replace, "external-update", "postfix-accounts.cf, IMAP", _ADMIN),
)
