#!/usr/bin/env python3
#
# tests/provisioning/test_inputs_and_tls.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Name checks, certificate validation and the status of an earlier provisioning marker (Requirement 52)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pydantic import TypeAdapter, ValidationError

from app.provisioning.inputs import check_dns_name
from app.provisioning.service import MARKER_FILE, STATE_COMPLETE, Marker
from app.provisioning.tls import CertificateError, generate_self_signed, validate_pair
from app.schemas.domain import DomainName
from app.services.provisioning_status import prepared_status

if TYPE_CHECKING:
    from pathlib import Path

HOST = "mail.mail-test.org"
DOMAIN = "mail-test.org"


def test_validate_pair_rejects_wrong_san_mismatch_and_expiry() -> None:
    cert_pem, key_pem = generate_self_signed(HOST)
    with pytest.raises(CertificateError, match="alternative name"):
        validate_pair(cert_pem, key_pem, "other.mail-test.org")
    with pytest.raises(CertificateError, match="does not belong"):
        validate_pair(cert_pem, generate_self_signed(HOST)[1], HOST)
    info = validate_pair(cert_pem, key_pem, HOST, now=datetime.now(UTC) + timedelta(days=400))
    assert info.expired
    assert info.self_signed


def test_self_signed_needs_a_signature_by_the_own_key_not_only_a_matching_name() -> None:
    issuer = ec.generate_private_key(ec.SECP256R1())
    leaf = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    moment = datetime.now(UTC)

    def issue(issuer_name: x509.Name) -> bytes:
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(issuer_name)
            .public_key(leaf.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(moment - timedelta(minutes=1))
            .not_valid_after(moment + timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
            .sign(issuer, hashes.SHA256())
        )
        return certificate.public_bytes(serialization.Encoding.PEM)

    key_pem = leaf.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
    assert not validate_pair(issue(name), key_pem, HOST).self_signed
    assert not validate_pair(issue(ca_name), key_pem, HOST).self_signed


@pytest.mark.parametrize(
    ("name", "fragment"),
    [
        ("", "is not set"),
        ("mail.example.com", "placeholder"),
        ("localhost", "fully qualified"),
        ("Bad_Domain", "lowercase"),
    ],
)
def test_an_invalid_name_is_rejected_with_a_reason(name: str, fragment: str) -> None:
    assert fragment in (check_dns_name(name, "the mail hostname") or "")


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("mail.example.de", True),
        ("example.xn--p1ai", True),
        ("mail.xn--80ak6aa92e.xn--p1ai", True),
        ("host.123", False),
        ("host.xn--", False),
        ("host.b-", False),
        ("host.a", False),
        ("host", False),
    ],
)
def test_the_name_check_and_the_domain_model_share_the_domain_rule(name: str, valid: bool) -> None:
    try:
        TypeAdapter(DomainName).validate_python(name)
        model_valid = True
    except ValidationError:
        model_valid = False
    assert model_valid is valid
    assert (check_dns_name(name, "the mail hostname") is None) is valid


def test_the_prepared_status_follows_the_marker(tmp_path: Path) -> None:
    assert prepared_status(tmp_path).status == "unknown"
    marker = Marker(
        STATE_COMPLETE, HOST, DOMAIN, "self-signed", f"postmaster@{DOMAIN}", "a", "b", "c", "2026-01-01T00:00:00+00:00"
    )
    (tmp_path / MARKER_FILE).write_bytes(marker.to_bytes())
    assert prepared_status(tmp_path).status == "ready"
