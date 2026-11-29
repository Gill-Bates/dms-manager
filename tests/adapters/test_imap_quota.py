#!/usr/bin/env python3
#
# tests/adapters/test_imap_quota.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""IMAP quota reader against a fake TLS IMAP server (Requirements 12.12, 17.6, 22.4)."""

from __future__ import annotations

import json
import logging
import re
import socket
import ssl
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.adapters import imap_quota
from app.adapters.imap_quota import (
    ALLOWED_COMMANDS,
    ImapCommandNotAllowedError,
    ImapQuotaConfig,
    ImapQuotaUsageReader,
    _GuardedImap,
    config_from_environment,
)
from app.provisioning.tls import generate_self_signed
from app.services.quota_usage import MailboxQuotaUsage

HOSTNAME = "mail.mail-test.org"
MASTER = "dms-manager-quota"
CREDENTIAL = "correct-master-password-0123456789"
KIB = 1024
TWO = 2
DEFAULT_TIMEOUT = 10.0
DEFAULT_CACHE = 60.0
START = datetime(2026, 1, 1, tzinfo=UTC)
LOGIN = re.compile(rb'^"(.*)" "(.*)"$')
FAIL = "fail"


class FakeImap:
    """Sequential IMAP/TLS server that records every command verb it receives."""

    def __init__(self, certificate: bytes, key: bytes, tmp: Path, quotas: dict[str, object], *, plain: bool = False):
        self.quotas = quotas
        self.verbs: list[str] = []
        self.connections = 0
        self.plain = plain
        cert_file, key_file = tmp / "server-cert.pem", tmp / "server-key.pem"
        cert_file.write_bytes(certificate)
        key_file.write_bytes(key)
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(cert_file, key_file)
        self._socket = socket.socket()
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(8)
        self.port = self._socket.getsockname()[1]
        self._stopped = False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stopped = True
        self._socket.close()

    def _serve(self) -> None:
        while not self._stopped:
            try:
                raw, _ = self._socket.accept()
            except OSError:
                return
            self.connections += 1
            raw.settimeout(5)
            try:
                if self.plain:
                    raw.sendall(b"* OK plaintext IMAP\r\n")
                    raw.recv(1024)
                    continue
                with self._context.wrap_socket(raw, server_side=True) as stream:
                    self._session(stream)
            except OSError, ssl.SSLError:
                continue
            finally:
                raw.close()

    def _session(self, stream: ssl.SSLSocket) -> None:
        stream.sendall(b"* OK [CAPABILITY IMAP4rev1 QUOTA] ready\r\n")
        reader = stream.makefile("rb")
        mailbox: str | None = None
        for line in reader:
            tag, _, rest = line.rstrip(b"\r\n").partition(b" ")
            verb, _, argument = rest.partition(b" ")
            name = verb.decode().upper()
            self.verbs.append(name)
            tag_text = tag.decode()
            if name == "CAPABILITY":
                stream.sendall(b"* CAPABILITY IMAP4rev1 QUOTA\r\n" + tag + b" OK done\r\n")
            elif name == "LOGIN":
                mailbox = self._login(argument)
                if mailbox is None:
                    stream.sendall(tag + b" NO [AUTHENTICATIONFAILED] Authentication failed.\r\n")
                else:
                    stream.sendall(tag + b" OK logged in\r\n")
            elif name == "GETQUOTAROOT" and mailbox is not None:
                stream.sendall(self._quota(mailbox, tag_text))
            elif name == "LOGOUT":
                stream.sendall(b"* BYE bye\r\n" + tag + b" OK logout\r\n")
                return
            else:
                stream.sendall(tag + b" BAD not allowed here\r\n")

    def _login(self, argument: bytes) -> str | None:
        match = LOGIN.match(argument)
        if match is None:
            return None
        user, password = match.group(1).decode(), match.group(2).decode()
        address, _, master = user.partition("*")
        if master == MASTER and password == CREDENTIAL and address in self.quotas:
            return address
        return None

    def _quota(self, mailbox: str, tag: str) -> bytes:
        behaviour = self.quotas[mailbox]
        if behaviour == FAIL:
            return f"{tag} NO [SERVERBUG] boom\r\n".encode()
        body = b"" if behaviour is None else b'* QUOTAROOT INBOX ""\r\n* QUOTA "" ' + bytes(behaviour) + b"\r\n"
        return body + f"{tag} OK done\r\n".encode()


@pytest.fixture
def pki() -> tuple[bytes, bytes]:
    return generate_self_signed(HOSTNAME)


def write_credential(directory: Path, certificate: bytes | None, password: str = CREDENTIAL) -> Path:
    directory.mkdir(exist_ok=True)
    master_file = directory / "quota-master.json"
    master_file.write_text(json.dumps({"username": MASTER, "password": password}))
    if certificate is not None:
        (directory / "imap-ca.pem").write_bytes(certificate)
    return master_file


def start_server(
    pki: tuple[bytes, bytes], tmp_path: Path, quotas: dict[str, object], *, plain: bool = False
) -> FakeImap:
    return FakeImap(pki[0], pki[1], tmp_path, quotas, plain=plain)


def make_reader(
    server: FakeImap,
    master_file: Path,
    addresses: list[str],
    *,
    tls_hostname: str = HOSTNAME,
    clock: list[datetime] | None = None,
) -> ImapQuotaUsageReader:
    config = ImapQuotaConfig(master_file, "127.0.0.1", server.port, tls_hostname, timeout=3)
    now = clock if clock is not None else [START]
    return ImapQuotaUsageReader(config, lambda: addresses, lambda: now[0])


@pytest.fixture
def server_factory(tmp_path: Path, pki: tuple[bytes, bytes]):
    servers: list[FakeImap] = []

    def factory(quotas: dict[str, object], *, plain: bool = False) -> FakeImap:
        server = start_server(pki, tmp_path, quotas, plain=plain)
        servers.append(server)
        return server

    yield factory
    for server in servers:
        server.close()


def test_usage_and_limit_are_parsed_in_bytes(tmp_path: Path, pki: tuple[bytes, bytes], server_factory) -> None:
    server = server_factory(
        {
            "a@mail-test.org": b"(STORAGE 12 512000 MESSAGE 3 1000)",
            "b@mail-test.org": b"(STORAGE 5 0)",
            "c@mail-test.org": None,
        }
    )
    reader = make_reader(server, write_credential(tmp_path / "s", pki[0]), list(server.quotas))
    snapshot = reader.read()
    assert snapshot.available is True
    assert snapshot.reason is None
    assert snapshot.observed_at == START
    assert snapshot.mailboxes == (
        MailboxQuotaUsage("a@mail-test.org", 12 * KIB, 512000 * KIB, "ok"),
        MailboxQuotaUsage("b@mail-test.org", 5 * KIB, None, "unlimited"),
        MailboxQuotaUsage("c@mail-test.org", None, None, "unlimited"),
    )


def test_only_allowed_commands_are_sent(tmp_path: Path, pki: tuple[bytes, bytes], server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)", "b@mail-test.org": b"(STORAGE 2 10)"})
    make_reader(server, write_credential(tmp_path / "s", pki[0]), list(server.quotas)).read()
    assert set(server.verbs) <= ALLOWED_COMMANDS
    assert server.verbs.count("GETQUOTAROOT") == TWO
    assert "SELECT" not in server.verbs
    assert "FETCH" not in server.verbs


def test_guard_blocks_any_other_command_before_it_is_sent(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    master_file = write_credential(tmp_path / "s", pki[0])
    context = ssl.create_default_context(cafile=str(master_file.parent / "imap-ca.pem"))
    client = _GuardedImap("127.0.0.1", server.port, context, HOSTNAME, 3)
    client.master_login("a@mail-test.org", MASTER, CREDENTIAL)
    for attempt in (lambda: client.select("INBOX"), lambda: client.fetch("1", "(BODY[])"), client.list):
        with pytest.raises(ImapCommandNotAllowedError):
            attempt()
    client.logout()
    assert set(server.verbs) <= ALLOWED_COMMANDS


def test_certificate_without_trust_anchor_is_refused(tmp_path: Path, server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    snapshot = make_reader(server, write_credential(tmp_path / "s", None), list(server.quotas)).read()
    assert (snapshot.available, snapshot.reason) == (False, imap_quota.REASON_TLS)
    assert "LOGIN" not in server.verbs


def test_certificate_for_another_hostname_is_refused(tmp_path: Path, pki: tuple[bytes, bytes], server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    reader = make_reader(
        server, write_credential(tmp_path / "s", pki[0]), list(server.quotas), tls_hostname="other.mail-test.org"
    )
    snapshot = reader.read()
    assert (snapshot.available, snapshot.reason) == (False, imap_quota.REASON_TLS)
    assert "LOGIN" not in server.verbs


def test_plaintext_server_gets_no_password(tmp_path: Path, pki: tuple[bytes, bytes], server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"}, plain=True)
    snapshot = make_reader(server, write_credential(tmp_path / "s", pki[0]), list(server.quotas)).read()
    assert (snapshot.available, snapshot.reason) == (False, imap_quota.REASON_TLS)


def test_unreachable_endpoint_is_reported(tmp_path: Path, pki: tuple[bytes, bytes]) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = ImapQuotaConfig(write_credential(tmp_path / "s", pki[0]), "127.0.0.1", port, HOSTNAME, timeout=3)
    snapshot = ImapQuotaUsageReader(config, lambda: ["a@mail-test.org"], lambda: START).read()
    assert (snapshot.available, snapshot.reason) == (False, imap_quota.REASON_UNREACHABLE)


def test_wrong_master_password_is_reported_after_two_rejections(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({f"m{index}@mail-test.org": b"(STORAGE 1 10)" for index in range(5)})
    reader = make_reader(server, write_credential(tmp_path / "s", pki[0], "wrong-password"), list(server.quotas))
    snapshot = reader.read()
    assert (snapshot.available, snapshot.reason) == (False, imap_quota.REASON_LOGIN)
    assert server.verbs.count("LOGIN") == TWO


def test_one_failing_mailbox_does_not_stop_the_others(tmp_path: Path, pki: tuple[bytes, bytes], server_factory) -> None:
    server = server_factory(
        {
            "a@mail-test.org": b"(STORAGE 1 10)",
            "b@mail-test.org": FAIL,
            "gone@mail-test.org": b"(STORAGE 1 10)",
            "c@mail-test.org": b"(STORAGE 2 10)",
        }
    )
    addresses = ["a@mail-test.org", "b@mail-test.org", "unknown@mail-test.org", "c@mail-test.org"]
    snapshot = make_reader(server, write_credential(tmp_path / "s", pki[0]), addresses).read()
    states = {box.address: box.state for box in snapshot.mailboxes}
    assert snapshot.available is True
    assert states == {
        "a@mail-test.org": "ok",
        "b@mail-test.org": "unknown",
        "unknown@mail-test.org": "unknown",
        "c@mail-test.org": "ok",
    }


def test_unsafe_address_is_unknown_and_never_sent(tmp_path: Path, pki: tuple[bytes, bytes], server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    snapshot = make_reader(
        server, write_credential(tmp_path / "s", pki[0]), ['x"@mail-test.org', "a*b@mail-test.org"]
    ).read()
    assert [box.state for box in snapshot.mailboxes] == ["unknown", "unknown"]
    assert server.connections == 0


def test_result_is_cached_for_sixty_seconds(tmp_path: Path, pki: tuple[bytes, bytes], server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    clock = [START]
    reader = make_reader(server, write_credential(tmp_path / "s", pki[0]), list(server.quotas), clock=clock)
    first = reader.read()
    clock[0] = START + timedelta(seconds=59)
    assert reader.read() is first
    assert server.connections == 1
    clock[0] = START + timedelta(seconds=61)
    assert reader.read() is not first
    assert server.connections == TWO


def test_missing_credential_means_not_provisioned_without_any_connection(tmp_path: Path, server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    reader = make_reader(server, tmp_path / "absent" / "quota-master.json", list(server.quotas))
    snapshot = reader.read()
    assert (snapshot.available, snapshot.reason, snapshot.mailboxes) == (
        False,
        "master account not provisioned",
        (),
    )
    assert server.connections == 0


def test_damaged_credential_is_reported_without_echoing_it(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    master_file = write_credential(tmp_path / "s", pki[0])
    master_file.write_text("{not json " + CREDENTIAL)
    snapshot = make_reader(server, master_file, list(server.quotas)).read()
    assert snapshot.reason == imap_quota.REASON_CREDENTIAL
    assert CREDENTIAL not in repr(snapshot)


def test_password_never_reaches_the_log(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory, caplog: pytest.LogCaptureFixture
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    with caplog.at_level(logging.DEBUG):
        make_reader(server, write_credential(tmp_path / "s", None), list(server.quotas)).read()
        make_reader(server, write_credential(tmp_path / "t", pki[0], "wrong-pw-zzz"), list(server.quotas)).read()
    assert CREDENTIAL not in caplog.text
    assert "wrong-pw-zzz" not in caplog.text


def test_missing_mailbox_list_makes_the_snapshot_unavailable(tmp_path: Path, pki: tuple[bytes, bytes]) -> None:
    master_file = write_credential(tmp_path / "s", pki[0])
    reader = ImapQuotaUsageReader(ImapQuotaConfig(master_file), lambda: None, lambda: START)
    assert reader.read().reason == imap_quota.REASON_NO_MAILBOXES


def test_configuration_comes_from_the_environment() -> None:
    assert config_from_environment({}) is None
    config = config_from_environment(
        {
            "DMS_MANAGER_QUOTA_MASTER_FILE": "/srv/manager-secrets/quota-master.json",
            "DMS_MANAGER_DMS_HOST": "mailserver",
            "DMS_MANAGER_QUOTA_IMAP_PORT": "993",
            "DMS_MANAGER_QUOTA_TLS_HOSTNAME": HOSTNAME,
        }
    )
    assert config is not None
    assert (config.host, config.port, config.tls_hostname) == ("mailserver", 993, HOSTNAME)
    assert config.ca_file == Path("/srv/manager-secrets/imap-ca.pem")
    assert config.timeout == DEFAULT_TIMEOUT
    assert config.cache_seconds == DEFAULT_CACHE


def test_a_background_read_answers_loading_at_once_and_collects_off_the_caller_thread(tmp_path: Path) -> None:
    release, listed = threading.Event(), []

    def lister() -> list[str] | None:
        listed.append(threading.current_thread())
        release.wait(2)
        return []

    (tmp_path / "master.json").write_text(json.dumps({"username": "m", "password": "p"}))
    reader = imap_quota.ImapQuotaUsageReader(ImapQuotaConfig(tmp_path / "master.json"), lister, background=True)
    first = reader.read()
    assert not first.available
    assert first.reason == imap_quota.REASON_LOADING
    assert reader.read().reason == imap_quota.REASON_LOADING
    release.set()
    deadline = datetime.now(UTC) + timedelta(seconds=2)
    while not reader.read().available and datetime.now(UTC) < deadline:
        pass
    assert reader.read().available
    assert len(listed) == 1
    assert listed[0] is not threading.current_thread()
