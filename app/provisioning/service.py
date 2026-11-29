#!/usr/bin/env python3
#
# app/provisioning/service.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Provisioning of a fresh DMS config volume before the first DMS start (Requirement 52).

Order for an empty installation: stage and validate every file, store the credential, write the
`pending` marker, install the files, verify them and write the `complete` marker. A crash after the
`pending` marker resumes from the staged files; without a marker nothing was ever installed. A volume
that already holds DMS data is never touched.
Model M2b (ADR-001): the files the manager writes go to the managed directory and the config root links
to them (`<name> -> managed/<name>`), the same layout the adapter reads and DMS sees.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import stat
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from passlib.hash import sha512_crypt

from app.adapters.formats import ACCOUNTS_FORMAT, AccountEntry, ConfigFormatError
from app.adapters.v17 import MANAGED_FILES
from app.security.dms_password_hash import Sha512CryptHasher

from .inputs import SSL_TYPE_MANUAL, TLS_EXISTING, TLS_EXTERNAL, TLS_SELF_SIGNED, ProvisioningInputs
from .master import MASTERS_FILE, MasterMaterial, build_master, store_secret, verify_masters_file
from .tls import CERT_FILE, KEY_FILE, CertificateError, CertificateInfo, generate_self_signed, handshake, validate_pair

MARKER_FILE = ".dms-manager-provisioning.json"
STAGING_DIR = ".provisioning-staging"
CREDENTIALS_FILE = ".bootstrap-mailbox-credentials"
ACCOUNTS_FILE = "postfix-accounts.cf"
HASH_PREFIX = "{SHA512-CRYPT}"
MARKER_VERSION = 1
STATE_PENDING = "pending"
STATE_COMPLETE = "complete"
LINK_DIR = "managed"
_IGNORED_ENTRIES = frozenset({"lost+found", STAGING_DIR, LINK_DIR})
_IGNORED_MANAGED_ENTRIES = frozenset({"lost+found", STAGING_DIR})
_PUBLIC_DIR = 0o755
_MAX_FILE_BYTES = 1_000_000
_PRIVATE_FILE = 0o600
_PUBLIC_FILE = 0o644
_PRIVATE_DIR = 0o700
_PASSWORD_BYTES = 24

log = logging.getLogger("dms-provisioning")


class Outcome(StrEnum):
    PROVISIONED = "provisioned"
    RESUMED = "resumed"
    ALREADY_PROVISIONED = "already-provisioned"
    EXISTING_INSTALLATION = "existing-installation"


class ProvisioningError(RuntimeError):
    """The state is not safe to continue; nothing was changed beyond what the message says."""

    def __init__(self, message: str, recovery: str = "") -> None:
        super().__init__(f"{message}. {recovery}".strip() if recovery else message)


class StorageError(RuntimeError):
    """A volume is missing or not writable."""


@dataclass(frozen=True)
class Marker:
    state: str
    hostname: str
    domain: str
    tls_mode: str
    address: str
    accounts_sha256: str
    cert_sha256: str
    key_sha256: str
    provisioned_at: str
    version: int = MARKER_VERSION
    masters_sha256: str = ""

    def to_bytes(self) -> bytes:
        return (json.dumps(asdict(self), indent=2, sort_keys=True) + "\n").encode()

    @classmethod
    def from_bytes(cls, raw: bytes) -> Marker:
        try:
            marker = cls(**json.loads(raw))
        except (ValueError, TypeError) as error:
            message = f"the marker file {MARKER_FILE} is damaged"
            raise ProvisioningError(message, _MARKER_RECOVERY) from error
        if marker.version != MARKER_VERSION or marker.state not in {STATE_PENDING, STATE_COMPLETE}:
            message = f"the marker file {MARKER_FILE} has an unknown version or state"
            raise ProvisioningError(message, _MARKER_RECOVERY)
        return marker


_MARKER_RECOVERY = "Restore the config volume from a backup; do not delete the marker while DMS data exists"


def provision(inputs: ProvisioningInputs) -> Outcome:
    """Provision an empty installation, resume an interrupted one or leave an existing one untouched."""
    marker = read_marker(inputs.config_dir)
    if marker is not None:
        _note_input_drift(marker, inputs)
        if marker.state == STATE_COMPLETE:
            _verify_installed(inputs, marker)
            note_managed_state(inputs)
            log.info("already provisioned for %s, nothing changed", marker.address)
            return Outcome.ALREADY_PROVISIONED
        return _resume(inputs, marker)
    _require_directory(inputs.config_dir)
    if _entries(inputs.config_dir):
        log.warning(
            "%s holds DMS data without a provisioning marker: existing installation, nothing changed", inputs.config_dir
        )
        _warn_missing_tls(inputs)
        note_managed_state(inputs)
        return Outcome.EXISTING_INSTALLATION
    _require_tls_source(inputs)
    if inputs.tls_mode == TLS_SELF_SIGNED and _entries(inputs.tls_dir):
        message = f"the config volume is empty but {inputs.tls_dir} already holds files"
        raise ProvisioningError(
            message, "Use DMS_MANAGER_BOOTSTRAP_TLS_MODE=existing for your own files or empty the TLS volume by hand"
        )
    _require_empty_managed(inputs.managed_dir)
    return _provision_fresh(inputs)


def _require_empty_managed(managed_dir: Path) -> None:
    _require_directory(managed_dir)
    leftovers = sorted(_entries(managed_dir, _IGNORED_MANAGED_ENTRIES))
    if leftovers:
        message = f"the config volume is empty but {managed_dir} already holds {', '.join(leftovers)}"
        raise ProvisioningError(
            message,
            "Restore the config volume from a backup, or empty the managed directory by hand if it is a leftover",
        )


def _require_tls_source(inputs: ProvisioningInputs) -> None:
    """Refuse a fresh start whose DMS would crash-loop on missing certificate files."""
    if inputs.tls_mode == TLS_EXTERNAL and inputs.ssl_type == SSL_TYPE_MANUAL:
        message = "TLS mode external writes no certificate files, but DMS_SSL_TYPE=manual needs them"
        raise ProvisioningError(
            message,
            "Set DMS_SSL_TYPE to a DMS-managed type such as letsencrypt, or use "
            "DMS_MANAGER_BOOTSTRAP_TLS_MODE=self-signed or existing. Nothing was written",
        )


def read_marker(config_dir: Path) -> Marker | None:
    raw = _read_file(config_dir / MARKER_FILE)
    return None if raw is None else Marker.from_bytes(raw)


def classify(inputs: ProvisioningInputs) -> str:
    """Read-only state: fresh, pending, complete or existing."""
    marker = read_marker(inputs.config_dir)
    if marker is not None:
        return marker.state
    return "existing" if _entries(inputs.config_dir) else "fresh"


def read_credentials(secrets_dir: Path) -> tuple[str, str] | None:
    raw = _read_file(secrets_dir / CREDENTIALS_FILE)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        return str(data["username"]), str(data["password"])
    except (ValueError, KeyError, TypeError) as error:
        message = f"{CREDENTIALS_FILE} is damaged"
        raise ProvisioningError(message) from error


def acknowledge_credentials(secrets_dir: Path) -> None:
    """Remove the credential file after the operator confirmed the hand-over."""
    try:
        (secrets_dir / CREDENTIALS_FILE).unlink(missing_ok=True)
    except OSError as error:
        message = f"cannot remove {CREDENTIALS_FILE}: {error.strerror}"
        raise StorageError(message) from error


def _provision_fresh(inputs: ProvisioningInputs) -> Outcome:
    for directory in (inputs.config_dir, inputs.tls_dir, inputs.secrets_dir, inputs.manager_secrets_dir):
        if directory is not None:
            _require_writable(directory)
    _require_writable(inputs.managed_dir)
    for directory in (inputs.config_dir, inputs.tls_dir, inputs.managed_dir):
        _reset_staging(directory)
    password = secrets.token_urlsafe(_PASSWORD_BYTES)
    password_hash = HASH_PREFIX + Sha512CryptHasher().hash(password)
    accounts = (ACCOUNTS_FORMAT.print_entry(AccountEntry(inputs.address, password_hash)) + "\n").encode()
    cert_pem, key_pem = _tls_material(inputs)
    material = build_master() if inputs.manager_secrets_dir is not None else None
    try:
        _stage(inputs, accounts, cert_pem, key_pem, material)
        _validate_staged(inputs, accounts, password, cert_pem, key_pem)
        _store_credentials(inputs.secrets_dir, inputs.address, password)
        if material is not None and inputs.manager_secrets_dir is not None:
            ca_pem = cert_pem if inputs.tls_mode == TLS_SELF_SIGNED else b""
            store_secret(inputs.manager_secrets_dir, material, ca_pem)
        marker = Marker(
            state=STATE_PENDING,
            hostname=inputs.hostname,
            domain=inputs.domain,
            tls_mode=inputs.tls_mode,
            address=inputs.address,
            accounts_sha256=_sha256(accounts),
            cert_sha256=_sha256(cert_pem),
            key_sha256=_sha256(key_pem),
            provisioned_at=datetime.now(UTC).isoformat(timespec="seconds"),
            masters_sha256=_sha256(material.masters_file) if material is not None else "",
        )
        _write_marker(inputs.config_dir, marker)
    except OSError as error:
        _discard_staging(inputs)
        message = f"writing the initial configuration failed: {error.strerror}"
        raise StorageError(message) from error
    except CertificateError, ProvisioningError:
        _discard_staging(inputs)
        raise
    _install_and_finish(inputs, marker)
    log.info("provisioned %s with TLS mode %s", inputs.address, inputs.tls_mode)
    return Outcome.PROVISIONED


def _resume(inputs: ProvisioningInputs, marker: Marker) -> Outcome:
    if read_credentials(inputs.secrets_dir) is None:
        message = f"an interrupted provisioning has no credential file in {inputs.secrets_dir}"
        raise ProvisioningError(
            message, f"Remove {MARKER_FILE}, {STAGING_DIR} and the files it installed only if no DMS data exists yet"
        )
    _install_and_finish(inputs, marker)
    log.info("resumed and completed the interrupted provisioning of %s", marker.address)
    return Outcome.RESUMED


def _tls_material(inputs: ProvisioningInputs) -> tuple[bytes, bytes]:
    if inputs.tls_mode == TLS_SELF_SIGNED:
        return generate_self_signed(inputs.hostname)
    if inputs.tls_mode == TLS_EXISTING:
        cert_pem, key_pem = _read_pair(inputs)
        _check_pair(inputs, cert_pem, key_pem, inputs.hostname, trust_certificate=False)
        return cert_pem, key_pem
    return b"", b""


def _stage(
    inputs: ProvisioningInputs, accounts: bytes, cert_pem: bytes, key_pem: bytes, material: MasterMaterial | None
) -> None:
    for name, content in _managed_payloads(accounts).items():
        _write_atomic(inputs.managed_dir / STAGING_DIR / name, content, _PUBLIC_FILE)
    if material is not None:
        if not verify_masters_file(material.masters_file, material.password):
            message = "the generated master account entry does not verify"
            raise ProvisioningError(message)
        _write_atomic(inputs.config_dir / STAGING_DIR / MASTERS_FILE, material.masters_file, _PUBLIC_FILE)
    if inputs.tls_mode == TLS_SELF_SIGNED:
        _write_atomic(inputs.tls_dir / STAGING_DIR / KEY_FILE, key_pem, _PRIVATE_FILE)
        _write_atomic(inputs.tls_dir / STAGING_DIR / CERT_FILE, cert_pem, _PUBLIC_FILE)


def _managed_payloads(accounts: bytes) -> dict[str, bytes]:
    """Every managed file with its initial content: the postmaster account, the others empty."""
    return {name: accounts if name == ACCOUNTS_FILE else b"" for name in MANAGED_FILES}


def _validate_staged(
    inputs: ProvisioningInputs, accounts: bytes, password: str, cert_pem: bytes, key_pem: bytes
) -> None:
    try:
        entries = ACCOUNTS_FORMAT.parse(accounts.decode()).entries
    except ConfigFormatError as error:
        message = "the generated account line does not parse"
        raise ProvisioningError(message) from error
    if len(entries) != 1 or entries[0].address != inputs.address:
        message = "the generated account file does not hold exactly the postmaster mailbox"
        raise ProvisioningError(message)
    stored = entries[0].password_hash
    if not stored.startswith(HASH_PREFIX) or not sha512_crypt.verify(password, stored.removeprefix(HASH_PREFIX)):
        message = "the generated password hash does not verify"
        raise ProvisioningError(message)
    if inputs.tls_mode == TLS_SELF_SIGNED:
        info = validate_pair(cert_pem, key_pem, inputs.hostname)
        if info.expired:
            message = "the generated certificate is already expired"
            raise ProvisioningError(message)
        handshake(
            inputs.tls_dir / STAGING_DIR / CERT_FILE,
            inputs.tls_dir / STAGING_DIR / KEY_FILE,
            inputs.hostname,
            trust_certificate=True,
        )


def _install_and_finish(inputs: ProvisioningInputs, marker: Marker) -> None:
    empty = _sha256(b"")
    targets = [
        (inputs.managed_dir, name, marker.accounts_sha256 if name == ACCOUNTS_FILE else empty) for name in MANAGED_FILES
    ]
    if marker.tls_mode == TLS_SELF_SIGNED:
        targets = [
            (inputs.tls_dir, KEY_FILE, marker.key_sha256),
            (inputs.tls_dir, CERT_FILE, marker.cert_sha256),
            *targets,
        ]
    if marker.masters_sha256:
        targets.append((inputs.config_dir, MASTERS_FILE, marker.masters_sha256))
    try:
        pending = [target for target in targets if _needs_install(*target)]
        for directory, name, _digest in pending:
            _install(directory, name)
        _link_managed(inputs.config_dir)
        _verify_installed(inputs, marker, installing=True)
        _write_marker(inputs.config_dir, Marker(**{**asdict(marker), "state": STATE_COMPLETE}))
    except OSError as error:
        message = f"installing the initial configuration failed: {error.strerror}"
        raise StorageError(message) from error
    _discard_staging(inputs)


def _needs_install(directory: Path, name: str, digest: str) -> bool:
    """Check the whole set before the first move, so a conflict leaves every file where it was."""
    existing = _read_file(directory / name)
    if existing is not None:
        if _sha256(existing) != digest:
            message = f"{directory / name} exists with other content than the interrupted provisioning wrote"
            raise ProvisioningError(
                message, "Nothing was overwritten; compare the file with your backup before any retry"
            )
        return False
    staged = _read_file(directory / STAGING_DIR / name)
    if staged is None or _sha256(staged) != digest:
        message = f"the staged copy of {name} is missing or does not match the recorded digest"
        raise ProvisioningError(message, "Nothing was overwritten; restore the volume from a backup")
    return True


def _install(directory: Path, name: str) -> None:
    (directory / STAGING_DIR / name).replace(directory / name)
    _fsync_directory(directory)


def _link_target(name: str) -> str:
    return f"{LINK_DIR}/{name}"


def link_state(config_dir: Path, name: str) -> str:
    """`linked` (relative link into managed/), `absent`, `file` (a real file) or `foreign` (anything else)."""
    try:
        info = os.lstat(config_dir / name)
    except FileNotFoundError:
        return "absent"
    if stat.S_ISLNK(info.st_mode):
        return "linked" if str((config_dir / name).readlink()) == _link_target(name) else "foreign"
    return "file" if stat.S_ISREG(info.st_mode) else "foreign"


def _link_managed(config_dir: Path) -> None:
    """Create the mountpoint and the relative links; a different entry in the way stops before the first link."""
    states = {name: link_state(config_dir, name) for name in MANAGED_FILES}
    blocked = sorted(name for name, state in states.items() if state in {"file", "foreign"})
    if blocked:
        message = f"{', '.join(blocked)} in {config_dir} is not a link to {LINK_DIR}/"
        raise ProvisioningError(message, "Nothing was overwritten; run adopt-managed or move the files by hand")
    (config_dir / LINK_DIR).mkdir(mode=_PUBLIC_DIR, exist_ok=True)
    for name, state in states.items():
        if state == "absent":
            (config_dir / name).symlink_to(_link_target(name))
    _fsync_directory(config_dir)


def note_managed_state(inputs: ProvisioningInputs) -> None:
    """Say so when the config root does not link the managed files, as on an installation made before model M2b."""
    states = {name: link_state(inputs.config_dir, name) for name in MANAGED_FILES}
    if all(state == "linked" for state in states.values()):
        return
    loose = sorted(name for name, state in states.items() if state != "linked")
    log.warning(
        "the managed files are not linked from %s (%s): the Management_App does not see them and its changes do not "
        "reach DMS. Run 'python -m app.provisioning adopt-managed' once (docs/first-start.md)",
        inputs.config_dir,
        ", ".join(loose),
    )


def _postmaster_entries(inputs: ProvisioningInputs, *, installing: bool) -> tuple[AccountEntry, ...] | None:
    """The account entries, or None when this job cannot read them (managed directory owned by the manager)."""
    legacy = link_state(inputs.config_dir, ACCOUNTS_FILE) == "file"
    path = inputs.config_dir / ACCOUNTS_FILE if legacy else inputs.managed_dir / ACCOUNTS_FILE
    try:
        accounts = _read_file(path)
    except StorageError:
        if installing:
            raise
        log.info("%s is not readable for this job; the postmaster check is skipped", path.parent)
        return None
    try:
        return tuple(ACCOUNTS_FORMAT.parse(accounts.decode()).entries) if accounts is not None else ()
    except ConfigFormatError, UnicodeDecodeError:
        return ()


def _verify_installed(inputs: ProvisioningInputs, marker: Marker, *, installing: bool = False) -> None:
    entries = _postmaster_entries(inputs, installing=installing)
    mailbox = next((entry for entry in entries or () if entry.address == marker.address), None)
    if entries is not None and (mailbox is None or not mailbox.password_hash.startswith(HASH_PREFIX)):
        if installing:
            message = f"{ACCOUNTS_FILE} does not hold the postmaster mailbox after installing"
            raise ProvisioningError(message)
        log.warning("%s no longer lists %s; the Management_App may have changed it", ACCOUNTS_FILE, marker.address)
    if marker.tls_mode == TLS_EXTERNAL:
        log.warning("TLS is managed externally: certificate and key are not validated here")
        return
    cert_pem, key_pem = _read_pair(inputs)
    info = _check_pair(inputs, cert_pem, key_pem, marker.hostname, trust_certificate=marker.tls_mode == TLS_SELF_SIGNED)
    if info.self_signed:
        log.warning("the certificate is self-signed: NOT publicly trusted, for tests and local use only")
    if info.expired:
        log.warning("the certificate expired on %s, replace it", info.not_after.date())
    elif info.expires_soon:
        log.warning("the certificate expires on %s, replace it", info.not_after.date())


def _check_pair(
    inputs: ProvisioningInputs, cert_pem: bytes, key_pem: bytes, hostname: str, *, trust_certificate: bool
) -> CertificateInfo:
    try:
        info = validate_pair(cert_pem, key_pem, hostname)
        trust = trust_certificate and not info.expired
        handshake(inputs.tls_dir / CERT_FILE, inputs.tls_dir / KEY_FILE, hostname, trust_certificate=trust)
    except CertificateError as error:
        message = f"the TLS files in {inputs.tls_dir} are unusable: {error}"
        raise ProvisioningError(message, "Fix or replace the files; nothing was changed") from error
    return info


def _read_pair(inputs: ProvisioningInputs) -> tuple[bytes, bytes]:
    cert_pem = _read_file(inputs.tls_dir / CERT_FILE)
    key_pem = _read_file(inputs.tls_dir / KEY_FILE)
    if cert_pem is None or key_pem is None:
        message = f"{CERT_FILE} and {KEY_FILE} are required in {inputs.tls_dir} and at least one is missing"
        raise ProvisioningError(message, "Provide both files, or use DMS_MANAGER_BOOTSTRAP_TLS_MODE=self-signed")
    return cert_pem, key_pem


def _warn_missing_tls(inputs: ProvisioningInputs) -> None:
    if inputs.tls_mode != TLS_EXTERNAL and _read_file(inputs.tls_dir / CERT_FILE) is None:
        log.warning(
            "no certificate in %s: an existing installation brings its own TLS setup (SSL_TYPE=manual needs the files)",
            inputs.tls_dir,
        )


def _note_input_drift(marker: Marker, inputs: ProvisioningInputs) -> None:
    for name in ("hostname", "domain", "tls_mode"):
        if getattr(marker, name) != getattr(inputs, name):
            log.warning("%s differs from the provisioned value; the installation is not re-provisioned", name)


def _store_credentials(secrets_dir: Path, username: str, password: str) -> None:
    payload = json.dumps({"username": username, "password": password}).encode()
    _write_atomic(secrets_dir / CREDENTIALS_FILE, payload, _PRIVATE_FILE, scratch=secrets_dir)


def _write_marker(config_dir: Path, marker: Marker) -> None:
    _write_atomic(config_dir / MARKER_FILE, marker.to_bytes(), _PUBLIC_FILE, scratch=config_dir / STAGING_DIR)


def _write_atomic(path: Path, data: bytes, mode: int, *, scratch: Path | None = None) -> None:
    folder = scratch or path.parent
    folder.mkdir(mode=_PRIVATE_DIR, exist_ok=True)
    temporary = folder / f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    _fsync_directory(path.parent)


def _read_file(path: Path) -> bytes | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as error:
        message = f"cannot read {path}: {error.strerror}"
        raise StorageError(message) from error
    with os.fdopen(descriptor, "rb") as stream:
        return stream.read(_MAX_FILE_BYTES)


def _entries(directory: Path, ignored: frozenset[str] = _IGNORED_ENTRIES) -> set[str]:
    try:
        return {entry.name for entry in directory.iterdir()} - ignored
    except OSError as error:
        message = f"cannot list {directory}: {error.strerror}"
        raise StorageError(message) from error


def _require_directory(directory: Path) -> None:
    if not directory.is_dir():
        message = f"{directory} is not a mounted directory"
        raise StorageError(message)


def _require_writable(directory: Path) -> None:
    _require_directory(directory)
    if not os.access(directory, os.W_OK | os.X_OK):
        message = f"no write permission on {directory}"
        raise StorageError(message)


def _reset_staging(directory: Path) -> None:
    shutil.rmtree(directory / STAGING_DIR, ignore_errors=True)


def _discard_staging(inputs: ProvisioningInputs) -> None:
    for directory in (inputs.config_dir, inputs.tls_dir, inputs.managed_dir):
        _reset_staging(directory)


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
