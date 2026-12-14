#!/usr/bin/env python3
#
# app/provisioning/tls.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Certificate generation and validation for the SSL_TYPE=manual files (Requirement 52)."""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

if TYPE_CHECKING:
    from pathlib import Path

CERT_FILE = "fullchain.pem"
KEY_FILE = "privkey.pem"
SELF_SIGNED_DAYS = 365
ORGANIZATION = "DMS Manager self-signed (NOT publicly trusted)"
_MAX_COMMON_NAME = 64
_HANDSHAKE_ROUNDS = 16
_EXPIRY_WARNING = timedelta(days=30)


class CertificateError(ValueError):
    """The certificate or key is unusable; the message says why and never contains key material."""


@dataclass(frozen=True)
class CertificateInfo:
    not_after: datetime
    self_signed: bool
    expired: bool
    expires_soon: bool


def generate_self_signed(hostname: str, *, now: datetime | None = None) -> tuple[bytes, bytes]:
    """PEM certificate and unencrypted PEM key with a SAN for the hostname."""
    moment = now or datetime.now(UTC)
    key = ec.generate_private_key(ec.SECP256R1())
    attributes = [x509.NameAttribute(NameOID.ORGANIZATION_NAME, ORGANIZATION)]
    if len(hostname) <= _MAX_COMMON_NAME:
        attributes.append(x509.NameAttribute(NameOID.COMMON_NAME, hostname))
    name = x509.Name(attributes)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(moment - timedelta(minutes=5))
        .not_valid_after(moment + timedelta(days=SELF_SIGNED_DAYS))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return certificate.public_bytes(serialization.Encoding.PEM), key_pem


def validate_pair(cert_pem: bytes, key_pem: bytes, hostname: str, *, now: datetime | None = None) -> CertificateInfo:
    """Check parsing, key match, SAN and the start of validity, raising CertificateError on a failure.
    Expiry is reported in the returned CertificateInfo, not raised; the caller decides what an expired pair means.
    """
    moment = now or datetime.now(UTC)
    try:
        certificate = x509.load_pem_x509_certificate(cert_pem)
    except ValueError as error:
        message = "the certificate file is not a valid PEM certificate"
        raise CertificateError(message) from error
    try:
        key = serialization.load_pem_private_key(key_pem, password=None)
    except (ValueError, TypeError) as error:
        message = "the key file is not a valid unencrypted PEM private key"
        raise CertificateError(message) from error
    public = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    if key.public_key().public_bytes(*public) != certificate.public_key().public_bytes(*public):
        message = "the private key does not belong to the certificate"
        raise CertificateError(message)
    if not _covers(certificate, hostname):
        message = f"the certificate has no subject alternative name for {hostname}"
        raise CertificateError(message)
    if moment < certificate.not_valid_before_utc:
        message = "the certificate is not yet valid"
        raise CertificateError(message)
    not_after = certificate.not_valid_after_utc
    return CertificateInfo(
        not_after=not_after,
        self_signed=_self_signed(certificate),
        expired=moment > not_after,
        expires_soon=moment > not_after - _EXPIRY_WARNING,
    )


@dataclass(frozen=True)
class PairObservation:
    """Independent facts about an installed pair; None means unknown, never a fabricated valid."""

    pair_valid: bool | None = None
    hostname_match: bool | None = None
    expired: bool | None = None
    not_after: datetime | None = None
    error: str | None = None


def observe_pair(cert_pem: bytes, key_pem: bytes, hostname: str, *, now: datetime | None = None) -> PairObservation:
    """Report pair validity, hostname coverage and expiry separately, without relying on error texts."""
    moment = now or datetime.now(UTC)
    try:
        certificate = x509.load_pem_x509_certificate(cert_pem)
    except ValueError:
        return PairObservation(error="the certificate file is not a valid PEM certificate")
    covered = _covers(certificate, hostname)
    not_after = certificate.not_valid_after_utc
    dates = {"hostname_match": covered, "expired": moment > not_after, "not_after": not_after}
    try:
        key = serialization.load_pem_private_key(key_pem, password=None)
    except ValueError, TypeError:
        return PairObservation(**dates, error="the key file is not a valid unencrypted PEM private key")
    public = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    if key.public_key().public_bytes(*public) != certificate.public_key().public_bytes(*public):
        return PairObservation(pair_valid=False, **dates, error="the private key does not belong to the certificate")
    error = None
    if not covered:
        error = f"the certificate has no subject alternative name for {hostname}"
    elif moment < certificate.not_valid_before_utc:
        # Not-yet-valid is neither expired nor usable, so expiry stays unknown for the consumers.
        error = "the certificate is not yet valid"
        dates["expired"] = None
    return PairObservation(pair_valid=True, **dates, error=error)


def _self_signed(certificate: x509.Certificate) -> bool:
    """Self-issued and verifiable with its own key; a matching name alone does not prove the signature."""
    if certificate.issuer != certificate.subject:
        return False
    try:
        certificate.verify_directly_issued_by(certificate)
    except InvalidSignature, ValueError, TypeError:
        return False
    return True


def handshake(cert_path: Path, key_path: Path, hostname: str, *, trust_certificate: bool) -> None:
    """In-memory TLS handshake; with trust_certificate the client verifies chain and hostname."""
    try:
        server_context = _server_context(cert_path, key_path)
        client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client_context.minimum_version = ssl.TLSVersion.TLSv1_2
        if trust_certificate:
            client_context.load_verify_locations(cafile=cert_path)
        else:
            client_context.check_hostname = False
            client_context.verify_mode = ssl.CERT_NONE
        _run_handshake(server_context, client_context, hostname)
    except (ssl.SSLError, OSError) as error:
        message = f"the TLS handshake with the certificate failed: {error.__class__.__name__}"
        raise CertificateError(message) from error


def chain_is_trusted(cert_path: Path, key_path: Path, hostname: str, *, cafile: Path | None = None) -> bool:
    """True when a client verifies the served chain and hostname against `cafile` or the system trust store."""
    try:
        client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client_context.minimum_version = ssl.TLSVersion.TLSv1_2
        if cafile is None:
            client_context.load_default_certs()
        else:
            client_context.load_verify_locations(cafile=cafile)
        _run_handshake(_server_context(cert_path, key_path), client_context, hostname)
    except ssl.SSLError, OSError, CertificateError:
        return False
    return True


def _server_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert_path, key_path)
    return context


def _run_handshake(server_context: ssl.SSLContext, client_context: ssl.SSLContext, hostname: str) -> None:
    client_in, client_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    server_in, server_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_context.wrap_bio(client_in, client_out, server_hostname=hostname)
    server = server_context.wrap_bio(server_in, server_out, server_side=True)
    pending = [client, server]
    for _ in range(_HANDSHAKE_ROUNDS):
        for side in tuple(pending):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                continue
            pending.remove(side)
        server_in.write(client_out.read())
        client_in.write(server_out.read())
        if not pending:
            return
    message = "the TLS handshake did not complete"
    raise CertificateError(message)


def _covers(certificate: x509.Certificate, hostname: str) -> bool:
    try:
        extension = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    except x509.ExtensionNotFound:
        return False
    for name in extension.value.get_values_for_type(x509.DNSName):
        lowered = name.lower()
        if lowered == hostname:
            return True
        if lowered.startswith("*.") and hostname.partition(".")[2] == lowered[2:]:
            return True
    return False
