#!/usr/bin/env python3
#
# tools/integration-gate/single-image/clamav_driver.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Web GUI and mail driver of the CLAMAV gate group: staged switch through the Change_Set flow, EICAR, load monitor.

Every command prints one JSON line except `monitor`, which writes its result to the --out file.
Run it with the project interpreter (`uv run --no-sync python -B`), because it
imports the probe tool of the image.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import smtplib
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import lifecycle_driver as gui

PROBE = Path(__file__).resolve().parents[1] / "single-image" / "probe" / "probe.py"
SAMPLE_SECONDS = 0.5
SERVICE_TIMEOUT = 3.0
SMTP_REJECT = 500
SMTP_OK = 250
KEYWORDS = re.compile(r"appl|effective|recreate|unverified|fail|error|confirm|pending|restart", re.IGNORECASE)
STATE_WORDS = ("Effective", "Applied", "nverified", "Recreate", "pending", "restart", "force-recreate")
PAGES = ("/ui/system/mail-server", "/ui/antispam", "/ui/changes")
# The standard antivirus test string, assembled so that this file itself is no test signature.
EICAR = "X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


def _probe() -> Any:
    spec = importlib.util.spec_from_file_location("image_probe", PROBE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _plain(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _sentences(text: str, limit: int = 12) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text)
    return [part[:200] for part in parts if KEYWORDS.search(part)][:limit]


def _apply_with_notice(browser: Any) -> dict[str, Any]:
    cart = browser.step("cart", "GET", "/ui/changes/cart")
    identifier = gui.change_set_id(cart)
    if identifier is None:
        return {
            "ok": False,
            "error": "no change set with a prepare action in the cart",
            "cart": _sentences(_plain(cart)),
        }
    body = browser.step("prepare", "POST", f"/ui/changes/{identifier}/prepare")
    steps = ["prepare"]
    fields = gui.confirm_fields(body, identifier)
    if fields is not None:
        body = browser.step("confirm", "POST", f"/ui/changes/{identifier}/confirm", fields)
        steps.append("confirm")
    return {"ok": True, "change_set": identifier, "steps": steps, "notice": _sentences(_plain(body))}


def command_setting(arguments: argparse.Namespace) -> int:
    """Stage one service switch on the anti-spam page and apply it like a user: prepare, confirm."""
    browser = gui.DRIVER.Browser(arguments.base)
    try:
        gui.sign_in(browser, Path(arguments.credentials), arguments.admin_password, first=False)
        staged = browser.step(
            "stage", "POST", "/ui/antispam/settings", {"key": arguments.key, "value": arguments.value}
        )
        result = _apply_with_notice(browser)
        result["stage_notice"] = _sentences(_plain(staged), 3)
        pages: dict[str, Any] = {}
        for page in PAGES:
            status, body = browser.call("GET", page)
            text = _plain(body)
            pages[page] = {"status": status, "words": [word for word in STATE_WORDS if word in text]}
        result["pages"] = pages
    except (gui.DRIVER.WizardError, OSError, KeyError, ValueError) as error:
        gui.emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    gui.emit(result)
    return 0 if result["ok"] else 1


def command_service_row(arguments: argparse.Namespace) -> int:
    """Poll System → Services until the badge of one service row reads the expected word, or the time is up."""
    browser = gui.DRIVER.Browser(arguments.base)
    row = re.compile(rf'id="service-{re.escape(arguments.service)}"[^>]*>.*?</th>\s*<td[^>]*>(.*?)</td>', re.DOTALL)
    shown = ""
    try:
        gui.sign_in(browser, Path(arguments.credentials), arguments.admin_password, first=False)
        deadline = time.monotonic() + arguments.timeout
        while time.monotonic() < deadline:
            _status, body = browser.call("GET", "/ui/system?tab=services")
            match = row.search(body)
            shown = _plain(match.group(1)) if match else "no row"
            if shown == arguments.expect:
                gui.emit({"ok": True, "service": arguments.service, "shown": shown})
                return 0
            time.sleep(SAMPLE_SECONDS * 2)
    except (gui.DRIVER.WizardError, OSError, KeyError, ValueError) as error:
        gui.emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    gui.emit({"ok": False, "service": arguments.service, "shown": shown, "expected": arguments.expect})
    return 1


def command_eicar(arguments: argparse.Namespace) -> int:
    """One EICAR message to the local mailbox over port 25; a virus filter answers with a 5xx at the end of DATA."""
    message = (
        f"From: eicar@iana.org\r\nTo: {arguments.recipient}\r\nSubject: eicar probe\r\n"
        f"Message-ID: <eicar-{time.time_ns()}@image-probe.invalid>\r\n\r\n{EICAR}\r\n"
    )
    try:
        with smtplib.SMTP(arguments.host, arguments.port, timeout=60) as connection:
            connection.ehlo()
            connection.mail("eicar@iana.org")
            code, reply = connection.rcpt(arguments.recipient)
            if code != SMTP_OK:
                gui.emit({"ok": False, "error": f"recipient refused: {code} {reply.decode(errors='replace')[:160]}"})
                return 1
            code, reply = connection.data(message.encode("ascii"))
    except smtplib.SMTPDataError as error:
        code, reply = error.smtp_code, error.smtp_error
    except (OSError, smtplib.SMTPException) as error:
        gui.emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    text = reply.decode(errors="replace") if isinstance(reply, bytes) else str(reply)
    rejected = code >= SMTP_REJECT
    matches = rejected if arguments.expect == "reject" else not rejected
    gui.emit({"ok": matches, "code": code, "reply": text[:200], "rejected": rejected})
    return 0 if matches else 1


class _Outages:
    """Consecutive failed samples of one service; the duration is first failure to first success again."""

    def __init__(self) -> None:
        self.windows: list[list[float]] = []
        self._open: float | None = None

    def sample(self, up: bool, now: float) -> None:
        if not up and self._open is None:
            self._open = now
        elif up and self._open is not None:
            self.windows.append([self._open, now])
            self._open = None

    def close(self, now: float) -> None:
        if self._open is not None:
            self.windows.append([self._open, now])
            self._open = None

    def longest(self) -> float:
        return round(max((end - start for start, end in self.windows), default=0.0), 2)


def command_monitor(arguments: argparse.Namespace) -> int:
    """Send loop and one sampler per service, each on its own clock, until the stop file exists."""
    probe = _probe()
    stop = Path(arguments.stop_file)
    started = time.monotonic()
    accepted: list[str] = []
    refusals: list[float] = []
    sends = [0]

    def send_loop() -> None:
        while not stop.exists():
            sends[0] += 1
            at = round(time.monotonic() - started, 2)
            try:
                accepted.extend(
                    probe.send_message(
                        arguments.host, arguments.smtp, "loop@iana.org", arguments.recipient, f"loop-{sends[0]}"
                    )
                )
            except OSError, smtplib.SMTPException:
                refusals.append(at)
            threading.Event().wait(SAMPLE_SECONDS)

    services: dict[str, tuple[Callable[[], bool], _Outages]] = {
        "smtp_25": (lambda: probe.smtp_up(arguments.host, arguments.smtp, SERVICE_TIMEOUT), _Outages()),
        "smtp_587": (lambda: probe.smtp_up(arguments.host, arguments.submission, SERVICE_TIMEOUT), _Outages()),
        "imap_993": (lambda: probe.imap_up(arguments.host, arguments.imap, SERVICE_TIMEOUT), _Outages()),
    }

    def sample_loop(check: Callable[[], bool], outage: _Outages) -> None:
        while not stop.exists():
            outage.sample(check(), time.monotonic() - started)
            threading.Event().wait(SAMPLE_SECONDS)

    threads = [threading.Thread(target=send_loop)]
    threads += [threading.Thread(target=sample_loop, args=pair) for pair in services.values()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    end = time.monotonic() - started
    outages = {name: outage for name, (_, outage) in services.items()}
    for outage in outages.values():
        outage.close(end)
    report = {
        "accepted": accepted,
        "refused_sends": len(refusals),
        "refused_at": refusals,
        "samples": sends[0],
        "outage_seconds": {name: outage.longest() for name, outage in outages.items()},
        "outage_windows": {name: outage.windows for name, outage in outages.items()},
    }
    Path(arguments.out).write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
    return 0


def command_send(arguments: argparse.Namespace) -> int:
    """Authenticated submission of `count` messages to an address literal that never answers; they stay queued."""
    try:
        with smtplib.SMTP(arguments.host, arguments.submission, timeout=60) as connection:
            connection.ehlo()
            connection.starttls(context=gui.insecure_context())
            connection.ehlo()
            connection.login(arguments.address, arguments.mailbox_password)
            for number in range(arguments.count):
                connection.sendmail(
                    arguments.address,
                    [arguments.target],
                    f"From: {arguments.address}\r\nTo: {arguments.target}\r\n"
                    f"Subject: queued {number}\r\n\r\nqueued\r\n",
                )
    except (OSError, smtplib.SMTPException) as error:
        gui.emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    gui.emit({"ok": True, "sent": arguments.count})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setting = commands.add_parser("setting")
    setting.add_argument("--base", required=True)
    setting.add_argument("--credentials", required=True)
    setting.add_argument("--admin-password", **gui.secret_option("GATE_ADMIN_PASSWORD"))
    setting.add_argument("--key", required=True)
    setting.add_argument("--value", required=True, choices=["true", "false"])
    setting.set_defaults(handler=command_setting)
    service_row = commands.add_parser("service-row")
    service_row.add_argument("--base", required=True)
    service_row.add_argument("--credentials", required=True)
    service_row.add_argument("--admin-password", **gui.secret_option("GATE_ADMIN_PASSWORD"))
    service_row.add_argument("--service", required=True)
    service_row.add_argument("--expect", required=True, choices=["Active", "Inactive"])
    service_row.add_argument("--timeout", type=float, default=90.0)
    service_row.set_defaults(handler=command_service_row)
    eicar = commands.add_parser("eicar")
    eicar.add_argument("--host", default="127.0.0.1")
    eicar.add_argument("--port", type=int, required=True)
    eicar.add_argument("--recipient", required=True)
    eicar.add_argument("--expect", choices=["reject", "accept"], required=True)
    eicar.set_defaults(handler=command_eicar)
    monitor = commands.add_parser("monitor")
    monitor.add_argument("--host", default="127.0.0.1")
    monitor.add_argument("--smtp", type=int, required=True)
    monitor.add_argument("--submission", type=int, required=True)
    monitor.add_argument("--imap", type=int, required=True)
    monitor.add_argument("--recipient", required=True)
    monitor.add_argument("--stop-file", required=True)
    monitor.add_argument("--out", required=True)
    monitor.set_defaults(handler=command_monitor)
    send = commands.add_parser("send")
    send.add_argument("--host", default="127.0.0.1")
    send.add_argument("--submission", type=int, required=True)
    send.add_argument("--address", required=True)
    send.add_argument("--mailbox-password", **gui.secret_option("GATE_MAILBOX_PASSWORD"))
    send.add_argument("--target", required=True)
    send.add_argument("--count", type=int, default=2)
    send.set_defaults(handler=command_send)
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    return arguments.handler(arguments)


if __name__ == "__main__":
    sys.exit(main())
