#!/usr/bin/env python3
#
# tools/integration-gate/runner/cases/optional.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operation 7 (Rspamd controller) and log access; neither blocks the gate."""

import http.client
import json
import os
import re
import smtplib
import stat
import struct
from pathlib import Path

from runner.cases.provisioning import ready_mailbox, require
from runner.core import Case, CaseFailedError, CaseUnsupportedError, Context, Outcome, docker_socket_present
from runner.external import external_action, require_external
from runner.mail_probe import (
    HELO_NAME,
    RSPAMD_PORT,
    SUBMISSION_PORT,
    imap_accepts,
    new_password,
    send_probe,
    tls_context,
    wait_for,
)

# Set by `run.sh --log-prepared`: dms-prepare handled the log directory, so the cases get their own ids.
_LOG_PREPARED = os.environ.get("GATE_LOG_PREPARED") == "1"


class NoControllerPasswordError(CaseUnsupportedError):
    def __init__(self) -> None:
        super().__init__("no controller password configured for this run")


class ControllerPortClosedError(CaseUnsupportedError):
    def __init__(self) -> None:
        super().__init__("controller port closed (Rspamd disabled in DMS)")


class ProbeUnavailableError(CaseUnsupportedError):
    def __init__(self, name: str, error: BaseException) -> None:
        super().__init__(f"{name}: {type(error).__name__}")


class LogUnreadableError(CaseUnsupportedError):
    def __init__(self, what: str, summary: str) -> None:
        super().__init__(f"mail.log is not readable after {what}: {summary}")


class MissingLogLinesError(CaseFailedError):
    def __init__(self, name: str) -> None:
        super().__init__(f"no {name} lines in mail.log")


class DockerLogsUnavailableError(CaseUnsupportedError):
    def __init__(self, socket_present: bool) -> None:
        super().__init__(
            f"Docker logs need the Docker API; socket in the runner: {socket_present}. Supervisor "
            "output such as the DMS welcome line with the release exists only there",
            infeasible=not socket_present,
        )


LOG_FILES = ("mail.log", "rspamd.log")
# Only counts of these markers leave the case; log lines contain addresses.
_CATEGORIES = {
    "smtp": re.compile(r"postfix/(?:smtpd|smtp|lmtp)\["),
    "imap": re.compile(r"dovecot: imap-login:"),
    "security": re.compile(r"authentication failed|auth failed", re.IGNORECASE),
}
_INBOUND = re.compile(r"postfix/smtpd\[\d+\]: \w+: client=(?!.*sasl_username=)")
_SUBMITTED = re.compile(r"postfix/[\w/]*smtpd\[\d+\]: \w+: client=.*sasl_username=")


def _get(ctx: Context, path: str, password: str | None) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection(ctx.dms_host, RSPAMD_PORT, timeout=min(ctx.remaining(), 10))
    try:
        connection.request("GET", path, headers={} if password is None else {"Password": password})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def rspamd_statistics(ctx: Context) -> Outcome:
    password = os.environ.get("GATE_RSPAMD_PASSWORD", "")
    if not password:
        raise NoControllerPasswordError
    ctx.secrets.add(password)
    try:
        status, body = _get(ctx, "/stat", password)
    except ConnectionRefusedError:
        raise ControllerPortClosedError from None
    require(status == http.HTTPStatus.OK, f"/stat with the password answered {status}")
    before = json.loads(body)
    denied = [_get(ctx, "/stat", None)[0], _get(ctx, "/stat", new_password(ctx))[0]]
    require(all(code in (401, 403) for code in denied), f"/stat without password: {denied}")
    ping = _get(ctx, "/ping", None)[0]
    address, _password, _delay = ready_mailbox(ctx, "spam")
    send_probe(ctx, address)
    wait_for(
        ctx,
        "scanned counter increases",
        lambda: json.loads(_get(ctx, "/stat", password)[1])["scanned"] > before["scanned"],
    )
    after = json.loads(_get(ctx, "/stat", password)[1])
    history_status, history = _get(ctx, "/history", password)
    unpublished = external_action(ctx, "rspamd-unpublished")
    require(unpublished, "the DMS container publishes ports to the host")
    return Outcome(
        observations=(
            (
                f"authenticated /stat: scanned {before['scanned']} -> {after['scanned']}, learned "
                f"{after['learned']}, actions {after['actions']}"
            ),
            f"/stat anonymous and with a wrong credential answered {denied}; anonymous /ping {ping}",
            f"the credential's session is read_only={after['read_only']}",
            f"/history answered {history_status}; contains mail addresses: {b'@' in history}",
            "host inspection by run.sh: the DMS container publishes no port",
        ),
        limitations=(
            (
                "SECURITY: the single controller credential also grants write commands (read_only "
                "false); no separate read-only credential was tested"
            ),
            f"counters are cumulative and reset with Rspamd (uptime {after['uptime']} s)",
            "learning, lists and thresholds were not tested",
        ),
    )


def _read_log(ctx: Context, name: str) -> str:
    try:
        return (ctx.log_dir / name).read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, PermissionError) as error:
        raise ProbeUnavailableError(name, error) from None


def shared_log_volume(ctx: Context) -> Outcome:
    address, password, _delay = ready_mailbox(ctx, "log")
    text = _read_log(ctx, "mail.log")
    inbound, submitted = len(_INBOUND.findall(text)), len(_SUBMITTED.findall(text))
    send_probe(ctx, address)
    require(not imap_accepts(ctx, address, new_password(ctx)), "wrong password accepted")
    with smtplib.SMTP(
        ctx.dms_host,
        SUBMISSION_PORT,
        local_hostname=HELO_NAME,
        timeout=min(ctx.remaining(), 20),
    ) as client:
        client.starttls(context=tls_context(ctx))
        client.login(address, password)
        client.sendmail(address, [address], "Subject: submitted\r\n\r\nlog probe\r\n")

    def counted() -> bool:
        now = _read_log(ctx, "mail.log")
        return len(_INBOUND.findall(now)) > inbound and len(_SUBMITTED.findall(now)) > submitted

    wait_for(ctx, "inbound and submitted mail in mail.log", counted)
    text = _read_log(ctx, "mail.log")
    files = []
    for path in sorted(ctx.log_dir.iterdir()):
        info = path.lstat()
        readable = os.access(path, os.R_OK)
        files.append(f"{path.name} {stat.filemode(info.st_mode)} readable={readable}")
    counts = {name: len(pattern.findall(text)) for name, pattern in _CATEGORIES.items()}
    for name, count in counts.items():
        if not count:
            raise MissingLogLinesError(name)
    rspamd_lines = (
        len(_read_log(ctx, "rspamd.log").splitlines()) if any(name.startswith("rspamd.log ") for name in files) else 0
    )
    return Outcome(
        observations=(
            "files in the read-only log volume: " + "; ".join(files),
            f"mail.log lines per category: {counts}; spam: rspamd.log lines {rspamd_lines}",
            (
                f"countable without reporting addresses: inbound {len(_INBOUND.findall(text))}, "
                f"authenticated submissions {len(_SUBMITTED.findall(text))}"
            ),
        ),
        limitations=(
            "SECURITY: the reader sees full log lines including mail addresses and client IPs",
            "only before the first DMS restart: see channels external-recreate for later access",
            (
                "counts are cumulative per file and drop on rotation; outgoing deliveries to remote "
                "hosts were not tested (internal network); fail2ban is disabled"
            ),
        ),
    )


_ACL_XATTR = "system.posix_acl_access"
_ACL_TAGS = {1: "user", 2: "user", 4: "group", 8: "group", 0x10: "mask", 0x20: "other"}
_ACL_NAMED = {2, 8}
_ACL_HEADER = 4
_ACL_ENTRY = 8


def acl_text(path: Path) -> str:
    """The access ACL of a file as `tag:id:rwx` entries, or the reason it cannot be read."""
    try:
        raw = os.getxattr(path, _ACL_XATTR)
    except OSError as error:
        return f"acl: {error.strerror or type(error).__name__}"
    entries = []
    for offset in range(_ACL_HEADER, len(raw) - _ACL_ENTRY + 1, _ACL_ENTRY):
        tag, perm, ident = struct.unpack_from("<HHI", raw, offset)
        bits = "".join(flag if perm & bit else "-" for flag, bit in (("r", 4), ("w", 2), ("x", 1)))
        entries.append(f"{_ACL_TAGS.get(tag, tag)}:{ident if tag in _ACL_NAMED else ''}:{bits}")
    return "acl " + ",".join(entries)


def _log_state(ctx: Context) -> str:
    """Owner, group, mode and readability of mail.log for the runner; no content leaves the case."""
    path = ctx.log_dir / "mail.log"
    try:
        info = path.stat()
    except OSError as error:
        return f"mail.log: {type(error).__name__}"
    state = f"mail.log {info.st_uid}:{info.st_gid} {stat.filemode(info.st_mode)} readable={os.access(path, os.R_OK)}"
    state = f"{state}; runner {os.getuid()}:{os.getgid()}"
    return f"{state}; {acl_text(path)}" if _LOG_PREPARED else state


def _log_after(ctx: Context, action: str, what: str) -> Outcome:
    address, password, _delay = ready_mailbox(ctx, "logafter")
    before = _log_state(ctx)
    require_external(ctx, action)
    ctx.state.pop("tls", None)
    wait_for(ctx, f"IMAP login after {what}", lambda: imap_accepts(ctx, address, password))
    after = _log_state(ctx)
    summary = f"before: {before}; after {what}: {after}"
    if "readable=True" not in after:
        raise LogUnreadableError(what, summary)
    lines = len(_read_log(ctx, "mail.log").splitlines())
    send_probe(ctx, address)
    wait_for(ctx, "a new mail.log line", lambda: len(_read_log(ctx, "mail.log").splitlines()) > lines)
    return Outcome(
        observations=(summary, f"mail.log is readable after {what} and receives new lines"),
        limitations=("one DMS container and one run; other log files were not part of this case",),
    )


def log_after_restart(ctx: Context) -> Outcome:
    return _log_after(ctx, "restart", "restart")


def log_after_rotation(ctx: Context) -> Outcome:
    return _log_after(ctx, "rotate-logs", "rotation")


def docker_logs(_ctx: Context) -> Outcome:
    raise DockerLogsUnavailableError(docker_socket_present())


def _case(operation: str, run, variant: str | None, interface: str, permissions: str) -> Case:
    return Case(
        operation=operation,
        run=run,
        variant=variant,
        interface=interface,
        permissions=permissions,
        security_boundaries="internal network, no published port; log volume mounted read-only",
        apply_behavior="read only",
    )


def _log_variant(name: str) -> str:
    return f"prepared-{name}" if _LOG_PREPARED else name


CASES = (
    _case(
        "7",
        rspamd_statistics,
        None,
        "Rspamd controller HTTP 11334",
        "controller password",
    ),
    _case(
        "log-access",
        shared_log_volume,
        _log_variant("shared-volume"),
        "/var/log/mail volume",
        "ro mount",
    ),
    _case("log-access", log_after_restart, _log_variant("after-restart"), "/var/log/mail volume", "ro mount"),
    _case("log-access", log_after_rotation, _log_variant("after-rotation"), "/var/log/mail volume", "ro mount"),
    _case("log-access", docker_logs, "docker-logs", "Docker API", "Docker socket"),
)
