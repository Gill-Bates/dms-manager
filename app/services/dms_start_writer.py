#!/usr/bin/env python3
#
# app/services/dms_start_writer.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Manager-side writer of everything DMS needs for its first start (decision D1, file-based settings).
After the wizard is confirmed the manager writes the postmaster account with the wizard's password hash, the
empty managed files, the self-signed certificate and the quota master account. The start values go last: the
manager stages one file per variable and the Privileged_Executor validates and activates them (`managed/start/`
is root-owned), so every file they refer to exists by then. A finished write sets the Setup_Marker and starts DMS.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization

from app.adapters.formats import ACCOUNTS_FORMAT, AccountEntry, ConfigFormatError
from app.adapters.v17 import MANAGED_FILES
from app.adapters.v17.start_set import START_VALUE_DIR, render_value_files
from app.config.volume import LockTimeoutError, ManagedVolume
from app.executor_link import ExecutorError, ExecutorLink, ensure_started, mark_setup_complete, read_tls_state
from app.provisioning.master import CREDENTIAL_FILE, MASTER_USER, MASTERS_FILE, build_master, verify_masters_file
from app.provisioning.tls import CERT_FILE, KEY_FILE, generate_self_signed

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

ACCOUNTS_FILE = "postfix-accounts.cf"
LINK_DIR = "managed"
_PUBLIC_FILE = 0o644
_PRIVATE_FILE = 0o600
_PUBLIC_DIR = 0o755
_FOREIGN_WRITE = stat.S_IWGRP | stat.S_IWOTH
_MAX_BYTES = 1_000_000
log = logging.getLogger("dms-start-writer")


class StartWriteError(RuntimeError):
    """A file could not be written safely; the message names the cause, the path and a correction."""


@dataclass(frozen=True)
class WriterDirectories:
    """Where the manager writes; the TLS, secrets and config directories are optional mounts."""

    managed: Path
    tls: Path | None = None
    manager_secrets: Path | None = None
    config: Path | None = None


@dataclass(frozen=True)
class StartPlan:
    """What the confirmed wizard decided; the password only exists as its salted hash."""

    variables: Mapping[str, str]
    hostname: str
    postmaster_address: str
    postmaster_hash: str = field(repr=False)
    self_signed: bool
    certificate_required: bool = False


class DmsStartWriter:
    """The wizard's writer; it shares the volume lock with the apply path and only works during the setup phase."""

    def __init__(
        self,
        directories: WriterDirectories,
        *,
        volume: ManagedVolume | None = None,
        setup_completed: Callable[[], bool] | None = None,
        link: ExecutorLink | None = None,
    ) -> None:
        """``volume`` supplies the lock (default: the lock file of the managed directory, which apply uses too).

        ``setup_completed`` is asked under the lock; once it is true, no start value file is written or removed here.
        """
        self._dirs = directories
        self._volume = volume if volume is not None else ManagedVolume(directories.managed, ())
        self._setup_completed = setup_completed
        self._link = link if link is not None else ExecutorLink.from_environment()

    def write(self, plan: StartPlan) -> None:
        """Write every file of the plan; safe to repeat, never overwrites a different postmaster password."""
        with self._exclusive():
            self._write(plan)
            self._finish_setup()

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        stack = contextlib.ExitStack()
        try:
            stack.enter_context(self._volume.lock())
        except (LockTimeoutError, OSError) as error:
            message = f"the managed directory {self._dirs.managed} could not be locked: {error}; retry in a moment"
            raise StartWriteError(message) from error
        with stack:
            if self._setup_completed is not None and self._setup_completed():
                message = "the setup is completed; start settings change through a change set and the apply path"
                raise StartWriteError(message)
            yield

    def _write(self, plan: StartPlan) -> None:
        try:
            values = render_value_files(plan.variables)
        except ValueError as error:
            message = f"the start settings are invalid: {error}"
            raise StartWriteError(message) from error
        managed = self._dirs.managed
        self._ensure_accounts(plan)
        for name in MANAGED_FILES:
            if name != ACCOUNTS_FILE and _lstat(managed / name) is None:
                _write_file(managed, name, b"", _PUBLIC_FILE)
        if plan.self_signed:
            self._ensure_certificate(plan.hostname)
        elif plan.certificate_required:
            self._require_certificate(plan.hostname)
        self._ensure_master()
        self._link_config()
        self._apply_start_values(values)

    def _apply_start_values(self, values: Mapping[str, str]) -> None:
        """Stage one file per variable and let the executor validate and activate them (hostname last)."""
        names = []
        for relative, value in values.items():
            name = relative.removeprefix(f"{START_VALUE_DIR}/")
            _write_file(self._link.staging_dir, name, value.encode(), _PUBLIC_FILE)
            names.append(name)
        try:
            self._link.call("apply-start-settings", {"variables": names})
        except ExecutorError as error:
            message = f"the start values were not applied: {error}"
            raise StartWriteError(message) from error

    def _finish_setup(self) -> None:
        """The wizard is done once the start values are active: set the Setup_Marker, then start DMS."""
        try:
            mark_setup_complete(self._link)
        except OSError as error:
            message = f"the setup marker could not be written: {error.strerror}; check the manager data directory"
            raise StartWriteError(message) from error
        try:
            ensure_started(self._link, after_failure=True)
        except ExecutorError as error:
            message = f"DMS could not be started: {error}"
            raise StartWriteError(message) from error

    def _ensure_accounts(self, plan: StartPlan) -> None:
        path = self._dirs.managed / ACCOUNTS_FILE
        existing = _read_text(path)
        try:
            entries = ACCOUNTS_FORMAT.parse(existing).entries if existing else ()
        except ConfigFormatError as error:
            message = f"{path} is not a valid account file ({error}); fix or remove it, then retry"
            raise StartWriteError(message) from error
        known = next((entry for entry in entries if entry.address == plan.postmaster_address), None)
        if known is not None:
            if known.password_hash != plan.postmaster_hash:
                message = (
                    f"{path} already holds {plan.postmaster_address} with another password; remove that line "
                    "or restore the wizard's original password, then retry"
                )
                raise StartWriteError(message)
            return
        line = ACCOUNTS_FORMAT.print_entry(AccountEntry(plan.postmaster_address, plan.postmaster_hash)) + "\n"
        separator = "" if not existing or existing.endswith("\n") else "\n"
        _write_file(self._dirs.managed, ACCOUNTS_FILE, f"{existing}{separator}{line}".encode(), _PRIVATE_FILE)

    def _observe_certificate(self, hostname: str) -> dict[str, object]:
        directory = _require_tls_dir(self._dirs.tls)
        try:
            state = read_tls_state(self._link, hostname)
        except ExecutorError as error:
            message = f"the certificate in {directory} cannot be checked because the executor did not answer: {error}"
            raise StartWriteError(message) from error
        return state

    def _ensure_certificate(self, hostname: str) -> None:
        directory = _require_tls_dir(self._dirs.tls)
        state = self._observe_certificate(hostname)
        cert, key = state.get("cert_present"), state.get("key_present")
        if cert is True and key is True:
            if (
                state.get("pair_valid") is True
                and state.get("hostname_match") is True
                and state.get("expired") is False
            ):
                return
            message = (
                f"{directory} holds a certificate that does not fit {hostname}; "
                f"remove {CERT_FILE} and {KEY_FILE} there as root, then retry"
            )
            raise StartWriteError(message)
        if cert is True or key is True:
            message = f"{directory} holds only one of {CERT_FILE} and {KEY_FILE}; remove it, then retry"
            raise StartWriteError(message)
        if state.get("error") is not None or cert is not False or key is not False:
            message = f"the certificate in {directory} cannot be checked: {state.get('error') or 'unknown state'}"
            raise StartWriteError(message)
        cert_pem, key_pem = generate_self_signed(hostname)
        _install_pair(self._link, cert_pem, key_pem)

    def _require_certificate(self, hostname: str) -> None:
        """The wizard took over a supplied pair earlier; it must still be there, valid and fit the host name."""
        directory = _require_tls_dir(self._dirs.tls)
        state = self._observe_certificate(hostname)
        usable = (
            state.get("pair_valid") is True and state.get("hostname_match") is True and state.get("expired") is False
        )
        if not usable:
            message = (
                f"{directory} does not hold a valid certificate and key for {hostname}; "
                "go back to the TLS step and supply them again"
            )
            raise StartWriteError(message)

    def _ensure_master(self) -> None:
        """Install the hash of the credential the image bootstrap generated; never generate or replace one here."""
        secrets_dir = self._dirs.manager_secrets
        if secrets_dir is None:
            log.warning("no manager secrets directory: the quota master account is not provisioned")
            return
        password = _prepared_password(secrets_dir / CREDENTIAL_FILE)
        material = build_master(password)
        path = self._dirs.managed / MASTERS_FILE
        existing = _read_bytes(path)
        if existing is not None and existing.strip():
            if not verify_masters_file(existing, password):
                message = (
                    f"{path} already holds a Dovecot master entry that does not match the prepared credential; "
                    "the manager never changes it. Remove that entry or restore the credential, then retry"
                )
                raise StartWriteError(message)
            return
        _write_file(self._dirs.managed, MASTERS_FILE, material.masters_file, _PUBLIC_FILE)

    def _link_config(self) -> None:
        """DMS reads its config root, so each managed file is linked from there when the manager may write it."""
        config = self._dirs.config
        if config is None or not os.access(config, os.W_OK | os.X_OK):
            return
        missing = []
        for name in (*MANAGED_FILES, MASTERS_FILE):
            link = config / name
            expected = f"{LINK_DIR}/{name}"
            info = _lstat(link)
            if info is None:
                missing.append((link, expected))
            elif not stat.S_ISLNK(info.st_mode) or link.readlink().as_posix() != expected:
                message = (
                    f"{link} is not the link to {expected} that DMS must read; remove or move that file, then retry"
                )
                raise StartWriteError(message)
        for link, expected in missing:
            try:
                link.symlink_to(expected)
            except OSError as error:
                message = f"cannot link {link}: {error.strerror}; check that the manager may write there"
                raise StartWriteError(message) from error


def _prepared_password(path: Path) -> str:
    """The password the image bootstrap stored for the manager; a missing or unusable file stops the activation."""
    recovery = (
        "the image bootstrap generates it on a fresh installation: remove the manager and DMS data directories of this "
        "unused installation and run docker compose up again, or see the quota master section of docs/first-start.md"
    )
    try:
        data = _read_bytes(path)
    except StartWriteError as error:
        message = f"{error}; {recovery}"
        raise StartWriteError(message) from error
    if data is None:
        message = f"the quota master credential {path} is missing; {recovery}"
        raise StartWriteError(message)
    try:
        content = json.loads(data)
        username, password = content["username"], content["password"]
    except (ValueError, KeyError, TypeError) as error:
        message = f"the quota master credential {path} is not readable as a credential; {recovery}"
        raise StartWriteError(message) from error
    if username != MASTER_USER or not isinstance(password, str) or not password:
        message = f"the quota master credential {path} does not hold the expected master user; {recovery}"
        raise StartWriteError(message)
    return password


def _install_pair(link: ExecutorLink, certificate_pem: bytes, private_key_pem: bytes) -> None:
    """Stage the pair in the manager's staging directory; the executor validates it and installs it for root."""
    _write_file(link.tls_staging_dir, KEY_FILE, private_key_pem, _PRIVATE_FILE)
    _write_file(link.tls_staging_dir, CERT_FILE, certificate_pem, _PUBLIC_FILE)
    try:
        link.call("install-tls")
    except ExecutorError as error:
        message = f"the certificate was not installed: {error}"
        raise StartWriteError(message) from error


def install_certificate(certificate_pem: str, private_key_pem: str, link: ExecutorLink | None = None) -> None:
    """Take over a supplied chain and key: normalized PEM, staged for the executor, which installs it."""
    try:
        chain = x509.load_pem_x509_certificates(certificate_pem.encode())
        key = serialization.load_pem_private_key(private_key_pem.encode(), None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as error:
        message = "the certificate chain or the private key cannot be read"
        raise StartWriteError(message) from error
    chain_pem = b"".join(item.public_bytes(serialization.Encoding.PEM) for item in chain)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    _install_pair(link if link is not None else ExecutorLink.from_environment(), chain_pem, key_pem)


def _require_tls_dir(directory: Path | None) -> Path:
    if directory is None:
        message = "no TLS directory is mounted for the manager; mount the certificates volume writable"
        raise StartWriteError(message)
    return directory


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _require_directory(path: Path) -> None:
    info = _lstat(path)
    if info is None or not stat.S_ISDIR(info.st_mode):
        message = f"{path} is a symbolic link or not a directory; replace it with a plain directory"
        raise StartWriteError(message)


def _require_regular(path: Path) -> None:
    info = _lstat(path)
    if info is None:
        return
    if not stat.S_ISREG(info.st_mode):
        message = f"{path} is a symbolic link or not a regular file; remove it, then retry"
        raise StartWriteError(message)
    if info.st_mode & _FOREIGN_WRITE:
        message = f"{path} is writable by group or others; run chmod go-w on it, then retry"
        raise StartWriteError(message)


def _read_bytes(path: Path) -> bytes | None:
    _require_regular(path)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as error:
        message = f"cannot read {path}: {error.strerror}"
        raise StartWriteError(message) from error
    with os.fdopen(descriptor, "rb") as stream:
        data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        message = f"{path} is larger than {_MAX_BYTES} bytes; shrink or remove it, then retry"
        raise StartWriteError(message)
    return data


def _read_text(path: Path) -> str:
    data = _read_bytes(path)
    try:
        return "" if data is None else data.decode("utf-8")
    except UnicodeDecodeError as error:
        message = f"{path} is not valid UTF-8; fix or remove it, then retry"
        raise StartWriteError(message) from error


def _write_file(directory: Path, name: str, data: bytes, mode: int) -> None:
    """Atomic replace below a plain directory; a symlink or foreign-writable target is refused untouched."""
    target = directory / name
    parent = target.parent
    if _lstat(parent) is None:
        try:
            parent.mkdir(mode=_PUBLIC_DIR, parents=True)
        except OSError as error:
            message = f"cannot create {parent}: {error.strerror}; check that the manager may write there"
            raise StartWriteError(message) from error
    _require_directory(parent)
    _require_regular(target)
    temporary = parent / f".{target.name}.{secrets.token_hex(8)}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    except OSError as error:
        with contextlib.suppress(OSError):
            temporary.unlink()
        message = f"cannot write {target}: {error.strerror}; check that the manager may write there"
        raise StartWriteError(message) from error
