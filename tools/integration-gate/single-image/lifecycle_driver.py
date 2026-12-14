#!/usr/bin/env python3
#
# tools/integration-gate/single-image/lifecycle_driver.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Web GUI driver of the LIFECYCLE gate group: wizard, failure display, mailbox through the Change_Set flow, IMAP.

Every command prints one JSON line and exits 0 only when the step held. It reuses the browser client of the
first-start gate, so the GUI is driven the same way a user's browser does it.
"""

from __future__ import annotations

import argparse
import imaplib
import importlib.util
import json
import os
import re
import smtplib
import ssl
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

FIRST_START_WIZARD = Path(__file__).resolve().parent / "wizard.py"
WIZARD_TIMEOUT = 420.0
HEALTH_WAIT = 90.0
FAILURE_MARKER = "DMS aborted"
FAILURE_PAGES = (
    "/ui/dashboard/overview",
    "/ui/dashboard",
    "/ui/mail-server",
    "/ui/setup/step",
    "/ui/mailboxes",
    "/ui/changes",
)
_PREPARE_LINK = re.compile(r"/ui/changes/(\d+)/prepare")
NETWORK_TIMEOUT = 30.0
MAIL_WAIT_SECONDS = 60.0
POLL_SECONDS = 1.0


def _load_driver() -> Any:
    spec = importlib.util.spec_from_file_location("first_start_wizard", FIRST_START_WIZARD)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


DRIVER = _load_driver()


def emit(data: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(data, sort_keys=True) + "\n")


def sign_in(browser: Any, credentials_file: Path, admin_password: str, *, first: bool) -> None:
    """The one-time credential only allows the forced change; later sessions sign in with the chosen password."""
    credentials = json.loads(credentials_file.read_text(encoding="utf-8"))
    name = credentials["username"]
    if first:
        browser.step("login", "POST", "/ui/login", {"name": name, "password": credentials["password"]})
        browser.step(
            "change-password",
            "POST",
            "/ui/change-password",
            {"new_password": admin_password, "confirm_password": admin_password},
        )
    browser.step("login", "POST", "/ui/login", {"name": name, "password": admin_password})


class _Form(HTMLParser):
    """The inputs of the form whose action ends with a given suffix."""

    def __init__(self, suffix: str) -> None:
        super().__init__()
        self._suffix = suffix
        self._inside = False
        self.fields: dict[str, str] = {}
        self.found = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "form":
            target = values.get("action") or values.get("hx-post", "")
            self._inside = target.endswith(self._suffix)
            self.found = self.found or self._inside
        elif tag == "input" and self._inside and values.get("name"):
            kind = values.get("type", "text")
            if kind == "hidden":
                self.fields[values["name"]] = values.get("value", "")
            elif kind == "checkbox":
                self.fields[values["name"]] = "on"

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = False


def confirm_fields(html: str, change_set_id: int) -> dict[str, str] | None:
    """Hidden inputs of the confirmation form of one change set, or None when the page shows none."""
    parser = _Form(f"/ui/changes/{change_set_id}/confirm")
    parser.feed(html)
    return parser.fields if parser.found else None


def change_set_id(cart_html: str) -> int | None:
    match = _PREPARE_LINK.search(cart_html)
    return int(match.group(1)) if match else None


def wait_for_manager(browser: Any) -> None:
    deadline = time.monotonic() + HEALTH_WAIT
    while time.monotonic() < deadline:
        try:
            if browser.call("GET", "/health")[0] == DRIVER.HTTP_OK:
                return
        except OSError:
            pass
        time.sleep(POLL_SECONDS)
    message = "the manager did not answer /health"
    raise DRIVER.WizardError(message)


def _answers(browser: Any, hostname: str, domain: str, password: str) -> None:
    browser.step("setup", "GET", "/ui/setup/step")
    browser.step("version", "POST", "/ui/setup/version")
    identity = {"hostname": hostname, "mail_domain": domain, "postmaster_password": password}
    status, body = browser.call("POST", "/ui/setup/identity", identity)
    if status >= DRIVER.HTTP_REFUSED:
        text = " ".join(re.sub(r"<[^>]+>", " ", body).split())
        message = f"identity answered {status}: {text[-500:]}"
        raise DRIVER.WizardError(message)
    browser.step("tls", "POST", "/ui/setup/tls", {"mode": "self_signed"})
    browser.step("profile", "POST", "/ui/setup/profile")
    browser.step("recovery-export", "POST", "/ui/setup/recovery/export")
    browser.step("recovery-confirm", "POST", "/ui/setup/recovery/confirm", {"saved": "on"})


def _activate_and_wait(browser: Any) -> dict[str, Any]:
    progress = json.loads(browser.step("activate", "POST", "/ui/setup/activate"))
    deadline = time.monotonic() + WIZARD_TIMEOUT
    while progress["phase"] == "checking" and time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        progress = json.loads(browser.step("progress", "GET", "/ui/setup/activation/progress"))
    return progress


def command_wizard(arguments: argparse.Namespace) -> int:
    browser = DRIVER.Browser(arguments.base)
    try:
        wait_for_manager(browser)
        sign_in(browser, Path(arguments.credentials), arguments.admin_password, first=True)
        _answers(browser, arguments.hostname, arguments.domain, arguments.postmaster_password)
        progress = _activate_and_wait(browser)
    except (DRIVER.WizardError, OSError, KeyError, ValueError) as error:
        emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    finished = bool(progress.get("finished"))
    emit({"ok": finished, "finished": finished, "phase": progress.get("phase"), "message": progress.get("message")})
    return 0 if finished else 1


def command_signin(arguments: argparse.Namespace) -> int:
    """Consumes the one-time credential: first sign-in and the forced password change, nothing else."""
    browser = DRIVER.Browser(arguments.base)
    try:
        wait_for_manager(browser)
        sign_in(browser, Path(arguments.credentials), arguments.admin_password, first=True)
    except (DRIVER.WizardError, OSError, KeyError, ValueError) as error:
        emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    emit({"ok": True})
    return 0


def command_show(arguments: argparse.Namespace) -> int:
    """Looks for the DMS failure text on the pages a user would open; prints the page that showed it."""
    browser = DRIVER.Browser(arguments.base)
    try:
        sign_in(browser, Path(arguments.credentials), arguments.admin_password, first=False)
        for page in FAILURE_PAGES:
            status, body = browser.call("GET", page)
            text = " ".join(re.sub(r"<[^>]+>", " ", body).split())
            position = text.find(FAILURE_MARKER)
            if status == DRIVER.HTTP_OK and position >= 0:
                emit({"ok": True, "page": page, "text": text[position : position + 240]})
                return 0
    except (DRIVER.WizardError, OSError) as error:
        emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    emit({"ok": False, "error": f"no page of {len(FAILURE_PAGES)} shows '{FAILURE_MARKER}'"})
    return 1


_QUEUE_READING = re.compile(r'data-queue-reading="([^"]*)"')
_QUEUE_TOTAL = re.compile(
    r'data-queue-figure="total".*?data-queue-value[^>]*>\s*(?:<span[^>]*>)?\s*([^<]*?)\s*<', re.DOTALL
)


def command_queue(arguments: argparse.Namespace) -> int:
    """Reads /ui/queue as the signed-in user; passes only when the page shows exactly `expect` messages."""
    browser = DRIVER.Browser(arguments.base)
    try:
        sign_in(browser, Path(arguments.credentials), arguments.admin_password, first=False)
        status, body = browser.call("GET", "/ui/queue")
    except (DRIVER.WizardError, OSError) as error:
        emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    reading = _QUEUE_READING.search(body)
    total = _QUEUE_TOTAL.search(body)
    shown = total.group(1) if total else ""
    state = reading.group(1) if reading else "missing"
    ok = status == DRIVER.HTTP_OK and state == "known" and shown == str(arguments.expect)
    emit({"ok": ok, "status": status, "reading": state, "total": shown, "expected": arguments.expect})
    return 0 if ok else 1


def _stage_mailbox(browser: Any, address: str, password: str) -> None:
    local, _, domain = address.partition("@")
    browser.step(
        "mailbox-create",
        "POST",
        "/ui/mailboxes/create",
        {"local_part": local, "domain": domain, "password": password, "quota_mib": ""},
    )


def apply_staged(browser: Any) -> dict[str, Any]:
    cart = browser.step("cart", "GET", "/ui/changes/cart")
    identifier = change_set_id(cart)
    if identifier is None:
        return {"ok": False, "error": "no change set with a prepare action in the cart"}
    reviewed = browser.step("prepare", "POST", f"/ui/changes/{identifier}/prepare")
    fields = confirm_fields(reviewed, identifier)
    steps = ["prepare"]
    if fields is not None:
        browser.step("confirm", "POST", f"/ui/changes/{identifier}/confirm", fields)
        steps.append("confirm")
    return {"ok": True, "change_set": identifier, "steps": steps}


def command_mailbox(arguments: argparse.Namespace) -> int:
    browser = DRIVER.Browser(arguments.base)
    try:
        sign_in(browser, Path(arguments.credentials), arguments.admin_password, first=False)
        _stage_mailbox(browser, arguments.address, arguments.mailbox_password)
        result = apply_staged(browser)
        listing = browser.step("mailboxes", "GET", "/ui/mailboxes")
    except (DRIVER.WizardError, OSError) as error:
        emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    listed = arguments.address in listing
    result["listed"] = listed
    result["ok"] = bool(result["ok"] and listed)
    emit(result)
    return 0 if result["ok"] else 1


def insecure_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _imap_count(host: str, port: int, address: str, password: str) -> int:
    with imaplib.IMAP4_SSL(host, port, ssl_context=insecure_context(), timeout=NETWORK_TIMEOUT) as imap:
        imap.login(address, password)
        status, data = imap.select("INBOX", readonly=True)
        return int(data[0]) if status == "OK" else -1


def command_count(arguments: argparse.Namespace) -> int:
    """The INBOX message count of one mailbox."""
    try:
        count = _imap_count(arguments.host, arguments.imap, arguments.address, arguments.mailbox_password)
    except (OSError, imaplib.IMAP4.error) as error:
        emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    emit({"ok": count >= 0, "count": count})
    return 0 if count >= 0 else 1


def command_mail(arguments: argparse.Namespace) -> int:
    """IMAP login, then one authenticated submission to the same mailbox; waits for the message in INBOX."""
    try:
        before = _imap_count(arguments.host, arguments.imap, arguments.address, arguments.mailbox_password)
        with smtplib.SMTP(arguments.host, arguments.submission, timeout=NETWORK_TIMEOUT) as connection:
            connection.ehlo()
            connection.starttls(context=insecure_context())
            connection.ehlo()
            connection.login(arguments.address, arguments.mailbox_password)
            connection.sendmail(
                arguments.address,
                [arguments.address],
                f"From: {arguments.address}\r\nTo: {arguments.address}\r\nSubject: lifecycle probe\r\n\r\nbody\r\n",
            )
        deadline = time.monotonic() + MAIL_WAIT_SECONDS
        after = before
        while after <= before and time.monotonic() < deadline:
            time.sleep(POLL_SECONDS)
            after = _imap_count(arguments.host, arguments.imap, arguments.address, arguments.mailbox_password)
    except (OSError, imaplib.IMAP4.error, smtplib.SMTPException) as error:
        emit({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    emit({"ok": after > before, "inbox_before": before, "inbox_after": after})
    return 0 if after > before else 1


def secret_option(variable: str) -> dict[str, Any]:
    """Option settings of a password that the gate script passes in the environment, not in argv."""
    return {"default": os.environ.get(variable), "required": variable not in os.environ}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def web(name: str, handler: Any) -> argparse.ArgumentParser:
        command = commands.add_parser(name)
        command.add_argument("--base", required=True)
        command.add_argument("--credentials", required=True)
        command.add_argument("--admin-password", **secret_option("GATE_ADMIN_PASSWORD"))
        command.set_defaults(handler=handler)
        return command

    wizard = web("wizard", command_wizard)
    wizard.add_argument("--hostname", required=True)
    wizard.add_argument("--domain", required=True)
    wizard.add_argument("--postmaster-password", **secret_option("GATE_POSTMASTER_PASSWORD"))
    web("signin", command_signin)
    web("show", command_show)
    mailbox = web("mailbox", command_mailbox)
    mailbox.add_argument("--address", required=True)
    mailbox.add_argument("--mailbox-password", **secret_option("GATE_MAILBOX_PASSWORD"))
    queue = web("queue", command_queue)
    queue.add_argument("--expect", type=int, required=True)
    mail = commands.add_parser("mail")
    mail.add_argument("--host", default="127.0.0.1")
    mail.add_argument("--imap", type=int, required=True)
    mail.add_argument("--submission", type=int, required=True)
    mail.add_argument("--address", required=True)
    mail.add_argument("--mailbox-password", **secret_option("GATE_MAILBOX_PASSWORD"))
    mail.set_defaults(handler=command_mail)
    count = commands.add_parser("count")
    count.add_argument("--host", default="127.0.0.1")
    count.add_argument("--imap", type=int, required=True)
    count.add_argument("--address", required=True)
    count.add_argument("--mailbox-password", **secret_option("GATE_MAILBOX_PASSWORD"))
    count.set_defaults(handler=command_count)
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    return arguments.handler(arguments)


if __name__ == "__main__":
    sys.exit(main())
