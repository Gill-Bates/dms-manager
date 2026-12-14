#!/usr/bin/env python3
#
# app/services/onboarding.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""First-start onboarding: state machine, resumable persistence and guarded steps (design 7, decision D6).

The wizard records input and installs the chosen certificate files; it creates no desired-state snapshot, no
change set and no apply. It uses the
existing administrator, the required password change and re-authentication of the Auth_Module; there is no
second login. One session may be active at a time; the owner resumes after a browser restart.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, NoReturn

from pydantic import BaseModel, ConfigDict, SecretStr

from app.adapters.capability_matrix import load_matrix
from app.adapters.registry import real_adapter_spec
from app.adapters.version_declaration import SHIPPED_RELEASE, Declaration, LockState, declaration_lock
from app.auth.passwords import PasswordPolicyError, check_password_policy
from app.auth.roles import PERMISSION_SETTINGS
from app.db.sqlite.repositories import (
    AuditEvent,
    DesiredStateRepository,
    SettingsRepository,
    UserRepository,
    utc_now,
)
from app.provisioning.inputs import check_dns_name
from app.provisioning.service import ProvisioningError
from app.security.crypto import CryptoError
from app.security.dms_password_hash import Sha512CryptHasher
from app.services.dms_start_writer import StartWriteError, install_certificate
from app.services.host_hostname import suggested_hostname
from app.services.onboarding_profile import assess_profile
from app.services.onboarding_tls import TlsInput, TlsMode, assess_tls
from app.services.pending_passwords import PendingPasswords
from app.services.ports import PermissionDeniedError
from app.services.staging import PERMISSION_APPLY

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from app.adapters.capability_matrix import CapabilityMatrix
    from app.audit.service import AuditLog
    from app.auth.service import AuthService, Principal
    from app.db.sqlite.connection import Database
    from app.security.crypto import KeyRing

SETTING_KEY = "onboarding.session"
LEASE = timedelta(minutes=30)
HASH_PREFIX = "{SHA512-CRYPT}"
POSTMASTER_LOCAL = "postmaster"
MIN_LABELS = 2
_REQUIRED_PERMISSIONS = (PERMISSION_SETTINGS, PERMISSION_APPLY)
_INSTALLATION_OFFERED = frozenset({"fresh", "pending"})
_RESERVED_TLDS = frozenset({"invalid", "test", "example", "localhost"})
_MAX_PASSWORD = 256


class OnboardingStep(StrEnum):
    VERSION = "version"
    IDENTITY = "identity"
    TLS = "tls"
    PROFILE = "profile"
    RECOVERY = "recovery"
    SUMMARY = "summary"
    CONFIRMED = "confirmed"


_ORDER = tuple(OnboardingStep)


class OfferReason(StrEnum):
    OFFERED = "offered"
    EXISTING_INSTALLATION = "existing_installation"
    UNDETERMINABLE = "undeterminable"


class OnboardingErrorCode(StrEnum):
    NOT_OFFERED = "not_offered"
    SESSION_REQUIRED = "session_required"
    ACCOUNT_SETUP_PENDING = "account_setup_pending"
    NOT_STARTED = "not_started"
    NOT_OWNER = "not_owner"
    SESSION_ACTIVE = "session_active"
    WRONG_STEP = "wrong_step"
    INVALID_INPUT = "invalid_input"
    RECOVERY_UNAVAILABLE = "recovery_unavailable"


class OnboardingError(Exception):
    """A request is refused and nothing changed; ``code`` is stable, ``problems`` maps input fields to reasons."""

    def __init__(self, code: OnboardingErrorCode, message: str, problems: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.problems = problems or {}


@dataclass(frozen=True)
class Offer:
    offered: bool
    reason: OfferReason


class IdentityInput(BaseModel):
    """What step 2 asks for; logical keys only, no DMS variable names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hostname: str
    mail_domain: str
    postmaster_password: SecretStr

    @property
    def postmaster_address(self) -> str:
        """Never entered: the postmaster address is always postmaster@<mail domain>."""
        return f"{POSTMASTER_LOCAL}@{self.mail_domain}"


@dataclass(frozen=True)
class IdentitySummary:
    hostname: str
    mail_domain: str
    postmaster_address: str
    postmaster_password_set: bool = True


def _shipped_declaration() -> Declaration:
    return Declaration(SHIPPED_RELEASE.version, SHIPPED_RELEASE.digest)


@dataclass(frozen=True)
class OnboardingOptions:
    """Optional collaborators: the key source of the recovery package, the matrix and a trust anchor for tests."""

    key_ring: Callable[[], KeyRing] | None = None
    matrix: Callable[[], CapabilityMatrix] = load_matrix
    tls_trust_cafile: Path | None = None
    declaration: Callable[[], Declaration] = _shipped_declaration


@dataclass(frozen=True)
class VersionCheck:
    """Step 1: what the manager knows about the DMS release; the running container is never measured here."""

    expected_version: str
    expected_digest: str
    declared_version: str
    declared_digest: str
    supported: bool
    reason: str | None = None


@dataclass(frozen=True)
class TlsSummary:
    mode: str
    trust: str
    production_ready: bool
    warnings: tuple[str, ...]
    fingerprint: str | None = None
    not_after: str | None = None


@dataclass(frozen=True)
class RecoveryPackage:
    """The downloadable recovery file; the content holds the backup keys and stays out of every repr."""

    filename: str
    content: bytes = dataclass_field(repr=False)


@dataclass(frozen=True)
class Progress:
    step: OnboardingStep
    owner: str
    lease_until: datetime
    identity: IdentitySummary | None
    tls: TlsSummary | None = None
    profile: str | None = None
    recovery_exported: bool = False
    recovery_confirmed: bool = False


@dataclass(frozen=True)
class Suggestion:
    mail_domain: str
    postmaster_address: str


def suggest_identity(hostname: str) -> Suggestion:
    """A proposal derived from the FQDN; it is only shown and never accepted without the real-values confirmation."""
    host = hostname.strip()
    if check_dns_name(host, "hostname") or host.count(".") < MIN_LABELS:
        return Suggestion("", "")
    domain = host.split(".", 1)[1]
    if check_dns_name(domain, "mail_domain"):
        return Suggestion("", "")
    return Suggestion(domain, f"{POSTMASTER_LOCAL}@{domain}")


def validate_identity(data: IdentityInput) -> dict[str, str]:
    """Field to reason for every problem; empty when the input is usable. Placeholders are no real values."""
    problems: dict[str, str] = {}
    for field, value in (("hostname", data.hostname), ("mail_domain", data.mail_domain)):
        reason = _dns_problem(value, field)
        if reason:
            problems[field] = reason
    address = data.postmaster_address
    password = data.postmaster_password.get_secret_value()
    reason = _password_problem(password, address)
    if reason:
        problems["postmaster_password"] = reason
    return problems


def _dns_problem(value: str, field: str) -> str | None:
    reason = check_dns_name(value, field)
    if reason:
        return reason
    if value.rsplit(".", 1)[-1] in _RESERVED_TLDS:
        return f"{field} '{value}' uses a reserved top-level domain"
    return None


def _password_problem(password: str, address: str) -> str | None:
    if len(password) > _MAX_PASSWORD:
        return "the password is too long"
    local = address.split("@", 1)[0]
    if password.casefold() in {address.casefold(), local.casefold()}:
        return "the password must differ from the address"
    try:
        check_password_policy(password, user_name=address)
    except PasswordPolicyError as error:
        return str(error)
    return None


class OnboardingService:
    def __init__(
        self,
        database: Database,
        auth: AuthService,
        audit: AuditLog,
        config_state: Callable[[], str],
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._key_ring: Callable[[], KeyRing] | None = None
        self._matrix: Callable[[], CapabilityMatrix] = load_matrix
        self._trust_cafile: Path | None = None
        self._declaration: Callable[[], Declaration] = _shipped_declaration
        self._db = database
        self._auth = auth
        self._audit = audit
        self._config_state = config_state
        self._clock = clock
        self._settings = SettingsRepository(database, clock)
        self._users = UserRepository(database, clock)
        self._snapshots = DesiredStateRepository(database, clock)
        self._hasher = Sha512CryptHasher()
        self._pending = PendingPasswords()

    def with_options(self, options: OnboardingOptions) -> OnboardingService:
        """Attach the optional collaborators; returns the service for chaining."""
        self._key_ring = options.key_ring
        self._matrix = options.matrix
        self._trust_cafile = options.tls_trust_cafile
        self._declaration = options.declaration
        return self

    def version_check(self) -> VersionCheck:
        """Whether this manager has an adapter for the declared DMS release; reads no container and no secret."""
        declaration = self._declaration()
        lock = declaration_lock(declaration, None)
        reason: str | None = None
        if lock is not None and lock.state is not LockState.UNREACHABLE:
            reason = lock.reason
        elif real_adapter_spec(declaration.version) is None:
            reason = f"this manager has no adapter for DMS version {declaration.version or 'none'}"
        return VersionCheck(
            SHIPPED_RELEASE.version,
            SHIPPED_RELEASE.digest,
            declaration.version,
            declaration.image_digest,
            reason is None,
            reason,
        )

    def suggested_hostname(self) -> str | None:
        """The host name of this server as a pre-selection for the identity step; None when it gives no valid name."""
        return suggested_hostname()

    def offer(self) -> Offer:
        """The wizard is offered only for a new or interrupted installation without a confirmed snapshot."""
        try:
            state = self._config_state()
            has_snapshot = self._snapshots.latest() is not None
        except OSError, ValueError, ProvisioningError, sqlite3.Error:
            return Offer(False, OfferReason.UNDETERMINABLE)
        if has_snapshot or state not in _INSTALLATION_OFFERED:
            return Offer(False, OfferReason.EXISTING_INSTALLATION)
        return Offer(True, OfferReason.OFFERED)

    def may_run(self, principal: Principal) -> bool:
        """Whether this sign-in is offered the wizard: same rules as the gate, without an audit entry."""
        if principal.kind != "session" or principal.user_id is None:
            return False
        try:
            for permission in _REQUIRED_PERMISSIONS:
                self._auth.require(principal.actor, permission)
        except PermissionDeniedError:
            return False
        user = self._users.get(principal.user_id)
        usable = user is not None and user["active"] and not user["must_change_password"]
        return usable and self.offer().offered

    def start(self, principal: Principal) -> Progress:
        """Begin or resume; the owner resumes, another user needs an expired lease or `take_over`."""
        self._gate(principal, "onboarding.start")
        with self._db.transaction():
            record = self._load()
            now = self._clock()
            resumed = False
            if record is None or record["step"] is None:
                record = self._new_record(principal, now)
            elif record["owner_id"] != principal.user_id:
                if _lease(record) > now:
                    self._deny(principal, "onboarding.start", OnboardingErrorCode.SESSION_ACTIVE)
                record = self._new_record(principal, now)
            else:
                resumed = True
            record = {**record, "lease_until": _iso(now + LEASE)}
            self._store(record)
            if not resumed:
                self._record(principal, "onboarding.start", "success")
            return _progress(record)

    def progress(self, principal: Principal, *, action: str = "onboarding.progress") -> Progress:
        self._gate(principal, action)
        with self._db.transaction():
            record = self._owned(principal, action)
            record = self._touch(record)
            return _progress(record)

    def require_owner(self, principal: Principal, action: str, *, refresh: bool = True) -> bool:
        """Enforce the owner of an active wizard without requiring it to stay offered; a read passes refresh=False."""
        self._gate(principal, action, require_offer=False)
        with self._db.transaction():
            record = self._load()
            if record is None or record["step"] is None:
                return False
            record = self._owned(principal, action)
            if refresh:
                self._touch(record)
        return True

    def submit_version(self, principal: Principal) -> Progress:
        """Step 1: continue only when an adapter exists for the declared release; no input is recorded."""
        self._gate(principal, "onboarding.version")
        record = self._owned_read(principal, "onboarding.version")
        self._require_between(record, principal, "onboarding.version", OnboardingStep.VERSION)
        check = self.version_check()
        if not check.supported:
            self._record(principal, "onboarding.version", "rejected: unsupported_version")
            problems = {"version": check.reason or "the DMS version is not supported"}
            raise OnboardingError(OnboardingErrorCode.INVALID_INPUT, "the DMS version is not supported", problems)
        with self._db.transaction():
            record = self._owned(principal, "onboarding.version")
            self._require_between(record, principal, "onboarding.version", OnboardingStep.VERSION)
            if record["step"] == OnboardingStep.VERSION:
                record = {**record, "step": OnboardingStep.IDENTITY.value}
            record = self._touch(record)
            self._record(principal, "onboarding.version", "success")
            return _progress(record)

    def submit_identity(self, principal: Principal, data: IdentityInput) -> Progress:
        self._gate(principal, "onboarding.identity")
        record = self._owned_read(principal, "onboarding.identity")
        if not _identity_open(record):
            self._deny(principal, "onboarding.identity", OnboardingErrorCode.WRONG_STEP)
        problems = validate_identity(data)
        if problems:
            self._record(principal, "onboarding.identity", "rejected: invalid_input")
            raise OnboardingError(OnboardingErrorCode.INVALID_INPUT, "the input is invalid", problems)
        password_hash = f"{HASH_PREFIX}{self._hasher.hash(data.postmaster_password.get_secret_value())}"
        self._pending.remember(data.postmaster_address, password_hash, data.postmaster_password.get_secret_value())
        with self._db.transaction():
            record = self._owned(principal, "onboarding.identity")
            if not _identity_open(record):
                self._deny(principal, "onboarding.identity", OnboardingErrorCode.WRONG_STEP)
            record = self._touch(
                {
                    **record,
                    "step": OnboardingStep.TLS.value,
                    "identity": {
                        "hostname": data.hostname,
                        "mail_domain": data.mail_domain,
                        "postmaster_address": data.postmaster_address,
                        "postmaster_hash": password_hash,
                    },
                    "tls": None,
                    "profile": None,
                    "recovery": None,
                }
            )
            self._record(principal, "onboarding.identity", "success")
            return _progress(record)

    def submit_tls(self, principal: Principal, data: TlsInput) -> Progress:
        """Step 3: validate the TLS choice; only the mode, trust level and a fingerprint are kept."""
        self._gate(principal, "onboarding.tls")
        record = self._owned_read(principal, "onboarding.tls")
        self._require_between(record, principal, "onboarding.tls", OnboardingStep.TLS)
        assessment = assess_tls(
            data, record["identity"]["hostname"], now=self._clock(), trust_cafile=self._trust_cafile
        )
        if assessment.problems:
            self._record(principal, "onboarding.tls", "rejected: invalid_input")
            raise OnboardingError(OnboardingErrorCode.INVALID_INPUT, "the input is invalid", assessment.problems)
        install_error: StartWriteError | None = None
        with self._db.transaction():
            record = self._owned(principal, "onboarding.tls")
            self._require_between(record, principal, "onboarding.tls", OnboardingStep.TLS)
            if data.mode is TlsMode.EXISTING:
                # The write transaction serializes the ownership check and the certificate write.
                install_error = self._take_over_certificate(data)
            if install_error is None:
                record = self._touch(
                    {
                        **record,
                        "step": OnboardingStep.PROFILE.value,
                        "tls": {
                            "mode": assessment.mode.value,
                            "trust": assessment.trust.value,
                            "production_ready": assessment.production_ready,
                            "warnings": list(assessment.warnings),
                            "fingerprint": assessment.fingerprint,
                            "not_after": assessment.not_after.isoformat() if assessment.not_after else None,
                        },
                        "profile": None,
                        "recovery": None,
                    }
                )
                self._record(principal, "onboarding.tls", "success")
                return _progress(record)
        self._record(principal, "onboarding.tls", "rejected: install_failed")
        problems = {"mode": f"the certificate could not be installed: {install_error}"}
        raise OnboardingError(OnboardingErrorCode.INVALID_INPUT, "the input is invalid", problems) from install_error

    def _take_over_certificate(self, data: TlsInput) -> StartWriteError | None:
        """Write the validated pair into the TLS directory now; the database never holds the key."""
        try:
            install_certificate(data.certificate_pem, data.private_key_pem.get_secret_value())
        except StartWriteError as error:
            return error
        return None

    def submit_profile(self, principal: Principal) -> Progress:
        """Step 4: take over the secure minimal baseline; only a value the matrix proves unsupported refuses it."""
        self._gate(principal, "onboarding.profile")
        record = self._owned_read(principal, "onboarding.profile")
        self._require_between(record, principal, "onboarding.profile", OnboardingStep.PROFILE)
        assessment = assess_profile(self._matrix())
        if assessment.conflicts:
            self._record(principal, "onboarding.profile", "rejected: baseline_conflict")
            problem = {
                "profile": "the baseline conflicts with the compatibility matrix: " + ", ".join(assessment.conflicts)
            }
            raise OnboardingError(OnboardingErrorCode.INVALID_INPUT, "the input is invalid", problem)
        with self._db.transaction():
            record = self._owned(principal, "onboarding.profile")
            self._require_between(record, principal, "onboarding.profile", OnboardingStep.PROFILE)
            record = self._touch(
                {
                    **record,
                    "step": OnboardingStep.RECOVERY.value,
                    "profile": {"name": assessment.name},
                    "recovery": None,
                }
            )
            self._record(principal, "onboarding.profile", "success")
            return _progress(record)

    def export_recovery(self, principal: Principal) -> RecoveryPackage:
        """The recovery package with the backup keys; shown to the owner only, never stored or logged."""
        self._gate(principal, "onboarding.recovery_export")
        record = self._owned_read(principal, "onboarding.recovery_export")
        if record["step"] != OnboardingStep.RECOVERY:
            self._deny(principal, "onboarding.recovery_export", OnboardingErrorCode.WRONG_STEP)
        ring = self._ring(principal)
        created = self._clock()
        content = {
            "format": "dms-manager-recovery-package",
            "version": 1,
            "created": created.isoformat(),
            "hostname": record["identity"]["hostname"],
            "key_id": ring.active.key_id,
            "backup_key": base64.b64encode(ring.active.material).decode(),
            "previous_keys": [base64.b64encode(key.material).decode() for key in ring.previous],
        }
        with self._db.transaction():
            record = self._owned(principal, "onboarding.recovery_export")
            if record["step"] != OnboardingStep.RECOVERY:
                self._deny(principal, "onboarding.recovery_export", OnboardingErrorCode.WRONG_STEP)
            self._touch({**record, "recovery": {"exported": True, "confirmed": False}})
            self._record(principal, "onboarding.recovery_export", "success")
        stamp = created.strftime("%Y%m%dT%H%M%SZ")
        return RecoveryPackage(f"dms-manager-recovery-{stamp}.json", json.dumps(content, indent=2).encode())

    def confirm_recovery(self, principal: Principal) -> Progress:
        """Complete the recovery step; it needs a prior export of the package."""
        self._gate(principal, "onboarding.recovery_confirm")
        record = self._owned_read(principal, "onboarding.recovery_confirm")
        if record["step"] != OnboardingStep.RECOVERY:
            self._deny(principal, "onboarding.recovery_confirm", OnboardingErrorCode.WRONG_STEP)
        if not (record.get("recovery") or {}).get("exported"):
            problems = {"recovery_exported": "export the recovery package first"}
            self._record(principal, "onboarding.recovery_confirm", "rejected: invalid_input")
            raise OnboardingError(OnboardingErrorCode.INVALID_INPUT, "the input is invalid", problems)
        with self._db.transaction():
            record = self._owned(principal, "onboarding.recovery_confirm")
            if record["step"] != OnboardingStep.RECOVERY:
                self._deny(principal, "onboarding.recovery_confirm", OnboardingErrorCode.WRONG_STEP)
            record = self._touch(
                {
                    **record,
                    "step": OnboardingStep.SUMMARY.value,
                    "recovery": {"exported": True, "confirmed": True},
                }
            )
            self._record(principal, "onboarding.recovery_confirm", "success")
            return _progress(record)

    def confirm(self, principal: Principal) -> Progress:
        """Mark the reviewed input as confirmed; no snapshot, change set or apply is created here."""
        self._gate(principal, "onboarding.confirm")
        record = self._owned_read(principal, "onboarding.confirm")
        if record["step"] != OnboardingStep.SUMMARY:
            self._deny(principal, "onboarding.confirm", OnboardingErrorCode.WRONG_STEP)
        with self._db.transaction():
            record = self._owned(principal, "onboarding.confirm")
            if record["step"] != OnboardingStep.SUMMARY:
                self._deny(principal, "onboarding.confirm", OnboardingErrorCode.WRONG_STEP)
            record = self._touch({**record, "step": OnboardingStep.CONFIRMED.value})
            self._record(principal, "onboarding.confirm", "success")
            return _progress(record)

    def cancel(self, principal: Principal) -> None:
        """Drop the recorded input and free the slot; the input never leaves the database in clear text."""
        self._gate(principal, "onboarding.cancel")
        with self._db.transaction():
            self._owned(principal, "onboarding.cancel")
            self._settings.set(SETTING_KEY, None)
            self._record(principal, "onboarding.cancel", "success")

    def take_over(self, principal: Principal) -> Progress:
        """Replace the active session of another user; needs the rights."""
        self._gate(principal, "onboarding.take_over")
        with self._db.transaction():
            record = self._new_record(principal, self._clock())
            self._store(record)
            self._record(principal, "onboarding.take_over", "success")
            return _progress(record)

    def postmaster_hash(self, principal: Principal) -> str:
        """Return the persisted salted hash without exposing the pending plaintext password."""
        self._gate(principal, "onboarding.postmaster_hash")
        record = self._owned_read(principal, "onboarding.postmaster_hash")
        identity = record["identity"]
        if identity is None:
            raise OnboardingError(OnboardingErrorCode.WRONG_STEP, "no identity was submitted yet")
        return str(identity["postmaster_hash"])

    def postmaster_login(self, principal: Principal) -> tuple[str, str | None]:
        """The postmaster address and, while the manager still holds it in memory, the wizard password.

        The plaintext is never persisted; after a manager restart it is None and the login check stays unknown.
        """
        self._gate(principal, "onboarding.postmaster_login")
        record = self._owned_read(principal, "onboarding.postmaster_login")
        identity = record["identity"]
        if identity is None:
            raise OnboardingError(OnboardingErrorCode.WRONG_STEP, "no identity was submitted yet")
        address = str(identity["postmaster_address"])
        return address, self._pending.password_for(address, str(identity["postmaster_hash"]))

    def _gate(self, principal: Principal, action: str, *, require_offer: bool = True) -> None:
        if principal.kind != "session" or principal.user_id is None:
            raise OnboardingError(OnboardingErrorCode.SESSION_REQUIRED, "a user session is required")
        try:
            for permission in _REQUIRED_PERMISSIONS:
                self._auth.require(principal.actor, permission)
        except PermissionDeniedError:
            self._record(principal, action, "denied: permission")
            raise
        user = self._users.get(principal.user_id)
        if user is None or not user["active"] or user["must_change_password"]:
            self._deny(principal, action, OnboardingErrorCode.ACCOUNT_SETUP_PENDING)
        if require_offer and action != "onboarding.cancel" and not self.offer().offered:
            self._deny(principal, action, OnboardingErrorCode.NOT_OFFERED)

    def _owned_read(self, principal: Principal, action: str) -> dict[str, Any]:
        with self._db.transaction():
            return self._owned(principal, action)

    def _owned(self, principal: Principal, action: str) -> dict[str, Any]:
        record = self._load()
        if record is None or record["step"] is None:
            self._deny(principal, action, OnboardingErrorCode.NOT_STARTED)
        if record["owner_id"] != principal.user_id:
            self._deny(principal, action, OnboardingErrorCode.NOT_OWNER)
        return record

    def _ring(self, principal: Principal) -> KeyRing:
        if self._key_ring is None:
            self._deny(principal, "onboarding.recovery_export", OnboardingErrorCode.RECOVERY_UNAVAILABLE)
        try:
            return self._key_ring()
        except CryptoError:
            self._deny(principal, "onboarding.recovery_export", OnboardingErrorCode.RECOVERY_UNAVAILABLE)

    def _require_between(
        self, record: dict[str, Any], principal: Principal, action: str, first: OnboardingStep
    ) -> None:
        index = _ORDER.index(OnboardingStep(record["step"]))
        if not _ORDER.index(first) <= index <= _ORDER.index(OnboardingStep.SUMMARY):
            self._deny(principal, action, OnboardingErrorCode.WRONG_STEP)

    def _touch(self, record: dict[str, Any]) -> dict[str, Any]:
        updated = {**record, "lease_until": _iso(self._clock() + LEASE)}
        self._store(updated)
        return updated

    def _new_record(self, principal: Principal, now: datetime) -> dict[str, Any]:
        return {
            "step": OnboardingStep.VERSION.value,
            "owner": principal.name,
            "owner_id": principal.user_id,
            "lease_until": _iso(now + LEASE),
            "identity": None,
            "tls": None,
            "profile": None,
            "recovery": None,
        }

    def _load(self) -> dict[str, Any] | None:
        value = self._settings.get(SETTING_KEY)
        return value if isinstance(value, dict) else None

    def _store(self, record: dict[str, Any]) -> None:
        self._settings.set(SETTING_KEY, record)

    def _record(self, principal: Principal, action: str, result: str) -> None:
        self._audit.record(AuditEvent(principal.name, action, result, "onboarding", principal.source_ip))

    def _deny(self, principal: Principal, action: str, code: OnboardingErrorCode) -> NoReturn:
        self._record(principal, action, f"rejected: {code.value}")
        raise OnboardingError(code, code.value.replace("_", " "))


def _iso(value: datetime) -> str:
    return value.isoformat()


def _identity_open(record: dict[str, Any]) -> bool:
    index = _ORDER.index(OnboardingStep(record["step"]))
    return _ORDER.index(OnboardingStep.IDENTITY) <= index < _ORDER.index(OnboardingStep.CONFIRMED)


def _lease(record: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(record["lease_until"])


def _progress(record: dict[str, Any]) -> Progress:
    stored = record["identity"]
    identity = (
        None
        if stored is None
        else IdentitySummary(stored["hostname"], stored["mail_domain"], stored["postmaster_address"])
    )
    tls = record.get("tls")
    profile = record.get("profile")
    recovery = record.get("recovery") or {}
    return Progress(
        OnboardingStep(record["step"]),
        record["owner"],
        _lease(record),
        identity,
        None
        if tls is None
        else TlsSummary(
            tls["mode"],
            tls["trust"],
            tls["production_ready"],
            tuple(tls["warnings"]),
            tls["fingerprint"],
            tls["not_after"],
        ),
        None if profile is None else profile["name"],
        bool(recovery.get("exported")),
        bool(recovery.get("confirmed")),
    )
