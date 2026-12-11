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
import time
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
from app.startup import StartupError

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
        (directory / "fullchain.pem").write_bytes(certificate)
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
    config = ImapQuotaConfig(
        master_file,
        "127.0.0.1",
        server.port,
        tls_hostname,
        timeout=3,
        tls_dir=master_file.parent,
    )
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
    context = ssl.create_default_context(cafile=str(master_file.parent / "fullchain.pem"))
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


def _limited_reader(
    server: FakeImap, master_file: Path, addresses: list[str], clock: list[datetime], **limits: object
) -> ImapQuotaUsageReader:
    config = ImapQuotaConfig(
        master_file, "127.0.0.1", server.port, HOSTNAME, timeout=3, tls_dir=master_file.parent, **limits
    )
    return ImapQuotaUsageReader(config, lambda: addresses, lambda: clock[0])


def test_a_run_over_the_mailbox_cap_marks_the_rest_unknown_and_a_later_run_reaches_them(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    quotas = {f"{name}@mail-test.org": b"(STORAGE 1 10)" for name in "abcd"}
    server = server_factory(quotas)
    clock = [START]
    reader = _limited_reader(server, write_credential(tmp_path / "s", pki[0]), list(quotas), clock, max_mailboxes=TWO)
    first = reader.read()
    assert first.available is True
    assert [box.address for box in first.mailboxes] == list(quotas)
    assert [box.state for box in first.mailboxes] == ["ok", "ok", "unknown", "unknown"]
    assert all(box.used_bytes is None for box in first.mailboxes[TWO:])
    clock[0] = START + timedelta(seconds=61)
    second = reader.read()
    assert [box.address for box in second.mailboxes] == list(quotas)
    assert [box.state for box in second.mailboxes] == ["unknown", "unknown", "ok", "ok"]


def test_a_run_past_its_total_deadline_stops_connecting_and_still_publishes(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    quotas = {f"{name}@mail-test.org": b"(STORAGE 1 10)" for name in "abc"}
    server = server_factory(quotas)
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0])
    reader = _limited_reader(
        server,
        write_credential(tmp_path / "s", pki[0]),
        list(quotas),
        [START],
        max_run_seconds=50.0,
        monotonic=lambda: next(ticks),
    )
    snapshot = reader.read()
    assert snapshot.available is True
    assert [box.state for box in snapshot.mailboxes] == ["ok", "unknown", "unknown"]
    assert server.connections == 1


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


def test_a_credential_that_vanishes_replaces_the_cached_snapshot_in_the_background_mode(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    master_file = write_credential(tmp_path / "s", pki[0])
    clock = [START]
    config = ImapQuotaConfig(master_file, "127.0.0.1", server.port, HOSTNAME, timeout=3, tls_dir=master_file.parent)
    reader = ImapQuotaUsageReader(config, lambda: list(server.quotas), lambda: clock[0], background=True)
    reader.read()
    deadline = datetime.now(UTC) + timedelta(seconds=5)
    while ((read := reader.read()).pending or not read.available) and datetime.now(UTC) < deadline:
        time.sleep(0.005)
    assert reader.read().available
    master_file.unlink()
    clock[0] = START + timedelta(seconds=61)
    while reader.read().available and datetime.now(UTC) < deadline:
        time.sleep(0.005)
    assert reader.read().reason == imap_quota.REASON_NOT_PROVISIONED
    assert not reader.read().available


def test_failed_background_refreshes_keep_the_last_measurement_but_mark_it_stale(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    master_file = write_credential(tmp_path / "s", pki[0])
    clock = [START]
    broken = [False]

    def addresses() -> list[str]:
        if broken[0]:
            raise RuntimeError
        return list(server.quotas)

    config = ImapQuotaConfig(master_file, "127.0.0.1", server.port, HOSTNAME, timeout=3, tls_dir=master_file.parent)
    reader = ImapQuotaUsageReader(config, addresses, lambda: clock[0], background=True)
    deadline = datetime.now(UTC) + timedelta(seconds=5)
    reader.read()
    while ((read := reader.read()).pending or not read.available) and datetime.now(UTC) < deadline:
        time.sleep(0.005)
    good = reader.read()
    assert good.available
    assert good.stale_since is None
    broken[0] = True
    for step in (61, 122, 183):
        clock[0] = START + timedelta(seconds=step)
        while reader.read().stale_since is None and datetime.now(UTC) < deadline:
            time.sleep(0.005)
        shown = reader.read()
        assert shown.stale_since == START
        assert shown.observed_at == START
        assert shown.mailboxes == good.mailboxes
        assert shown.available


def test_a_finished_background_read_announces_a_changed_view_once_and_never_a_bare_timestamp(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    master_file = write_credential(tmp_path / "s", pki[0])
    clock = [START]
    announced: list[int] = []
    config = ImapQuotaConfig(master_file, "127.0.0.1", server.port, HOSTNAME, timeout=3, tls_dir=master_file.parent)
    reader = ImapQuotaUsageReader(
        config, lambda: list(server.quotas), lambda: clock[0], background=True, changed=lambda: announced.append(1)
    )
    assert reader.read().reason == imap_quota.REASON_LOADING
    deadline = datetime.now(UTC) + timedelta(seconds=5)
    while not announced and datetime.now(UTC) < deadline:
        time.sleep(0.005)
    assert announced == [1]
    assert reader.read().available
    clock[0] = START + timedelta(seconds=61)
    while reader.read().observed_at != clock[0] and datetime.now(UTC) < deadline:
        time.sleep(0.005)
    assert reader.read().observed_at == clock[0]
    assert announced == [1]
    master_file.unlink()
    clock[0] = START + timedelta(seconds=122)
    while len(announced) < TWO and datetime.now(UTC) < deadline:
        reader.read()
        time.sleep(0.005)
    assert announced == [1, 1]


@pytest.mark.parametrize(
    "answer",
    [b"(STORAGE abc def)", b"garbage without a resource list", b"(STORAGE", b"(STORAGE 5 x)"],
)
def test_an_uninterpretable_quota_answer_is_unknown_not_unlimited(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory, answer: bytes
) -> None:
    server = server_factory({"a@mail-test.org": answer})
    snapshot = make_reader(server, write_credential(tmp_path / "s", pki[0]), list(server.quotas)).read()
    assert snapshot.available is True
    assert snapshot.mailboxes == (
        MailboxQuotaUsage("a@mail-test.org", None, None, "unknown", imap_quota.ROW_NOT_UNDERSTOOD),
    )


def test_a_well_formed_answer_without_a_storage_resource_stays_unlimited(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(MESSAGE 3 1000)"})
    snapshot = make_reader(server, write_credential(tmp_path / "s", pki[0]), list(server.quotas)).read()
    assert snapshot.mailboxes == (MailboxQuotaUsage("a@mail-test.org", None, None, "unlimited"),)


def test_a_mailbox_without_a_limit_is_unlimited_without_a_reason_next_to_one_with_a_limit(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 12 1000)", "b@mail-test.org": b"(MESSAGE 3 1000)"})
    snapshot = make_reader(server, write_credential(tmp_path / "s", pki[0]), list(server.quotas)).read()
    limited, free = snapshot.mailboxes
    assert (limited.state, limited.used_bytes, limited.limit_bytes) == ("ok", 12 * KIB, 1000 * KIB)
    assert (free.state, free.used_bytes, free.limit_bytes, free.reason) == ("unlimited", None, None, None)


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
    assert config.ca_file is None
    assert config.timeout == DEFAULT_TIMEOUT
    assert config.cache_seconds == DEFAULT_CACHE


def test_an_unset_port_keeps_the_default() -> None:
    config = config_from_environment(
        {"DMS_MANAGER_QUOTA_MASTER_FILE": "/srv/m.json", "DMS_MANAGER_QUOTA_IMAP_PORT": " "}
    )
    assert config is not None
    assert config.port == imap_quota.DEFAULT_PORT


@pytest.mark.parametrize("value", ["abc", "993x", "0", "65536", "-1", "9.93"])
def test_an_invalid_port_is_a_configuration_error_naming_the_variable(value: str) -> None:
    environ = {"DMS_MANAGER_QUOTA_MASTER_FILE": "/srv/m.json", "DMS_MANAGER_QUOTA_IMAP_PORT": value}
    with pytest.raises(StartupError, match="DMS_MANAGER_QUOTA_IMAP_PORT"):
        config_from_environment(environ)


def test_the_port_is_not_read_without_a_master_file() -> None:
    assert config_from_environment({"DMS_MANAGER_QUOTA_IMAP_PORT": "abc"}) is None


def test_a_background_read_answers_loading_at_once_and_collects_off_the_caller_thread(tmp_path: Path) -> None:
    release, listed = threading.Event(), []

    def lister() -> list[str] | None:
        listed.append(threading.current_thread())
        release.wait(2)
        return []

    (tmp_path / "master.json").write_text(json.dumps({"username": "m", "password": "p"}))
    reader = imap_quota.ImapQuotaUsageReader(
        ImapQuotaConfig(tmp_path / "master.json", tls_hostname=HOSTNAME), lister, background=True
    )
    first = reader.read()
    assert not first.available
    assert first.reason == imap_quota.REASON_LOADING
    assert reader.read().reason == imap_quota.REASON_LOADING
    release.set()
    deadline = datetime.now(UTC) + timedelta(seconds=2)
    while ((read := reader.read()).pending or not read.available) and datetime.now(UTC) < deadline:
        time.sleep(0.005)
    assert reader.read().available
    assert len(listed) == 1
    assert listed[0] is not threading.current_thread()


def _wizard_reader(server: FakeImap, master_file: Path, managed_dir: Path | None) -> ImapQuotaUsageReader:
    config = ImapQuotaConfig(
        master_file, "127.0.0.1", server.port, timeout=3, tls_dir=master_file.parent, managed_dir=managed_dir
    )
    return ImapQuotaUsageReader(config, lambda: list(server.quotas), lambda: START)


def _wizard_hostname(directory: Path, name: str) -> Path:
    (directory / "start").mkdir(parents=True)
    (directory / "start" / "OVERRIDE_HOSTNAME").write_text(name)
    return directory


def test_the_certificate_is_verified_against_the_wizard_hostname_not_the_network_target(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    managed = _wizard_hostname(tmp_path / "managed", HOSTNAME)
    reader = _wizard_reader(server, write_credential(tmp_path / "s", pki[0]), managed)
    assert reader.read().available is True


def test_a_certificate_for_another_host_than_the_wizard_entered_is_refused(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    managed = _wizard_hostname(tmp_path / "managed", "other.example.org")
    reader = _wizard_reader(server, write_credential(tmp_path / "s", pki[0]), managed)
    snapshot = reader.read()
    assert (snapshot.available, snapshot.reason) == (False, imap_quota.REASON_TLS)
    assert "LOGIN" not in server.verbs


def test_without_a_known_certificate_hostname_nothing_is_connected(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    reader = _wizard_reader(server, write_credential(tmp_path / "s", pki[0]), None)
    snapshot = reader.read()
    assert (snapshot.available, snapshot.reason) == (False, imap_quota.REASON_TLS_IDENTITY)
    assert server.verbs == []


def test_an_unreadable_trust_anchor_fails_closed(tmp_path: Path, server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    master_file = write_credential(tmp_path / "s", b"not a certificate")
    snapshot = make_reader(server, master_file, list(server.quotas)).read()
    assert (snapshot.available, snapshot.reason) == (False, imap_quota.REASON_TLS)
    assert "LOGIN" not in server.verbs


def _private_ca_reader(
    tmp_path: Path, private_ca, *, explicit: bool, bundle_preamble: bytes = b""
) -> tuple[FakeImap, ImapQuotaUsageReader]:
    pki = private_ca(HOSTNAME)
    server = FakeImap(pki.leaf + pki.ca, pki.leaf_key, tmp_path, {"a@mail-test.org": b"(STORAGE 1 10)"})
    master_file = write_credential(tmp_path / "s", pki.leaf + pki.ca)
    ca_file = tmp_path / "private-ca.pem"
    ca_file.write_bytes(bundle_preamble + pki.ca)
    config = ImapQuotaConfig(
        master_file,
        "127.0.0.1",
        server.port,
        HOSTNAME,
        timeout=3,
        tls_dir=master_file.parent,
        explicit_ca_file=ca_file if explicit else None,
    )
    return server, ImapQuotaUsageReader(config, lambda: list(server.quotas), lambda: START)


@pytest.mark.parametrize("bundle_preamble", [b"", "# Autorité racine privée\n".encode()])
def test_a_private_ca_chain_is_trusted_through_the_explicit_ca_file(
    tmp_path: Path, private_ca, bundle_preamble: bytes
) -> None:
    server, reader = _private_ca_reader(tmp_path, private_ca, explicit=True, bundle_preamble=bundle_preamble)
    try:
        assert reader.read().available is True
    finally:
        server.close()


def test_a_private_ca_chain_without_an_explicit_ca_file_is_not_trusted(tmp_path: Path, private_ca) -> None:
    server, reader = _private_ca_reader(tmp_path, private_ca, explicit=False)
    try:
        snapshot = reader.read()
        assert (snapshot.available, snapshot.reason) == (False, imap_quota.REASON_TLS)
        assert "LOGIN" not in server.verbs
    finally:
        server.close()


def test_the_explicit_ca_file_comes_from_the_environment() -> None:
    environ = {"DMS_MANAGER_QUOTA_MASTER_FILE": "/srv/m.json", "DMS_MANAGER_IMAP_CA_FILE": "/srv/ca.pem"}
    config = config_from_environment(environ)
    assert config is not None
    assert config.explicit_ca_file == Path("/srv/ca.pem")


def test_certificate_and_hostname_verification_are_mandatory(
    tmp_path: Path,
    pki: tuple[bytes, bytes],
    server_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contexts: list[ssl.SSLContext] = []
    create = ssl.create_default_context

    def record(*args: object, **kwargs: object) -> ssl.SSLContext:
        contexts.append(create(*args, **kwargs))
        return contexts[-1]

    monkeypatch.setattr(imap_quota.ssl, "create_default_context", record)
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    make_reader(server, write_credential(tmp_path / "s", pki[0]), list(server.quotas)).read()
    make_reader(server, write_credential(tmp_path / "t", None), list(server.quotas)).read()
    assert len(contexts) == TWO
    assert all(context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname for context in contexts)


def test_an_explicit_override_wins_over_the_wizard_hostname(tmp_path: Path) -> None:
    managed = _wizard_hostname(tmp_path / "managed", "wizard.example.org")
    config = ImapQuotaConfig(tmp_path / "m.json", tls_hostname="override.example.org", managed_dir=managed)
    assert config.certificate_hostname() == "override.example.org"
    assert ImapQuotaConfig(tmp_path / "m.json", managed_dir=managed).certificate_hostname() == "wizard.example.org"


def test_a_failed_mailbox_row_says_why_it_is_unknown(tmp_path: Path, pki: tuple[bytes, bytes], server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)", "b@mail-test.org": FAIL})
    addresses = ["a@mail-test.org", "b@mail-test.org", "fresh@mail-test.org"]
    snapshot = make_reader(server, write_credential(tmp_path / "s", pki[0]), addresses).read()
    reasons = {box.address: box.reason for box in snapshot.mailboxes}
    assert reasons == {
        "a@mail-test.org": None,
        "b@mail-test.org": imap_quota.ROW_QUERY_FAILED,
        "fresh@mail-test.org": imap_quota.ROW_NOT_YET_KNOWN,
    }
    assert snapshot.pending is False


def test_the_first_background_read_is_pending_per_row_until_it_finishes(
    tmp_path: Path,
    pki: tuple[bytes, bytes],
    server_factory,
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)", "b@mail-test.org": b"(STORAGE 2 10)"})
    master_file = write_credential(tmp_path / "s", pki[0])
    config = ImapQuotaConfig(master_file, "127.0.0.1", server.port, HOSTNAME, timeout=3, tls_dir=master_file.parent)
    gate, second_started = threading.Event(), threading.Event()

    class SlowSecond(ImapQuotaUsageReader):
        def _read_mailbox(self, context, credential, address, hostname):
            if address == "b@mail-test.org":
                second_started.set()
                assert gate.wait(5)
            return super()._read_mailbox(context, credential, address, hostname)

    reader = SlowSecond(config, lambda: list(server.quotas), lambda: START, background=True)
    placeholder = reader.read()
    assert placeholder.pending is True
    assert placeholder.available is False
    assert placeholder.reason == imap_quota.REASON_LOADING
    assert second_started.wait(5)
    partial = reader.read()
    assert partial.pending is True
    assert {box.address: box.state for box in partial.mailboxes} == {
        "a@mail-test.org": "ok",
        "b@mail-test.org": "pending",
    }
    gate.set()
    deadline = datetime.now(UTC) + timedelta(seconds=5)
    while reader.read().pending and datetime.now(UTC) < deadline:
        time.sleep(0.005)
    final = reader.read()
    assert final.pending is False
    assert [box.state for box in final.mailboxes] == ["ok", "ok"]


def test_a_failed_first_background_read_is_final_and_never_stays_pending(
    tmp_path: Path, pki: tuple[bytes, bytes], server_factory
) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    master_file = write_credential(tmp_path / "s", pki[0])
    config = ImapQuotaConfig(master_file, "127.0.0.1", server.port, HOSTNAME, timeout=3, tls_dir=master_file.parent)

    def addresses() -> list[str]:
        raise RuntimeError

    reader = ImapQuotaUsageReader(config, addresses, lambda: START, background=True)
    assert reader.read().pending is True
    deadline = datetime.now(UTC) + timedelta(seconds=5)
    while reader.read().pending and datetime.now(UTC) < deadline:
        time.sleep(0.005)
    failed = reader.read()
    assert failed.pending is False
    assert failed.available is False
    assert failed.reason == imap_quota.REASON_READ_FAILED


def test_a_permanent_gap_is_not_pending(tmp_path: Path, server_factory) -> None:
    server = server_factory({"a@mail-test.org": b"(STORAGE 1 10)"})
    missing = tmp_path / "none" / "quota-master.json"
    config = ImapQuotaConfig(missing, "127.0.0.1", server.port, HOSTNAME, timeout=3)
    reader = ImapQuotaUsageReader(config, lambda: ["a@mail-test.org"], lambda: START, background=True)
    reader.read()
    deadline = datetime.now(UTC) + timedelta(seconds=5)
    while reader.read().pending and datetime.now(UTC) < deadline:
        time.sleep(0.005)
    final = reader.read()
    assert final.reason == imap_quota.REASON_NOT_PROVISIONED
    assert final.pending is False
