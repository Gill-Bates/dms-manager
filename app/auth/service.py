#!/usr/bin/env python3
#
# app/auth/service.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Auth_Module: login, sessions, lockout, roles, API keys, re-authentication (Requirements 23, 24).

Changes to the Management_Application_State (users, roles, API keys, sessions, security settings) run
directly as one SQLite transaction together with their audit entry and without a Change_Set (23.9,
42.12). A failing audit write rolls the change back (26.6). A refused or failed attempt is audited
outside the aborted transaction, so it stays visible.

Session tokens and API keys are random 256-bit values; only their SHA-256 digest is stored, so a copy of
the database yields no usable session or key. The digest is the lookup key; a high-entropy random secret
needs no slow hash, the slow PBKDF2 is for passwords.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, NoReturn

from app.auth import bootstrap as bootstrap_credentials
from app.auth.passwords import (
    PasswordParameters,
    PasswordPolicyError,
    check_password_policy,
    dummy_hash,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.auth.roles import (
    ASSIGNABLE_PERMISSIONS,
    CONFIGURABLE_ROLES,
    DEFAULT_PERMISSIONS,
    PERMISSION_API_KEYS,
    PERMISSION_SETTINGS,
    PERMISSION_USERS,
    Role,
    parse_role,
)
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import (
    ApiKeyRepository,
    ApiKeyUpdate,
    AuditEvent,
    Clock,
    LoginAttemptRepository,
    Record,
    SessionRepository,
    SettingsRepository,
    UserRepository,
    utc_now,
)
from app.security.client_address import client_bucket, is_private_ipv4
from app.services.ports import Actor, AuditSink, PermissionDeniedError

API_KEY_PREFIX = "dmsk_"
API_KEY_ACTOR_PREFIX = "apikey:"
SETTING_ROLE_PERMISSIONS = "auth.role_permissions"
SETTING_SESSION_MINUTES = "session.lifetime_minutes"
SETTING_LOGIN_ATTEMPT_DAYS = "retention.login_attempts.days"
MIN_SESSION_MINUTES = 5
MAX_SESSION_MINUTES = 24 * 60
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,63}")
_RESERVED_NAMES = frozenset({"system", "anonymous"})
_MAX_LABEL = 100
_ACCOUNT_KEY_LENGTH = 128
LOG = logging.getLogger(__name__)
_INVALID_CREDENTIALS = "name or password is wrong"


class AuthErrorCode(StrEnum):
    INVALID_CREDENTIALS = "invalid_credentials"
    LOCKED = "locked"
    REAUTH_REQUIRED = "reauth_required"
    REAUTH_FAILED = "reauth_failed"
    REAUTH_UNAVAILABLE = "reauth_unavailable"
    LAST_ADMINISTRATOR = "last_administrator"
    INVALID_INPUT = "invalid_input"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    SETUP_DONE = "setup_done"


class BootstrapCredentialError(RuntimeError):
    """The initial administrator credential could not be stored durably, so no administrator was created."""


class AuthError(Exception):
    """A request is refused and nothing changed; ``code`` is stable."""

    def __init__(self, code: AuthErrorCode, message: str, *, retry_after: timedelta | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


DEFAULT_SESSION_LIFETIME = timedelta(hours=8)
LOCKOUT_THRESHOLD = 5
LOCKOUT_WINDOW = timedelta(minutes=15)


@dataclass(frozen=True)
class AuthOptions:
    passwords: PasswordParameters = field(default_factory=PasswordParameters)
    session_lifetime: timedelta = DEFAULT_SESSION_LIFETIME
    lockout_threshold: int = LOCKOUT_THRESHOLD
    lockout_window: timedelta = LOCKOUT_WINDOW


@dataclass(frozen=True)
class Principal:
    """An authenticated App_Benutzer (session) or API key; the only source of an `Actor`."""

    kind: str
    name: str
    role: Role
    source_ip: str | None = None
    user_id: int | None = None
    key_id: int | None = None
    session_id: str | None = None
    must_change_password: bool = False

    @property
    def actor(self) -> Actor:
        return Actor(self.name, self.source_ip)


@dataclass(frozen=True)
class ApiKeyChange:
    """Requested changes of an API key; unset fields stay as they are."""

    role: Role | None = None
    label: str | None = None
    active: bool | None = None
    expires_at: datetime | None = None
    clear_expiry: bool = False


@dataclass(frozen=True)
class _Change:
    """What one management action needs: permission, re-authentication and the audit target."""

    action: str
    permission: str | None
    target: str | None
    critical: bool = False
    reauth: str | None = field(default=None, repr=False)
    target_of_result: Callable[[Any], str] | None = None


@dataclass(frozen=True)
class LoginResult:
    token: str = field(repr=False)
    principal: Principal
    expires_at: datetime


@dataclass(frozen=True)
class CreatedApiKey:
    """The only moment the plaintext exists (23.3); the database keeps the digest."""

    key_id: int
    plaintext: str = field(repr=False)
    role: Role
    expires_at: datetime | None


class AuthService:
    """Authentication and management of App_Benutzer, roles, API keys and sessions."""

    def __init__(
        self,
        database: Database,
        audit: AuditSink,
        options: AuthOptions | None = None,
        clock: Clock = utc_now,
        bootstrap_password_file: Path | None = None,
    ) -> None:
        self._db = database
        self._audit = audit
        self._options = options or AuthOptions()
        self._clock = clock
        self._bootstrap_password_file = bootstrap_password_file
        self._users = UserRepository(database, clock)
        self._keys = ApiKeyRepository(database, clock)
        self._sessions = SessionRepository(database, clock)
        self._attempts = LoginAttemptRepository(database, clock)
        self._settings = SettingsRepository(database, clock)
        self._dummy = dummy_hash(self._options.passwords)

    def login(
        self, name: str, password: str, *, source_ip: str | None = None, previous_token: str | None = None
    ) -> LoginResult:
        """Check the credentials and issue a new session id (24.3); a presented old session ends."""
        now = self._clock()
        keys = self._attempt_keys(name, source_ip)
        self._refuse_when_locked(keys, now, source_ip)
        user = self._users.get_by_name(name.strip())
        password_ok = verify_password(password, user["pwd_hash"] if user else self._dummy)
        if user is None or not user["active"] or not password_ok:
            with self._db.transaction():
                for key in keys:
                    self._attempts.record(key, success=False)
                self._record_failure(keys, source_ip)
                self._audit.record(self._event_for_login(user, "failed", source_ip))
            raise AuthError(AuthErrorCode.INVALID_CREDENTIALS, _INVALID_CREDENTIALS)
        token = secrets.token_urlsafe(32)
        expires_at = now + self._session_lifetime()
        refusal: AuthError | None = None
        with self._db.transaction():
            # Verification ran outside this write lock; a password change, deactivation or lockout committed
            # meanwhile must win over the verified result.
            current = self._users.get(int(user["id"]))
            refusal = self._login_refusal(user, current, keys, source_ip)
            if refusal is None and current is not None:
                user = current
                for key in keys:
                    self._attempts.record(key, success=True)
                if previous_token:
                    self._sessions.delete(_digest(previous_token))
                self._sessions.create(_digest(token), int(user["id"]), expires_at)
                if needs_rehash(user["pwd_hash"], self._options.passwords):
                    self._users.update(int(user["id"]), pwd_hash=hash_password(password, self._options.passwords))
                self._attempts.purge_before(now - self._attempt_horizon())
                self._sessions.delete_expired()
                self._audit.record(self._event_for_login(user, "success", source_ip))
        if refusal is not None:
            raise refusal
        principal = self._principal_of(user, source_ip, _digest(token))
        return LoginResult(token, principal, expires_at)

    def _attempt_horizon(self) -> timedelta:
        """How long login attempts stay: the longer of the lockout look-back and the configured retention."""
        horizon = 3 * self._options.lockout_window
        days = self._settings.get(SETTING_LOGIN_ATTEMPT_DAYS)
        if isinstance(days, int) and not isinstance(days, bool) and days > 0:
            horizon = max(horizon, timedelta(days=days))
        return horizon

    def _login_refusal(
        self, verified: Record, current: Record | None, keys: tuple[str, ...], source_ip: str | None
    ) -> AuthError | None:
        """Re-check, inside the write transaction, what a verified login depended on; audit and count a refusal."""
        locked = self._locked_refusal(keys, self._clock(), source_ip)
        if locked is not None:
            return locked
        if current is None or not current["active"] or current["pwd_hash"] != verified["pwd_hash"]:
            for key in keys:
                self._attempts.record(key, success=False)
            self._record_failure(keys, source_ip)
            self._audit.record(self._event_for_login(verified, "failed", source_ip))
            return AuthError(AuthErrorCode.INVALID_CREDENTIALS, _INVALID_CREDENTIALS)
        return None

    def refuse_automated_login(self, name: str, *, source_ip: str | None = None) -> NoReturn:
        """Fail a login that filled the honeypot field, indistinguishably from wrong credentials.

        The password is not looked at and only the source address is counted, so the trap cannot lock an account.

        Raises:
            AuthError: always; `LOCKED` or `INVALID_CREDENTIALS`.
        """
        now = self._clock()
        keys = self._attempt_keys(name, source_ip)
        self._refuse_when_locked(keys, now, source_ip)
        verify_password("", self._dummy)
        with self._db.transaction():
            for key in keys[1:]:
                self._attempts.record(key, success=False)
            self._audit.record(AuditEvent("anonymous", "login", "rejected: honeypot", None, source_ip))
        raise AuthError(AuthErrorCode.INVALID_CREDENTIALS, _INVALID_CREDENTIALS)

    def logout(self, token: str, *, source_ip: str | None = None) -> None:
        """Invalidate the session on the server (24.4)."""
        session = self._sessions.get(_digest(token))
        user = self._users.get(int(session["user_id"])) if session else None
        with self._db.transaction():
            self._sessions.delete(_digest(token))
            if user is not None:
                self._audit.record(AuditEvent(user["name"], "logout", "success", None, source_ip))

    def authenticate_session(self, token: str | None, *, source_ip: str | None = None) -> Principal | None:
        if not token:
            return None
        session = self._sessions.get(_digest(token))
        if session is None:
            return None
        if datetime.fromisoformat(session["expires_at"]) <= self._clock():
            self._sessions.delete(session["id"])
            return None
        user = self._users.get(int(session["user_id"]))
        if user is None or not user["active"]:
            return None
        return self._principal_of(user, source_ip, session["id"])

    def authenticate_api_key(self, plaintext: str | None, *, source_ip: str | None = None) -> Principal | None:
        if not plaintext or not plaintext.startswith(API_KEY_PREFIX):
            return None
        digest = _digest(plaintext)
        record = self._keys.get_by_hash(digest)
        if record is None or not secrets.compare_digest(record["hash"], digest) or not self._key_usable(record):
            return None
        self._keys.touch(int(record["id"]))
        return Principal(
            "api_key", _key_actor(int(record["id"])), parse_role(record["role"]), source_ip, key_id=int(record["id"])
        )

    def permissions_of(self, role: Role) -> frozenset[str]:
        """The permissions of a role: the default assignment or the stored override for Operator and Read_Only."""
        if role not in CONFIGURABLE_ROLES:
            return DEFAULT_PERMISSIONS[role]
        stored = self._settings.get(SETTING_ROLE_PERMISSIONS)
        if isinstance(stored, dict) and isinstance(stored.get(role.value), list):
            return frozenset(stored[role.value]) & ASSIGNABLE_PERMISSIONS
        return DEFAULT_PERMISSIONS[role]

    def role_of_actor(self, actor_name: str) -> Role | None:
        """The current role of an acting user or API key; None when unknown, inactive or expired."""
        if actor_name.startswith(API_KEY_ACTOR_PREFIX):
            try:
                key_id = int(actor_name.removeprefix(API_KEY_ACTOR_PREFIX))
            except ValueError:
                return None
            record = self._keys.get(key_id)
            return parse_role(record["role"]) if record and self._key_usable(record) else None
        user = self._users.get_by_name(actor_name)
        return parse_role(user["role"]) if user and user["active"] else None

    def require(self, actor: Actor, permission: str) -> None:
        """`PermissionChecker` of the services: return when the actor holds the permission."""
        role = self.role_of_actor(actor.name)
        if role is None or permission not in self.permissions_of(role):
            raise PermissionDeniedError(actor.name, permission)

    def create_initial_administrator(self, name: str, password: str, *, source_ip: str | None = None) -> int:
        """First start: the one way to a first Administrator; refused as soon as any user exists."""
        _check_name(name)
        _check_password(password, name)
        with self._db.transaction():
            if self._users.list_all():
                message = "a user exists already"
                raise AuthError(AuthErrorCode.SETUP_DONE, message)
            user_id = self._users.create(name, hash_password(password, self._options.passwords), Role.ADMINISTRATOR)
            self._audit.record(AuditEvent("system", "user.bootstrap", "success", f"user:{name}", source_ip))
        return user_id

    def ensure_initial_administrator(self) -> bool:
        """Create the first administrator or redisplay its pending credential from a private file."""
        path = self._bootstrap_password_file
        if path is None:
            return False
        generated: str | None = None
        pending: tuple[str, str] | None = None
        try:
            with self._db.transaction():
                users = self._users.list_all()
                if not users:
                    generated = bootstrap_credentials.generate_initial_password()
                    user_id = self._users.create(
                        "admin",
                        hash_password(generated, self._options.passwords),
                        Role.ADMINISTRATOR,
                        must_change_password=True,
                    )
                    # Storing precedes the commit: an administrator without a recoverable password must not exist.
                    _store_initial_credential(path, generated)
                    self._audit.record(AuditEvent("system", "user.bootstrap", "success", f"user:{user_id}"))
                else:
                    stored = bootstrap_credentials.load(path)
                    user = None if stored is None else self._users.get_by_name(stored[0])
                    if (
                        stored is not None
                        and user is not None
                        and user["active"]
                        and user["must_change_password"]
                        and verify_password(stored[1], user["pwd_hash"])
                    ):
                        pending = stored
        except BaseException:
            if generated is not None:
                # The rolled-back administrator never existed, so its credential file must not outlive it.
                bootstrap_credentials.discard(path)
            raise
        if generated is not None:
            bootstrap_credentials.display("admin", generated)
            return True
        if pending is not None:
            bootstrap_credentials.display(*pending)
            return False
        bootstrap_credentials.discard(path)
        return False

    def complete_required_password_change(self, principal: Principal, new_password: str) -> None:
        """Change a pending bootstrap password once and revoke sessions created with it."""
        try:
            self._complete_required_password_change(principal, new_password)
        except AuthError as error:
            self._refuse(principal, "user.bootstrap_password_change", f"user:{principal.user_id}", error)

    def _complete_required_password_change(self, principal: Principal, new_password: str) -> None:
        user_id = principal.user_id
        if principal.kind != "session" or user_id is None:
            raise AuthError(AuthErrorCode.REAUTH_REQUIRED, "a user session is required")
        user = self._users.get(user_id)
        if user is None or not user["active"] or not user["must_change_password"]:
            raise AuthError(AuthErrorCode.SETUP_DONE, "no required password change is pending")
        if verify_password(new_password, user["pwd_hash"]):
            raise AuthError(AuthErrorCode.INVALID_INPUT, "the new password must differ from the temporary password")
        _check_password(new_password, user["name"])
        with self._db.transaction():
            if not self._users.change_required_password(
                user_id, user["pwd_hash"], hash_password(new_password, self._options.passwords)
            ):
                raise AuthError(AuthErrorCode.CONFLICT, "the password changed concurrently; please retry")
            self._sessions.delete_for_user(user_id)
            self._audit.record(
                AuditEvent(
                    principal.name,
                    "user.bootstrap_password_change",
                    "success",
                    f"user:{user_id}",
                    principal.source_ip,
                )
            )
        if self._bootstrap_password_file is not None:
            bootstrap_credentials.discard(self._bootstrap_password_file)

    def list_users(self, principal: Principal) -> list[Record]:
        self._authorize(principal, PERMISSION_USERS, "user.list", None)
        return [_public_user(user) for user in self._users.list_all()]

    def create_user(
        self, principal: Principal, name: str, password: str, role: Role, *, reauth_password: str | None = None
    ) -> int:
        def work() -> int:
            _check_name(name)
            _check_password(password, name)
            if self._users.get_by_name(name) is not None:
                message = "the name is taken"
                raise AuthError(AuthErrorCode.CONFLICT, message)
            return self._users.create(name, hash_password(password, self._options.passwords), role)

        return self._manage(
            principal,
            _Change("user.create", PERMISSION_USERS, f"user:{name}", critical=True, reauth=reauth_password),
            work,
        )

    def set_user_role(
        self, principal: Principal, user_id: int, role: Role, *, reauth_password: str | None = None
    ) -> None:
        def work() -> None:
            user = self._existing_user(user_id)
            if user["role"] == Role.ADMINISTRATOR and role is not Role.ADMINISTRATOR:
                self._protect_last_administrator(user)
            self._users.update(user_id, role=role.value)

        self._manage(
            principal,
            _Change(
                "user.set_role", PERMISSION_USERS, self._user_target(user_id), critical=True, reauth=reauth_password
            ),
            work,
        )

    def set_user_active(
        self, principal: Principal, user_id: int, *, active: bool, reauth_password: str | None = None
    ) -> None:
        """Deactivation only removes access; reactivation restores rights and needs re-authentication (23.10)."""

        def work() -> None:
            user = self._existing_user(user_id)
            if not active:
                self._protect_last_administrator(user)
            self._users.update(user_id, active=active)
            if not active:
                self._sessions.delete_for_user(user_id)

        self._manage(
            principal,
            _Change(
                "user.activate" if active else "user.deactivate",
                PERMISSION_USERS,
                self._user_target(user_id),
                critical=active,
                reauth=reauth_password,
            ),
            work,
        )

    def delete_user(self, principal: Principal, user_id: int) -> None:
        def work() -> None:
            user = self._existing_user(user_id)
            self._protect_last_administrator(user)
            self._users.delete(user_id)

        self._manage(
            principal, _Change("user.delete", PERMISSION_USERS, self._user_target(user_id), critical=False), work
        )

    def change_password(
        self, principal: Principal, user_id: int, new_password: str, *, reauth_password: str | None = None
    ) -> None:
        """Own password or, with the user permission, another account's; always after re-authentication."""

        def work() -> None:
            user = self._existing_user(user_id)
            _check_password(new_password, user["name"])
            self._users.update(user_id, pwd_hash=hash_password(new_password, self._options.passwords))
            keep = principal.session_id if principal.user_id == user_id else None
            self._sessions.delete_for_user(user_id, except_id=keep)

        own = principal.user_id == user_id
        self._manage(
            principal,
            _Change(
                "user.change_password",
                None if own else PERMISSION_USERS,
                self._user_target(user_id),
                critical=True,
                reauth=reauth_password,
            ),
            work,
        )

    def revoke_sessions(self, principal: Principal, user_id: int) -> None:
        def work() -> None:
            self._existing_user(user_id)
            self._sessions.delete_for_user(user_id)

        self._manage(
            principal, _Change("session.revoke", PERMISSION_USERS, self._user_target(user_id), critical=False), work
        )

    def set_role_permissions(
        self, principal: Principal, role: Role, permissions: frozenset[str], *, reauth_password: str | None = None
    ) -> None:
        """Change the assignable permissions of Operator or Read_Only (23.7)."""
        self._manage(principal, *self._role_change(role, permissions, reauth_password))

    def set_session_lifetime(self, principal: Principal, minutes: int, *, reauth_password: str | None = None) -> None:
        """A security setting of the Management_App: the absolute session lifetime."""
        self._manage(principal, *self._session_lifetime_change(minutes, reauth_password))

    def set_management_data(
        self,
        principal: Principal,
        roles: dict[Role, frozenset[str]],
        session_minutes: int | None,
        *,
        reauth_password: str | None = None,
    ) -> None:
        """Change role permissions and the session lifetime together: all inputs are validated first, and
        every change commits with its audit entry in one transaction or none does."""
        steps = [self._role_change(role, permissions, reauth_password) for role, permissions in roles.items()]
        if session_minutes is not None:
            steps.append(self._session_lifetime_change(session_minutes, reauth_password))
        if steps:
            self._manage_all(principal, steps)

    def _role_change(
        self, role: Role, permissions: frozenset[str], reauth_password: str | None
    ) -> tuple[_Change, Callable[[], None]]:
        if role not in CONFIGURABLE_ROLES:
            message = "only the roles Operator and Read_Only are configurable"
            raise AuthError(AuthErrorCode.INVALID_INPUT, message)
        unknown = permissions - ASSIGNABLE_PERMISSIONS
        if unknown:
            message = f"not assignable: {', '.join(sorted(unknown))}"
            raise AuthError(AuthErrorCode.INVALID_INPUT, message)

        def work() -> None:
            stored = self._settings.get(SETTING_ROLE_PERMISSIONS)
            current: dict[str, Any] = dict(stored) if isinstance(stored, dict) else {}
            current[role.value] = sorted(permissions)
            self._settings.set(SETTING_ROLE_PERMISSIONS, current)

        change = _Change(
            "role.set_permissions", PERMISSION_USERS, f"role:{role.value}", critical=True, reauth=reauth_password
        )
        return change, work

    def _session_lifetime_change(self, minutes: int, reauth_password: str | None) -> tuple[_Change, Callable[[], None]]:
        if not MIN_SESSION_MINUTES <= minutes <= MAX_SESSION_MINUTES:
            message = f"the lifetime lies between {MIN_SESSION_MINUTES} and {MAX_SESSION_MINUTES} minutes"
            raise AuthError(AuthErrorCode.INVALID_INPUT, message)
        change = _Change(
            "setting.set",
            PERMISSION_SETTINGS,
            f"setting:{SETTING_SESSION_MINUTES}",
            critical=True,
            reauth=reauth_password,
        )
        return change, lambda: self._settings.set(SETTING_SESSION_MINUTES, minutes)

    def list_api_keys(self, principal: Principal) -> list[Record]:
        self._authorize(principal, PERMISSION_API_KEYS, "apikey.list", None)
        return [{key: value for key, value in record.items() if key != "hash"} for record in self._keys.list_all()]

    def create_api_key(
        self,
        principal: Principal,
        role: Role,
        *,
        label: str = "",
        expires_at: datetime | None = None,
        reauth_password: str | None = None,
    ) -> CreatedApiKey:
        """Create a key; the plaintext is returned here and never again (23.3)."""
        label = _check_label(label)
        self._check_expiry(expires_at)
        plaintext = API_KEY_PREFIX + secrets.token_urlsafe(32)

        def work() -> int:
            return self._keys.create(_digest(plaintext), role.value, label=label, expires_at=expires_at)

        key_id = self._manage(
            principal,
            _Change(
                "apikey.create",
                PERMISSION_API_KEYS,
                f"role:{role.value}",
                critical=True,
                reauth=reauth_password,
                target_of_result=_key_actor,
            ),
            work,
        )
        return CreatedApiKey(key_id, plaintext, role, expires_at)

    def update_api_key(
        self, principal: Principal, key_id: int, change: ApiKeyChange, *, reauth_password: str | None = None
    ) -> None:
        """Change role, label, state or expiry; whatever grants rights needs re-authentication."""
        label = None if change.label is None else _check_label(change.label)
        self._check_expiry(change.expires_at)

        def work() -> None:
            self._existing_key(key_id)
            self._keys.update(
                key_id,
                ApiKeyUpdate(
                    role=change.role.value if change.role else None,
                    label=label,
                    active=change.active,
                    expires_at=change.expires_at,
                    clear_expiry=change.clear_expiry,
                ),
            )

        # Extending or removing an expiry can revive an expired key, so every expiry change counts as granting.
        grants_rights = (
            change.role is not None or change.active is True or change.expires_at is not None or change.clear_expiry
        )
        self._manage(
            principal,
            _Change(
                "apikey.update", PERMISSION_API_KEYS, _key_actor(key_id), critical=grants_rights, reauth=reauth_password
            ),
            work,
        )

    def delete_api_key(self, principal: Principal, key_id: int) -> None:
        def work() -> None:
            self._existing_key(key_id)
            self._keys.delete(key_id)

        self._manage(principal, _Change("apikey.delete", PERMISSION_API_KEYS, _key_actor(key_id), critical=False), work)

    def reauthenticate(self, principal: Principal, password: str | None, *, action: str, target: str | None) -> str:
        """Confirm a security-critical change with the acting user's password (23.10); refusals are audited (23.11).
        Returns the verified password hash, the proof that _manage_all checks again inside its write transaction.
        """
        if principal.user_id is None:
            message = "an API key cannot re-authenticate; use a session"
            self._refuse(principal, action, target, AuthError(AuthErrorCode.REAUTH_UNAVAILABLE, message))
        if not password:
            message = "re-authentication is required"
            self._refuse(principal, action, target, AuthError(AuthErrorCode.REAUTH_REQUIRED, message))
        now = self._clock()
        keys = self._attempt_keys(principal.name, principal.source_ip)
        locked = self._locked_until(keys, now)
        if locked is not None:
            message = "too many failed attempts"
            self._refuse(principal, action, target, AuthError(AuthErrorCode.LOCKED, message, retry_after=locked - now))
        user = self._users.get(principal.user_id)
        verified = user is not None and user["active"] and verify_password(password, user["pwd_hash"])
        locked_now: datetime | None = None
        with self._db.transaction():
            if verified and user is not None:
                # The check above ran outside this write lock; a password change or lockout committed since then wins.
                current = self._users.get(principal.user_id)
                verified = current is not None and current["active"] and current["pwd_hash"] == user["pwd_hash"]
                locked_now = self._locked_until(keys, self._clock())
            if not verified and locked_now is None:
                for key in keys:
                    self._attempts.record(key, success=False)
                self._record_failure(keys, principal.source_ip)
        if locked_now is not None:
            message = "too many failed attempts"
            error = AuthError(AuthErrorCode.LOCKED, message, retry_after=locked_now - self._clock())
            self._refuse(principal, action, target, error)
        if not verified or user is None:
            message = "re-authentication failed"
            self._refuse(principal, action, target, AuthError(AuthErrorCode.REAUTH_FAILED, message))
        return str(user["pwd_hash"])

    def _require_reauth_current(self, principal: Principal, proof: str) -> None:
        """Refuse when the password changed, the account was disabled or the session was revoked since the proof."""
        current = self._users.get(principal.user_id) if principal.user_id is not None else None
        session = self._sessions.get(principal.session_id) if principal.session_id is not None else None
        session_gone = principal.session_id is not None and (
            session is None or datetime.fromisoformat(session["expires_at"]) <= self._clock()
        )
        if current is None or not current["active"] or current["pwd_hash"] != proof or session_gone:
            message = "re-authentication is no longer valid"
            raise AuthError(AuthErrorCode.REAUTH_FAILED, message)

    def confirm_reauth(self, principal: Principal, proof: str, *, action: str, target: str | None) -> None:
        """Refuse (and audit) an action outside _manage_all whose reauthentication proof is no longer current."""
        try:
            self._require_reauth_current(principal, proof)
        except AuthError as error:
            self._refuse(principal, action, target, error)

    def _manage[T](self, principal: Principal, change: _Change, work: Callable[[], T]) -> T:
        """Authorize, re-authenticate where critical, then run `work` and its audit entry as one transaction."""
        return self._manage_all(principal, [(change, work)])[0]

    def _manage_all[T](self, principal: Principal, steps: list[tuple[_Change, Callable[[], T]]]) -> list[T]:
        """Authorize and re-authenticate every step, then run all steps with their audit entries in one transaction."""
        proofs: dict[int, str] = {}
        for index, (change, _) in enumerate(steps):
            self._authorize(principal, change.permission, change.action, change.target)
            if change.critical:
                proofs[index] = self.reauthenticate(
                    principal, change.reauth, action=change.action, target=change.target
                )
        results: list[T] = []
        change = steps[0][0]
        try:
            with self._db.transaction():
                for index, (change, work) in enumerate(steps):
                    # The checks above ran outside this write lock; a revocation committed since then must win.
                    self._require_still_held(principal, change.permission)
                    if index in proofs:
                        self._require_reauth_current(principal, proofs[index])
                    result = work()
                    target = change.target_of_result(result) if change.target_of_result else change.target
                    self._audit.record(
                        AuditEvent(principal.name, change.action, "success", target, principal.source_ip)
                    )
                    results.append(result)
        except PermissionDeniedError:
            self._audit.record(AuditEvent(principal.name, change.action, "denied", change.target, principal.source_ip))
            raise
        except AuthError as error:
            result_text = f"rejected: {error.code.value}"
            self._audit.record(
                AuditEvent(principal.name, change.action, result_text, change.target, principal.source_ip)
            )
            raise
        return results

    def _authorize(self, principal: Principal, permission: str | None, action: str, target: str | None) -> None:
        """The permission, or (None) just a current, active account for an action on its own data."""
        if not self._holds(principal.name, permission):
            self._audit.record(AuditEvent(principal.name, action, "denied", target, principal.source_ip))
            raise PermissionDeniedError(principal.name, permission or "authenticated")

    def _require_still_held(self, principal: Principal, permission: str | None) -> None:
        if not self._holds(principal.name, permission):
            raise PermissionDeniedError(principal.name, permission or "authenticated")

    def _holds(self, actor_name: str, permission: str | None) -> bool:
        held = self.role_of_actor(actor_name)
        return held is not None and (permission is None or permission in self.permissions_of(held))

    def _refuse(self, principal: Principal, action: str, target: str | None, error: AuthError) -> NoReturn:
        self._audit.record(
            AuditEvent(principal.name, action, f"rejected: {error.code.value}", target, principal.source_ip)
        )
        raise error

    def _event_for_login(self, user: Record | None, result: str, source_ip: str | None) -> AuditEvent:
        if user is None:
            return AuditEvent("anonymous", "login", result, "account:unknown", source_ip)
        return AuditEvent(user["name"], "login", result, None, source_ip)

    def _principal_of(self, user: Record, source_ip: str | None, session_id: str) -> Principal:
        return Principal(
            "session",
            user["name"],
            parse_role(user["role"]),
            source_ip,
            user_id=int(user["id"]),
            session_id=session_id,
            must_change_password=bool(user["must_change_password"]),
        )

    def _existing_user(self, user_id: int) -> Record:
        user = self._users.get(user_id)
        if user is None:
            message = "unknown user"
            raise AuthError(AuthErrorCode.NOT_FOUND, message)
        return user

    def _existing_key(self, key_id: int) -> Record:
        record = self._keys.get(key_id)
        if record is None:
            message = "unknown API key"
            raise AuthError(AuthErrorCode.NOT_FOUND, message)
        return record

    def _user_target(self, user_id: int) -> str:
        user = self._users.get(user_id)
        return f"user:{user['name']}" if user else f"user:#{user_id}"

    def _protect_last_administrator(self, user: Record) -> None:
        if user["role"] == Role.ADMINISTRATOR and user["active"]:
            others = self._users.count_active_with_role(Role.ADMINISTRATOR.value, excluding=int(user["id"]))
            if others == 0:
                message = "the last active Administrator stays"
                raise AuthError(AuthErrorCode.LAST_ADMINISTRATOR, message)

    def _key_usable(self, record: Record) -> bool:
        if not record.get("active", 1):
            return False
        expires = record["expires_at"]
        return expires is None or datetime.fromisoformat(expires) > self._clock()

    def _check_expiry(self, expires_at: datetime | None) -> None:
        if expires_at is not None and expires_at.tzinfo is None:
            message = "the expiry needs a time zone"
            raise AuthError(AuthErrorCode.INVALID_INPUT, message)

    def _session_lifetime(self) -> timedelta:
        minutes = self._settings.get(SETTING_SESSION_MINUTES)
        if isinstance(minutes, int) and MIN_SESSION_MINUTES <= minutes <= MAX_SESSION_MINUTES:
            return timedelta(minutes=minutes)
        return self._options.session_lifetime

    @staticmethod
    def _attempt_keys(name: str, source_ip: str | None) -> tuple[str, ...]:
        """The account key and, unless the source is a private IPv4 address, the bucketed source key.

        A private source is typically a shared NAT or an unlisted reverse proxy, where an IP lock would
        shut out every other user; only the account is then counted.
        """
        account = f"account:{name.strip().casefold()[:_ACCOUNT_KEY_LENGTH]}"
        if is_private_ipv4(source_ip):
            return (account,)
        return account, f"ip:{client_bucket(source_ip)}"

    @staticmethod
    def _record_failure(keys: tuple[str, ...], source_ip: str | None) -> None:
        if len(keys) == 1:
            LOG.info("login failure counted for the account only: source=%s private=true", source_ip)

    def _refuse_when_locked(self, keys: tuple[str, ...], now: datetime, source_ip: str | None) -> None:
        refusal = self._locked_refusal(keys, now, source_ip)
        if refusal is not None:
            raise refusal

    def _locked_refusal(self, keys: tuple[str, ...], now: datetime, source_ip: str | None) -> AuthError | None:
        """The audited LOCKED refusal while a lock is in force, else None."""
        locked = self._locked_until(keys, now)
        if locked is None:
            return None
        self._audit.record(AuditEvent("anonymous", "login", "locked", None, source_ip))
        message = "too many failed attempts; try again later"
        return AuthError(AuthErrorCode.LOCKED, message, retry_after=locked - now)

    def _locked_until(self, keys: tuple[str, ...], now: datetime) -> datetime | None:
        """The end of the latest lock in force for any key, else None.

        A lock starts at the failure that makes `lockout_threshold` failures within `lockout_window` and
        lasts one window from that failure, so it holds for at least the window (24.5).
        """
        window = self._options.lockout_window
        latest: datetime | None = None
        for key in keys:
            failures = self._attempts.failure_times(key, now - 2 * window)
            for moment in failures:
                if moment + window <= now:
                    continue
                inside = [other for other in failures if moment - window <= other <= moment]
                if len(inside) >= self._options.lockout_threshold:
                    end = moment + window
                    latest = end if latest is None else max(latest, end)
        return latest


def _store_initial_credential(path: Path, password: str) -> None:
    if not bootstrap_credentials.store(path, "admin", password):
        message = f"cannot store the initial credential in {path}; no administrator was created"
        raise BootstrapCredentialError(message)


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _key_actor(key_id: int) -> str:
    return f"{API_KEY_ACTOR_PREFIX}{key_id}"


def _check_name(name: str) -> None:
    if not _NAME.fullmatch(name) or name.casefold() in _RESERVED_NAMES:
        message = "the name has 1 to 64 letters, digits, '.', '_', '@' or '-' and is not reserved"
        raise AuthError(AuthErrorCode.INVALID_INPUT, message)


def _check_password(password: str, name: str) -> None:
    try:
        check_password_policy(password, user_name=name)
    except PasswordPolicyError as error:
        raise AuthError(AuthErrorCode.INVALID_INPUT, str(error)) from error


def _check_label(label: str) -> str:
    cleaned = label.strip()
    if len(cleaned) > _MAX_LABEL or any(ord(char) < ord(" ") for char in cleaned):
        message = f"the label has at most {_MAX_LABEL} printable characters"
        raise AuthError(AuthErrorCode.INVALID_INPUT, message)
    return cleaned


def _public_user(user: Record) -> Record:
    return {key: value for key, value in user.items() if key != "pwd_hash"}


__all__ = [
    "API_KEY_PREFIX",
    "ApiKeyChange",
    "AuthError",
    "AuthErrorCode",
    "AuthOptions",
    "AuthService",
    "BootstrapCredentialError",
    "CreatedApiKey",
    "LoginResult",
    "Principal",
]
