#!/usr/bin/env python3
#
# tools/integration-gate/runner/cases/provisioning.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operations 3 to 6: mailbox, password, alias variants and quota target."""

import platform
import secrets
import smtplib
import time
from typing import Self

from passlib.hash import sha512_crypt

from runner.core import Case, CaseFailedError, Context, Outcome
from runner.mail_probe import (
    HASH_ROUNDS,
    QUOTAS,
    REGEXP,
    SALT_SIZE,
    SMTP_OK,
    VIRTUAL,
    has_message,
    imap_accepts,
    imap_connection,
    new_password,
    recipient_reply,
    send_probe,
    set_account,
    set_entry,
    smtp_accepts,
    storage_limit,
    wait_for,
)


class MailNotAcceptedError(CaseFailedError):
    def __init__(self, recipient: str, error: object) -> None:
        super().__init__(f"mail to {recipient} not accepted: {error}")


DOMAIN = "example.test"
# Catch-all gets its own domain so it cannot reroute the mail of other cases.
CATCH_DOMAIN = "catchall.example.test"
_REJECTED = range(400, 600)


def new_address(prefix: str, domain: str = DOMAIN) -> str:
    return f"{prefix}-{secrets.token_hex(4)}@{domain}"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CaseFailedError(message)


def ready_mailbox(ctx: Context, prefix: str, domain: str = DOMAIN) -> tuple[str, str, float]:
    """Create a mailbox and wait until DMS accepts its login and its mail address."""
    address, password = new_address(prefix, domain), new_password(ctx)
    written = set_account(ctx, address, password)
    wait_for(ctx, f"IMAP login of {address}", lambda: imap_accepts(ctx, address, password))
    return address, password, _wait_accepted(ctx, address, written)


def create_mailbox(ctx: Context) -> Outcome:
    address = new_address("box")
    before = recipient_reply(ctx, address)
    require(before in _REJECTED, f"unknown recipient answered {before} before creation")
    password = new_password(ctx)
    hash_started = time.monotonic()
    written = set_account(ctx, address, password)
    hash_seconds = round(written - hash_started, 2)
    imap_delay = wait_for(ctx, "IMAP login", lambda: imap_accepts(ctx, address, password), since=written)
    smtp_delay = wait_for(ctx, "SMTP AUTH", lambda: smtp_accepts(ctx, address, password), since=written)
    wait_for(ctx, "RCPT acceptance", lambda: recipient_reply(ctx, address) == SMTP_OK)
    wrong = new_password(ctx)
    require(not imap_accepts(ctx, address, wrong), "IMAP accepted a wrong password")
    require(not smtp_accepts(ctx, address, wrong), "SMTP AUTH accepted a wrong password")
    token = send_probe(ctx, address)
    wait_for(ctx, "delivery", lambda: has_message(ctx, address, password, token))
    ctx.state["mailbox"] = (address, password)
    return Outcome(
        observations=(
            f"before creation RCPT TO answered {before}",
            f"IMAP login accepted {imap_delay} s after the file was replaced",
            f"SMTP AUTH on 587 accepted by {smtp_delay} s",
            "wrong password rejected by IMAP and SMTP AUTH",
            "probe mail delivered on port 25 and found in INBOX",
            (
                f"SHA512-CRYPT by passlib backend '{sha512_crypt.get_backend()}' on Python "
                f"{platform.python_version()}, rounds={HASH_ROUNDS}, salt_size={SALT_SIZE}, "
                f"hash and write took {hash_seconds} s"
            ),
        )
    )


def change_password(ctx: Context) -> Outcome:
    if "mailbox" in ctx.state:
        address, old = ctx.state["mailbox"]
    else:
        address, old, _delay = ready_mailbox(ctx, "pw")
    require(imap_accepts(ctx, address, old), "old password not accepted before the change")
    new = new_password(ctx)
    written = set_account(ctx, address, new)
    delay = wait_for(ctx, "login with new password", lambda: imap_accepts(ctx, address, new), since=written)
    wait_for(ctx, "SMTP AUTH with new password", lambda: smtp_accepts(ctx, address, new))
    wait_for(ctx, "IMAP rejects old password", lambda: not imap_accepts(ctx, address, old))
    wait_for(ctx, "SMTP rejects old password", lambda: not smtp_accepts(ctx, address, old))
    ctx.state["mailbox"] = (address, new)
    return Outcome(
        observations=(
            f"new password accepted by IMAP {delay} s after the file was replaced",
            "new password accepted by SMTP AUTH",
            "old password rejected by IMAP and SMTP AUTH afterwards",
        ),
        limitations=("already open sessions were not tested",),
    )


class _Aliases:
    """Alias entries of one case; all of them are removed when the case ends."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.entries: list[tuple[str, str]] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        for name, key in self.entries:
            set_entry(self.ctx, name, key, None, " ")

    def add(self, key: str, targets: str, name: str = VIRTUAL) -> float:
        self.entries.append((name, key))
        return set_entry(self.ctx, name, key, f"{key} {targets}", " ")


def _wait_accepted(ctx: Context, recipient: str, since: float) -> float:
    return wait_for(
        ctx,
        f"RCPT acceptance of {recipient}",
        lambda: recipient_reply(ctx, recipient) == SMTP_OK,
        since=since,
    )


def _wait_rejected(ctx: Context, recipient: str, since: float) -> float:
    return wait_for(
        ctx,
        f"RCPT rejection of {recipient} after removal",
        lambda: recipient_reply(ctx, recipient) in _REJECTED,
        since=since,
    )


def _deliver(ctx: Context, recipient: str, boxes: dict[str, str], expected: int) -> set[str]:
    """Send one probe and return the mailboxes that hold it once ``expected`` of them do."""
    try:
        token = send_probe(ctx, recipient)
    except smtplib.SMTPException as error:
        raise MailNotAcceptedError(recipient, error) from error
    hits: set[str] = set()

    def arrived() -> bool:
        hits.update(user for user, pw in boxes.items() if has_message(ctx, user, pw, token))
        return len(hits) >= expected

    wait_for(ctx, f"delivery of mail to {recipient}", arrived)
    # A second look catches copies that are delivered slightly later than the expected ones.
    time.sleep(2)
    arrived()
    return hits


def _boxes(ctx: Context, count: int, domain: str = DOMAIN) -> dict[str, str]:
    boxes = {}
    for index in range(count):
        address, password, _delay = ready_mailbox(ctx, f"t{index}", domain)
        boxes[address] = password
    return boxes


def _expect(hits: set[str], expected: set[str], what: str) -> None:
    require(hits == expected, f"{what}: delivered to {sorted(hits)}, not {sorted(expected)}")


def alias_single(ctx: Context) -> Outcome:
    boxes = _boxes(ctx, 2)
    target, other = boxes
    alias = new_address("single")
    with _Aliases(ctx) as aliases:
        written = aliases.add(alias, target)
        added = _wait_accepted(ctx, alias, written)
        _expect(_deliver(ctx, alias, boxes, 1), {target}, "alias")
        _expect(_deliver(ctx, other, boxes, 1), {other}, "regular mailbox")
        alias_login = imap_accepts(ctx, alias, boxes[target])
        removed_at = set_entry(ctx, VIRTUAL, alias, None, " ")
        removed = _wait_rejected(ctx, alias, removed_at)
    limitations = []
    if alias_login:
        limitations.append(
            "SECURITY: with ENABLE_QUOTAS=1 the alias address logs in over IMAP with the "
            "target mailbox password (DMS adds it to the Dovecot userdb)"
        )
    return Outcome(
        observations=(
            f"alias accepted {added} s after the file was replaced, mail reached only the target",
            "unrelated mailbox still received its own mail",
            f"IMAP login with alias address and target password accepted: {alias_login}",
            f"after removal RCPT TO rejected, effective after {removed} s",
        ),
        limitations=tuple(limitations),
    )


def alias_multiple(ctx: Context) -> Outcome:
    boxes = _boxes(ctx, 3)
    first, second, other = boxes
    alias = new_address("multi")
    with _Aliases(ctx) as aliases:
        written = aliases.add(alias, f"{first},{second}")
        added = _wait_accepted(ctx, alias, written)
        _expect(_deliver(ctx, alias, boxes, 2), {first, second}, "alias")
        _expect(_deliver(ctx, other, boxes, 1), {other}, "regular mailbox")
        removed_at = set_entry(ctx, VIRTUAL, alias, None, " ")
        removed = _wait_rejected(ctx, alias, removed_at)
    return Outcome(
        observations=(
            f"alias accepted after {added} s, one mail reached both targets and no other",
            "unrelated mailbox still received its own mail",
            f"after removal RCPT TO rejected, effective after {removed} s",
        ),
        limitations=(
            (
                "over-quota targets were not tested; DMS maps a multi-target alias to the quota of "
                "its first local target only (backscatter risk, from the DMS source)"
            ),
        ),
    )


def alias_nested(ctx: Context) -> Outcome:
    boxes = _boxes(ctx, 2)
    target, other = boxes
    outer, inner = new_address("outer"), new_address("inner")
    with _Aliases(ctx) as aliases:
        aliases.add(inner, target)
        written = aliases.add(outer, inner)
        added = _wait_accepted(ctx, outer, written)
        _expect(_deliver(ctx, outer, boxes, 1), {target}, "nested alias")
        _expect(_deliver(ctx, other, boxes, 1), {other}, "regular mailbox")
        set_entry(ctx, VIRTUAL, outer, None, " ")
        removed_at = set_entry(ctx, VIRTUAL, inner, None, " ")
        removed = _wait_rejected(ctx, outer, removed_at)
    return Outcome(
        observations=(
            f"alias to alias accepted after {added} s, mail reached only the final mailbox",
            "unrelated mailbox still received its own mail",
            f"after removal RCPT TO rejected, effective after {removed} s",
        ),
        limitations=("one level of nesting tested; loops were not tested",),
    )


def _owner(hits: set[str], sink: str) -> str:
    return "the catch-all sink" if sink in hits else "the intended mailbox"


def alias_catchall(ctx: Context) -> Outcome:
    boxes = _boxes(ctx, 3, CATCH_DOMAIN)
    sink, regular, explicit_target = boxes
    unknown, explicit = new_address("nobody", CATCH_DOMAIN), new_address("explicit", CATCH_DOMAIN)
    catch_key = f"@{CATCH_DOMAIN}"
    before = recipient_reply(ctx, unknown)
    require(before in _REJECTED, f"unknown recipient answered {before} before the catch-all")
    with _Aliases(ctx) as aliases:
        aliases.add(explicit, explicit_target)
        written = aliases.add(catch_key, sink)
        added = _wait_accepted(ctx, unknown, written)
        _expect(_deliver(ctx, unknown, boxes, 1), {sink}, "catch-all")
        plain = _deliver(ctx, regular, boxes, 1)
        require(plain in ({sink}, {regular}), f"regular mailbox mail reached {sorted(plain)}")
        via_alias = _deliver(ctx, explicit, boxes, 1)
        require(
            via_alias in ({sink}, {explicit_target}),
            f"explicit alias mail reached {sorted(via_alias)}",
        )
        needs_self_entry = sink in plain | via_alias
        if needs_self_entry:
            aliases.add(regular, regular)
            written = aliases.add(explicit_target, explicit_target)

            def reaches_owners() -> bool:
                return _deliver(ctx, regular, boxes, 1) == {regular} and _deliver(ctx, explicit, boxes, 1) == {
                    explicit_target
                }

            wait_for(ctx, "self entries take effect", reaches_owners, since=written)
            _expect(_deliver(ctx, unknown, boxes, 1), {sink}, "catch-all with self entries")
        set_entry(ctx, VIRTUAL, catch_key, None, " ")
        removed_at = time.monotonic()
        removed = _wait_rejected(ctx, unknown, removed_at)
    limitations = ()
    if needs_self_entry:
        limitations = (
            (
                "the catch-all takes mail of existing mailboxes, also behind explicit aliases; every "
                "mailbox of the domain needs a self entry 'address address' in postfix-virtual.cf"
            ),
        )
    return Outcome(
        observations=(
            f"unknown recipient: {before} before, accepted after {added} s, delivered to the sink",
            (
                f"without self entries: regular mailbox mail went to {_owner(plain, sink)}, "
                f"explicit alias mail to {_owner(via_alias, sink)}"
            ),
            "final configuration: regular mailbox, explicit alias and catch-all each reached their own target",
            f"after removal RCPT TO rejected, effective after {removed} s",
        ),
        limitations=limitations,
    )


def alias_regex(ctx: Context) -> Outcome:
    boxes = _boxes(ctx, 2)
    target, other = boxes
    tag = secrets.token_hex(4)
    recipient = f"re-{tag}-{secrets.token_hex(2)}@{DOMAIN}"
    pattern = f"/^re-{tag}-.*@example\\.test$/"
    before = recipient_reply(ctx, recipient)
    require(before in _REJECTED, f"recipient answered {before} before the regex alias")
    with _Aliases(ctx) as aliases:
        written = aliases.add(pattern, target, REGEXP)
        added = _wait_accepted(ctx, recipient, written)
        _expect(_deliver(ctx, recipient, boxes, 1), {target}, "regex alias")
        _expect(_deliver(ctx, other, boxes, 1), {other}, "regular mailbox")
        removed_at = set_entry(ctx, REGEXP, pattern, None, " ")
        removed = _wait_rejected(ctx, recipient, removed_at)
    return Outcome(
        observations=(
            f"matching recipient: {before} before, accepted after {added} s",
            "mail reached only the target; unrelated mailbox still received its own mail",
            f"after removal RCPT TO rejected, effective after {removed} s",
        ),
        limitations=("a regex that also matches existing mailboxes was not tested",),
    )


def manage_quota(ctx: Context) -> Outcome:
    address, password, _delay = ready_mailbox(ctx, "quota")
    initial_limit = storage_limit(ctx, address, password)

    def set_target(value: str | None, limit_kib: int | None) -> float:
        line = None if value is None else f"{address}:{value}"
        written = set_entry(ctx, QUOTAS, address, line, ":")

        def reported() -> bool:
            return storage_limit(ctx, address, password) == limit_kib

        return wait_for(ctx, f"GETQUOTAROOT limit {limit_kib} KiB", reported, since=written)

    first = set_target("5M", 5 * 1024)
    second = set_target("1M", 1024)
    with imap_connection(ctx) as client:
        client.login(address, password)
        message = b"Subject: quota probe\r\n\r\n" + (b"x" * 998 + b"\r\n") * 2048
        status, data = client.append("INBOX", None, None, message)
    reply = data[0].decode(errors="replace")
    require(status == "NO", f"2 MiB append above a 1M quota answered {status}: {reply}")
    removed = set_target(None, initial_limit)
    return Outcome(
        observations=(
            f"limit before any entry: {initial_limit} KiB (None = no STORAGE quota reported)",
            f"5M: GETQUOTAROOT reported 5120 KiB after {first} s",
            f"1M: reported 1024 KiB after {second} s",
            f"2 MiB APPEND refused: {reply[:120]}",
            f"entry removed: previous limit reported again after {removed} s",
        ),
        limitations=("actual usage and over-quota SMTP delivery were not tested",),
    )


PERMISSIONS = "write access to the managed directory only; mail ports of DMS"
BOUNDARIES = "config root stays root-owned and unmounted; TLS pinned on first use"
APPLY_BEHAVIOR = "atomic file replace; DMS change detector (DMS_CONFIG_POLL=2) reloads services"
_LATENCY = (
    "measured delays are upper bounds: probes poll about every second and failed logins add "
    "Dovecot's authentication delay"
)


def _case(operation: str, run, interface: str, variant: str | None = None, *limits: str) -> Case:
    return Case(
        operation=operation,
        run=run,
        interface=interface,
        variant=variant,
        permissions=PERMISSIONS,
        security_boundaries=BOUNDARIES,
        apply_behavior=APPLY_BEHAVIOR,
        limitations=(_LATENCY, "write coordination with DMS is not covered here", *limits),
    )


_QUOTAS_ON = "tested with ENABLE_QUOTAS=1 only"

CASES = (
    _case("3", create_mailbox, "postfix-accounts.cf, IMAP, SMTP"),
    _case("4", change_password, "postfix-accounts.cf, IMAP, SMTP AUTH"),
    _case("5", alias_single, "postfix-virtual.cf, SMTP, IMAP", "single-target", _QUOTAS_ON),
    _case("5", alias_multiple, "postfix-virtual.cf, SMTP, IMAP", "multiple-recipients", _QUOTAS_ON),
    _case("5", alias_nested, "postfix-virtual.cf, SMTP, IMAP", "nested", _QUOTAS_ON),
    _case("5", alias_catchall, "postfix-virtual.cf, SMTP, IMAP", "catch-all", _QUOTAS_ON),
    _case("5", alias_regex, "postfix-regexp.cf, SMTP, IMAP", "regex", _QUOTAS_ON),
    _case("6", manage_quota, "dovecot-quotas.cf, IMAP GETQUOTAROOT and APPEND"),
)
