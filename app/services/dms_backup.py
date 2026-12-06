#!/usr/bin/env python3
#
# app/services/dms_backup.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DMS_Backup: the DMS data the gate proved reachable, nothing else (Requirements 46.1, 46.3-46.7, 46.11-46.13).

Only the files of the managed volume are saved: mailboxes with their password hashes, aliases, regex
aliases and quota targets. Maildata, DKIM keys, Sieve filters, Rspamd learning data, mail-state and the
rest of the DMS configuration volume have no gate-proven access; they are listed as "not backed up"
with the operator procedure that must cover them, and the recovery coverage stays "partial"
until every procedure carries a test evidence. A restore therefore never claims a complete mail server.

Artifact: magic, header length, JSON header, then the AES-256-GCM sealed payload (all file contents,
password hashes included). The header (versions, manifest with per-file SHA-256, key id) is authenticated
as additional data; a SHA-256 checksum of the whole artifact sits beside it in `<artifact>.sha256`.
Consistency: the fingerprints of the files are taken before and after one read and compared, which detects
a change during the read but does not lock out writes; the manager is the only writer of the volume.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config.volume import ManagedVolume
from app.security.crypto import (
    CryptoError,
    KeyRing,
    MissingKeyError,
    seal,
)
from app.services.backup import (
    ARTIFACT_SUFFIX,
    INCLUDED,
    BackupError,
    BackupResult,
    decrypt_sealed,
    sha256_file,
    sidecar_path,
    verify_checksum_file,
    write_private,
)

log = logging.getLogger(__name__)

LABEL = "DMS configuration backup"
LEVEL = "dms"
FORMAT_VERSION = 1
UNKNOWN_DMS_VERSION = "unknown"
ARTIFACT_PREFIX = "dms-backup"
_MAGIC = b"DMSDBAK1"
_LENGTH_BYTES = 4
_MAX_HEADER_BYTES = 256 * 1024
_READ_ATTEMPTS = 3

COVERAGE_PARTIAL = "partial"
COVERAGE_UNVERIFIED = "unverified"
COVERAGE_VERIFIED = "verified"

# Data kind of the managed volume and what it holds.
BACKED_UP_KINDS = {
    "mailboxes_and_credentials": "Mailboxes with password hashes (postfix-accounts.cf)",
    "aliases": "Aliases and regex aliases (postfix-virtual.cf, postfix-regexp.cf)",
    "quota_targets": "Quota targets (dovecot-quotas.cf)",
}


@dataclass(frozen=True)
class OperatorProcedure:
    """What the operator runs for a data kind the backup does not contain, and whether a test proved it."""

    kind: str
    procedure: str
    tested: bool = False


NOT_BACKED_UP_PROCEDURES = (
    OperatorProcedure("maildata", "Back up volume `dms-mail-data` with the host backup tool (stop or snapshot)."),
    OperatorProcedure("dkim_keys", "Back up directory `rspamd/dkim` of the config volume `dms-config` on the host."),
    OperatorProcedure("sieve_filters", "Back up the Sieve directories in the mail data volume with the mail data."),
    OperatorProcedure("rspamd_learning", "Back up the Rspamd statistics files in volume `dms-state`."),
    OperatorProcedure("mail_state", "Back up volume `dms-state` (Postfix queue, Dovecot indexes)."),
    OperatorProcedure(
        "dms_configuration_rest", "Back up the other files in `dms-config` (TLS, overrides) on the host."
    ),
)


@dataclass(frozen=True)
class DmsBackupCoverage:
    """App and DMS coverage kept apart (Requirement 46.13); the recovery coverage is never inferred."""

    app_included: tuple[str, ...]
    dms_backed_up: dict[str, str]
    dms_not_backed_up: tuple[OperatorProcedure, ...]
    recovery_coverage: str
    files: tuple[str, ...] = ()


def coverage(files: tuple[str, ...] = ()) -> DmsBackupCoverage:
    """The separate scopes: app data, DMS data saved here and DMS data left to the operator."""
    tested = all(item.tested for item in NOT_BACKED_UP_PROCEDURES)
    return DmsBackupCoverage(
        app_included=INCLUDED,
        dms_backed_up=dict(BACKED_UP_KINDS),
        dms_not_backed_up=NOT_BACKED_UP_PROCEDURES,
        recovery_coverage=COVERAGE_VERIFIED if tested else COVERAGE_PARTIAL,
        files=files,
    )


@dataclass
class DmsRestoreProtocol:
    """Restore result (Requirement 46.7): checks, restored files and what was not covered."""

    backup: str
    started_at: str
    checks: list[dict[str, Any]] = field(default_factory=list)
    restored: list[str] = field(default_factory=list)
    not_restored: list[str] = field(default_factory=list)
    result: str = "aborted"
    recovery_coverage: str = COVERAGE_UNVERIFIED
    safety_backup: str | None = None

    def check(self, name: str, *, ok: bool, detail: str = "") -> None:
        self.checks.append({"name": name, "ok": ok, "detail": detail})


@dataclass(frozen=True)
class DmsBackupConfig:
    """Where artifacts go, which keys seal them and which versions go into the metadata."""

    directory: Path
    keyring: KeyRing | None
    app_version: str
    dms_version: Callable[[], str | None] = lambda: None
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)


class DmsBackupService:
    """Creates, verifies and restores the DMS_Backup of the managed volume."""

    def __init__(self, volume: ManagedVolume, config: DmsBackupConfig) -> None:
        self._volume = volume
        self._dir = config.directory
        self._keyring = config.keyring
        self._app_version = config.app_version
        self._dms_version = config.dms_version
        self._clock = config.clock

    @property
    def directory(self) -> Path:
        return self._dir

    @property
    def keyring(self) -> KeyRing | None:
        return self._keyring

    def create(self, label: str = "manual") -> BackupResult:
        """A verified, encrypted DMS_Backup; without a key there is no backup and no plaintext fallback."""
        keyring = self._require_keyring()
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        contents = self._consistent_read()
        created = self._clock()
        header = {
            "format": FORMAT_VERSION,
            "level": LEVEL,
            "label": LABEL,
            "created_at": created.isoformat(),
            "dms_version": self._dms_version() or UNKNOWN_DMS_VERSION,
            "app_version": self._app_version,
            "key_id": keyring.active.key_id,
            "manifest": {
                "files": {name: _digest(text) for name, text in contents.items()},
                "backed_up": dict(BACKED_UP_KINDS),
                "not_backed_up": [
                    {"kind": item.kind, "procedure": item.procedure, "tested": item.tested}
                    for item in NOT_BACKED_UP_PROCEDURES
                ],
                "recovery_coverage": coverage().recovery_coverage,
            },
        }
        header_bytes = json.dumps(header, sort_keys=True).encode()
        prefix = _MAGIC + len(header_bytes).to_bytes(_LENGTH_BYTES, "big") + header_bytes
        payload = json.dumps(contents, sort_keys=True).encode()
        stamp = created.strftime("%Y%m%dT%H%M%S%fZ")
        target = self._dir / f"{ARTIFACT_PREFIX}-{label}-{stamp}{ARTIFACT_SUFFIX}"
        try:
            write_private(target, prefix + seal(keyring.active, payload, prefix), exclusive=True)
            digest = sha256_file(target)
            write_private(sidecar_path(target), f"{digest}  {target.name}\n".encode(), exclusive=True)
        except (OSError, CryptoError) as exc:
            if not isinstance(exc, FileExistsError):
                target.unlink(missing_ok=True)
                sidecar_path(target).unlink(missing_ok=True)
            message = f"the backup could not be written: {exc}"
            raise BackupError("backup_failed", message) from exc
        self._verify_created(target, payload)
        size = target.stat().st_size
        return BackupResult(target, sidecar_path(target), digest, size, header["created_at"], 0, True, LABEL)

    def artifact(self, name: str) -> Path:
        """The DMS_Backup file of that plain name in the backup directory; anything else is not found."""
        path = self._dir / name
        plain = bool(name) and Path(name).name == name and not name.startswith(".")
        named = name.startswith(ARTIFACT_PREFIX) and name.endswith(ARTIFACT_SUFFIX)
        if not plain or not named or not path.is_file():
            raise BackupError("backup_not_found", "the backup file does not exist")
        return path

    def restore(self, artifact: Path, *, change_set_id: int | None = None) -> DmsRestoreProtocol:
        """Restore after checksum, version, key and file-checksum checks; a failed check changes nothing."""
        protocol = DmsRestoreProtocol(artifact.name, self._clock().isoformat())
        protocol.not_restored = [item.kind for item in NOT_BACKED_UP_PROCEDURES]
        contents = self._verified_contents(artifact, protocol)
        safety = self.create("pre-restore")
        protocol.safety_backup = safety.path.name
        self._write_files(contents, protocol, change_set_id)
        protocol.result = "restored"
        protocol.recovery_coverage = coverage().recovery_coverage
        return protocol

    def _verified_contents(self, artifact: Path, protocol: DmsRestoreProtocol) -> dict[str, str]:
        state: dict[str, Any] = {}

        def checksum() -> None:
            verify_checksum_file(artifact)

        def compatibility() -> None:
            state["header"], state["sealed"], state["aad"] = _read_artifact(artifact)
            self._check_versions(state["header"])

        def decryption() -> None:
            state["plain"] = self._decrypt(state["header"], state["sealed"], state["aad"])

        def files() -> None:
            state["contents"] = _check_files(state["header"], state["plain"], self._volume.files)

        steps: list[tuple[str, Callable[[], Any]]] = [
            ("checksum", checksum),
            ("compatibility", compatibility),
            ("key", decryption),
            ("files", files),
        ]
        for name, step in steps:
            try:
                step()
            except BackupError as exc:
                protocol.check(name, ok=False, detail=str(exc))
                raise
            protocol.check(name, ok=True)
        return dict(state["contents"])

    def _check_versions(self, header: dict[str, Any]) -> None:
        if header["format"] != FORMAT_VERSION or header["level"] != LEVEL:
            message = f"unsupported backup format {header['format']} / level {header['level']}"
            raise BackupError("incompatible", message)
        current = self._dms_version()
        saved = header["dms_version"]
        if current is None or UNKNOWN_DMS_VERSION in {saved, current}:
            message = "the DMS version of the backup or of the running system is not confirmed"
            raise BackupError("version_unconfirmed", message)
        if saved != current:
            message = f"the backup is from DMS {saved}, the running DMS is {current}"
            raise BackupError("incompatible", message)

    def _decrypt(self, header: dict[str, Any], sealed: bytes, aad: bytes) -> bytes:
        return decrypt_sealed(self._keyring, header, sealed, aad)

    def _write_files(self, contents: dict[str, str], protocol: DmsRestoreProtocol, change_set_id: int | None) -> None:
        try:
            if change_set_id is None:
                self._replace(contents, protocol, rollback=True)
            else:
                with self._volume.change_set(change_set_id):
                    self._replace(contents, protocol)
        except Exception as exc:
            protocol.result = "incomplete" if protocol.restored else "aborted"
            message = f"the managed files could not be written ({type(exc).__name__}): {exc}"
            raise BackupError("restore_failed", message) from exc

    def _replace(self, contents: dict[str, str], protocol: DmsRestoreProtocol, *, rollback: bool = False) -> None:
        originals = {name: self._volume.read(name) for name in contents} if rollback else {}
        try:
            for name, text in contents.items():
                self._volume.update(name, lambda _old, new=text: new)
                protocol.restored.append(name)
        except Exception:
            if rollback:
                self._roll_back(originals, protocol)
            raise

    def _roll_back(self, originals: dict[str, str], protocol: DmsRestoreProtocol) -> None:
        """Best effort: files that cannot be put back stay in protocol.restored (result "incomplete")."""
        for name in list(reversed(protocol.restored)):
            try:
                self._volume.update(name, lambda _old, old=originals[name]: old)
            except Exception:
                log.exception("restore rollback of %s failed", name)
            else:
                protocol.restored.remove(name)

    def _consistent_read(self) -> dict[str, str]:
        for _ in range(_READ_ATTEMPTS):
            before = self._volume.fingerprint()
            contents = {name: self._volume.read(name) for name in self._volume.files}
            if self._volume.fingerprint() == before:
                return contents
        message = "the managed files kept changing while they were read"
        raise BackupError("backup_failed", message)

    def _verify_created(self, target: Path, payload: bytes) -> None:
        """Re-read the finished backup: checksum, authentication and equality with what was written."""
        try:
            verify_checksum_file(target)
            header, sealed, aad = _read_artifact(target)
            matches = self._decrypt(header, sealed, aad) == payload
        except BackupError:
            matches = False
        if not matches:
            target.unlink(missing_ok=True)
            sidecar_path(target).unlink(missing_ok=True)
            message = "the finished backup does not read back as written"
            raise BackupError("verification_failed", message)

    def _require_keyring(self) -> KeyRing:
        if self._keyring is None:
            message = "no backup key is available"
            raise MissingKeyError(message)
        return self._keyring


def read_header(artifact: Path) -> dict[str, Any]:
    """Public metadata of a DMS_Backup (versions, manifest); readable without the key."""
    return _read_artifact(artifact)[0]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_artifact(artifact: Path) -> tuple[dict[str, Any], bytes, bytes]:
    try:
        data = artifact.read_bytes()
    except OSError as exc:
        message = "the backup file is unreadable"
        raise BackupError("format_invalid", message) from exc
    start = len(_MAGIC) + _LENGTH_BYTES
    if not data.startswith(_MAGIC) or len(data) < start:
        message = "not a DMS_Backup of this application"
        raise BackupError("format_invalid", message)
    length = int.from_bytes(data[len(_MAGIC) : start], "big")
    if length > _MAX_HEADER_BYTES or len(data) < start + length:
        message = "the backup header is invalid"
        raise BackupError("format_invalid", message)
    try:
        header = json.loads(data[start : start + length])
        _ = (header["format"], header["level"], header["dms_version"], header["key_id"], header["manifest"]["files"])
    except (ValueError, KeyError, TypeError) as exc:
        message = "the backup header is invalid"
        raise BackupError("format_invalid", message) from exc
    end = start + length
    return header, data[end:], data[:end]


def _check_files(header: dict[str, Any], plain: bytes, allowed: tuple[str, ...]) -> dict[str, str]:
    """The decrypted files against the per-file checksums of the authenticated header and the managed names."""
    try:
        contents = json.loads(plain)
        expected = header["manifest"]["files"]
        valid = isinstance(contents, dict) and set(contents) == set(expected) <= set(allowed)
        valid = valid and all(
            isinstance(text, str) and secrets.compare_digest(_digest(text), expected[name])
            for name, text in contents.items()
        )
    except (ValueError, KeyError, TypeError) as exc:
        message = "the backup content is not readable"
        raise BackupError("integrity_failed", message) from exc
    if not valid:
        message = "the files of the backup do not match their checksums or the managed files"
        raise BackupError("integrity_failed", message)
    return dict(contents)
