#!/usr/bin/env python3
#
# tools/integration-gate/single-image/probe/probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Fingerprint and mail integrity tool of the unified image (Requirements 3.5, 5.3, 6.1 to 6.4).

The tool starts no process; `smtp_up`, `imap_up` and `send_message` are its only network calls.
The gate script runs the listed commands in a container (`probe.py commands`),
stores their output in a directory and hands the directory back; everything else here parses and compares.
"""

from __future__ import annotations

import argparse
import json
import re
import smtplib
import socket
import ssl
import sys
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Any

# The DMS config root comes from the release metadata the adapter reads too.
DMS_CONFIG_ROOT = json.loads(
    (Path(__file__).resolve().parents[4] / "app" / "adapters" / "dms_release.json").read_text(encoding="utf-8")
)["config_root"]
IMAGE_GATE_PROGRAMS = frozenset({"image-init", "dms-executor", "dms-manager"})
FINGERPRINT_COMMANDS: dict[str, list[str]] = {
    "postconf": ["postconf", "-n"],
    "doveconf": ["doveconf", "-n"],
    "rspamd": ["rspamadm", "configdump"],
    "supervisor": ["supervisorctl", "status"],
    "clamav.antivirus_conf": ["cat", "/etc/rspamd/local.d/antivirus.conf"],
    "clamav.amavis_bypass": ["grep", "-c", "bypass_virus_checks", "/etc/amavis/conf.d/61-dms_auto_generated"],
    "clamav.cron": ["grep", "-rs", "freshclam", "/etc/cron.d"],
    "clamav.cron_files": ["ls", "/etc/cron.d"],
    "clamav.logrotate": ["ls", "/etc/logrotate.d"],
    "clamav.rspamd_groups": ["id", "-Gn", "_rspamd"],
    "clamav.lib_clamav": ["stat", "-c", "%F %U:%G %a", "/var/mail-state/lib-clamav"],
}
_MAILDIR_FIND = ["find", "/var/mail", "-type", "f", "(", "-path", "*/cur/*", "-o", "-path", "*/new/*", ")"]
BASELINE_COMMANDS: dict[str, list[str]] = {
    "maildir": [*_MAILDIR_FIND, "-exec", "sha256sum", "{}", "+"],
    "mail_state": [
        "find",
        "/var/mail-state",
        "-maxdepth",
        "1",
        "-type",
        "f",
        "-name",
        "*.secret",
        "-exec",
        "sha256sum",
        "{}",
        "+",
    ],
    # The key directories are optional until a DKIM key exists: only a directory that is there is read,
    # and a find or sha256sum failure on it still gives a non-zero code.
    "dkim": [
        "sh",
        "-c",
        'for dir in "$@"; do if [ -d "$dir" ]; then find "$dir" -type f -exec sha256sum {} + || exit 1; fi; done',
        "dkim-keys",
        f"{DMS_CONFIG_ROOT}/opendkim",
        f"{DMS_CONFIG_ROOT}/rspamd/dkim",
    ],
}
_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
    r"|[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}"
    r"|\d{2}:\d{2}:\d{2}(?:\s?[AP]M)?"
)
_PID = re.compile(r"(?i)\bpid[ =:]+\d+")
_QUEUED_AS = re.compile(r"queued as ([0-9A-Za-z]+)")
_SENT = re.compile(r"\b([0-9A-Za-z]{6,20}): to=<[^>]*>.*\bstatus=sent\b")
SMTP_OK = 250
SMTP_RCPT_FORWARDED = 251
MIN_STATUS_FIELDS = 2
NETWORK_TIMEOUT = 30.0
_SHA_LINE = re.compile(r"^([0-9a-f]{64})\s+\*?(.+)$")
_CONTROLLER_SECRET = re.compile(r'(?<![\w])((?:enable_)?password)(\s*=\s*|\s+)"([^"]*)"')
_HASH_SCHEME = re.compile(r"^\$[^$]+\$")


def mask_controller_secrets(text: str) -> str:
    """The rspamd controller password values without their random salt: a hash keeps its scheme only."""

    def mask(match: re.Match[str]) -> str:
        value = match.group(3)
        scheme = _HASH_SCHEME.match(value)
        masked = f"<hash {scheme.group(0)}>" if scheme else ("<plaintext>" if value else "")
        return f'{match.group(1)}{match.group(2)}"{masked}"'

    return _CONTROLLER_SECRET.sub(mask, text)


# --- Effective_Config_Fingerprint ----------------------------------------------------------------------------


def normalize(source: str, text: str, returncode: int = 0) -> list[str]:
    """Sorted lines without timestamps and PIDs; the random freshclam minute and hour become placeholders."""
    lines: list[str] = []
    if source == "rspamd":
        text = mask_controller_secrets(text)
    for raw in text.splitlines():
        line = _PID.sub("pid <PID>", _TIME.sub("<TIME>", raw)).strip()
        if not line:
            continue
        if source == "supervisor":
            fields = line.split()
            if len(fields) < MIN_STATUS_FIELDS or fields[0] in IMAGE_GATE_PROGRAMS:
                continue
            line = f"{fields[0]} {fields[1]}"
        elif "freshclam" in line and not line.startswith("#"):
            line = re.sub(r"^((?:[^:\s]+:)?)\s*\S+\s+\S+(\s)", r"\1<MIN> <HOUR>\2", line, count=1)
        lines.append(line)
    if not lines and returncode != 0:
        return ["<missing>"]
    if source == "clamav.rspamd_groups":
        lines = sorted(lines[0].split()) if lines else lines
    return sorted(lines)


def fingerprint_from_outputs(outputs: Mapping[str, tuple[int, str]]) -> dict[str, list[str]]:
    """Normalized fingerprint from `{source: (returncode, stdout)}`."""
    return {source: normalize(source, text, code) for source, (code, text) in sorted(outputs.items())}


def read_outputs(directory: Path, names: Sequence[str]) -> dict[str, tuple[int, str]]:
    """Read `<name>.out` and `<name>.rc` as the gate script stored them; a missing pair is an error."""
    outputs: dict[str, tuple[int, str]] = {}
    for name in names:
        out, code = directory / f"{name}.out", directory / f"{name}.rc"
        if not out.is_file() or not code.is_file():
            message = f"no captured output for {name} in {directory}"
            raise FileNotFoundError(message)
        outputs[name] = (int(code.read_text().strip()), out.read_text(errors="replace"))
    return outputs


def diff_fingerprints(
    reference: Mapping[str, list[str]], image: Mapping[str, list[str]]
) -> dict[str, dict[str, list[str]]]:
    """Per source the lines only the reference has and the lines only the image has; duplicates count."""
    result: dict[str, dict[str, list[str]]] = {}
    for source in sorted(set(reference) | set(image)):
        left, right = Counter(reference.get(source, [])), Counter(image.get(source, []))
        only_reference = sorted((left - right).elements())
        only_image = sorted((right - left).elements())
        if only_reference or only_image:
            result[source] = {"only_reference": only_reference, "only_image": only_image}
    return result


# --- Baseline ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Baseline:
    """Mail_Baseline_Data: messages by content (Dovecot renames files on read) and stable files by path."""

    messages: Counter[str] = field(default_factory=Counter)
    stable: dict[str, str] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {"messages": dict(self.messages), "stable": self.stable}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Baseline:
        return cls(Counter(data["messages"]), dict(data["stable"]))


def parse_sha256sum(text: str) -> dict[str, str]:
    """`sha256sum` output to `{path: digest}`."""
    result: dict[str, str] = {}
    for line in text.splitlines():
        match = _SHA_LINE.match(line)
        if match:
            result[match.group(2)] = match.group(1)
    return result


class BaselineError(ValueError):
    """A baseline command failed, so its output says nothing about the mail data."""


def baseline_from_outputs(outputs: Mapping[str, tuple[int, str]]) -> Baseline:
    """Baseline from the recorded commands; a non-zero code fails, an error would look like no files."""
    failed = sorted(name for name, (code, _) in outputs.items() if code != 0)
    if failed:
        message = f"baseline command failed: {', '.join(failed)}"
        raise BaselineError(message)
    messages = Counter(parse_sha256sum(outputs["maildir"][1]).values())
    stable = {**parse_sha256sum(outputs["mail_state"][1]), **parse_sha256sum(outputs["dkim"][1])}
    return Baseline(messages, stable)


@dataclass(frozen=True)
class BaselineVerdict:
    unchanged: bool
    lost_messages: int
    changed_stable: list[str]
    missing_stable: list[str]
    unexpected_stable: list[str]
    test_deliveries: int


def compare_baseline(before: Baseline, after: Baseline) -> BaselineVerdict:
    """A message that left the maildir is a loss; a new one is a legitimate test delivery and only counted."""
    lost = sum((before.messages - after.messages).values())
    test_deliveries = sum((after.messages - before.messages).values())
    changed = sorted(
        path for path, digest in before.stable.items() if path in after.stable and after.stable[path] != digest
    )
    missing = sorted(path for path in before.stable if path not in after.stable)
    unexpected = sorted(path for path in after.stable if path not in before.stable)
    return BaselineVerdict(
        not (lost or changed or missing or unexpected), lost, changed, missing, unexpected, test_deliveries
    )


# --- queue IDs and delivery ---------------------------------------------------------------------------------


def parse_queue_ids(reply: str) -> list[str]:
    """Every queue ID a `250 ... queued as <ID>` reply names (a content filter nests a second one)."""
    return _QUEUED_AS.findall(reply)


def parse_postqueue(text: str) -> dict[str, dict[str, Any]]:
    """`postqueue -j` (one JSON object per line) to `{queue_id: entry}`; lines that are not JSON are ignored."""
    queue: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("queue_id"), str):
            queue[entry["queue_id"]] = entry
    return queue


def parse_sent_ids(log_text: str) -> set[str]:
    """Queue IDs the mail log shows as `status=sent`."""
    return {match.group(1) for line in log_text.splitlines() if (match := _SENT.search(line))}


@dataclass(frozen=True)
class QueueVerdict:
    """Where each accepted queue ID is after the change; `lost` must be empty."""

    accepted: int
    delivered: int
    still_queued: int
    lost: list[str]


def classify_accepted(accepted: Sequence[str], queued: Mapping[str, Any], sent: set[str]) -> QueueVerdict:
    delivered = [queue_id for queue_id in accepted if queue_id in sent]
    waiting = [queue_id for queue_id in accepted if queue_id not in sent and queue_id in queued]
    lost = [queue_id for queue_id in accepted if queue_id not in sent and queue_id not in queued]
    return QueueVerdict(len(accepted), len(delivered), len(waiting), lost)


# --- network checks and the send loop -----------------------------------------------------------------------


def smtp_up(host: str, port: int, timeout: float = 10.0) -> bool:
    """The port answers with an SMTP greeting and EHLO."""
    try:
        with smtplib.SMTP(host, port, timeout=timeout) as connection:
            return connection.ehlo()[0] == SMTP_OK
    except OSError, smtplib.SMTPException:
        return False


def imap_up(host: str, port: int = 993, timeout: float = 10.0) -> bool:
    """The IMAPS port completes TLS (self-signed certificate accepted) and sends its `* OK` greeting."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout) as raw, context.wrap_socket(raw) as secure:
            return secure.recv(256).startswith(b"* OK")
    except OSError:
        return False


def send_message(host: str, port: int, sender: str, recipient: str, subject: str) -> list[str]:
    """Deliver one test message; returns the queue IDs of the `250` reply, or raises when it was not accepted."""
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, recipient, subject
    message["Message-ID"] = f"<{uuid.uuid4()}@image-probe.invalid>"
    message.set_content(f"Probe message {subject}\n")
    with smtplib.SMTP(host, port, timeout=NETWORK_TIMEOUT) as connection:
        connection.ehlo()
        for code, reply in (connection.mail(sender), connection.rcpt(recipient)):
            if code not in {SMTP_OK, SMTP_RCPT_FORWARDED}:
                text = f"envelope refused: {code} {reply.decode(errors='replace')}"
                raise smtplib.SMTPResponseException(code, text)
        code, reply = connection.data(message.as_bytes())
    if code != SMTP_OK:
        text = f"message not accepted: {code} {reply.decode(errors='replace')}"
        raise smtplib.SMTPDataError(code, text)
    return parse_queue_ids(reply.decode(errors="replace"))


class SendLoop:
    """Sends test messages from a thread while a change runs; `stop()` returns the IDs of every accepted one."""

    def __init__(self, send: Callable[[str], list[str]], interval: float = 1.0) -> None:
        self._send = send
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.accepted: list[str] = []
        self.refused = 0

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        number = 0
        while not self._stop.is_set():
            number += 1
            try:
                self.accepted.extend(self._send(f"loop-{number}"))
            except OSError, smtplib.SMTPException:
                self.refused += 1
            self._stop.wait(self._interval)

    def stop(self) -> list[str]:
        self._stop.set()
        self._thread.join()
        return self.accepted


# --- command line --------------------------------------------------------------------------------------------


def _write(data: object) -> None:
    sys.stdout.write(json.dumps(data, indent=2, sort_keys=True) + "\n")


def _load(path: str) -> Any:
    return json.loads(Path(path).read_text())


def _command_commands(arguments: argparse.Namespace) -> int:
    _write(FINGERPRINT_COMMANDS if arguments.kind == "fingerprint" else BASELINE_COMMANDS)
    return 0


def _command_fingerprint(arguments: argparse.Namespace) -> int:
    _write(fingerprint_from_outputs(read_outputs(Path(arguments.outputs), list(FINGERPRINT_COMMANDS))))
    return 0


def _command_diff(arguments: argparse.Namespace) -> int:
    difference = diff_fingerprints(_load(arguments.reference), _load(arguments.image))
    _write(difference)
    return 1 if difference else 0


def _command_baseline(arguments: argparse.Namespace) -> int:
    try:
        baseline = baseline_from_outputs(read_outputs(Path(arguments.outputs), list(BASELINE_COMMANDS)))
    except (BaselineError, FileNotFoundError, ValueError) as error:
        sys.stderr.write(f"baseline measurement failed: {error}\n")
        return 1
    _write(baseline.to_json())
    return 0


def _command_baseline_compare(arguments: argparse.Namespace) -> int:
    verdict = compare_baseline(Baseline.from_json(_load(arguments.before)), Baseline.from_json(_load(arguments.after)))
    _write(asdict(verdict))
    return 0 if verdict.unchanged else 1


def _command_queue(arguments: argparse.Namespace) -> int:
    accepted = _load(arguments.accepted)
    verdict = classify_accepted(
        accepted,
        parse_postqueue(Path(arguments.postqueue).read_text()),
        parse_sent_ids(Path(arguments.log).read_text()),
    )
    _write(asdict(verdict))
    return 0 if not verdict.lost else 1


def _command_services(arguments: argparse.Namespace) -> int:
    state = {
        "smtp_25": smtp_up(arguments.host, arguments.smtp),
        "smtp_587": smtp_up(arguments.host, arguments.submission),
        "imap_993": imap_up(arguments.host, arguments.imap),
    }
    _write(state)
    return 0 if all(state.values()) else 1


def _command_send(arguments: argparse.Namespace) -> int:
    identifiers = send_message(arguments.host, arguments.port, arguments.sender, arguments.recipient, arguments.subject)
    _write(identifiers)
    return 0 if identifiers else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, handler: Callable[[argparse.Namespace], int], *positional: str) -> None:
        command = commands.add_parser(name)
        for argument in positional:
            command.add_argument(argument)
        command.set_defaults(handler=handler)

    listing = commands.add_parser("commands")
    listing.add_argument("kind", choices=["fingerprint", "baseline"])
    listing.set_defaults(handler=_command_commands)
    add("fingerprint", _command_fingerprint, "outputs")
    add("diff", _command_diff, "reference", "image")
    add("baseline", _command_baseline, "outputs")
    add("baseline-compare", _command_baseline_compare, "before", "after")
    add("queue", _command_queue, "accepted", "postqueue", "log")
    services = commands.add_parser("services")
    services.add_argument("--host", default="127.0.0.1")
    services.add_argument("--smtp", type=int, required=True)
    services.add_argument("--submission", type=int, required=True)
    services.add_argument("--imap", type=int, required=True)
    services.set_defaults(handler=_command_services)
    send = commands.add_parser("send")
    send.add_argument("--host", default="127.0.0.1")
    send.add_argument("--port", type=int, required=True)
    send.add_argument("--sender", required=True)
    send.add_argument("--recipient", required=True)
    send.add_argument("--subject", default="image probe")
    send.set_defaults(handler=_command_send)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = arguments.handler
    return handler(arguments)


if __name__ == "__main__":
    sys.exit(main())
