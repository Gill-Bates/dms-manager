#!/usr/bin/env python3
#
# tests/provisioning/test_provisioning.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""First-start provisioning on temporary volumes (Requirements 50 to 56)."""

from __future__ import annotations

import io
import json
import logging
import stat
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from passlib.hash import sha512_crypt
from pydantic import TypeAdapter, ValidationError

from app.adapters.formats import ACCOUNTS_FORMAT
from app.provisioning import service
from app.provisioning.__main__ import EXIT_INPUT, EXIT_OK, EXIT_STATE, EXIT_STORAGE, main
from app.provisioning.inputs import InputError, ProvisioningInputs, check_dns_name, load_inputs
from app.provisioning.service import (
    ACCOUNTS_FILE,
    CREDENTIALS_FILE,
    MARKER_FILE,
    Outcome,
    ProvisioningError,
    StorageError,
    provision,
    read_credentials,
)
from app.provisioning.tls import (
    CERT_FILE,
    KEY_FILE,
    CertificateError,
    generate_self_signed,
    handshake,
    validate_pair,
)
from app.schemas.domain import DomainName
from app.services.provisioning_status import provisioning_status

PRIVATE_MODE = 0o600
MIN_PASSWORD_LENGTH = 32
HOST = "mail.mail-test.org"
DOMAIN = "mail-test.org"


@pytest.fixture
def volumes(tmp_path: Path) -> tuple[Path, Path, Path]:
    config, tls, secrets = tmp_path / "config", tmp_path / "tls", tmp_path / "secrets"
    for directory in (config, tls, secrets, tmp_path / "managed"):
        directory.mkdir()
    return config, tls, secrets


def managed_of(volumes: tuple[Path, Path, Path]) -> Path:
    return volumes[0].parent / "managed"


def make_inputs(volumes: tuple[Path, Path, Path], mode: str = "self-signed") -> ProvisioningInputs:
    return ProvisioningInputs(HOST, DOMAIN, mode, *volumes, managed_dir=managed_of(volumes))


def snapshot(*roots: Path) -> dict[str, tuple[bytes, int]]:
    if any(root.name == "config" for root in roots):
        roots = (*roots, roots[0].parent / "managed")
    return {
        str(path): (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _interrupt_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_install", lambda *_: (_ for _ in ()).throw(OSError(5, "I/O error")))


def test_empty_volumes_are_fully_prepared(volumes: tuple[Path, Path, Path]) -> None:
    config, tls, secrets = volumes
    assert provision(make_inputs(volumes)) is Outcome.PROVISIONED
    entries = ACCOUNTS_FORMAT.parse((managed_of(volumes) / ACCOUNTS_FILE).read_text()).entries
    assert [entry.address for entry in entries] == [f"postmaster@{DOMAIN}"]
    username, password = read_credentials(secrets) or ("", "")
    assert username == f"postmaster@{DOMAIN}"
    assert entries[0].password_hash.startswith("{SHA512-CRYPT}$6$")
    assert sha512_crypt.verify(password, entries[0].password_hash.removeprefix("{SHA512-CRYPT}"))
    assert not sha512_crypt.verify("wrong-password", entries[0].password_hash.removeprefix("{SHA512-CRYPT}"))
    assert len(password) >= MIN_PASSWORD_LENGTH
    marker = json.loads((config / MARKER_FILE).read_text())
    assert marker["state"] == "complete"
    assert marker["address"] == username
    assert stat.S_IMODE((tls / KEY_FILE).stat().st_mode) == PRIVATE_MODE
    assert stat.S_IMODE((secrets / CREDENTIALS_FILE).stat().st_mode) == PRIVATE_MODE
    assert not (config / ".provisioning-staging").exists()
    assert not (tls / ".provisioning-staging").exists()


def test_plaintext_and_key_never_reach_config_marker_or_logs(
    volumes: tuple[Path, Path, Path], caplog: pytest.LogCaptureFixture
) -> None:
    config, tls, secrets = volumes
    with caplog.at_level(logging.DEBUG):
        provision(make_inputs(volumes))
    password = (read_credentials(secrets) or ("", ""))[1]
    key_body = (tls / KEY_FILE).read_text().splitlines()[1]
    for text in (*(path.read_text() for path in config.rglob("*") if path.is_file()), caplog.text):
        assert password not in text
        assert key_body not in text
    assert str(tls / KEY_FILE) not in {str(path) for path in config.rglob("*")}


def test_certificate_matches_host_and_handshake_works(
    volumes: tuple[Path, Path, Path], caplog: pytest.LogCaptureFixture
) -> None:
    _, tls, _ = volumes
    provision(make_inputs(volumes))
    info = validate_pair((tls / CERT_FILE).read_bytes(), (tls / KEY_FILE).read_bytes(), HOST)
    assert info.self_signed
    handshake(tls / CERT_FILE, tls / KEY_FILE, HOST, trust_certificate=True)
    with pytest.raises(CertificateError):
        handshake(tls / CERT_FILE, tls / KEY_FILE, "other.mail-test.org", trust_certificate=True)
    with caplog.at_level(logging.WARNING):
        provision(make_inputs(volumes))
    assert "NOT publicly trusted" in caplog.text


def test_second_run_changes_nothing(volumes: tuple[Path, Path, Path]) -> None:
    provision(make_inputs(volumes))
    before = snapshot(*volumes)
    assert provision(make_inputs(volumes)) is Outcome.ALREADY_PROVISIONED
    assert snapshot(*volumes) == before


def test_existing_installation_is_left_alone(volumes: tuple[Path, Path, Path]) -> None:
    config, _, secrets = volumes
    (config / ACCOUNTS_FILE).write_text("old@old.example.test|{SHA512-CRYPT}$6$x$y\n")
    before = snapshot(*volumes)
    assert provision(make_inputs(volumes)) is Outcome.EXISTING_INSTALLATION
    assert snapshot(*volumes) == before
    assert not (secrets / CREDENTIALS_FILE).exists()
    assert not (config / MARKER_FILE).exists()


def test_foreign_tls_files_on_empty_config_stop_the_run(volumes: tuple[Path, Path, Path]) -> None:
    _, tls, _ = volumes
    (tls / "something.pem").write_text("keep me")
    before = snapshot(*volumes)
    with pytest.raises(ProvisioningError, match="existing"):
        provision(make_inputs(volumes))
    assert snapshot(*volumes) == before


def test_interrupted_run_resumes_with_the_same_credential(
    volumes: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config, tls, secrets = volumes
    _interrupt_install(monkeypatch)
    with pytest.raises(StorageError):
        provision(make_inputs(volumes))
    assert json.loads((config / MARKER_FILE).read_text())["state"] == "pending"
    credential = read_credentials(secrets)
    monkeypatch.undo()
    assert provision(make_inputs(volumes)) is Outcome.RESUMED
    assert read_credentials(secrets) == credential
    assert (managed_of(volumes) / ACCOUNTS_FILE).exists()
    assert (tls / KEY_FILE).exists()
    assert provision(make_inputs(volumes)) is Outcome.ALREADY_PROVISIONED


def test_resume_refuses_a_file_with_other_content(
    volumes: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _interrupt_install(monkeypatch)
    with pytest.raises(StorageError):
        provision(make_inputs(volumes))
    monkeypatch.undo()
    (managed_of(volumes) / ACCOUNTS_FILE).write_text("someone@else.example.test|{SHA512-CRYPT}$6$x$y\n")
    before = snapshot(*volumes)
    with pytest.raises(ProvisioningError, match="other content"):
        provision(make_inputs(volumes))
    assert snapshot(*volumes) == before


def test_resume_without_credential_file_is_refused(
    volumes: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, secrets = volumes
    _interrupt_install(monkeypatch)
    with pytest.raises(StorageError):
        provision(make_inputs(volumes))
    (secrets / CREDENTIALS_FILE).unlink()
    with pytest.raises(ProvisioningError, match="credential"):
        provision(make_inputs(volumes))


def test_damaged_marker_is_refused_without_changes(volumes: tuple[Path, Path, Path]) -> None:
    config, _, _ = volumes
    (config / MARKER_FILE).write_text("{not json")
    before = snapshot(*volumes)
    with pytest.raises(ProvisioningError, match="damaged"):
        provision(make_inputs(volumes))
    assert snapshot(*volumes) == before


def test_missing_secrets_volume_fails_and_leaves_config_empty(volumes: tuple[Path, Path, Path]) -> None:
    config, tls, secrets = volumes
    secrets.rmdir()
    with pytest.raises(StorageError, match="not a mounted directory"):
        provision(make_inputs(volumes))
    assert list(config.iterdir()) == []
    assert list(tls.iterdir()) == []


def test_write_failure_discards_staging(volumes: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    config, tls, _ = volumes
    monkeypatch.setattr(service, "_store_credentials", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left")))
    with pytest.raises(StorageError, match="No space left"):
        provision(make_inputs(volumes))
    assert list(config.iterdir()) == []
    assert list(tls.iterdir()) == []


def test_damaged_certificate_fails_the_rerun_without_changes(volumes: tuple[Path, Path, Path]) -> None:
    _, tls, _ = volumes
    provision(make_inputs(volumes))
    (tls / CERT_FILE).write_text("garbage")
    before = snapshot(*volumes)
    with pytest.raises(ProvisioningError, match="unusable"):
        provision(make_inputs(volumes))
    assert snapshot(*volumes) == before


def test_existing_mode_adopts_supplied_certificate_and_never_writes_it(volumes: tuple[Path, Path, Path]) -> None:
    _, tls, _ = volumes
    cert_pem, key_pem = generate_self_signed(HOST)
    (tls / CERT_FILE).write_bytes(cert_pem)
    (tls / KEY_FILE).write_bytes(key_pem)
    before = snapshot(tls)
    assert provision(make_inputs(volumes, "existing")) is Outcome.PROVISIONED
    assert snapshot(tls) == before
    assert (managed_of(volumes) / ACCOUNTS_FILE).exists()


def test_existing_mode_rejects_wrong_key_or_missing_files(volumes: tuple[Path, Path, Path]) -> None:
    config, tls, _ = volumes
    with pytest.raises(ProvisioningError, match="required"):
        provision(make_inputs(volumes, "existing"))
    (tls / CERT_FILE).write_bytes(generate_self_signed(HOST)[0])
    (tls / KEY_FILE).write_bytes(generate_self_signed(HOST)[1])
    with pytest.raises(ProvisioningError, match="unusable"):
        provision(make_inputs(volumes, "existing"))
    assert list(config.iterdir()) == []


def test_external_mode_writes_no_tls_files(volumes: tuple[Path, Path, Path]) -> None:
    _, tls, _ = volumes
    inputs = replace(make_inputs(volumes, "external"), ssl_type="letsencrypt")
    assert provision(inputs) is Outcome.PROVISIONED
    assert list(tls.iterdir()) == []
    assert (managed_of(volumes) / ACCOUNTS_FILE).exists()


def test_external_mode_with_manual_ssl_type_aborts_before_writing(volumes: tuple[Path, Path, Path]) -> None:
    before = snapshot(*volumes)
    with pytest.raises(ProvisioningError, match="DMS_SSL_TYPE=manual"):
        provision(make_inputs(volumes, "external"))
    assert snapshot(*volumes) == before
    assert not any(path.name.startswith(".provisioning") for root in volumes for path in root.iterdir())


def test_validate_pair_rejects_wrong_san_mismatch_and_expiry() -> None:
    cert_pem, key_pem = generate_self_signed(HOST)
    with pytest.raises(CertificateError, match="alternative name"):
        validate_pair(cert_pem, key_pem, "other.mail-test.org")
    with pytest.raises(CertificateError, match="does not belong"):
        validate_pair(cert_pem, generate_self_signed(HOST)[1], HOST)
    info = validate_pair(cert_pem, key_pem, HOST, now=datetime.now(UTC) + timedelta(days=400))
    assert info.expired


@pytest.mark.parametrize(
    ("environment", "fragment"),
    [
        ({}, "DMS_HOSTNAME is not set"),
        ({"DMS_HOSTNAME": "mail.example.com", "DMS_MANAGER_BOOTSTRAP_DOMAIN": DOMAIN}, "placeholder"),
        ({"DMS_HOSTNAME": HOST}, "DMS_MANAGER_BOOTSTRAP_DOMAIN is not set"),
        ({"DMS_HOSTNAME": "localhost", "DMS_MANAGER_BOOTSTRAP_DOMAIN": DOMAIN}, "fully qualified"),
        ({"DMS_HOSTNAME": HOST, "DMS_MANAGER_BOOTSTRAP_DOMAIN": "Bad_Domain"}, "lowercase"),
        (
            {"DMS_HOSTNAME": HOST, "DMS_MANAGER_BOOTSTRAP_DOMAIN": DOMAIN, "DMS_MANAGER_BOOTSTRAP_TLS_MODE": "off"},
            "unknown",
        ),
    ],
)
def test_invalid_input_is_rejected_with_a_reason(environment: dict[str, str], fragment: str) -> None:
    with pytest.raises(InputError, match=fragment):
        load_inputs(environment)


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
def test_provisioning_and_the_domain_model_share_the_domain_rule(name: str, valid: bool) -> None:
    try:
        TypeAdapter(DomainName).validate_python(name)
        model_valid = True
    except ValidationError:
        model_valid = False
    assert model_valid is valid
    assert (check_dns_name(name, "DMS_HOSTNAME") is None) is valid


def test_domain_is_never_derived_from_the_hostname() -> None:
    with pytest.raises(InputError, match="DMS_MANAGER_BOOTSTRAP_DOMAIN"):
        load_inputs({"DMS_HOSTNAME": HOST})


def _environment(monkeypatch: pytest.MonkeyPatch, volumes: tuple[Path, Path, Path]) -> None:
    for name, value in {
        "DMS_HOSTNAME": HOST,
        "DMS_MANAGER_BOOTSTRAP_DOMAIN": DOMAIN,
        "DMS_MANAGER_BOOTSTRAP_CONFIG_DIR": str(volumes[0]),
        "DMS_MANAGER_BOOTSTRAP_TLS_DIR": str(volumes[1]),
        "DMS_MANAGER_BOOTSTRAP_SECRETS_DIR": str(volumes[2]),
        "DMS_MANAGER_BOOTSTRAP_MANAGED_DIR": str(managed_of(volumes)),
    }.items():
        monkeypatch.setenv(name, value)


def test_cli_exit_codes_status_and_one_time_credential(
    volumes: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _environment(monkeypatch, volumes)
    assert main(["status"]) == EXIT_OK
    assert capsys.readouterr().out.strip() == "fresh"
    assert main(["provision"]) == EXIT_OK
    assert main(["status"]) == EXIT_OK
    assert capsys.readouterr().out.strip().endswith("complete")
    assert main(["provision"]) == EXIT_OK
    assert main(["credentials"]) == EXIT_OK
    shown = capsys.readouterr().out
    assert f"username: postmaster@{DOMAIN}" in shown
    assert (volumes[2] / CREDENTIALS_FILE).exists()
    assert main(["credentials", "--acknowledge"]) == EXIT_OK
    assert not (volumes[2] / CREDENTIALS_FILE).exists()
    assert main(["credentials"]) == EXIT_STATE
    assert main(["provision"]) == EXIT_OK


def test_a_failed_credential_output_keeps_the_file(
    volumes: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _environment(monkeypatch, volumes)
    assert main(["provision"]) == EXIT_OK

    class BrokenPipe(io.StringIO):
        def flush(self) -> None:
            raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(sys, "stdout", BrokenPipe())
    assert main(["credentials", "--acknowledge"]) == EXIT_STORAGE
    assert (volumes[2] / CREDENTIALS_FILE).exists()


def test_cli_maps_errors_to_exit_codes(volumes: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    _environment(monkeypatch, volumes)
    monkeypatch.setenv("DMS_HOSTNAME", "mail.example.com")
    assert main(["provision"]) == EXIT_INPUT
    monkeypatch.setenv("DMS_HOSTNAME", HOST)
    (volumes[0] / MARKER_FILE).write_text("broken")
    assert main(["provision"]) == EXIT_STATE
    (volumes[0] / MARKER_FILE).unlink()
    monkeypatch.setenv("DMS_MANAGER_BOOTSTRAP_SECRETS_DIR", str(volumes[2] / "missing"))
    assert main(["provision"]) == EXIT_STORAGE


def test_gui_status_combines_marker_reachability_and_adoption(tmp_path: Path) -> None:
    prepared, operational, adoption = provisioning_status(tmp_path, initialized=False, dms_reachable=True)
    assert (prepared.status, operational.status, adoption.label) == ("unknown", "ready", "Initialübernahme ausstehend")
    inputs = ProvisioningInputs(
        HOST, DOMAIN, "self-signed", *(tmp_path / name for name in ("c", "t", "s")), managed_dir=tmp_path / "m"
    )
    for directory in (inputs.config_dir, inputs.tls_dir, inputs.secrets_dir, inputs.managed_dir):
        directory.mkdir()
    provision(inputs)
    prepared, operational, adoption = provisioning_status(inputs.config_dir, initialized=True, dms_reachable=False)
    assert (prepared.status, operational.status, adoption.status) == ("ready", "unavailable", "ready")
    assert adoption.label == "Initialübernahme bestätigt"
