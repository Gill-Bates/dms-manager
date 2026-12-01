#!/usr/bin/env python3
#
# app/services/onboarding_tls.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""TLS step of the onboarding wizard: three modes and their validation (design 7, step 3).

A self-signed certificate is for local tests only; production needs a chain that clients verify. Only
a fingerprint is kept from an existing certificate; the key is validated, handed to the safe file writer by the
onboarding service and never stored in the database.
"""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from itertools import pairwise
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import BaseModel, ConfigDict, SecretStr

from app.provisioning.tls import CERT_FILE, KEY_FILE, CertificateError, chain_is_trusted, validate_pair

CERTIFICATE = "certificate_pem"
PRIVATE_KEY = "private_key_pem"
ACKNOWLEDGE = "acknowledge_untrusted"
_MAX_CERTIFICATE_CHARS = 65_536
_MAX_KEY_CHARS = 16_384
_MIN_RSA_BITS = 2048
_EXPIRY_WARNING = timedelta(days=30)


class TlsMode(StrEnum):
    SELF_SIGNED = "self_signed"
    EXISTING = "existing"
    EXTERNAL = "external"


class TrustLevel(StrEnum):
    LOCAL_TEST_ONLY = "local_test_only"
    PUBLICLY_TRUSTED = "publicly_trusted"
    NOT_PUBLICLY_TRUSTED = "not_publicly_trusted"
    UNVERIFIED = "unverified"


class TlsInput(BaseModel):
    """Logical input of step 3; the key is a secret and absent from every representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: TlsMode
    certificate_pem: str = ""
    private_key_pem: SecretStr = SecretStr("")
    acknowledge_untrusted: bool = False


@dataclass(frozen=True)
class TlsAssessment:
    mode: TlsMode
    problems: dict[str, str]
    trust: TrustLevel
    warnings: tuple[str, ...]
    fingerprint: str | None = None
    not_after: datetime | None = None

    @property
    def production_ready(self) -> bool:
        return not self.problems and self.trust is TrustLevel.PUBLICLY_TRUSTED


def assess_tls(
    data: TlsInput, hostname: str, *, now: datetime | None = None, trust_cafile: Path | None = None
) -> TlsAssessment:
    """Validate one TLS choice for `hostname`; `trust_cafile` replaces the system trust store (tests)."""
    moment = now or datetime.now(UTC)
    if data.mode is TlsMode.EXISTING:
        return _existing(data, hostname, moment, trust_cafile)
    problems = _unexpected_material(data)
    if data.mode is TlsMode.SELF_SIGNED:
        if not data.acknowledge_untrusted:
            problems[ACKNOWLEDGE] = "confirm that a self-signed certificate is for local tests only"
        warning = (
            "A self-signed certificate is not trusted by mail clients or other servers; use it for local tests "
            "and the setup phase only."
        )
        return TlsAssessment(data.mode, problems, TrustLevel.LOCAL_TEST_ONLY, (warning,))
    warning = (
        f"Externally managed: DMS Manager writes, checks and renews nothing. You provide {CERT_FILE} and {KEY_FILE} "
        f"for {hostname} in the certificates directory before the mail server starts."
    )
    return TlsAssessment(data.mode, problems, TrustLevel.UNVERIFIED, (warning,))


def _unexpected_material(data: TlsInput) -> dict[str, str]:
    problems: dict[str, str] = {}
    if data.certificate_pem:
        problems[CERTIFICATE] = f"this mode takes no certificate; choose {TlsMode.EXISTING.value} to supply one"
    if data.private_key_pem.get_secret_value():
        problems[PRIVATE_KEY] = f"this mode takes no private key; choose {TlsMode.EXISTING.value} to supply one"
    return problems


def _existing(data: TlsInput, hostname: str, moment: datetime, trust_cafile: Path | None) -> TlsAssessment:
    key_pem = data.private_key_pem.get_secret_value()
    problems = _size_problems(data.certificate_pem, key_pem)
    if problems:
        return TlsAssessment(data.mode, problems, TrustLevel.UNVERIFIED, ())
    chain = _parse_chain(data.certificate_pem)
    if isinstance(chain, str):
        return TlsAssessment(data.mode, {CERTIFICATE: chain}, TrustLevel.UNVERIFIED, ())
    problems = _chain_problems(chain, moment)
    leaf_pem = chain[0].public_bytes(serialization.Encoding.PEM)
    info = None
    try:
        info = validate_pair(leaf_pem, key_pem.encode(), hostname, now=moment)
    except CertificateError as error:
        problems.setdefault(CERTIFICATE if str(error).startswith("the certificate") else PRIVATE_KEY, str(error))
    if info is not None and info.expired:
        problems.setdefault(CERTIFICATE, "the certificate has expired")
    if is_weak_key(chain[0].public_key()):
        problems.setdefault(PRIVATE_KEY, f"the key is weak: RSA below {_MIN_RSA_BITS} bits")
    fingerprint = hashlib.sha256(chain[0].public_bytes(serialization.Encoding.DER)).hexdigest()
    not_after = chain[0].not_valid_after_utc
    warnings: list[str] = []
    if info is not None and info.expires_soon and not info.expired:
        warnings.append(f"The certificate expires on {not_after.date().isoformat()}; renew it soon.")
    if chain[0].issuer == chain[0].subject:
        if not data.acknowledge_untrusted:
            problems[ACKNOWLEDGE] = "confirm that a self-signed certificate is for local tests only"
        warnings.append("The certificate is self-signed and not trusted by mail clients or other servers.")
        trust = TrustLevel.LOCAL_TEST_ONLY
    elif problems:
        trust = TrustLevel.UNVERIFIED
    else:
        trust = _trust(chain, key_pem, hostname, trust_cafile)
        if trust is TrustLevel.NOT_PUBLICLY_TRUSTED:
            warnings.append("The chain does not lead to a publicly trusted authority; clients may refuse it.")
    return TlsAssessment(data.mode, problems, trust, tuple(warnings), fingerprint, not_after)


def is_weak_key(public: object) -> bool:
    """RSA keys below 2048 bits."""
    return isinstance(public, rsa.RSAPublicKey) and public.key_size < _MIN_RSA_BITS


def _size_problems(certificate_pem: str, key_pem: str) -> dict[str, str]:
    problems: dict[str, str] = {}
    if len(certificate_pem) > _MAX_CERTIFICATE_CHARS:
        problems[CERTIFICATE] = "the certificate input is too large"
    if len(key_pem) > _MAX_KEY_CHARS:
        problems[PRIVATE_KEY] = "the key input is too large"
    return problems


def _parse_chain(text: str) -> list[x509.Certificate] | str:
    try:
        chain = x509.load_pem_x509_certificates(text.encode())
    except ValueError:
        return "the certificate file is not a valid PEM certificate chain"
    return chain or "the certificate file holds no certificate"


def _chain_problems(chain: list[x509.Certificate], moment: datetime) -> dict[str, str]:
    for position, certificate in enumerate(chain):
        label = "the certificate" if position == 0 else f"certificate {position + 1} of the chain"
        if moment > certificate.not_valid_after_utc:
            return {CERTIFICATE: f"{label} has expired"}
        if moment < certificate.not_valid_before_utc:
            return {CERTIFICATE: f"{label} is not yet valid"}
    for position, (certificate, issuer) in enumerate(pairwise(chain), 1):
        try:
            certificate.verify_directly_issued_by(issuer)
        except ValueError, TypeError, InvalidSignature:
            return {CERTIFICATE: f"the certificate chain is broken or in the wrong order after certificate {position}"}
    return {}


def _trust(chain: list[x509.Certificate], key_pem: str, hostname: str, cafile: Path | None) -> TrustLevel:
    with tempfile.TemporaryDirectory(prefix="dms-tls-") as directory:
        root = Path(directory)
        cert_path, key_path = root / CERT_FILE, root / KEY_FILE
        cert_path.write_bytes(b"".join(item.public_bytes(serialization.Encoding.PEM) for item in chain))
        key_path.touch(mode=0o600)
        key_path.write_text(key_pem, encoding="ascii")
        trusted = chain_is_trusted(cert_path, key_path, hostname, cafile=cafile)
    return TrustLevel.PUBLICLY_TRUSTED if trusted else TrustLevel.NOT_PUBLICLY_TRUSTED
