#!/usr/bin/env python3
#
# tests/services/test_onboarding_tls.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""TLS modes of the onboarding wizard: validation of chain, expiry, hostname and key pair."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID

from app.provisioning.tls import generate_self_signed
from app.services.onboarding_tls import TlsInput, TlsMode, TrustLevel, assess_tls, is_weak_key

if TYPE_CHECKING:
    from pathlib import Path

HOSTNAME = "mail.acme-corp.de"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


@dataclass
class Issued:
    certificate: x509.Certificate
    key: ec.EllipticCurvePrivateKey

    @property
    def pem(self) -> str:
        return self.certificate.public_bytes(serialization.Encoding.PEM).decode()

    @property
    def key_pem(self) -> str:
        return self.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()


def issue(
    subject: str,
    signer: Issued | None = None,
    *,
    san: str | None = None,
    ca: bool = False,
    valid: tuple[timedelta, timedelta] = (timedelta(days=-1), timedelta(days=90)),
) -> Issued:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])
    issuer = signer.certificate.subject if signer else name
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW + valid[0])
        .not_valid_after(NOW + valid[1])
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if san:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
    certificate = builder.sign((signer.key if signer else key), hashes.SHA256())
    return Issued(certificate, key)


def existing(leaf: Issued, *chain: Issued, key: Issued | None = None, **extra: object) -> TlsInput:
    pem = leaf.pem + "".join(item.pem for item in chain)
    return TlsInput(
        mode=TlsMode.EXISTING,
        certificate_pem=pem,
        private_key_pem=(key or leaf).key_pem,
        **extra,  # type: ignore[arg-type]
    )


@pytest.fixture
def authority() -> Issued:
    return issue("Test Root CA", ca=True, valid=(timedelta(days=-1), timedelta(days=3650)))


def ca_file(tmp_path: Path, authority: Issued) -> Path:
    path = tmp_path / "ca.pem"
    path.write_text(authority.pem)
    return path


# --- self-signed: local test only ------------------------------------------------------------------------------


def test_self_signed_is_local_test_only_and_needs_the_acknowledgement() -> None:
    refused = assess_tls(TlsInput(mode=TlsMode.SELF_SIGNED), HOSTNAME, now=NOW)
    assert "acknowledge_untrusted" in refused.problems
    accepted = assess_tls(TlsInput(mode=TlsMode.SELF_SIGNED, acknowledge_untrusted=True), HOSTNAME, now=NOW)
    assert accepted.problems == {}
    assert accepted.trust is TrustLevel.LOCAL_TEST_ONLY
    assert accepted.production_ready is False
    assert any("not trusted" in warning for warning in accepted.warnings)


def test_self_signed_input_carries_no_certificate_material() -> None:
    data = TlsInput(mode=TlsMode.SELF_SIGNED, acknowledge_untrusted=True, certificate_pem="x")
    assessment = assess_tls(data, HOSTNAME, now=NOW)
    assert "certificate_pem" in assessment.problems


# --- existing certificate: positive ----------------------------------------------------------------------------


def test_a_valid_chain_from_a_trusted_root_is_production_ready(authority: Issued, tmp_path: Path) -> None:
    leaf = issue(HOSTNAME, authority, san=HOSTNAME)
    result = assess_tls(existing(leaf, authority), HOSTNAME, now=NOW, trust_cafile=ca_file(tmp_path, authority))
    assert result.problems == {}
    assert result.trust is TrustLevel.PUBLICLY_TRUSTED
    assert result.production_ready is True
    assert result.fingerprint
    assert result.not_after == NOW + timedelta(days=90)


def test_a_valid_chain_from_an_unknown_authority_is_not_production_ready(authority: Issued, tmp_path: Path) -> None:
    other = issue("Other CA", ca=True, valid=(timedelta(days=-1), timedelta(days=3650)))
    leaf = issue(HOSTNAME, authority, san=HOSTNAME)
    result = assess_tls(existing(leaf, authority), HOSTNAME, now=NOW, trust_cafile=ca_file(tmp_path, other))
    assert result.problems == {}
    assert result.trust is TrustLevel.NOT_PUBLICLY_TRUSTED
    assert result.production_ready is False


def test_a_wildcard_san_covers_the_hostname(authority: Issued, tmp_path: Path) -> None:
    leaf = issue(HOSTNAME, authority, san="*.acme-corp.de")
    result = assess_tls(existing(leaf, authority), HOSTNAME, now=NOW, trust_cafile=ca_file(tmp_path, authority))
    assert result.problems == {}


def test_a_self_signed_certificate_in_existing_mode_is_local_test_only() -> None:
    cert, key = generate_self_signed(HOSTNAME, now=NOW)
    data = TlsInput(mode=TlsMode.EXISTING, certificate_pem=cert.decode(), private_key_pem=key.decode())
    result = assess_tls(data, HOSTNAME, now=NOW)
    assert "acknowledge_untrusted" in result.problems
    acknowledged = assess_tls(data.model_copy(update={"acknowledge_untrusted": True}), HOSTNAME, now=NOW)
    assert acknowledged.problems == {}
    assert acknowledged.trust is TrustLevel.LOCAL_TEST_ONLY


# --- existing certificate: negative ----------------------------------------------------------------------------


def test_an_expired_certificate_is_refused(authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority, san=HOSTNAME, valid=(timedelta(days=-100), timedelta(days=-1)))
    result = assess_tls(existing(leaf, authority), HOSTNAME, now=NOW)
    assert "expired" in result.problems["certificate_pem"]


def test_a_certificate_that_is_not_yet_valid_is_refused(authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority, san=HOSTNAME, valid=(timedelta(days=2), timedelta(days=90)))
    result = assess_tls(existing(leaf, authority), HOSTNAME, now=NOW)
    assert "not yet valid" in result.problems["certificate_pem"]


def test_an_expired_intermediate_is_refused(authority: Issued) -> None:
    intermediate = issue("Old Intermediate", authority, ca=True, valid=(timedelta(days=-400), timedelta(days=-1)))
    leaf = issue(HOSTNAME, intermediate, san=HOSTNAME)
    result = assess_tls(existing(leaf, intermediate, authority), HOSTNAME, now=NOW)
    assert "expired" in result.problems["certificate_pem"]


def test_a_certificate_for_another_hostname_is_refused(authority: Issued) -> None:
    leaf = issue("mail.other.example", authority, san="mail.other.example")
    result = assess_tls(existing(leaf, authority), HOSTNAME, now=NOW)
    assert "subject alternative name" in result.problems["certificate_pem"]


def test_a_common_name_without_san_is_refused(authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority)
    result = assess_tls(existing(leaf, authority), HOSTNAME, now=NOW)
    assert "subject alternative name" in result.problems["certificate_pem"]


def test_a_key_that_does_not_belong_to_the_certificate_is_refused(authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority, san=HOSTNAME)
    stranger = issue(HOSTNAME, authority, san=HOSTNAME)
    result = assess_tls(existing(leaf, authority, key=stranger), HOSTNAME, now=NOW)
    assert "does not belong" in result.problems["private_key_pem"]


def test_a_broken_chain_is_refused(authority: Issued) -> None:
    other = issue("Other CA", ca=True, valid=(timedelta(days=-1), timedelta(days=3650)))
    leaf = issue(HOSTNAME, authority, san=HOSTNAME)
    result = assess_tls(existing(leaf, other), HOSTNAME, now=NOW)
    assert "chain" in result.problems["certificate_pem"]


def test_a_chain_in_the_wrong_order_is_refused(authority: Issued) -> None:
    intermediate = issue("Intermediate", authority, ca=True)
    leaf = issue(HOSTNAME, intermediate, san=HOSTNAME)
    result = assess_tls(existing(leaf, authority, intermediate), HOSTNAME, now=NOW)
    assert "chain" in result.problems["certificate_pem"]


@pytest.mark.parametrize(
    "garbage", ["", "not a certificate", "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"]
)
def test_garbage_instead_of_a_certificate_is_refused(garbage: str, authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority, san=HOSTNAME)
    data = TlsInput(mode=TlsMode.EXISTING, certificate_pem=garbage, private_key_pem=leaf.key_pem)
    assert "certificate_pem" in assess_tls(data, HOSTNAME, now=NOW).problems


def test_garbage_instead_of_a_key_is_refused(authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority, san=HOSTNAME)
    data = TlsInput(mode=TlsMode.EXISTING, certificate_pem=leaf.pem, private_key_pem="nope")
    assert "private_key_pem" in assess_tls(data, HOSTNAME, now=NOW).problems


def test_an_encrypted_key_is_refused(authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority, san=HOSTNAME)
    encrypted = leaf.key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"secret"),
    ).decode()
    data = TlsInput(mode=TlsMode.EXISTING, certificate_pem=leaf.pem, private_key_pem=encrypted)
    assert "unencrypted" in assess_tls(data, HOSTNAME, now=NOW).problems["private_key_pem"]


def test_an_rsa_key_below_2048_bits_is_weak() -> None:
    small = rsa.RSAPublicNumbers(65537, (1 << 1023) + 1).public_key()
    large = rsa.RSAPublicNumbers(65537, (1 << 2047) + 1).public_key()
    assert is_weak_key(small) is True
    assert is_weak_key(large) is False


def test_oversized_input_is_refused() -> None:
    data = TlsInput(mode=TlsMode.EXISTING, certificate_pem="A" * 200_000, private_key_pem="B")
    assert "too large" in assess_tls(data, HOSTNAME, now=NOW).problems["certificate_pem"]


def test_the_assessment_never_repeats_the_private_key(authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority, san="mail.other.example")
    result = assess_tls(existing(leaf, authority), HOSTNAME, now=NOW)
    text = repr(result) + str(result.problems) + str(result.warnings)
    assert "PRIVATE KEY" not in text
    assert leaf.key_pem.splitlines()[1] not in text


def test_the_input_repr_hides_the_key(authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority, san=HOSTNAME)
    assert "PRIVATE KEY" not in repr(existing(leaf, authority))


# --- external certificate management ---------------------------------------------------------------------------


def test_external_management_stores_no_material_and_is_not_verified_here() -> None:
    result = assess_tls(TlsInput(mode=TlsMode.EXTERNAL), HOSTNAME, now=NOW)
    assert result.problems == {}
    assert result.trust is TrustLevel.UNVERIFIED
    assert result.production_ready is False
    assert result.fingerprint is None
    assert any("Externally managed" in warning and "renews nothing" in warning for warning in result.warnings)


def test_external_management_refuses_pasted_material(authority: Issued) -> None:
    leaf = issue(HOSTNAME, authority, san=HOSTNAME)
    data = TlsInput(mode=TlsMode.EXTERNAL, certificate_pem=leaf.pem, private_key_pem=leaf.key_pem)
    problems = assess_tls(data, HOSTNAME, now=NOW).problems
    assert {"certificate_pem", "private_key_pem"} <= set(problems)
