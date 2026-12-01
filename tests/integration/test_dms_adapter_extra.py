#!/usr/bin/env python3
#
# tests/integration/test_dms_adapter_extra.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Catch-all alias, SMTP AUTH and IMAP login with the right and a wrong password, and honest unsupported answers.
Run: tools/run-limited.sh uv run --no-sync pytest -m dms_integration tests/integration/test_dms_adapter_extra.py
The tests use the throwaway DMS stack fixture shared through conftest.py and run in file order.
"""

from __future__ import annotations

import imaplib
import smtplib
import ssl
from typing import Any

import pytest
from passlib.hash import sha512_crypt
from test_dms_adapter import LOGIN_A, Stack, _adapter, _call, _ok

from app.adapters.contract import OperationStatus
from app.db.sqlite.connection import Database
from app.security.crypto import KeyRing

pytestmark = pytest.mark.dms_integration
ADDRESS = "login@example.test"
WRONG = "not-the-Secret-0"
SMTP_OK = 250
UNSUPPORTED_OPERATIONS: dict[str, dict[str, Any]] = {
    "read-logs": {"category": "smtp"},
    "read-deployment-state": {},
    "export-deployment": {"settings": {"dummy": True}},
    "read-dkim-status": {"domain": "example.test"},
    "read-spam-statistics": {},
    "read-quota-usage": {"address": ADDRESS},
    "list-queue": {},
    "train-spam": {"address": ADDRESS, "verdict": "spam"},
    "delete-queue-entries": {"entry_ids": ["ABC123"]},
}


def _tls() -> ssl.SSLContext:
    # DMS runs with a snakeoil certificate in this throwaway stack, so only the credential check is under test.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _smtp_login(stack: Stack, password: str) -> bool:
    with smtplib.SMTP(stack.address, 587, timeout=30) as client:
        client.starttls(context=_tls())
        try:
            client.login(ADDRESS, password)
        except smtplib.SMTPAuthenticationError:
            return False
    return True


def _imap_login(stack: Stack, password: str) -> bool:
    client = imaplib.IMAP4(stack.address, 143, timeout=30)
    client.starttls(_tls())
    try:
        client.login(ADDRESS, password)
    except imaplib.IMAP4.error:
        client.shutdown()
        return False
    client.logout()
    return True


def _accepts_recipient(stack: Stack, recipient: str) -> bool:
    with smtplib.SMTP(stack.address, 25, timeout=30) as client:
        client.ehlo("tester.example.test")
        code, _ = client.docmd("MAIL FROM:<sender@example.test>")
        assert code == SMTP_OK
        code, _ = client.docmd(f"RCPT TO:<{recipient}>")
    return code == SMTP_OK


def test_a_created_mailbox_logs_in_over_smtp_auth_and_imap_only_with_its_password(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    adapter = _adapter(stack, database, keyring)
    hashed = "{SHA512-CRYPT}" + sha512_crypt.hash(LOGIN_A)
    _ok(adapter, database, "create-mailbox", address=ADDRESS, password_hash=hashed)
    stack.wait_for(lambda: _imap_login(stack, LOGIN_A), "the IMAP login")
    stack.wait_for(lambda: _smtp_login(stack, LOGIN_A), "the SMTP AUTH login")
    assert _smtp_login(stack, WRONG) is False
    assert _imap_login(stack, WRONG) is False


def test_a_catch_all_alias_makes_dms_accept_unknown_recipients_of_the_domain(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    adapter = _adapter(stack, database, keyring)
    stranger = "nobody-here@example.test"
    stack.wait_for(lambda: _accepts_recipient(stack, ADDRESS), "the mailbox as a recipient")
    assert _accepts_recipient(stack, stranger) is False
    _ok(adapter, database, "set-alias", source="@example.test", kind="catch_all", targets=[ADDRESS])
    stack.wait_for(lambda: _accepts_recipient(stack, stranger), "the catch-all")
    catch_alls = {a.source: a.targets for a in _ok(adapter, database, "list-aliases") if a.kind.value == "catch_all"}
    assert catch_alls == {"@example.test": [ADDRESS]}
    _ok(adapter, database, "delete-alias", source="@example.test", kind="catch_all")
    stack.wait_for(lambda: not _accepts_recipient(stack, stranger), "the removed catch-all")


@pytest.mark.parametrize("name", sorted(UNSUPPORTED_OPERATIONS))
def test_an_operation_without_a_proven_way_answers_unsupported_and_changes_nothing(
    stack: Stack, database: Database, keyring: KeyRing, name: str
) -> None:
    adapter = _adapter(stack, database, keyring)
    before = {path.name: path.read_bytes() for path in stack.managed.iterdir()}
    result = _call(adapter, database, name, **UNSUPPORTED_OPERATIONS[name])
    assert result.status is OperationStatus.UNSUPPORTED, result
    assert {path.name: path.read_bytes() for path in stack.managed.iterdir()} == before
