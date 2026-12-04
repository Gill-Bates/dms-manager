#!/usr/bin/env python3
#
# app/services/log_events.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Structured log events: the one parser, the classification and the one filter predicate of the Logs page."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from app.services.dms_views import mask_secrets

MAX_LINE_CHARS = 4096
KINDS = ("success", "warning", "error", "info")
KIND_OPTIONS = (
    ("all", "All events"),
    ("success", "Success"),
    ("warning", "Warning"),
    ("error", "Error"),
    ("info", "Info"),
)
RANGE_OPTIONS = (("all", "All time"), ("15m", "Last 15 minutes"), ("1h", "Last hour"), ("24h", "Last 24 hours"))
_RANGES = {"15m": timedelta(minutes=15), "1h": timedelta(hours=1), "24h": timedelta(hours=24)}
_TITLE_CHARS = 80
_MAIL_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})) (?P<host>\S+) "
    r"(?P<program>[\w./-]+)(?:\[(?P<pid>\d+)\])?: (?P<message>.*)$"
)
_RSPAMD_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) #(?P<pid>\d+)\((?P<proc>[^)]*)\) <(?P<tag>[^>]*)>; "
    r"(?P<module>[^;]+); (?P<message>.*)$"
)
_DOVECOT = re.compile(r"^(?P<sub>[\w-]+)(?:\((?P<arg>[^)]*)\))?(?:<[^>]*>)*: (?P<rest>.*)$")
_USER = re.compile(r"\buser=<([^>]*)>")
_METHOD = re.compile(r"\bmethod=([\w-]+)")
_RIP = re.compile(r"\brip=([0-9a-fA-F:.]+)")
_BRACKET_IP = re.compile(r"\[([0-9a-fA-F:.]+)\]")
_ATTEMPTS = re.compile(r"auth failed, (\d+) attempts?")
_SASL = re.compile(r"sasl_method=(?P<method>[\w-]+), sasl_username=(?P<user>[^\s,]+)")
_TO = re.compile(r"\bto=<([^>]*)>")
_FROM = re.compile(r"\bfrom=<([^>]*)>")
_RELAY = re.compile(r"\brelay=([^,\s]+)")
_STATUS = re.compile(r"\bstatus=(\w+)(?: \((.*)\))?")
_REJECT_CODE = re.compile(r": (\d{3} \d\.\d\.\d)")
_STORED = re.compile(r"stored mail into mailbox '([^']*)'|saved mail to (\S+)")
_RSPAMD_ACTION = re.compile(
    r"\([\w-]+: [TF] \((reject|add header|rewrite subject|no action|greylist|soft reject)\): \[(-?[\d.]+)/"
)
_AUTH_FAIL = re.compile(r"auth failed|authentication fail|password mismatch", re.IGNORECASE)
_SASL_FAIL = re.compile(r"SASL \w+ authentication failed")
_ERROR_PREFIX = re.compile(r"^(?:error|fatal|panic):", re.IGNORECASE)
_RSPAMD_TITLES = {
    "reject": ("warning", "Spam rejected"),
    "add header": ("warning", "Marked as spam"),
    "rewrite subject": ("warning", "Marked as spam"),
    "no action": ("info", "Message scanned"),
    "greylist": ("info", "Greylisted"),
    "soft reject": ("info", "Greylisted"),
}


@dataclass(frozen=True)
class LogEvent:
    """One structured event; ``raw`` is the masked line exactly as the page shows it in the details."""

    key: str
    raw: str
    at: datetime | None
    iso: str
    clock: str
    host: str
    component: str
    pid: str
    kind: str
    title: str
    detail: str
    address: str
    client: str
    method: str
    marker: bool = False


@dataclass(frozen=True)
class LogFilter:
    """The one predicate for the history and the live tail, so a live row shows only when the page would."""

    q: str = ""
    kind: str = "all"
    range: str = "all"

    @classmethod
    def of(cls, q: str = "", kind: str = "all", range_: str = "all") -> LogFilter:
        known_kinds = {name for name, _label in KIND_OPTIONS}
        known_ranges = {name for name, _label in RANGE_OPTIONS}
        # Surrounding whitespace is never part of a search; whitespace inside the text matches literally.
        return cls(q.strip(), kind if kind in known_kinds else "all", range_ if range_ in known_ranges else "all")

    def matches(self, event: LogEvent, now: datetime) -> bool:
        if event.marker:
            return True
        if self.kind not in ("all", event.kind):
            return False
        if self.q and self.q.casefold() not in event.raw.casefold():
            return False
        window = _RANGES.get(self.range)
        return window is None or (event.at is not None and now - window <= event.at <= now + timedelta(minutes=5))


def bound(masked: str) -> str:
    """Limit the length of an already masked line."""
    return masked if len(masked) <= MAX_LINE_CHARS else masked[:MAX_LINE_CHARS] + " …"


def prepare(line: str) -> str:
    """Mask through the one masking path, then bound the length; parsing sees only this text."""
    return bound(mask_secrets(line))


def parse(category: str, prepared: str) -> LogEvent:
    """Structure one prepared (masked) line; an unknown format stays the raw line with kind info."""
    key = hashlib.sha256(f"{category}\0{prepared}".encode()).hexdigest()[:16]
    if category == "spam":
        found = _RSPAMD_LINE.match(prepared)
        if found:
            return _rspamd_event(key, prepared, found)
    else:
        found = _MAIL_LINE.match(prepared)
        if found:
            return _mail_event(key, prepared, found)
    return _event(key, prepared, None, _Facts(prepared))


def skipped_marker(category: str, seq: int, now: datetime) -> LogEvent:
    """The visible row for lines the tail could not deliver."""
    return LogEvent(
        key=hashlib.sha256(f"{category}\0marker\0{seq}".encode()).hexdigest()[:16],
        raw="",
        at=now,
        iso=_iso(now),
        clock=now.strftime("%H:%M:%S"),
        host="",
        component="",
        pid="",
        kind="warning",
        title="Some events were skipped",
        detail="Open the history to see them",
        address="",
        client="",
        method="",
        marker=True,
    )


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


class _Facts(NamedTuple):
    title: str
    kind: str = "info"
    detail: str = ""
    component: str = ""
    host: str = ""
    pid: str = ""
    address: str = ""
    client: str = ""
    method: str = ""


@dataclass(frozen=True)
class _Line:
    """What the classification rules look at: the message without its syslog prefix."""

    program: str
    component: str
    message: str
    arg: str
    client: str
    user: str
    method: str


def _event(key: str, raw: str, at: datetime | None, facts: _Facts) -> LogEvent:
    return LogEvent(
        key=key,
        raw=raw,
        at=at,
        iso="" if at is None else _iso(at),
        clock="" if at is None else at.strftime("%H:%M:%S"),
        host=facts.host,
        component=facts.component,
        pid=facts.pid,
        kind=facts.kind,
        title=facts.title,
        detail=facts.detail,
        address=facts.address,
        client=facts.client,
        method=facts.method,
    )


def _moment(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)


def _join(*parts: str) -> str:
    return " · ".join(part for part in parts if part)


def _first(pattern: re.Pattern[str], text: str) -> str:
    found = pattern.search(text)
    return found.group(1) if found else ""


def _short(text: str) -> str:
    return text if len(text) <= _TITLE_CHARS else text[: _TITLE_CHARS - 1] + "…"


def _rspamd_event(key: str, raw: str, found: re.Match[str]) -> LogEvent:
    message = found["message"]
    base = _Facts("", component=f"rspamd {found['module'].strip()}", pid=found["pid"])
    action = _RSPAMD_ACTION.search(message)
    if action:
        kind, title = _RSPAMD_TITLES[action.group(1)]
        sender = _first(_FROM, message.replace("from: <", "from=<"))
        detail = _join(sender, f"score {action.group(2)}")
        return _event(key, raw, _moment(found["ts"]), base._replace(title=title, kind=kind, detail=detail))
    if _ERROR_PREFIX.match(message):
        return _event(key, raw, _moment(found["ts"]), base._replace(title=_short(message), kind="error"))
    return _event(key, raw, _moment(found["ts"]), base._replace(title=_short(message.split(": ", 1)[0])))


def _mail_event(key: str, raw: str, found: re.Match[str]) -> LogEvent:
    program, message, arg = found["program"], found["message"], ""
    component = program
    if program == "dovecot":
        sub = _DOVECOT.match(message)
        if sub:
            name, message, arg = sub["sub"], sub["rest"], sub["arg"] or ""
            component = name if name.endswith("-login") else f"dovecot {name}"
        else:
            component = "dovecot"
    line = _Line(
        program=program,
        component=component,
        message=message,
        arg=arg,
        client=_first(_RIP, message) or _first(_BRACKET_IP, message),
        user=_first(_USER, message),
        method=_first(_METHOD, message),
    )
    facts = next(result for rule in _RULES if (result := rule(line)) is not None)
    return _event(
        key, raw, _moment(found["ts"]), facts._replace(component=component, host=found["host"], pid=found["pid"] or "")
    )


def _login_failed(line: _Line) -> _Facts | None:
    attempts = _ATTEMPTS.search(line.message)
    if not line.component.endswith("-login") or attempts is None:
        return None
    count = int(attempts.group(1))
    failed = f"{count} failed attempt" + ("" if count == 1 else "s")
    return _Facts(
        "Authentication failed",
        "warning",
        _join(line.component, failed),
        address=line.user,
        client=line.client,
        method=line.method,
    )


def _login_plaintext(line: _Line) -> _Facts | None:
    if "tried to use disallowed plaintext auth" not in line.message:
        return None
    return _Facts(
        "Plaintext login refused", "warning", _join(line.component, line.client), address=line.user, client=line.client
    )


def _login_ok(line: _Line) -> _Facts | None:
    if not line.component.endswith("-login") or not line.message.startswith("Login: "):
        return None
    return _Facts(
        "Login successful",
        "success",
        _join(line.user, line.method),
        address=line.user,
        client=line.client,
        method=line.method,
    )


def _login_closed(line: _Line) -> _Facts | None:
    if not line.component.endswith("-login") or not (
        "no auth attempts" in line.message or "Logged out" in line.message
    ):
        return None
    title = "Login aborted" if line.message.startswith("Login aborted") else "Connection closed"
    return _Facts(title, "info", _join(line.component, "No authentication attempted"), client=line.client)


def _auth_failure(line: _Line) -> _Facts | None:
    if not (_SASL_FAIL.search(line.message) or _AUTH_FAIL.search(line.message)):
        return None
    return _Facts(
        "Authentication failed", "warning", _join(line.component, line.client), address=line.user, client=line.client
    )


def _sasl_login(line: _Line) -> _Facts | None:
    sasl = _SASL.search(line.message)
    if sasl is None:
        return None
    return _Facts(
        "Authenticated",
        "success",
        _join(sasl["user"], sasl["method"]),
        address=sasl["user"],
        client=line.client,
        method=sasl["method"],
    )


def _delivery(line: _Line) -> _Facts | None:
    status = _STATUS.search(line.message)
    if status is None or status.group(1) not in ("sent", "deferred", "bounced"):
        return None
    recipient, reason = _first(_TO, line.message), _short(status.group(2) or "")
    if status.group(1) == "sent":
        return _Facts(
            "Delivered",
            "success",
            _join(recipient, _first(_RELAY, line.message)),
            address=recipient,
            client=line.client,
        )
    if status.group(1) == "deferred":
        return _Facts("Delivery deferred", "warning", _join(recipient, reason), address=recipient, client=line.client)
    return _Facts("Delivery failed", "error", _join(recipient, reason), address=recipient, client=line.client)


def _rejected(line: _Line) -> _Facts | None:
    if "NOQUEUE: reject:" not in line.message:
        return None
    return _Facts(
        "Message rejected", "warning", _join(line.client, _first(_REJECT_CODE, line.message)), client=line.client
    )


def _postscreen(line: _Line) -> _Facts | None:
    if not line.program.endswith("/postscreen"):
        return None
    if re.search(r"\b(?:PREGREET|DNSBL|HANGUP|COMMAND PIPELINING)\b", line.message):
        return _Facts("Suspicious client", "warning", line.client, client=line.client)
    if re.match(r"PASS (?:NEW|OLD)\b", line.message):
        return _Facts("Client passed screening", "info", line.client, client=line.client)
    return None


def _stored(line: _Line) -> _Facts | None:
    stored = _STORED.search(line.message)
    if stored is None:
        return None
    address = line.arg if "@" in line.arg else line.user
    return _Facts(
        "Stored in mailbox",
        "success",
        _join(address, stored.group(1) or stored.group(2)),
        address=address,
        client=line.client,
    )


def _lifecycle(line: _Line) -> _Facts | None:
    message, component, client = line.message, line.component, line.client
    sender = _first(_FROM, message)
    if sender and "size=" in message:
        return _Facts("Queued", "info", _join(sender, component), address=sender)
    if re.match(r"\w+: removed\b", message):
        return _Facts("Removed from queue", "info", component)
    for prefix, title in (("connect from", "Connected"), ("disconnect from", "Disconnected")):
        if message.startswith(prefix):
            return _Facts(title, "info", _join(component, client), client=client)
    if "TLS connection established" in message:
        return _Facts("TLS established", "info", _join(component, client), client=client)
    return None


def _tone(line: _Line) -> _Facts:
    message = line.message
    if message.startswith("warning:"):
        return _Facts(
            "Warning",
            "warning",
            _join(line.component, _short(message[8:].strip())),
            address=line.user,
            client=line.client,
        )
    if _ERROR_PREFIX.match(message):
        return _Facts(
            "Error",
            "error",
            _join(line.component, _short(message.split(":", 1)[1].strip())),
            address=line.user,
            client=line.client,
        )
    return _Facts(_short(message.split(": ", 1)[0]), "info", line.component, address=line.user, client=line.client)


_RULES = (
    _login_failed,
    _login_plaintext,
    _login_ok,
    _login_closed,
    _auth_failure,
    _sasl_login,
    _delivery,
    _rejected,
    _postscreen,
    _stored,
    _lifecycle,
    _tone,
)
