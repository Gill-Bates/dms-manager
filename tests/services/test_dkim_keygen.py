#!/usr/bin/env python3
#
# tests/services/test_dkim_keygen.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DKIM staging: private key stays in a 0600 file, the record matches it, and nothing is overwritten."""

from __future__ import annotations

import base64
import os
import stat
import threading
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.db.sqlite.repositories import AuditEvent
from app.services import dkim_keygen
from app.services.dkim_keygen import (
    DMS_PATH_TEMPLATE,
    PRODUCTIVE_DIR,
    SELECTOR_MAP,
    SIGNING_CONF,
    STAGING_DIR,
    DkimKeyError,
    generate_staged_key,
    normalize_domain,
    normalize_selector,
    staged_record,
)
from app.services.dkim_record import describe_key
from app.services.dkim_reuse import DkimReuse, DkimReuseResult
from app.services.ports import Actor, PermissionDeniedError

_KEY_MODE = 0o600
_DIR_MODE = 0o700
_MANAGED = frozenset({"example.org", "other.org"})
_CONTROL = ["\n", "\r", "\t", "\x00", "\x0b", "\x0c", "\x1b", "\x7f"]


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path]:
    """A managed dir and a DMS config root laid out as `setup config dkim` of DMS 17 leaves it."""
    managed, config = tmp_path / "managed", tmp_path / "config"
    managed.mkdir()
    (config / PRODUCTIVE_DIR).mkdir(parents=True, mode=0o755)
    (config / SIGNING_CONF).parent.mkdir(parents=True)
    (config / SIGNING_CONF).write_text(
        f'# path = "/elsewhere/x.private";\nselector = "mail";\npath = "{DMS_PATH_TEMPLATE}";\n'
    )
    return managed, config


def _generate(managed: Path, config: Path | None, domain: str, selector: str) -> dkim_keygen.StagedKey:
    return generate_staged_key(managed, config, domain, selector, managed_domains=_MANAGED)


def _files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir()) if directory.exists() else []


def test_generated_key_is_private_and_matches_the_record(roots: tuple[Path, Path]) -> None:
    managed, config = roots
    staged = _generate(managed, config, "Example.ORG.", "Mail")

    key_file = managed / STAGING_DIR / "example.org-mail.private"
    assert stat.S_IMODE(key_file.stat().st_mode) == _KEY_MODE
    assert stat.S_IMODE((managed / STAGING_DIR).stat().st_mode) == _DIR_MODE
    assert _files(managed / STAGING_DIR) == ["example.org-mail.private"]
    assert staged.record_name == "mail._domainkey.example.org"
    assert "PRIVATE" not in staged.record_value
    key = serialization.load_pem_private_key(key_file.read_bytes(), password=None)
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    assert staged.record_value == f"v=DKIM1; k=rsa; p={base64.b64encode(der).decode()}"
    assert staged_record(managed, "example.org", "mail") == staged


def test_the_staged_record_reflects_the_actual_key_length_of_a_retained_file(roots: tuple[Path, Path]) -> None:
    managed, _ = roots
    staging = managed / STAGING_DIR
    staging.mkdir(mode=_DIR_MODE)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    (staging / "example.org-mail.private").write_bytes(pem)
    staged = staged_record(managed, "example.org", "mail")
    assert staged is not None
    assert describe_key(staged.record_value) == ("rsa", 3072)
    assert "PRIVATE" not in repr(staged)


def test_existing_staged_key_is_never_replaced(roots: tuple[Path, Path]) -> None:
    managed, config = roots
    _generate(managed, config, "example.org", "mail")
    before = (managed / STAGING_DIR / "example.org-mail.private").read_bytes()
    with pytest.raises(DkimKeyError, match="already staged"):
        _generate(managed, config, "example.org", "mail")
    assert (managed / STAGING_DIR / "example.org-mail.private").read_bytes() == before


@pytest.mark.parametrize("where", ["key-file", "selector-map"])
def test_productive_key_in_the_config_root_is_detected(roots: tuple[Path, Path], where: str) -> None:
    managed, config = roots
    if where == "key-file":
        (config / PRODUCTIVE_DIR / "example.org-s2.private").write_text("operator key")
    else:
        (config / SELECTOR_MAP).write_text("other.org mail\nexample.org s2\n")
    with pytest.raises(DkimKeyError, match="already installed"):
        _generate(managed, config, "example.org", "s2")
    assert _files(managed / STAGING_DIR) == []


def test_other_selectors_in_the_config_root_do_not_block(roots: tuple[Path, Path]) -> None:
    managed, config = roots
    (config / PRODUCTIVE_DIR / "example.org-mail.private").write_text("operator key")
    (config / SELECTOR_MAP).write_text("# comment\nother.org s9\nexample.org mail\n")
    staged = _generate(managed, config, "example.org", "s2")
    assert _files(managed / STAGING_DIR) == ["example.org-s2.private"]
    assert staged.selector == "s2"
    assert staged.active_selectors == ("mail",)


@pytest.mark.parametrize("managed_domains", [frozenset(), frozenset({"other.org"}), frozenset({"sub.example.org"})])
def test_a_domain_outside_the_managed_domains_is_refused(
    roots: tuple[Path, Path], managed_domains: frozenset[str]
) -> None:
    managed, config = roots
    with pytest.raises(DkimKeyError, match="not managed"):
        generate_staged_key(managed, config, "example.org", "mail", managed_domains=managed_domains)
    assert _files(managed / STAGING_DIR) == []


def test_unreadable_managed_domains_refuse(roots: tuple[Path, Path]) -> None:
    managed, config = roots
    with pytest.raises(DkimKeyError, match="managed domains could not be read"):
        generate_staged_key(managed, config, "example.org", "mail", managed_domains=None)
    assert _files(managed / STAGING_DIR) == []


@pytest.mark.parametrize("content", ["example.org\n", "example.org mail extra\n", b"example.org \xff\n"])
def test_a_selector_map_that_cannot_be_parsed_refuses(roots: tuple[Path, Path], content: str | bytes) -> None:
    managed, config = roots
    data = content if isinstance(content, bytes) else content.encode()
    (config / SELECTOR_MAP).write_bytes(data)
    with pytest.raises(DkimKeyError, match="could not be checked"):
        _generate(managed, config, "example.org", "s2")
    assert _files(managed / STAGING_DIR) == []


def test_unverifiable_productive_state_refuses(roots: tuple[Path, Path], tmp_path: Path) -> None:
    managed, config = roots
    with pytest.raises(DkimKeyError, match="could not be checked"):
        _generate(managed, None, "example.org", "mail")
    with pytest.raises(DkimKeyError, match="could not be checked"):
        _generate(managed, tmp_path / "missing", "example.org", "mail")
    (config / SIGNING_CONF).write_text('path = "/var/lib/rspamd/dkim/$selector.key";\n')
    with pytest.raises(DkimKeyError, match="could not be checked"):
        _generate(managed, config, "example.org", "mail")
    assert _files(managed / STAGING_DIR) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_permission_denied_on_the_config_root_refuses(roots: tuple[Path, Path]) -> None:
    managed, config = roots
    (config / PRODUCTIVE_DIR).chmod(0o000)
    try:
        with pytest.raises(DkimKeyError, match="could not be checked"):
            _generate(managed, config, "example.org", "mail")
    finally:
        (config / PRODUCTIVE_DIR).chmod(0o755)
    assert _files(managed / STAGING_DIR) == []


@pytest.mark.parametrize("error", [PermissionError(13, "denied"), OSError(5, "I/O error")])
def test_any_stat_error_other_than_enoent_refuses(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    managed, config = roots
    real_stat = os.stat

    def failing(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if str(path).endswith(".private") and kwargs.get("dir_fd") is not None and "rspamd" in str(path):
            raise error
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(dkim_keygen.os, "stat", failing)
    with pytest.raises(DkimKeyError, match="could not be checked"):
        _generate(managed, config, "example.org", "mail")
    assert _files(managed / STAGING_DIR) == []


@pytest.mark.parametrize("failing", ["write", "fsync"])
def test_an_aborted_write_publishes_no_key(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    managed, config = roots

    def abort(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(dkim_keygen.os, failing, abort)
    with pytest.raises(OSError, match="No space left"):
        _generate(managed, config, "example.org", "mail")
    monkeypatch.undo()
    assert _files(managed / STAGING_DIR) == []
    assert staged_record(managed, "example.org", "mail") is None


def test_concurrent_generation_for_one_pair_publishes_exactly_one_key(roots: tuple[Path, Path]) -> None:
    managed, config = roots
    barrier = threading.Barrier(2)
    results: list[object] = []

    def run() -> None:
        barrier.wait()
        try:
            results.append(_generate(managed, config, "example.org", "mail"))
        except DkimKeyError as error:
            results.append(error)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    successes = [result for result in results if isinstance(result, dkim_keygen.StagedKey)]
    refusals = [result for result in results if isinstance(result, DkimKeyError)]
    assert len(successes) == 1
    assert len(refusals) == 1
    assert "already staged" in str(refusals[0])
    assert _files(managed / STAGING_DIR) == ["example.org-mail.private"]
    assert staged_record(managed, "example.org", "mail") == successes[0]


@pytest.mark.parametrize("content", [b"not a key", b"\xff\xfe"])
def test_a_corrupt_staged_key_raises_a_key_error(roots: tuple[Path, Path], content: bytes) -> None:
    managed, _ = roots
    (managed / STAGING_DIR).mkdir(mode=0o700)
    (managed / STAGING_DIR / "example.org-mail.private").write_bytes(content)
    with pytest.raises(DkimKeyError, match="could not be read"):
        staged_record(managed, "example.org", "mail")


def test_unsafe_staging_directory_is_refused(roots: tuple[Path, Path], tmp_path: Path) -> None:
    managed, config = roots
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (managed / STAGING_DIR).symlink_to(elsewhere)
    with pytest.raises(DkimKeyError, match="symbolic link"):
        _generate(managed, config, "example.org", "mail")
    assert not any(elsewhere.iterdir())

    (managed / STAGING_DIR).unlink()
    (managed / STAGING_DIR).mkdir(mode=0o750)
    (managed / STAGING_DIR).chmod(0o750)
    with pytest.raises(DkimKeyError, match="mode 0700"):
        _generate(managed, config, "example.org", "mail")


def test_staged_symlink_key_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / STAGING_DIR).mkdir(mode=0o700)
    (tmp_path / STAGING_DIR / "example.org-mail.private").symlink_to("/etc/passwd")
    with pytest.raises(DkimKeyError, match="could not be read"):
        staged_record(tmp_path, "example.org", "mail")


@pytest.mark.parametrize(
    "domain",
    ["192.168.0.1", "1.2.3.4", "example.123", "mail.example.1a", "example.-org", "exa mple.org", "example.org/x"],
)
def test_ip_like_and_numeric_tld_domains_are_refused(domain: str) -> None:
    with pytest.raises(DkimKeyError, match="not a valid DNS name"):
        normalize_domain(domain)


@pytest.mark.parametrize("domain", ["", "localhost", "a..b", "-x.org", "x_y.org", "../etc.org", "a" * 64 + ".org"])
def test_invalid_domains_are_refused(domain: str) -> None:
    with pytest.raises(DkimKeyError):
        normalize_domain(domain)


@pytest.mark.parametrize("selector", ["", "a.b", "-mail", "mail/../x", "m" * 64])
def test_invalid_selectors_are_refused(selector: str) -> None:
    with pytest.raises(DkimKeyError):
        normalize_selector(selector)


@pytest.mark.parametrize("char", _CONTROL)
@pytest.mark.parametrize("position", ["leading", "inner", "trailing"])
def test_control_characters_are_refused(char: str, position: str) -> None:
    def place(value: str) -> str:
        return {"leading": char + value, "inner": value[:2] + char + value[2:], "trailing": value + char}[position]

    with pytest.raises(DkimKeyError):
        normalize_domain(place("example.org"))
    with pytest.raises(DkimKeyError):
        normalize_selector(place("mail"))


class _Permissions:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed

    def require(self, actor: Actor, permission: str) -> None:
        if not self.allowed:
            raise PermissionDeniedError(actor.name, permission)


class _Audit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


def _reuse(tmp_path: Path, *, allowed: bool, with_key: bool) -> tuple[DkimReuseResult, _Audit, Path]:
    key = tmp_path / PRODUCTIVE_DIR / "example.org-mail.private"
    key.parent.mkdir(parents=True)
    if with_key:
        key.write_bytes(b"productive")
    audit = _Audit()
    result = DkimReuse(_Permissions(allowed), audit, tmp_path).reuse(Actor("admin", "10.0.0.1"), "Example.org", "mail")
    return result, audit, key


def test_reusing_a_productive_key_needs_settings_manage_and_is_audited(tmp_path: Path) -> None:
    result, audit, key = _reuse(tmp_path, allowed=False, with_key=True)
    assert result is DkimReuseResult.DENIED
    assert [(e.action, e.result, e.target) for e in audit.events] == [
        ("dkim.reuse", "denied", "mail._domainkey.example.org")
    ]
    assert key.read_bytes() == b"productive"


def test_reusing_without_a_productive_key_is_rejected(tmp_path: Path) -> None:
    result, audit, key = _reuse(tmp_path, allowed=True, with_key=False)
    assert result is DkimReuseResult.NO_KEY
    assert [e.result for e in audit.events] == ["rejected"]
    assert not key.exists()


def test_reusing_a_productive_key_overwrites_nothing(tmp_path: Path) -> None:
    key = tmp_path / PRODUCTIVE_DIR / "example.org-mail.private"
    key.parent.mkdir(parents=True)
    key.write_bytes(b"productive")
    before = key.stat()
    audit = _Audit()
    result = DkimReuse(_Permissions(True), audit, tmp_path).reuse(Actor("admin"), "example.org", "mail")
    assert result is DkimReuseResult.REUSED
    assert [e.result for e in audit.events] == ["success"]
    after = key.stat()
    assert (key.read_bytes(), after.st_mtime_ns) == (b"productive", before.st_mtime_ns)
    assert list(key.parent.iterdir()) == [key]
