#!/usr/bin/env python3
#
# tests/adapters/test_imap_login.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""IMAP login verifier configuration: the port comes from the environment or is refused."""

from __future__ import annotations

import socket
import ssl
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.adapters.imap_login import (
    CA_FILE_ENV,
    DEFAULT_PORT,
    HOST_ENV,
    MANAGED_DIR_ENV,
    PORT_ENV,
    TLS_DIR_ENV,
    ImapLoginConfig,
    ImapLoginVerifier,
    config_from_environment,
)
from app.provisioning.tls import generate_self_signed
from app.startup import StartupError

HOST = "mailserver"


def _environ(port: str | None) -> dict[str, str]:
    environ = {HOST_ENV: HOST}
    if port is not None:
        environ[PORT_ENV] = port
    return environ


def test_the_port_variable_is_the_documented_one() -> None:
    assert PORT_ENV == "DMS_MANAGER_IMAP_PORT"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_unset_or_blank_port_keeps_the_default(value: str | None) -> None:
    config = config_from_environment(_environ(value))
    assert config is not None
    assert config.port == DEFAULT_PORT


@pytest.mark.parametrize(("value", "expected"), [("1", 1), ("143", 143), ("65535", 65535), (" 993 ", 993)])
def test_a_valid_port_is_used_and_surrounding_whitespace_is_ignored(value: str, expected: int) -> None:
    config = config_from_environment(_environ(value))
    assert config is not None
    assert config.port == expected


@pytest.mark.parametrize("value", ["0", "65536", "abc", "99x", "-1", "9.93", "+993", "٩٩٣"])
def test_an_invalid_port_is_a_configuration_error_naming_the_variable(value: str) -> None:
    with pytest.raises(StartupError, match=PORT_ENV):
        config_from_environment(_environ(value))


def test_the_port_is_not_read_without_a_dms_host() -> None:
    assert config_from_environment({PORT_ENV: "abc"}) is None


WIZARD_NAME = "mail.mail-test.org"
CREDENTIAL = "correct-horse-battery"
LOOPBACK = "127.0.0.1"


class _TlsImap:
    """Single-purpose implicit-TLS IMAP server that accepts exactly CREDENTIAL."""

    def __init__(self, certificate: bytes, key: bytes, tmp: Path) -> None:
        cert_file, key_file = tmp / "srv-cert.pem", tmp / "srv-key.pem"
        cert_file.write_bytes(certificate)
        key_file.write_bytes(key)
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(cert_file, key_file)
        self._socket = socket.socket()
        self._socket.bind((LOOPBACK, 0))
        self._socket.listen(8)
        self.port = self._socket.getsockname()[1]
        self._stopped = False
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self) -> None:
        self._stopped = True
        self._socket.close()

    def _serve(self) -> None:
        while not self._stopped:
            try:
                raw, _ = self._socket.accept()
                raw.settimeout(5)
            except OSError:
                return
            try:
                with self._context.wrap_socket(raw, server_side=True) as stream:
                    self._session(stream)
            except ssl.SSLError, OSError:
                continue

    def _session(self, stream: ssl.SSLSocket) -> None:
        stream.sendall(b"* OK ready\r\n")
        reader = stream.makefile("rb")
        for line in reader:
            tag, _, rest = line.decode().strip().partition(" ")
            verb = rest.split(" ", 1)[0].upper()
            if verb == "LOGIN":
                good = CREDENTIAL in rest
                stream.sendall(f"{tag} {'OK' if good else 'NO [AUTHENTICATIONFAILED]'} done\r\n".encode())
            elif verb == "LOGOUT":
                stream.sendall(f"* BYE\r\n{tag} OK done\r\n".encode())
                return
            else:
                stream.sendall(f"* CAPABILITY IMAP4rev1\r\n{tag} OK done\r\n".encode())


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[_TlsImap, Path, Path]]:
    """A server with a wizard-style self-signed certificate, plus the TLS and managed directories holding it."""
    certificate, key = generate_self_signed(WIZARD_NAME)
    tls_dir, managed_dir = tmp_path / "tls", tmp_path / "managed"
    (managed_dir / "start").mkdir(parents=True)
    tls_dir.mkdir()
    (tls_dir / "fullchain.pem").write_bytes(certificate)
    (managed_dir / "start" / "OVERRIDE_HOSTNAME").write_text(WIZARD_NAME, encoding="ascii")
    server = _TlsImap(certificate, key, tmp_path)
    yield server, tls_dir, managed_dir
    server.close()


def _verifier(
    port: int,
    *,
    tls_hostname: str = "",
    ca_file: Path | None = None,
    tls_dir: Path | None = None,
    managed_dir: Path | None = None,
) -> ImapLoginVerifier:
    config = ImapLoginConfig(
        LOOPBACK,
        port,
        settle_seconds=0,
        timeout=5,
        tls_hostname=tls_hostname,
        ca_file=ca_file,
        tls_dir=tls_dir,
        managed_dir=managed_dir,
    )
    return ImapLoginVerifier(config)


def test_the_installed_self_signed_certificate_is_trusted_as_the_only_anchor(served) -> None:
    server, tls_dir, managed_dir = served
    verifier = _verifier(server.port, tls_dir=tls_dir, managed_dir=managed_dir)
    assert verifier.login("a@mail-test.org", CREDENTIAL) is True
    assert verifier.login("a@mail-test.org", "wrong") is False


def test_another_self_signed_certificate_is_not_trusted(served, tmp_path: Path) -> None:
    _, tls_dir, managed_dir = served
    other_cert, other_key = generate_self_signed(WIZARD_NAME)
    impostor = _TlsImap(other_cert, other_key, tmp_path)
    try:
        verifier = _verifier(impostor.port, tls_dir=tls_dir, managed_dir=managed_dir)
        assert verifier.login("a@mail-test.org", CREDENTIAL) is None
    finally:
        impostor.close()


def test_a_certificate_name_other_than_the_wizard_hostname_is_refused(served) -> None:
    server, tls_dir, managed_dir = served
    (managed_dir / "start" / "OVERRIDE_HOSTNAME").write_text("elsewhere.mail-test.org", encoding="ascii")
    verifier = _verifier(server.port, tls_dir=tls_dir, managed_dir=managed_dir)
    assert verifier.login("a@mail-test.org", CREDENTIAL) is None


def test_without_a_known_wizard_hostname_nothing_is_verified_or_sent(served) -> None:
    server, tls_dir, managed_dir = served
    (managed_dir / "start" / "OVERRIDE_HOSTNAME").unlink()
    verifier = _verifier(server.port, tls_dir=tls_dir, managed_dir=managed_dir)
    assert verifier.login("a@mail-test.org", CREDENTIAL) is None


def test_an_explicit_ca_file_wins_over_the_installed_certificate(served, tmp_path: Path) -> None:
    server, tls_dir, managed_dir = served
    other_cert, _ = generate_self_signed(WIZARD_NAME)
    elsewhere = tmp_path / "operator-ca.pem"
    elsewhere.write_bytes(other_cert)
    refused = _verifier(
        server.port, tls_hostname=WIZARD_NAME, ca_file=elsewhere, tls_dir=tls_dir, managed_dir=managed_dir
    )
    assert refused.login("a@mail-test.org", CREDENTIAL) is None
    installed = tls_dir / "fullchain.pem"
    accepted = _verifier(server.port, tls_hostname=WIZARD_NAME, ca_file=installed)
    assert accepted.login("a@mail-test.org", CREDENTIAL) is True


def test_a_chain_that_is_not_self_signed_keeps_the_system_trust_store(served) -> None:
    server, tls_dir, managed_dir = served
    ca_key, leaf_key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, WIZARD_NAME)])
    now = datetime.now(UTC)
    leaf = (
        x509.CertificateBuilder()
        .subject_name(leaf_name)
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(WIZARD_NAME)]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    (tls_dir / "fullchain.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    config = ImapLoginConfig(LOOPBACK, server.port, tls_dir=tls_dir, managed_dir=managed_dir)
    assert config.trust() == (None, LOOPBACK)
    assert _verifier(server.port, tls_dir=tls_dir, managed_dir=managed_dir).login("a@mail-test.org", CREDENTIAL) is None


def test_a_private_ca_chain_needs_the_explicit_ca_file(tmp_path: Path, private_ca) -> None:
    pki = private_ca(WIZARD_NAME)
    server = _TlsImap(pki.leaf + pki.ca, pki.leaf_key, tmp_path)
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    (tls_dir / "fullchain.pem").write_bytes(pki.leaf + pki.ca)
    ca_file = tmp_path / "private-ca.pem"
    ca_file.write_bytes(pki.ca)
    try:
        without = _verifier(server.port, tls_hostname=WIZARD_NAME, tls_dir=tls_dir)
        assert without.login("a@mail-test.org", CREDENTIAL) is None
        explicit = _verifier(server.port, tls_hostname=WIZARD_NAME, tls_dir=tls_dir, ca_file=ca_file)
        assert explicit.login("a@mail-test.org", CREDENTIAL) is True
    finally:
        server.close()


def test_the_directories_come_from_the_environment(tmp_path: Path) -> None:
    config = config_from_environment(
        {HOST_ENV: HOST, TLS_DIR_ENV: str(tmp_path / "t"), MANAGED_DIR_ENV: str(tmp_path / "m"), CA_FILE_ENV: ""}
    )
    assert config is not None
    assert config.tls_dir == tmp_path / "t"
    assert config.managed_dir == tmp_path / "m"
    assert config.ca_file is None
