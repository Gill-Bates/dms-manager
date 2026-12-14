#!/usr/bin/env python3
#
# app/services/backup.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Backup_Service for the Management_Backup, the "Management data backup" (Requirements 28, 46).
The Management_Backup covers the SQLite database and, when a metric store is attached, the optional encrypted
metric part `<artifact>.tsdb` (manual and pre-restore copies; a failed metric restore is `partial`).
Its manifest says: maildata, DMS configuration, DKIM keys, Sieve filters, Rspamd learning data and
mail-state are listed as not backed up, so a Management_Backup never claims full recoverability
(Requirement 46.13). The DMS_Backup is a separate level.
Artifact: magic, header length, JSON header, then the AES-256-GCM sealed database copy. The header
(versions, manifest, key id) is authenticated as additional data. A SHA-256 checksum of the whole
artifact sits beside it in `<artifact>.sha256`. Consistency: SQLite online backup, so the copy is
taken from the live database without stopping it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import string
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.db.sqlite.connection import Database
from app.db.sqlite.schema import SCHEMA_VERSION, current_schema_hash, schema_matches_current
from app.metrics.tsdb import MetricStore
from app.metrics.tsdb_backup import MetricsArchiveError, pack_sealed, sha256_of, unpack_sealed
from app.security.crypto import (
    AuthenticationError,
    CryptoError,
    KeyRing,
    MissingKeyError,
    UnknownKeyError,
    seal,
    unseal,
)

LABEL = "Management data backup"
LEVEL = "management"
FORMAT_VERSION = 2
UNKNOWN_DMS_VERSION = "unknown"
ARTIFACT_SUFFIX = ".dmsbak"
CHECKSUM_SUFFIX = ".sha256"
# Fixed ceiling of an uploaded backup; the upload is read into memory only up to this size.
MAX_UPLOAD_BYTES = 32 * 1024 * 1024
_MAGIC = b"DMSMBAK2"
METRICS_SUFFIX = ".tsdb"
_METRICS_AAD = b"DMSMTSDB2"
# A restore replaces the metric store, so its safety copy includes the encrypted metrics archive.
_METRICS_KINDS = frozenset({"manual", "pre-restore"})
_LENGTH_BYTES = 4
_MAX_HEADER_BYTES = 64 * 1024
_PRIVATE_FILE_MODE = 0o600
_CHUNK = 1 << 20
# SQLite's NOCASE folds ASCII only, so the user identity must not use str.lower().
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
_SECURITY_TABLES = frozenset({"audit_log", "app_users", "api_keys", "sessions"})
# Live values that win over the backup for an identity that still exists: credentials, grants, status.
_USER_LIVE_COLUMNS = {
    "pwd_hash": "UPDATE app_users SET pwd_hash = ? WHERE id = ?",
    "role": "UPDATE app_users SET role = ? WHERE id = ?",
    "active": "UPDATE app_users SET active = ? WHERE id = ?",
    "must_change_password": "UPDATE app_users SET must_change_password = ? WHERE id = ?",
    "updated_at": "UPDATE app_users SET updated_at = ? WHERE id = ?",
}
_KEY_LIVE_COLUMNS = {
    "role": "UPDATE api_keys SET role = ? WHERE id = ?",
    "label": "UPDATE api_keys SET label = ? WHERE id = ?",
    "active": "UPDATE api_keys SET active = ? WHERE id = ?",
    "expires_at": "UPDATE api_keys SET expires_at = ? WHERE id = ?",
}
INCLUDED = (
    "app_users",
    "roles",
    "api_key_hashes",
    "settings",
    "change_sets",
    "desired_state_snapshots",
    "config_snapshots",
    "apply_history",
    "drift_records",
    "execution_journals",
    "audit_log",
)
# Data kinds of the full DMS recovery scope (Requirement 46.3) that this backup does not contain.
NOT_BACKED_UP = (
    "maildata",
    "dms_configuration",
    "mailbox_and_alias_data",
    "dkim_keys",
    "sieve_filters",
    "rspamd_learning",
    "mail_state",
)
RESULT_RESTORED = "restored"
RESULT_PARTIAL = "partial"


class BackupError(Exception):
    """A backup operation was refused; `code` names the reason, an aborted restore changes nothing."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class BackupResult:
    path: Path
    checksum_path: Path
    sha256: str
    size: int
    created_at: str
    schema_version: int
    verified: bool
    label: str = LABEL


@dataclass(frozen=True)
class BackupEntry:
    """One backup file of the backup directory, as the list shows it."""

    name: str
    created_at: str
    size: int


@dataclass(frozen=True)
class _LiveState:
    """What the running system knows and a restored backup must not undo."""

    audit: list[tuple[Any, ...]]
    users: dict[tuple[str, str], dict[str, Any]] | None
    keys: dict[str, dict[str, Any]] | None


@dataclass
class RestoreProtocol:
    """Restore protocol (Requirement 46.7): level, backup, check results, restored parts and result."""

    level: str
    backup: str
    started_at: str
    checks: list[dict[str, Any]] = field(default_factory=list)
    restored: list[str] = field(default_factory=list)
    result: str = "aborted"
    reason: str = ""
    safety_backup: str | None = None
    notes: list[str] = field(default_factory=list)
    protocol_persisted: bool = True

    def check(self, name: str, *, ok: bool, detail: str = "") -> None:
        self.checks.append({"name": name, "ok": ok, "detail": detail})


@dataclass(frozen=True)
class BackupConfig:
    """Where backups go, which keys encrypt them and which versions go into the metadata."""

    directory: Path
    keyring: KeyRing | None
    app_version: str
    dms_version: Callable[[], str | None] = lambda: None
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    metrics: MetricStore | None = None


class BackupService:
    """Creates, verifies and restores the Management_Backup; it satisfies `PreMigrationBackup`."""

    def __init__(self, database: Database, config: BackupConfig) -> None:
        self._db = database
        self._dir = config.directory
        self._keyring = config.keyring
        self._app_version = config.app_version
        self._dms_version = config.dms_version
        self._clock = config.clock
        self._metrics = config.metrics

    def attach_metrics(self, store: MetricStore) -> None:
        """Include the metric store as the optional part of every manual backup and restore it with it."""
        self._metrics = store

    def check_ready(self) -> None:
        """Without a key there is no backup and no plaintext fallback (Requirement 46.12)."""
        self._require_keyring()
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _require_keyring(self) -> KeyRing:
        if self._keyring is None:
            message = "no backup key is available"
            raise MissingKeyError(message)
        return self._keyring

    def create_management_backup(self) -> BackupResult:
        return self._create(self._db, "manual")

    def verify_checksum(self, artifact: Path) -> str:
        """Compare the artifact with its checksum file; needs no key."""
        return verify_checksum_file(artifact)

    def artifact(self, name: str) -> Path:
        """The backup file of that plain name in the backup directory; anything else is not found."""
        path = self._dir / name
        plain = bool(name) and Path(name).name == name and not name.startswith(".")
        if not plain or not name.endswith(ARTIFACT_SUFFIX) or path.is_symlink() or not path.is_file():
            raise BackupError("backup_not_found", "the backup file does not exist")
        return path

    def list_backups(self) -> list[BackupEntry]:
        """The backup files of the directory, newest first; protocols, checksum and metric parts are not listed."""
        entries: list[tuple[float, BackupEntry]] = []
        try:
            candidates = sorted(self._dir.iterdir())
        except FileNotFoundError:
            return []
        except OSError as exc:
            message = "the backup directory is unreadable"
            raise BackupError("backup_failed", message) from exc
        for path in candidates:
            if path.name.startswith(".") or not path.name.endswith(ARTIFACT_SUFFIX) or path.is_symlink():
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            if not path.is_file():
                continue
            created = datetime.fromtimestamp(info.st_mtime, UTC).isoformat()
            entries.append((info.st_mtime, BackupEntry(path.name, created, info.st_size)))
        entries.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        return [entry for _, entry in entries]

    def upload_name(self) -> str:
        """The name an uploaded backup is known by in the protocol and the audit."""
        return f"uploaded-backup-{self._clock().strftime('%Y%m%dT%H%M%S%fZ')}{ARTIFACT_SUFFIX}"

    def restore_uploaded(self, data: bytes, name: str, *, gate: Callable[[], None] | None = None) -> RestoreProtocol:
        """Restore from uploaded bytes through the same checks as a listed backup; the upload is not kept.

        The checksum file is derived from the bytes, so only the authenticated encryption vouches for them.
        A metric part is not part of an upload, so a backup that holds one restores as `partial`.
        """
        if not data.startswith(_MAGIC):
            message = "not a management data backup of this application"
            raise BackupError("format_invalid", message)
        self.check_ready()
        try:
            scratch = Path(tempfile.mkdtemp(prefix=".upload-", dir=self._dir))
        except OSError as exc:
            message = "the upload could not be prepared"
            raise BackupError("restore_failed", message) from exc
        try:
            artifact = scratch / name
            try:
                write_private(artifact, data, exclusive=True)
                digest = hashlib.sha256(data).hexdigest()
                write_private(sidecar_path(artifact), f"{digest}  {name}\n".encode(), exclusive=True)
            except OSError as exc:
                message = "the upload could not be prepared"
                raise BackupError("restore_failed", message) from exc
            return self.restore_management_backup(artifact, gate=gate)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def restore_management_backup(self, artifact: Path, *, gate: Callable[[], None] | None = None) -> RestoreProtocol:
        """Restore after checksum, compatibility, key and integrity checks; a failure before the swap changes nothing.

        After the swap, a failed transfer of the security state leaves a partial restore (`restore_incomplete`).

        `gate` runs under the connection lock that is held through the safety backup and the swap;
        when it raises, nothing is replaced.
        """
        protocol = RestoreProtocol(LEVEL, artifact.name, self._clock().isoformat())
        try:
            self._restore(artifact, protocol, gate)
        except BackupError as exc:
            protocol.reason = f"{exc.code}: {exc}"
            raise
        finally:
            self._write_protocol(protocol)
        return protocol

    def _restore(self, artifact: Path, protocol: RestoreProtocol, gate: Callable[[], None] | None) -> None:
        try:
            self.verify_checksum(artifact)
        except BackupError as exc:
            protocol.check("checksum", ok=False, detail=str(exc))
            raise
        protocol.check("checksum", ok=True)
        try:
            header, sealed, aad = _read_artifact(artifact)
            _check_compatibility(header)
        except BackupError as exc:
            protocol.check("compatibility", ok=False, detail=str(exc))
            raise
        protocol.check("compatibility", ok=True, detail=f"schema {header['schema_version']}")
        try:
            plaintext = self._decrypt(header, sealed, aad)
        except BackupError as exc:
            protocol.check("key", ok=False, detail=str(exc))
            raise
        protocol.check("key", ok=True)
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as exc:
            message = "the restore directory could not be prepared"
            raise BackupError("restore_failed", message) from exc
        staging = self._dir / f".restore-{secrets.token_hex(8)}.db"
        try:
            try:
                write_private(staging, plaintext)
            except OSError as exc:
                message = "the backup directory is missing or not writable"
                protocol.check("staging", ok=False, detail=message)
                raise BackupError("restore_failed", message) from exc
            try:
                _check_database(staging, header["schema_version"])
            except BackupError as exc:
                protocol.check("integrity", ok=False, detail=str(exc))
                raise
            protocol.check("integrity", ok=True)
            self._gated_swap(staging, protocol, gate)
        finally:
            staging.unlink(missing_ok=True)
        protocol.restored = list(header["manifest"]["included"])
        protocol.result = RESULT_RESTORED if self._restore_metrics(artifact, header, protocol) else RESULT_PARTIAL

    def _gated_swap(self, staging: Path, protocol: RestoreProtocol, gate: Callable[[], None] | None) -> None:
        # Every in-process writer, credential changes included, waits on this lock until the swap is done.
        with self._db.exclusive():
            if gate is not None:
                try:
                    gate()
                except Exception as exc:
                    protocol.check("gate", ok=False, detail=type(exc).__name__)
                    raise
            safety = self._create(self._db, "pre-restore")
            protocol.safety_backup = safety.path.name
            self._replace_keeping_security_state(staging, protocol)

    def _replace_keeping_security_state(self, staging: Path, protocol: RestoreProtocol) -> None:
        """Replace the data, then keep what must not come back: audit entries, revoked keys and users, sessions."""
        with self._db.exclusive():
            kept = self._capture_live_state(staging)
            self._db.replace_contents(staging)
            try:
                self._reapply_live_state(kept)
            except sqlite3.Error as exc:
                with contextlib.suppress(sqlite3.Error):
                    self._db.execute("DELETE FROM sessions")
                protocol.result = "incomplete"
                message = "the data was replaced but the audit and access state could not be carried over"
                raise BackupError("restore_incomplete", message) from exc

    def _capture_live_state(self, staging: Path) -> _LiveState:
        live_tables = _table_names(self._db.query_all("SELECT name FROM sqlite_master WHERE type = 'table'"))
        origin = sqlite3.connect(f"file:{staging}?mode=ro", uri=True)
        try:
            staged_tables = _table_names(origin.execute("SELECT name FROM sqlite_master WHERE type = 'table'"))
            staged_max = 0
            if "audit_log" in live_tables:
                staged_max = int(origin.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0])
        except sqlite3.Error as exc:
            message = "the database copy is not a valid database of this application"
            raise BackupError("integrity_failed", message) from exc
        finally:
            origin.close()
        if not (live_tables & _SECURITY_TABLES) <= staged_tables:
            message = "the database copy lacks the access tables of the live database"
            raise BackupError("integrity_failed", message)
        audit: list[tuple[Any, ...]] = []
        if "audit_log" in live_tables:
            rows = self._db.query_all(
                "SELECT id, ts_utc, actor, source_ip, action, target, change_set_id, result"
                " FROM audit_log WHERE id > ? ORDER BY id",
                (staged_max,),
            )
            audit = [tuple(row) for row in rows]
        users = None
        if "app_users" in live_tables:
            users = {_user_identity(row): dict(row) for row in self._db.query_all("SELECT * FROM app_users")}
        keys = None
        if "api_keys" in live_tables:
            keys = {row["hash"]: dict(row) for row in self._db.query_all("SELECT * FROM api_keys")}
        return _LiveState(audit=audit, users=users, keys=keys)

    def _reapply_live_state(self, kept: _LiveState) -> None:
        with self._db.transaction():
            for row in kept.audit:
                self._db.execute(
                    "INSERT OR IGNORE INTO audit_log"
                    " (id, ts_utc, actor, source_ip, action, target, change_set_id, result)"
                    " VALUES (?, ?, ?, ?, ?, ?, (SELECT id FROM change_sets WHERE id = ?), ?)",
                    row,
                )
            if kept.users is not None:
                self._reapply_users(kept.users)
                self._db.execute("DELETE FROM sessions")
            if kept.keys is not None:
                self._reapply_keys(kept.keys)

    def _reapply_users(self, live: dict[tuple[str, str], dict[str, Any]]) -> None:
        # Ids restart from the backup's sequence and can be reused, so name plus creation time is the identity.
        statements = self._shared_columns("app_users", _USER_LIVE_COLUMNS, live)
        for row in self._db.query_all("SELECT * FROM app_users"):
            current = live.get(_user_identity(row))
            if current is None:
                # Deleted or replaced since the backup: the old identity and its old credential stay disabled.
                self._db.execute("UPDATE app_users SET active = 0 WHERE id = ?", (row["id"],))
            else:
                self._overwrite(row["id"], statements, current)

    def _reapply_keys(self, live: dict[str, dict[str, Any]]) -> None:
        statements = self._shared_columns("api_keys", _KEY_LIVE_COLUMNS, live)
        for row in self._db.query_all("SELECT id, hash FROM api_keys"):
            current = live.get(row["hash"])
            if current is None:
                self._db.execute("DELETE FROM api_keys WHERE id = ?", (row["id"],))
            else:
                self._overwrite(row["id"], statements, current)

    def _shared_columns(
        self, table: str, statements: dict[str, str], live: dict[Any, dict[str, Any]]
    ) -> dict[str, str]:
        """Only columns both schemas have; an older backup may lack a column added later."""
        restored = {row["name"] for row in self._db.query_all("SELECT name FROM pragma_table_info(?)", (table,))}
        sample = next(iter(live.values()), None)
        live_columns = restored if sample is None else set(sample)
        return {column: sql for column, sql in statements.items() if column in restored & live_columns}

    def _overwrite(self, row_id: int, statements: dict[str, str], values: dict[str, Any]) -> None:
        for column, sql in statements.items():
            self._db.execute(sql, (values[column], row_id))

    def _decrypt(self, header: dict[str, Any], sealed: bytes, aad: bytes) -> bytes:
        return decrypt_sealed(self._keyring, header, sealed, aad)

    def _create(self, database: Database, kind: str) -> BackupResult:
        self.check_ready()
        keyring = self._require_keyring()
        created = self._clock()
        stamp = created.strftime("%Y%m%dT%H%M%S%fZ")
        target = self._dir / f"management-backup-{kind}-{stamp}{ARTIFACT_SUFFIX}"
        copy = self._dir / f".copy-{secrets.token_hex(8)}.db"
        try:
            database.online_backup(copy)
            schema_version = _check_database(copy, None)
            plaintext = copy.read_bytes()
            metrics_info = self._seal_metrics(keyring, kind, target)
            header = {
                "format": FORMAT_VERSION,
                "level": LEVEL,
                "label": LABEL,
                "created_at": created.isoformat(),
                "dms_version": self._dms_version() or UNKNOWN_DMS_VERSION,
                "app_version": self._app_version,
                "schema_version": schema_version,
                "schema_hash": current_schema_hash(),
                "key_id": keyring.active.key_id,
                "manifest": {"included": list(INCLUDED), "not_backed_up": list(NOT_BACKED_UP)},
            }
            if metrics_info is not None:
                header["metrics"] = metrics_info
            header_bytes = json.dumps(header, sort_keys=True).encode()
            prefix = _MAGIC + len(header_bytes).to_bytes(_LENGTH_BYTES, "big") + header_bytes
            sealed = seal(keyring.active, plaintext, prefix)
            write_private(target, prefix + sealed, exclusive=True)
        except (OSError, sqlite3.Error, CryptoError) as exc:
            # A FileExistsError means the exclusive create found a foreign artifact, which is not ours to remove.
            if not isinstance(exc, FileExistsError):
                target.unlink(missing_ok=True)
                _metrics_path(target).unlink(missing_ok=True)
            message = f"the backup could not be written: {exc}"
            raise BackupError("backup_failed", message) from exc
        finally:
            copy.unlink(missing_ok=True)
        checksum_path = sidecar_path(target)
        try:
            digest = sha256_file(target)
            write_private(checksum_path, f"{digest}  {target.name}\n".encode(), exclusive=True)
        except OSError as exc:
            _discard_artifact(target)
            message = f"the backup could not be written: {exc}"
            raise BackupError("backup_failed", message) from exc
        self._verify_created(target, plaintext)
        return BackupResult(
            target, checksum_path, digest, target.stat().st_size, header["created_at"], schema_version, True
        )

    def _seal_metrics(self, keyring: KeyRing, kind: str, target: Path) -> dict[str, Any] | None:
        """Write the metric part next to ``target`` in sealed blocks; None without a store or for a manual backup."""
        if self._metrics is None or kind not in _METRICS_KINDS:
            return None
        key = keyring.active
        digest, count = pack_sealed(
            self._metrics, _metrics_path(target), lambda block, aad: seal(key, block, _METRICS_AAD + aad)
        )
        return {"sha256": digest, "files": count, "key_id": key.key_id, "framed": True}

    def _restore_metrics(self, artifact: Path, header: dict[str, Any], protocol: RestoreProtocol) -> bool:
        """Restore the metric part; False when the backup holds one that could not be restored (a partial restore).
        The configuration stays restored either way and the previous metric store stays intact on a failure.
        """
        info = header.get("metrics")
        if info is None:
            return True
        if self._metrics is None:
            return self._metrics_failed(protocol, "no metric store attached, the metric part was not restored")
        try:
            sidecar = _metrics_path(artifact)
            if self._keyring is None or not info.get("framed") or sha256_of(sidecar) != info["sha256"]:
                return self._metrics_failed(
                    protocol, "the metric part does not match the backup or no key is available"
                )
            key = self._keyring.lookup(info["key_id"])
            with tempfile.TemporaryDirectory(prefix="tsdb-restore-", dir=self._dir) as scratch:
                unpack_sealed(sidecar, Path(scratch), lambda block, aad: unseal(key, block, _METRICS_AAD + aad))
                self._metrics.replace_from(Path(scratch))
        except (OSError, BackupError, MetricsArchiveError, CryptoError) as exc:
            return self._metrics_failed(protocol, f"the metric part was not restored ({exc})")
        protocol.restored.append("metrics")
        return True

    @staticmethod
    def _metrics_failed(protocol: RestoreProtocol, detail: str) -> bool:
        protocol.notes.append(f"metrics: {detail}")
        protocol.reason = f"metrics: {detail}"
        return False

    def _verify_created(self, target: Path, plaintext: bytes) -> None:
        """Re-read the finished backup: checksum, authentication and equality with what was written."""
        try:
            self.verify_checksum(target)
            header, sealed, aad = _read_artifact(target)
            matches = self._decrypt(header, sealed, aad) == plaintext
        except BackupError:
            _discard_artifact(target)
            raise
        if not matches:
            _discard_artifact(target)
            message = "the decrypted backup differs from the source copy"
            raise BackupError("verification_failed", message)

    def _write_protocol(self, protocol: RestoreProtocol) -> None:
        name = f"restore-protocol-{self._clock().strftime('%Y%m%dT%H%M%S%fZ')}.json"
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_private(self._dir / name, json.dumps(asdict(protocol), indent=2).encode(), exclusive=True)
        except OSError:
            protocol.protocol_persisted = False
            protocol.notes.append("the restore protocol could not be written to disk")


def read_header(artifact: Path) -> dict[str, Any]:
    """Public metadata of a backup (versions, manifest); readable without the key."""
    return _read_artifact(artifact)[0]


def _table_names(rows: Any) -> set[str]:
    return {row[0] for row in rows}


def _user_identity(row: Any) -> tuple[str, str]:
    return (str(row["name"]).translate(_ASCII_LOWER), str(row["created_at"]))


def _metrics_path(artifact: Path) -> Path:
    return artifact.with_name(artifact.name + METRICS_SUFFIX)


def sidecar_path(artifact: Path) -> Path:
    return artifact.with_name(artifact.name + CHECKSUM_SUFFIX)


def _discard_artifact(artifact: Path) -> None:
    artifact.unlink(missing_ok=True)
    _metrics_path(artifact).unlink(missing_ok=True)
    sidecar_path(artifact).unlink(missing_ok=True)


def verify_checksum_file(artifact: Path) -> str:
    """The SHA-256 of an artifact once it equals the one in its checksum file."""
    sidecar = sidecar_path(artifact)
    try:
        expected = sidecar.read_text(encoding="ascii").split()[0]
    except (OSError, IndexError, UnicodeDecodeError) as exc:
        message = "the checksum file is missing or unreadable"
        raise BackupError("checksum_missing", message) from exc
    try:
        actual = sha256_file(artifact)
    except OSError as exc:
        message = "the backup file is unreadable"
        raise BackupError("checksum_mismatch", message) from exc
    if not secrets.compare_digest(expected, actual):
        message = "the checksum does not match: the backup is damaged"
        raise BackupError("checksum_mismatch", message)
    return actual


def decrypt_sealed(keyring: KeyRing | None, header: dict[str, Any], sealed: bytes, aad: bytes) -> bytes:
    """Decrypt a backup payload, mapping key and authentication failures to BackupError."""
    if keyring is None:
        message = "no backup key is available"
        raise BackupError("missing_key", message)
    try:
        return unseal(keyring.lookup(header["key_id"]), sealed, aad)
    except UnknownKeyError as exc:
        message = "the backup was encrypted with a different key"
        raise BackupError("unknown_key", message) from exc
    except AuthenticationError as exc:
        message = "the backup is damaged or was changed"
        raise BackupError("authentication_failed", message) from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def write_private(path: Path, data: bytes, *, exclusive: bool = False) -> None:
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    descriptor = os.open(path, flags, _PRIVATE_FILE_MODE)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _read_artifact(artifact: Path) -> tuple[dict[str, Any], bytes, bytes]:
    try:
        data = artifact.read_bytes()
    except OSError as exc:
        message = "the backup file is unreadable"
        raise BackupError("format_invalid", message) from exc
    start = len(_MAGIC) + _LENGTH_BYTES
    if not data.startswith(_MAGIC) or len(data) < start:
        message = "not a management data backup of this application"
        raise BackupError("format_invalid", message)
    header_length = int.from_bytes(data[len(_MAGIC) : start], "big")
    if header_length > _MAX_HEADER_BYTES or len(data) < start + header_length:
        message = "the backup header is invalid"
        raise BackupError("format_invalid", message)
    try:
        header = json.loads(data[start : start + header_length])
        _ = (
            header["format"],
            header["level"],
            header["schema_version"],
            header["schema_hash"],
            header["key_id"],
            header["manifest"]["included"],
        )
    except (ValueError, KeyError, TypeError) as exc:
        message = "the backup header is invalid"
        raise BackupError("format_invalid", message) from exc
    end = start + header_length
    return header, data[end:], data[:end]


def _check_compatibility(header: dict[str, Any]) -> None:
    if header["format"] != FORMAT_VERSION or header["level"] != LEVEL:
        message = f"unsupported backup format {header['format']} / level {header['level']}"
        raise BackupError("incompatible", message)
    version = header["schema_version"]
    if version != SCHEMA_VERSION:
        message = (
            f"the backup has schema {version}, this application uses schema {SCHEMA_VERSION}; "
            "this development schema is not compatible and cannot be restored"
        )
        raise BackupError("incompatible", message)
    if header["schema_hash"] != current_schema_hash():
        message = "the backup schema does not match this development build and cannot be restored"
        raise BackupError("incompatible", message)


def _check_database(path: Path, expected_schema: int | None) -> int:
    """SQLite integrity and foreign keys of a database copy; returns its schema version."""
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                message = "the database copy fails the SQLite integrity check"
                raise BackupError("integrity_failed", message)
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                message = "the database copy violates foreign keys"
                raise BackupError("integrity_failed", message)
            if not schema_matches_current(connection):
                message = "the database copy does not match the current development schema"
                raise BackupError("incompatible", message)
        finally:
            connection.close()
    except sqlite3.Error as exc:
        message = "the database copy is not a valid database of this application"
        raise BackupError("integrity_failed", message) from exc
    version = SCHEMA_VERSION
    if expected_schema is not None and version != expected_schema:
        message = f"the database has schema {version}, the header says {expected_schema}"
        raise BackupError("integrity_failed", message)
    return version
