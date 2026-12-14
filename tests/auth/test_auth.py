#!/usr/bin/env python3
#
# tests/auth/test_auth.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Auth_Module: passwords, sessions, lockout, roles, API keys, last Administrator, re-authentication."""

from __future__ import annotations

import base64
import errno
import os
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.audit.service import AuditLog
from app.auth import bootstrap as bootstrap_credentials
from app.auth import passwords, service
from app.auth.bootstrap import CREDENTIAL_FILE
from app.auth.cookies import SESSION_COOKIE, session_cookie_options
from app.auth.roles import (
    ALL_PERMISSIONS,
    PERMISSION_OPERATIONAL_ACTION,
    PERMISSION_USERS,
    Role,
)
from app.auth.service import (
    API_KEY_PREFIX,
    ApiKeyChange,
    AuthError,
    AuthErrorCode,
    AuthOptions,
    AuthService,
    BootstrapCredentialError,
    Principal,
)
from app.container import build_services
from app.db.sqlite.repositories import UserRepository
from app.services.diagnostics import PERMISSION_OPERATIONAL_ACTION as DIAGNOSTICS_PERMISSION
from app.services.drift import PERMISSION_DECIDE
from app.services.ports import Actor, AuditWriteError, PermissionDeniedError
from app.services.staging import PERMISSION_APPLY, PERMISSION_STAGE, PERMISSION_VIEW
from app.settings.registry import default_registry
from tests.auth.support import (
    FAST_ITERATIONS,
    GOOD_LOGIN,
    IP,
    OTHER_LOGIN,
    FakeClock,
    World,
    build_world,
)
from tests.services.doubles import FailingAudit, FastPasswordParameters, fresh_database

FAST = FastPasswordParameters(FAST_ITERATIONS)
THRESHOLD = 5
DOCUMENTED_ITERATIONS = 600_000
WRONG = "not the password"
GUESS = "guess guess guess"
WINDOW_MINUTES = 15


@pytest.fixture
def world() -> World:
    return build_world()


def test_bootstrap_password_is_repeatable_until_required_change_then_removed(tmp_path: Path, capsys) -> None:
    database = fresh_database()
    credential_path = tmp_path / CREDENTIAL_FILE
    audit = AuditLog(database)
    auth = AuthService(
        database,
        audit,
        AuthOptions(passwords=FAST),
        FakeClock(),
        bootstrap_password_file=credential_path,
    )

    assert auth.ensure_initial_administrator() is True
    first_output = capsys.readouterr().out
    password = next(line.split("Password: ", 1)[1] for line in first_output.splitlines() if "Password: " in line)
    user = UserRepository(database).get_by_name("admin")
    assert user is not None
    assert user["must_change_password"] == 1
    assert password not in user["pwd_hash"]

    assert auth.ensure_initial_administrator() is False
    assert capsys.readouterr().out.count(password) == 1
    login = auth.login("admin", password, source_ip=IP)
    assert login.principal.must_change_password is True

    for refused_password in (password, "short"):
        with pytest.raises(AuthError):
            auth.complete_required_password_change(login.principal, refused_password)
        unchanged = UserRepository(database).get_by_name("admin")
        assert unchanged is not None and unchanged["pwd_hash"] == user["pwd_hash"]
        assert unchanged["must_change_password"] == 1
        assert credential_path.exists()
        assert auth.authenticate_session(login.token) is not None

    failing = AuthService(database, FailingAudit(), AuthOptions(passwords=FAST), FakeClock())
    with pytest.raises(AuditWriteError):
        failing.complete_required_password_change(login.principal, OTHER_LOGIN)
    unchanged = UserRepository(database).get_by_name("admin")
    assert unchanged is not None and unchanged["pwd_hash"] == user["pwd_hash"]
    assert unchanged["must_change_password"] == 1
    assert credential_path.exists()
    assert auth.authenticate_session(login.token) is not None

    auth.complete_required_password_change(login.principal, OTHER_LOGIN)

    assert not credential_path.exists()
    assert auth.authenticate_session(login.token) is None
    assert auth.login("admin", OTHER_LOGIN, source_ip=IP).principal.must_change_password is False
    with pytest.raises(AuthError) as caught:
        auth.login("admin", password, source_ip=IP)
    assert caught.value.code is AuthErrorCode.INVALID_CREDENTIALS
    assert GOOD_LOGIN not in str([dict(row) for row in database.query_all("SELECT * FROM audit_log")])
    assert password not in str([dict(row) for row in database.query_all("SELECT * FROM audit_log")])
    assert any(
        row["action"] == "user.bootstrap_password_change" for row in database.query_all("SELECT * FROM audit_log")
    )
    database.close()


@pytest.mark.parametrize("content", ["[]", "null", "1", '"invalid"', '{"username":"admin"}'])
def test_malformed_initial_credentials_are_not_loaded(tmp_path: Path, content: str) -> None:
    path = tmp_path / CREDENTIAL_FILE
    path.write_text(content)
    path.chmod(0o600)
    assert bootstrap_credentials.load(path) is None


def test_the_credential_file_is_stored_and_its_directory_is_synced_after_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / CREDENTIAL_FILE
    real_fsync = bootstrap_credentials.os.fsync
    synced_directory_with_file_in_place: list[bool] = []

    def recording_fsync(descriptor: int) -> None:
        if os.fstat(descriptor).st_ino == tmp_path.stat().st_ino:
            synced_directory_with_file_in_place.append(path.exists())
        real_fsync(descriptor)

    monkeypatch.setattr(bootstrap_credentials.os, "fsync", recording_fsync)
    assert bootstrap_credentials.store(path, "admin", "Tujoza47!")
    assert synced_directory_with_file_in_place == [True]
    assert bootstrap_credentials.load(path) == ("admin", "Tujoza47!")


def test_a_failing_directory_sync_is_reported_as_a_failed_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_sync(directory: Path) -> None:
        raise OSError(errno.EIO, "I/O error", str(directory))

    monkeypatch.setattr(bootstrap_credentials, "_sync_directory", failing_sync)
    assert not bootstrap_credentials.store(tmp_path / CREDENTIAL_FILE, "admin", "Tujoza47!")
    assert list(tmp_path.glob("*.tmp")) == []


def _bootstrap_service(database, tmp_path: Path, audit=None) -> AuthService:
    return AuthService(
        database,
        audit or AuditLog(database),
        AuthOptions(passwords=FAST),
        FakeClock(),
        bootstrap_password_file=tmp_path / CREDENTIAL_FILE,
    )


def test_a_credential_that_cannot_be_stored_leaves_no_administrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    database = fresh_database()
    with monkeypatch.context() as broken:
        broken.setattr(bootstrap_credentials, "store", lambda *_args: False)
        with pytest.raises(BootstrapCredentialError):
            _bootstrap_service(database, tmp_path).ensure_initial_administrator()
    assert UserRepository(database).list_all() == []
    assert capsys.readouterr().out == ""
    assert _bootstrap_service(database, tmp_path).ensure_initial_administrator() is True
    assert UserRepository(database).get_by_name("admin") is not None
    database.close()


def test_a_failing_commit_after_storing_leaves_no_administrator_and_no_credential_file(tmp_path: Path) -> None:
    database = fresh_database()
    with pytest.raises(AuditWriteError):
        _bootstrap_service(database, tmp_path, FailingAudit()).ensure_initial_administrator()
    assert UserRepository(database).list_all() == []
    assert not (tmp_path / CREDENTIAL_FILE).exists()
    database.close()


def test_a_restart_before_the_password_display_still_shows_the_stored_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    database = fresh_database()

    def crash(*_args: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as interrupted:
        interrupted.setattr(bootstrap_credentials, "display", crash)
        with pytest.raises(KeyboardInterrupt):
            _bootstrap_service(database, tmp_path).ensure_initial_administrator()
    assert UserRepository(database).get_by_name("admin") is not None
    assert _bootstrap_service(database, tmp_path).ensure_initial_administrator() is False
    assert "Password: " in capsys.readouterr().out
    database.close()


def test_an_existing_installation_starts_without_touching_an_unwritable_credential_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = fresh_database()
    UserRepository(database).create("owner", "$argon2id$existing", Role.ADMINISTRATOR)
    directory = tmp_path / "locked"
    directory.mkdir(mode=0o500)
    directory.chmod(0o500)

    def refuse(*_args: object) -> bool:
        message = "the credential store must not be used for an existing installation"
        raise AssertionError(message)

    monkeypatch.setattr(bootstrap_credentials, "store", refuse)
    services = build_services(database, bootstrap_password_file=directory / CREDENTIAL_FILE)
    try:
        services.start()
        assert services.auth.ensure_initial_administrator() is False
    finally:
        directory.chmod(0o700)
    assert list(directory.iterdir()) == []
    assert [row["name"] for row in UserRepository(database).list_all()] == ["owner"]
    database.close()


def failing_logins(world: World, name: str, count: int, ip: str = IP) -> None:
    for _ in range(count):
        with pytest.raises(AuthError) as caught:
            world.auth.login(name, "wrong password!", source_ip=ip)
        assert caught.value.code is AuthErrorCode.INVALID_CREDENTIALS


def _after_verification(monkeypatch: pytest.MonkeyPatch, password: str, action) -> None:
    """Run `action` once, right after `password` verified and before the caller opens its write transaction."""
    real = service.verify_password
    pending = [action]

    def verify(candidate: str, stored: str) -> bool:
        verified = real(candidate, stored)
        if verified and candidate == password and pending:
            pending.pop()()
        return verified

    monkeypatch.setattr(service, "verify_password", verify)


@pytest.mark.parametrize("meanwhile", ["password_changed", "deactivated"])
def test_a_login_verified_before_a_credential_change_creates_no_session(
    world: World, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    carol = world.add_user("carol", "operator")

    def change() -> None:
        if meanwhile == "password_changed":
            world.auth.change_password(world.admin, carol, OTHER_LOGIN, reauth_password=GOOD_LOGIN)
        else:
            world.auth.set_user_active(world.admin, carol, active=False)

    _after_verification(monkeypatch, GOOD_LOGIN, change)
    with pytest.raises(AuthError) as refused:
        world.auth.login("carol", GOOD_LOGIN, source_ip=IP)
    assert refused.value.code is AuthErrorCode.INVALID_CREDENTIALS
    assert world.database.query_one("SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (carol,))["n"] == 0
    assert any(row["result"] == "failed" for row in world.audit_rows("login"))
    if meanwhile == "password_changed":
        assert world.auth.login("carol", OTHER_LOGIN, source_ip=IP).principal.name == "carol"


def test_a_login_verified_before_the_lock_was_reached_is_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add_user("carol", "operator")
    sessions = "SELECT COUNT(*) AS n FROM sessions"
    successes = "SELECT COUNT(*) AS n FROM login_attempts WHERE success = 1"
    before = (world.database.query_one(sessions)["n"], world.database.query_one(successes)["n"])
    _after_verification(monkeypatch, GOOD_LOGIN, lambda: failing_logins(world, "carol", THRESHOLD))
    with pytest.raises(AuthError) as locked:
        world.auth.login("carol", GOOD_LOGIN, source_ip=IP)
    assert locked.value.code is AuthErrorCode.LOCKED
    assert (world.database.query_one(sessions)["n"], world.database.query_one(successes)["n"]) == before


def test_parallel_wrong_logins_that_all_passed_the_lock_check_still_lock_the_account(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add_user("carol", "operator")
    parallel = THRESHOLD + 2
    gate = threading.Barrier(parallel)
    real = service.verify_password

    def verify(candidate: str, stored: str) -> bool:
        if candidate == WRONG:
            gate.wait(timeout=30)  # every request has passed the lock check before any failure is recorded
        return real(candidate, stored)

    monkeypatch.setattr(service, "verify_password", verify)
    codes: list[AuthErrorCode] = []

    def attempt() -> None:
        try:
            world.auth.login("carol", WRONG, source_ip=IP)
        except AuthError as error:
            codes.append(error.code)

    threads = [threading.Thread(target=attempt) for _ in range(parallel)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert codes == [AuthErrorCode.INVALID_CREDENTIALS] * parallel
    with pytest.raises(AuthError) as locked:
        world.auth.login("carol", GOOD_LOGIN, source_ip=IP)
    assert locked.value.code is AuthErrorCode.LOCKED


def test_a_reauthentication_verified_before_the_lock_was_reached_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _after_verification(monkeypatch, GOOD_LOGIN, lambda: failing_logins(world, "root", THRESHOLD))
    with pytest.raises(AuthError) as locked:
        world.auth.reauthenticate(world.admin, GOOD_LOGIN, action="user.create", target=None)
    assert locked.value.code is AuthErrorCode.LOCKED


@pytest.mark.parametrize("meanwhile", ["password_changed", "sessions_revoked", "session_expired"])
def test_a_reauthentication_overtaken_by_a_credential_change_creates_no_api_key(
    world: World, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    real = world.auth.reauthenticate

    def reauthenticate(*args, **kwargs) -> str:
        proof = real(*args, **kwargs)
        if meanwhile == "password_changed":
            world.database.execute(
                "UPDATE app_users SET pwd_hash = ? WHERE name = 'root'", (passwords.hash_password(OTHER_LOGIN, FAST),)
            )
        elif meanwhile == "sessions_revoked":
            world.database.execute("DELETE FROM sessions")
        else:
            world.database.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00'")
        return proof

    monkeypatch.setattr(world.auth, "reauthenticate", reauthenticate)
    with pytest.raises(AuthError) as refused:
        world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert refused.value.code is AuthErrorCode.REAUTH_FAILED
    assert world.database.query_one("SELECT COUNT(*) AS n FROM api_keys")["n"] == 0


# passwords (Requirements 24.1, 24.6)


def test_the_documented_parameters_are_pbkdf2_hmac_sha256_with_600000_iterations() -> None:
    stored = passwords.hash_password(GOOD_LOGIN)
    scheme, iterations, salt, key = stored.split("$")
    assert scheme == "pbkdf2_sha256"
    assert int(iterations) == passwords.DEFAULT_ITERATIONS == DOCUMENTED_ITERATIONS
    assert len(base64.b64decode(salt)) == passwords.SALT_BYTES
    assert len(base64.b64decode(key)) == passwords.KEY_BYTES
    assert GOOD_LOGIN not in stored


def test_a_hash_is_salted_and_verifies_only_the_right_password() -> None:
    first = passwords.hash_password(GOOD_LOGIN, FAST)
    second = passwords.hash_password(GOOD_LOGIN, FAST)
    assert first != second
    assert passwords.verify_password(GOOD_LOGIN, first)
    assert not passwords.verify_password(GOOD_LOGIN + "x", first)
    assert not passwords.verify_password("", first)


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "plain text",
        "pbkdf2_sha256$1000$AAAA",
        "pbkdf2_sha256$abc$AAAAAAAAAAAAAAAAAAAAAA==$AAAA",
        "pbkdf2_sha256$0$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        "md5$1000$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        "pbkdf2_sha256$99999999999$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    ],
)
def test_a_damaged_or_foreign_hash_never_verifies(stored: str) -> None:
    assert not passwords.verify_password(GOOD_LOGIN, stored)


def test_new_hashes_keep_the_production_iteration_floor() -> None:
    with pytest.raises(ValueError, match="iterations"):
        passwords.PasswordParameters(passwords.MIN_ITERATIONS)


def test_a_lower_iteration_count_asks_for_a_rehash() -> None:
    old = passwords.hash_password(GOOD_LOGIN, FastPasswordParameters(500))
    assert passwords.needs_rehash(old, FAST)
    assert not passwords.needs_rehash(passwords.hash_password(GOOD_LOGIN, FAST), FAST)


def test_login_upgrades_a_weaker_stored_hash() -> None:
    world = build_world()
    weak = passwords.hash_password(GOOD_LOGIN, FastPasswordParameters(500))
    world.database.execute("UPDATE app_users SET pwd_hash = ? WHERE name = 'root'", (weak,))
    world.auth.login("root", GOOD_LOGIN, source_ip=IP)
    stored = world.database.query_one("SELECT pwd_hash FROM app_users WHERE name = 'root'")["pwd_hash"]
    assert stored != weak
    assert not passwords.needs_rehash(stored, FAST)
    assert passwords.verify_password(GOOD_LOGIN, stored)


@given(password=st.text(min_size=1, max_size=40))
@settings(max_examples=100, deadline=None)
def test_verification_accepts_exactly_the_hashed_password(password: str) -> None:
    stored = passwords.hash_password(password, FastPasswordParameters(1))
    assert passwords.verify_password(password, stored)
    assert not passwords.verify_password(password + "!", stored)


@pytest.mark.parametrize(
    "candidate",
    [
        "Short1!",
        "x" * 300,
        "Has\x00control chars1",
        "Has\x85c1 control1!",
        "Has\x7fdelete1!",
        "Has\u202ebidi override1!",
        "Has\u2066bidi isolate1!",
        "Has\u2069bidi pop1!",
        "Has\u200bzero width space1!",
        "Has\ufeffno break1!",
        "Has\u00adsoft hyphen1!",
        "Has\ncontrol chars1",
        "root",
        "only lowercase letters",
        "Password1!",
    ],
)
def test_a_password_that_breaks_the_policy_is_rejected(world: World, candidate: str) -> None:
    name = "root" if candidate == "root" else "carol"
    with pytest.raises(AuthError) as caught:
        world.auth.create_user(world.admin, name, candidate, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert caught.value.code is AuthErrorCode.INVALID_INPUT


# sessions (24.2 to 24.4)


@pytest.mark.parametrize("joiner", ["\u200c", "\u200d"])
def test_zero_width_joiners_remain_allowed_in_a_new_password(world: World, joiner: str) -> None:
    candidate = f"Has{joiner}joiner Ok1!"
    world.auth.create_user(world.admin, "carol", candidate, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert world.login("carol", candidate).name == "carol"


def test_a_password_hashed_before_the_unicode_policy_still_logs_in(world: World) -> None:
    legacy = "Old\u202epassword1!"
    stored = passwords.hash_password(legacy, FAST)
    world.database.execute("UPDATE app_users SET pwd_hash = ? WHERE name = 'root'", (stored,))
    assert world.login("root", legacy).name == "root"
    with pytest.raises(passwords.PasswordPolicyError):
        passwords.check_password_policy(legacy)


def test_every_login_issues_a_new_session_id(world: World) -> None:
    first = world.auth.login("root", GOOD_LOGIN, source_ip=IP)
    second = world.auth.login("root", GOOD_LOGIN, source_ip=IP)
    assert first.token != second.token
    assert world.auth.authenticate_session(first.token) is not None
    assert world.auth.authenticate_session(second.token) is not None


def test_a_login_with_a_presented_session_ends_that_session(world: World) -> None:
    first = world.auth.login("root", GOOD_LOGIN, source_ip=IP)
    second = world.auth.login("root", GOOD_LOGIN, source_ip=IP, previous_token=first.token)
    assert world.auth.authenticate_session(first.token) is None
    assert world.auth.authenticate_session(second.token) is not None


def test_logout_invalidates_the_session_on_the_server(world: World) -> None:
    result = world.auth.login("root", GOOD_LOGIN, source_ip=IP)
    world.auth.logout(result.token, source_ip=IP)
    assert world.auth.authenticate_session(result.token) is None
    assert world.audit_rows("logout")


def test_the_database_holds_no_usable_session_token(world: World) -> None:
    result = world.auth.login("root", GOOD_LOGIN, source_ip=IP)
    stored = [row["id"] for row in world.database.query_all("SELECT id FROM sessions")]
    assert stored
    assert result.token not in stored
    assert all(result.token not in value for value in stored)


def test_a_session_expires_after_its_lifetime(world: World) -> None:
    result = world.auth.login("root", GOOD_LOGIN, source_ip=IP)
    world.clock.advance(hours=7, minutes=59)
    assert world.auth.authenticate_session(result.token) is not None
    world.clock.advance(minutes=2)
    assert world.auth.authenticate_session(result.token) is None


def test_a_deactivated_user_loses_every_session(world: World) -> None:
    user_id = world.add_user("carol", "operator")
    session = world.auth.login("carol", GOOD_LOGIN, source_ip=IP)
    world.auth.set_user_active(world.admin, user_id, active=False)
    assert world.auth.authenticate_session(session.token) is None
    with pytest.raises(AuthError):
        world.auth.login("carol", GOOD_LOGIN, source_ip=IP)


def test_the_session_cookie_is_http_only_strict_and_secure_over_https(world: World) -> None:
    result = world.auth.login("root", GOOD_LOGIN, source_ip=IP)
    over_https = session_cookie_options(secure=True, expires_at=result.expires_at, now=world.clock())
    over_http = session_cookie_options(secure=False, expires_at=result.expires_at, now=world.clock())
    assert over_https["key"] == SESSION_COOKIE
    assert over_https["httponly"] is True
    assert over_https["samesite"] == "strict"
    assert over_https["secure"] is True
    assert over_http["secure"] is False
    assert over_https["max_age"] == int(timedelta(hours=8).total_seconds())


def test_unknown_and_wrong_credentials_give_the_same_answer(world: World) -> None:
    with pytest.raises(AuthError) as unknown:
        world.auth.login("nobody", GOOD_LOGIN, source_ip=IP)
    with pytest.raises(AuthError) as wrong:
        world.auth.login("root", "wrong password!", source_ip=IP)
    assert (unknown.value.code, str(unknown.value)) == (wrong.value.code, str(wrong.value))


def test_a_failed_login_for_an_unknown_name_stores_no_typed_text(world: World) -> None:
    typed_text = "Sup3rSecret-typed-in-the-name-field"
    with pytest.raises(AuthError):
        world.auth.login(typed_text, GOOD_LOGIN, source_ip=IP)
    dump = " ".join(str(tuple(row)) for row in world.database.query_all("SELECT * FROM audit_log"))
    assert typed_text not in dump


# lockout (Requirements 24.5)


@pytest.mark.parametrize("failures", [THRESHOLD - 1, THRESHOLD, THRESHOLD + 1])
def test_the_lockout_threshold_at_4_5_and_6_attempts(world: World, failures: int) -> None:
    world.add_user("carol", "operator")
    failing_logins(world, "carol", min(failures, THRESHOLD))
    if failures < THRESHOLD:
        assert world.auth.login("carol", GOOD_LOGIN, source_ip=IP).principal.name == "carol"
        return
    with pytest.raises(AuthError) as locked:
        world.auth.login("carol", GOOD_LOGIN, source_ip=IP)  # the correct password does not help
    assert locked.value.code is AuthErrorCode.LOCKED
    if failures > THRESHOLD:
        with pytest.raises(AuthError) as again:
            world.auth.login("carol", "wrong password!", source_ip=IP)
        assert again.value.code is AuthErrorCode.LOCKED


def test_the_lock_holds_for_the_full_window_after_the_fifth_failure(world: World) -> None:
    world.add_user("carol", "operator")
    for _ in range(THRESHOLD):
        world.clock.advance(minutes=1)
        failing_logins(world, "carol", 1)
    world.clock.advance(minutes=WINDOW_MINUTES - 1)
    with pytest.raises(AuthError) as still:
        world.auth.login("carol", GOOD_LOGIN, source_ip=IP)
    assert still.value.code is AuthErrorCode.LOCKED
    assert still.value.retry_after is not None
    assert still.value.retry_after <= timedelta(minutes=1)
    world.clock.advance(minutes=1, seconds=1)
    assert world.auth.login("carol", GOOD_LOGIN, source_ip=IP).principal.name == "carol"


def test_a_login_keeps_attempts_for_the_configured_retention_and_drops_older_ones(world: World) -> None:
    world.add_user("carol", "operator")
    failing_logins(world, "carol", 1)
    world.database.execute(
        "INSERT INTO settings_values (key, value, updated_at) VALUES (?, ?, ?)",
        (service.SETTING_LOGIN_ATTEMPT_DAYS, "30", "2026-11-27T12:00:00+00:00"),
    )
    world.clock.advance(days=20)
    world.login("carol")
    assert world.database.query_one("SELECT COUNT(*) AS n FROM login_attempts WHERE success = 0")["n"] > 0
    world.clock.advance(days=20)
    world.login("carol")
    assert world.database.query_one("SELECT COUNT(*) AS n FROM login_attempts WHERE success = 0")["n"] == 0


def test_rejected_attempts_during_the_lock_do_not_extend_it(world: World) -> None:
    world.add_user("carol", "operator")
    failing_logins(world, "carol", THRESHOLD)
    for _ in range(5):
        world.clock.advance(minutes=2)
        with pytest.raises(AuthError) as caught:
            world.auth.login("carol", "wrong password!", source_ip=IP)
        assert caught.value.code is AuthErrorCode.LOCKED
    world.clock.advance(minutes=6)
    assert world.auth.login("carol", GOOD_LOGIN, source_ip=IP).principal.name == "carol"


@pytest.mark.parametrize(
    ("span", "locked"),
    [(timedelta(minutes=WINDOW_MINUTES), True), (timedelta(minutes=WINDOW_MINUTES, seconds=1), False)],
)
def test_the_window_boundary_five_failures_within_15_minutes_lock_and_16_do_not(
    world: World, span: timedelta, locked: bool
) -> None:
    world.add_user("dave", "operator")
    failing_logins(world, "dave", 1, ip="10.1.0.1")
    world.clock.advance(minutes=1)
    failing_logins(world, "dave", THRESHOLD - 2, ip="10.1.0.1")
    world.clock.advance(seconds=span.total_seconds() - 60)
    failing_logins(world, "dave", 1, ip="10.1.0.1")
    if locked:
        with pytest.raises(AuthError) as caught:
            world.auth.login("dave", GOOD_LOGIN, source_ip="10.1.9.9")
        assert caught.value.code is AuthErrorCode.LOCKED
    else:
        assert world.auth.login("dave", GOOD_LOGIN, source_ip="10.1.9.9").principal.name == "dave"


def test_failures_older_than_the_window_do_not_add_up(world: World) -> None:
    world.add_user("carol", "operator")
    failing_logins(world, "carol", THRESHOLD - 1)
    world.clock.advance(minutes=WINDOW_MINUTES + 1)
    failing_logins(world, "carol", 1)
    assert world.auth.login("carol", GOOD_LOGIN, source_ip=IP).principal.name == "carol"


def test_failures_from_one_address_lock_that_address_for_every_account(world: World) -> None:
    world.add_user("carol", "operator")
    for index in range(THRESHOLD):
        failing_logins(world, f"ghost{index}", 1, ip="203.0.113.9")
    with pytest.raises(AuthError) as locked:
        world.auth.login("carol", GOOD_LOGIN, source_ip="203.0.113.9")
    assert locked.value.code is AuthErrorCode.LOCKED
    assert world.auth.login("carol", GOOD_LOGIN, source_ip="203.0.113.1").principal.name == "carol"


def test_failures_from_one_ipv6_prefix_lock_every_address_of_it(world: World) -> None:
    world.add_user("carol", "operator")
    for index in range(THRESHOLD):
        failing_logins(world, f"ghost{index}", 1, ip=f"2001:db8:1:2::{index + 1}")
    with pytest.raises(AuthError) as locked:
        world.auth.login("carol", GOOD_LOGIN, source_ip="2001:db8:1:2:ffff::9")
    assert locked.value.code is AuthErrorCode.LOCKED
    assert world.auth.login("carol", GOOD_LOGIN, source_ip="2001:db8:1:3::1").principal.name == "carol"


def test_an_ipv4_mapped_address_is_locked_as_its_ipv4_form(world: World) -> None:
    world.add_user("carol", "operator")
    for index in range(THRESHOLD):
        failing_logins(world, f"ghost{index}", 1, ip="::ffff:203.0.113.5")
    with pytest.raises(AuthError) as locked:
        world.auth.login("carol", GOOD_LOGIN, source_ip="203.0.113.5")
    assert locked.value.code is AuthErrorCode.LOCKED


@pytest.mark.parametrize("private", ["10.4.4.4", "172.16.0.9", "192.168.1.1", "::ffff:10.4.4.4"])
def test_failures_from_a_private_address_lock_the_account_only(
    world: World, caplog: pytest.LogCaptureFixture, private: str
) -> None:
    world.add_user("carol", "operator")
    world.add_user("dave", "operator")
    with caplog.at_level("INFO", logger=service.__name__):
        failing_logins(world, "carol", THRESHOLD, ip=private)
    assert "private=true" in caplog.text
    with pytest.raises(AuthError) as locked:
        world.auth.login("carol", GOOD_LOGIN, source_ip=private)
    assert locked.value.code is AuthErrorCode.LOCKED
    assert world.auth.login("dave", GOOD_LOGIN, source_ip=private).principal.name == "dave"
    keys = [row["key"] for row in world.database.query_all("SELECT key FROM login_attempts WHERE success = 0")]
    assert not any(key.startswith("ip:") for key in keys)


def test_failures_against_one_account_lock_it_from_every_address(world: World) -> None:
    world.add_user("carol", "operator")
    for index in range(THRESHOLD):
        failing_logins(world, "carol", 1, ip=f"10.8.0.{index}")
    with pytest.raises(AuthError) as locked:
        world.auth.login("carol", GOOD_LOGIN, source_ip="10.8.1.1")
    assert locked.value.code is AuthErrorCode.LOCKED


def test_an_unknown_account_is_locked_like_a_known_one(world: World) -> None:
    failing_logins(world, "ghost", THRESHOLD)
    with pytest.raises(AuthError) as locked:
        world.auth.login("ghost", GOOD_LOGIN, source_ip="10.7.7.7")
    assert locked.value.code is AuthErrorCode.LOCKED


def test_login_outcomes_are_audited(world: World) -> None:
    world.add_user("carol", "operator")
    failing_logins(world, "carol", THRESHOLD)
    with pytest.raises(AuthError):
        world.auth.login("carol", GOOD_LOGIN, source_ip=IP)
    results = [row["result"] for row in world.audit_rows("login")]
    assert "failed" in results
    assert "locked" in results
    assert "success" in results  # the administrator's own login of the fixture


# roles and permissions (Requirements 23.1, 23.7, 23.8)


def test_the_default_assignment_of_the_three_roles(world: World) -> None:
    held = {role: world.auth.permissions_of(role) for role in Role}
    assert held[Role.READ_ONLY] == {PERMISSION_VIEW}
    assert held[Role.OPERATOR] == {PERMISSION_VIEW, PERMISSION_STAGE, PERMISSION_OPERATIONAL_ACTION}
    assert {PERMISSION_APPLY, PERMISSION_DECIDE} <= held[Role.ADMINISTRATOR]
    assert not {PERMISSION_APPLY, PERMISSION_DECIDE} & held[Role.OPERATOR]
    assert PERMISSION_USERS in held[Role.ADMINISTRATOR]
    assert PERMISSION_USERS not in held[Role.OPERATOR]


def test_every_permission_the_services_ask_for_is_one_the_auth_module_knows() -> None:
    asked = {PERMISSION_STAGE, PERMISSION_VIEW, PERMISSION_APPLY, PERMISSION_DECIDE, DIAGNOSTICS_PERMISSION}
    asked |= {definition.required_permission for definition in default_registry().definitions}
    assert asked <= ALL_PERMISSIONS
    assert DIAGNOSTICS_PERMISSION == PERMISSION_OPERATIONAL_ACTION


def test_the_checker_resolves_the_current_role_of_a_name(world: World) -> None:
    user_id = world.add_user("carol", "operator")
    carol = Actor("carol", IP)
    world.auth.require(carol, PERMISSION_STAGE)
    with pytest.raises(PermissionDeniedError):
        world.auth.require(carol, PERMISSION_APPLY)
    world.auth.set_user_role(world.admin, user_id, Role.ADMINISTRATOR, reauth_password=GOOD_LOGIN)
    world.auth.require(carol, PERMISSION_APPLY)
    world.auth.set_user_active(world.admin, user_id, active=False)
    with pytest.raises(PermissionDeniedError):
        world.auth.require(carol, PERMISSION_STAGE)


@pytest.mark.parametrize("name", ["nobody", "system", "apikey:999", "apikey:x", ""])
def test_unknown_actors_hold_no_permission(world: World, name: str) -> None:
    with pytest.raises(PermissionDeniedError):
        world.auth.require(Actor(name), PERMISSION_VIEW)


def test_the_four_permissions_are_granted_separately(world: World) -> None:
    world.auth.set_role_permissions(
        world.admin, Role.OPERATOR, frozenset({PERMISSION_VIEW, PERMISSION_APPLY}), reauth_password=GOOD_LOGIN
    )
    world.add_user("carol", "operator")
    carol = Actor("carol")
    world.auth.require(carol, PERMISSION_APPLY)
    for denied in (PERMISSION_STAGE, PERMISSION_DECIDE, PERMISSION_OPERATIONAL_ACTION):
        with pytest.raises(PermissionDeniedError):
            world.auth.require(carol, denied)
    # An override never removes anything from the Administrator.
    assert world.auth.permissions_of(Role.ADMINISTRATOR) >= {PERMISSION_STAGE, PERMISSION_DECIDE}


def test_management_permissions_cannot_be_given_to_other_roles(world: World) -> None:
    with pytest.raises(AuthError) as caught:
        world.auth.set_role_permissions(
            world.admin, Role.OPERATOR, frozenset({PERMISSION_USERS}), reauth_password=GOOD_LOGIN
        )
    assert caught.value.code is AuthErrorCode.INVALID_INPUT
    with pytest.raises(AuthError):
        world.auth.set_role_permissions(
            world.admin, Role.ADMINISTRATOR, frozenset({PERMISSION_VIEW}), reauth_password=GOOD_LOGIN
        )


def test_an_action_without_the_permission_is_denied_changes_nothing_and_is_audited(world: World) -> None:
    world.add_user("carol", "operator")
    carol = world.login("carol")
    before = world.database.query_one("SELECT COUNT(*) AS n FROM app_users")["n"]
    with pytest.raises(PermissionDeniedError):
        world.auth.create_user(carol, "mallory", GOOD_LOGIN, Role.ADMINISTRATOR, reauth_password=GOOD_LOGIN)
    assert world.database.query_one("SELECT COUNT(*) AS n FROM app_users")["n"] == before
    denied = [row for row in world.audit_rows("user.create") if row["result"] == "denied"]
    assert [row["actor"] for row in denied] == ["carol"]


# re-authentication (Requirements 23.10, 23.11, 48.12)

CRITICAL = {
    "create_user": lambda w, reauth: w.auth.create_user(
        w.admin, "frank", GOOD_LOGIN, Role.OPERATOR, reauth_password=reauth
    ),
    "set_user_role": lambda w, reauth: w.auth.set_user_role(
        w.admin, w.users["carol"], Role.ADMINISTRATOR, reauth_password=reauth
    ),
    "create_api_key": lambda w, reauth: w.auth.create_api_key(w.admin, Role.OPERATOR, reauth_password=reauth),
    "set_role_permissions": lambda w, reauth: w.auth.set_role_permissions(
        w.admin, Role.OPERATOR, frozenset({PERMISSION_VIEW}), reauth_password=reauth
    ),
    "set_session_lifetime": lambda w, reauth: w.auth.set_session_lifetime(w.admin, 60, reauth_password=reauth),
    "change_password": lambda w, reauth: w.auth.change_password(
        w.admin, w.users["carol"], OTHER_LOGIN, reauth_password=reauth
    ),
    "reactivate_api_key": lambda w, reauth: w.auth.update_api_key(
        w.admin, w.keys["old"], ApiKeyChange(active=True), reauth_password=reauth
    ),
    "api_key_role": lambda w, reauth: w.auth.update_api_key(
        w.admin, w.keys["old"], ApiKeyChange(role=Role.ADMINISTRATOR), reauth_password=reauth
    ),
}


def snapshot(world: World) -> tuple:
    queries = (
        "SELECT * FROM app_users ORDER BY 1",
        "SELECT * FROM api_keys ORDER BY 1",
        "SELECT * FROM settings_values ORDER BY 1",
        "SELECT * FROM sessions ORDER BY 1",
    )
    return tuple(tuple(tuple(row) for row in world.database.query_all(query)) for query in queries)


@pytest.fixture
def prepared(world: World) -> World:
    world.users["carol"] = world.add_user("carol", "operator")
    created = world.auth.create_api_key(world.admin, Role.READ_ONLY, label="old", reauth_password=GOOD_LOGIN)
    world.auth.update_api_key(world.admin, created.key_id, ApiKeyChange(active=False))
    world.keys["old"] = created.key_id
    return world


@pytest.mark.parametrize("action", sorted(CRITICAL))
def test_a_critical_change_without_reauthentication_has_no_effect_and_is_audited(prepared: World, action: str) -> None:
    before = snapshot(prepared)
    with pytest.raises(AuthError) as caught:
        CRITICAL[action](prepared, None)
    assert caught.value.code is AuthErrorCode.REAUTH_REQUIRED
    assert snapshot(prepared) == before
    last = prepared.audit_rows()[-1]
    assert last["result"] == "rejected: reauth_required"
    assert last["actor"] == "root"


@pytest.mark.parametrize("action", sorted(CRITICAL))
def test_a_critical_change_with_a_wrong_password_has_no_effect_and_is_audited(prepared: World, action: str) -> None:
    before = snapshot(prepared)
    with pytest.raises(AuthError) as caught:
        CRITICAL[action](prepared, WRONG)
    assert caught.value.code is AuthErrorCode.REAUTH_FAILED
    assert snapshot(prepared) == before
    assert prepared.audit_rows()[-1]["result"] == "rejected: reauth_failed"


@pytest.mark.parametrize("action", sorted(CRITICAL))
def test_a_critical_change_with_the_right_password_takes_effect_and_is_audited(prepared: World, action: str) -> None:
    before = snapshot(prepared)
    CRITICAL[action](prepared, GOOD_LOGIN)
    assert snapshot(prepared) != before
    assert prepared.audit_rows()[-1]["result"] == "success"


def test_repeated_wrong_reauthentication_runs_into_the_lockout(world: World) -> None:
    for _ in range(THRESHOLD):
        with pytest.raises(AuthError) as caught:
            world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GUESS)
        assert caught.value.code is AuthErrorCode.REAUTH_FAILED
    with pytest.raises(AuthError) as locked:
        world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert locked.value.code is AuthErrorCode.LOCKED
    assert world.database.query_one("SELECT COUNT(*) AS n FROM api_keys")["n"] == 0


def test_an_api_key_cannot_confirm_a_critical_change(world: World) -> None:
    created = world.auth.create_api_key(world.admin, Role.ADMINISTRATOR, reauth_password=GOOD_LOGIN)
    principal = world.auth.authenticate_api_key(created.plaintext)
    assert principal is not None
    with pytest.raises(AuthError) as caught:
        world.auth.create_user(principal, "mallory", GOOD_LOGIN, Role.ADMINISTRATOR, reauth_password=GOOD_LOGIN)
    assert caught.value.code is AuthErrorCode.REAUTH_UNAVAILABLE
    assert world.auth.role_of_actor("mallory") is None


def test_reauthentication_uses_the_password_of_the_acting_user_only(world: World) -> None:
    world.add_user("carol", "operator", password=OTHER_LOGIN)
    with pytest.raises(AuthError) as caught:
        world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=OTHER_LOGIN)
    assert caught.value.code is AuthErrorCode.REAUTH_FAILED


def test_changes_that_only_remove_access_need_no_reauthentication(prepared: World) -> None:
    user_id = prepared.users["carol"]
    prepared.auth.set_user_active(prepared.admin, user_id, active=False)
    prepared.auth.revoke_sessions(prepared.admin, user_id)
    prepared.auth.delete_api_key(prepared.admin, prepared.keys["old"])
    prepared.auth.delete_user(prepared.admin, user_id)
    assert prepared.auth.role_of_actor("carol") is None


def test_reactivating_a_user_needs_reauthentication(world: World) -> None:
    user_id = world.add_user("carol", "operator")
    world.auth.set_user_active(world.admin, user_id, active=False)
    with pytest.raises(AuthError) as caught:
        world.auth.set_user_active(world.admin, user_id, active=True)
    assert caught.value.code is AuthErrorCode.REAUTH_REQUIRED
    with pytest.raises(AuthError):
        world.auth.login("carol", GOOD_LOGIN, source_ip=IP)
    world.auth.set_user_active(world.admin, user_id, active=True, reauth_password=GOOD_LOGIN)
    assert world.auth.login("carol", GOOD_LOGIN, source_ip=IP)


def test_a_password_change_ends_the_other_sessions_of_the_account(world: World) -> None:
    user_id = world.add_user("carol", "operator")
    one = world.auth.login("carol", GOOD_LOGIN, source_ip=IP)
    two = world.auth.login("carol", GOOD_LOGIN, source_ip=IP)
    world.auth.change_password(two.principal, user_id, OTHER_LOGIN, reauth_password=GOOD_LOGIN)
    assert world.auth.authenticate_session(one.token) is None
    assert world.auth.authenticate_session(two.token) is not None
    assert world.auth.login("carol", OTHER_LOGIN, source_ip=IP)


def test_an_operator_cannot_change_another_accounts_password(world: World) -> None:
    root_id = world.database.query_one("SELECT id FROM app_users WHERE name = 'root'")["id"]
    world.add_user("carol", "operator")
    carol = world.login("carol")
    with pytest.raises(PermissionDeniedError):
        world.auth.change_password(carol, root_id, OTHER_LOGIN, reauth_password=GOOD_LOGIN)
    assert world.auth.login("root", GOOD_LOGIN, source_ip=IP)


# last Administrator (Requirements 23.6)


def admin_id(world: World) -> int:
    return world.database.query_one("SELECT id FROM app_users WHERE name = 'root'")["id"]


def test_the_last_administrator_cannot_be_deactivated_removed_or_demoted(world: World) -> None:
    root = admin_id(world)
    attempts = {
        "deactivate": lambda: world.auth.set_user_active(world.admin, root, active=False),
        "delete": lambda: world.auth.delete_user(world.admin, root),
        "demote": lambda: world.auth.set_user_role(world.admin, root, Role.OPERATOR, reauth_password=GOOD_LOGIN),
    }
    for attempt in attempts.values():
        with pytest.raises(AuthError) as caught:
            attempt()
        assert caught.value.code is AuthErrorCode.LAST_ADMINISTRATOR
    row = world.database.query_one("SELECT role, active FROM app_users WHERE id = ?", (root,))
    assert (row["role"], row["active"]) == ("administrator", 1)
    refused = [row["result"] for row in world.audit_rows() if "last_administrator" in row["result"]]
    assert len(refused) == len(attempts)


def test_with_a_second_active_administrator_the_first_can_go_and_the_remaining_one_is_the_last(world: World) -> None:
    second = world.add_user("second", "administrator")
    world.auth.set_user_active(world.admin, admin_id(world), active=False)
    with pytest.raises(AuthError) as caught:
        world.auth.delete_user(world.auth.login("second", GOOD_LOGIN, source_ip=IP).principal, second)
    assert caught.value.code is AuthErrorCode.LAST_ADMINISTRATOR


def test_an_inactive_administrator_does_not_count(world: World) -> None:
    second = world.add_user("second", "administrator")
    world.auth.set_user_active(world.admin, second, active=False)
    with pytest.raises(AuthError) as caught:
        world.auth.set_user_active(world.admin, admin_id(world), active=False)
    assert caught.value.code is AuthErrorCode.LAST_ADMINISTRATOR


def test_the_first_administrator_can_be_created_only_once(world: World) -> None:
    with pytest.raises(AuthError) as caught:
        world.auth.create_initial_administrator("second", GOOD_LOGIN)
    assert caught.value.code is AuthErrorCode.SETUP_DONE


# API keys (23.2 to 23.4)


def test_an_api_key_is_shown_once_and_only_its_hash_is_stored(world: World) -> None:
    created = world.auth.create_api_key(
        world.admin,
        Role.OPERATOR,
        label="ci",
        expires_at=world.clock() + timedelta(days=30),
        reauth_password=GOOD_LOGIN,
    )
    assert created.plaintext.startswith(API_KEY_PREFIX)
    stored = [tuple(row) for row in world.database.query_all("SELECT * FROM api_keys")]
    dump = repr(stored) + repr([tuple(row) for row in world.database.query_all("SELECT * FROM audit_log")])
    assert created.plaintext not in dump
    assert created.plaintext.removeprefix(API_KEY_PREFIX) not in dump
    listed = world.auth.list_api_keys(world.admin)
    assert [key["label"] for key in listed] == ["ci"]
    assert all("hash" not in key and created.plaintext not in repr(key) for key in listed)


def test_an_api_key_stores_role_expiry_and_last_use(world: World) -> None:
    expiry = world.clock() + timedelta(days=1)
    created = world.auth.create_api_key(world.admin, Role.READ_ONLY, expires_at=expiry, reauth_password=GOOD_LOGIN)
    [record] = world.auth.list_api_keys(world.admin)
    assert record["role"] == "read_only"
    assert record["expires_at"] == expiry.isoformat()
    assert record["last_used_at"] is None
    world.clock.advance(hours=1)
    principal = world.auth.authenticate_api_key(created.plaintext, source_ip=IP)
    assert principal is not None
    assert (principal.role, principal.kind) == (Role.READ_ONLY, "api_key")
    [used] = world.auth.list_api_keys(world.admin)
    assert used["last_used_at"] == world.clock().isoformat()


def test_an_api_key_authorizes_by_its_role(world: World) -> None:
    created = world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    principal = world.auth.authenticate_api_key(created.plaintext)
    assert principal is not None
    world.auth.require(principal.actor, PERMISSION_STAGE)
    with pytest.raises(PermissionDeniedError):
        world.auth.require(principal.actor, PERMISSION_APPLY)
    with pytest.raises(PermissionDeniedError):
        world.auth.list_users(principal)


def test_an_expired_deactivated_or_deleted_key_does_not_authenticate(world: World) -> None:
    short = world.auth.create_api_key(
        world.admin, Role.OPERATOR, expires_at=world.clock() + timedelta(hours=1), reauth_password=GOOD_LOGIN
    )
    off = world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    gone = world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    world.auth.update_api_key(world.admin, off.key_id, ApiKeyChange(active=False))
    world.auth.delete_api_key(world.admin, gone.key_id)
    assert world.auth.authenticate_api_key(short.plaintext) is not None
    world.clock.advance(hours=2)
    assert world.auth.authenticate_api_key(short.plaintext) is None
    assert world.auth.authenticate_api_key(off.plaintext) is None
    assert world.auth.authenticate_api_key(gone.plaintext) is None
    with pytest.raises(PermissionDeniedError):
        world.auth.require(Actor(f"apikey:{off.key_id}"), PERMISSION_STAGE)


@pytest.mark.parametrize("presented", [None, "", "dmsk_", "not-a-key", API_KEY_PREFIX + "x" * 43])
def test_a_malformed_or_unknown_key_does_not_authenticate(world: World, presented: str | None) -> None:
    world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert world.auth.authenticate_api_key(presented) is None


def test_a_key_without_expiry_can_be_given_one_and_back(world: World) -> None:
    created = world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    world.auth.update_api_key(
        world.admin,
        created.key_id,
        ApiKeyChange(expires_at=world.clock() + timedelta(days=1), label="renewed"),
        reauth_password=GOOD_LOGIN,
    )
    [record] = world.auth.list_api_keys(world.admin)
    assert (record["label"], record["expires_at"] is not None) == ("renewed", True)
    world.auth.update_api_key(world.admin, created.key_id, ApiKeyChange(clear_expiry=True), reauth_password=GOOD_LOGIN)
    assert world.auth.list_api_keys(world.admin)[0]["expires_at"] is None


@pytest.mark.parametrize("revive", ["extend", "clear"])
def test_reviving_an_expired_key_needs_reauthentication(world: World, revive: str) -> None:
    short = world.auth.create_api_key(
        world.admin, Role.OPERATOR, expires_at=world.clock() + timedelta(hours=1), reauth_password=GOOD_LOGIN
    )
    world.clock.advance(hours=2)
    later = world.clock() + timedelta(days=1)
    change = ApiKeyChange(expires_at=later) if revive == "extend" else ApiKeyChange(clear_expiry=True)
    with pytest.raises(AuthError) as caught:
        world.auth.update_api_key(world.admin, short.key_id, change)
    assert caught.value.code is AuthErrorCode.REAUTH_REQUIRED
    assert world.auth.authenticate_api_key(short.plaintext) is None


def test_a_permission_lost_after_the_first_check_stops_the_change(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    confirm = world.auth.reauthenticate

    def demote_meanwhile(principal: Principal, password: str | None, *, action: str, target: str | None) -> None:
        confirm(principal, password, action=action, target=target)
        world.database.execute("UPDATE app_users SET role = ? WHERE name = ?", (Role.READ_ONLY.value, principal.name))

    monkeypatch.setattr(world.auth, "reauthenticate", demote_meanwhile)
    with pytest.raises(PermissionDeniedError):
        world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert world.database.query_one("SELECT COUNT(*) AS n FROM api_keys")["n"] == 0
    assert ("apikey.create", "denied") in {(row["action"], row["result"]) for row in world.audit_rows()}


def test_the_listing_of_users_never_contains_a_hash(world: World) -> None:
    world.add_user("carol", "operator")
    users = world.auth.list_users(world.admin)
    assert {user["name"] for user in users} == {"root", "carol"}
    assert all("pwd_hash" not in user for user in users)


# state changes in one transaction (Requirements 23.9, 26.6)


def test_a_management_change_needs_no_change_set(world: World) -> None:
    world.add_user("carol", "operator")
    world.auth.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert world.database.query_one("SELECT COUNT(*) AS n FROM change_sets")["n"] == 0
    actions = {row["action"] for row in world.audit_rows()}
    assert {"user.create", "apikey.create"} <= actions


def test_a_failing_audit_write_rolls_the_change_back() -> None:
    world = build_world()
    failing = AuthService(world.database, FailingAudit(), AuthOptions(passwords=FAST), world.clock)
    before = snapshot(world)
    with pytest.raises(AuditWriteError):
        failing.create_user(world.admin, "carol", GOOD_LOGIN, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    with pytest.raises(AuditWriteError):
        failing.create_api_key(world.admin, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert snapshot(world) == before


def test_a_failing_audit_write_stops_a_login_without_a_session() -> None:
    world = build_world()
    failing = AuthService(world.database, FailingAudit(), AuthOptions(passwords=FAST), world.clock)
    sessions = world.database.query_one("SELECT COUNT(*) AS n FROM sessions")["n"]
    with pytest.raises(AuditWriteError):
        failing.login("root", GOOD_LOGIN, source_ip=IP)
    assert world.database.query_one("SELECT COUNT(*) AS n FROM sessions")["n"] == sessions


def test_a_duplicate_name_is_a_conflict_and_audited(world: World) -> None:
    world.add_user("carol", "operator")
    with pytest.raises(AuthError) as caught:
        world.auth.create_user(world.admin, "CAROL", GOOD_LOGIN, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert caught.value.code is AuthErrorCode.CONFLICT
    assert world.audit_rows("user.create")[-1]["result"] == "rejected: conflict"


@pytest.mark.parametrize("name", ["", " ", "a b", "x:y", "apikey:1", "system", "ANONYMOUS", "n" * 65, "a/b"])
def test_a_name_that_could_collide_with_an_actor_is_rejected(world: World, name: str) -> None:
    with pytest.raises(AuthError) as caught:
        world.auth.create_user(world.admin, name, GOOD_LOGIN, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert caught.value.code is AuthErrorCode.INVALID_INPUT


def test_the_session_lifetime_setting_applies_to_new_sessions(world: World) -> None:
    world.auth.set_session_lifetime(world.admin, 30, reauth_password=GOOD_LOGIN)
    result = world.auth.login("root", GOOD_LOGIN, source_ip=IP)
    assert result.expires_at - world.clock() == timedelta(minutes=30)
    for minutes in (4, 24 * 60 + 1):
        with pytest.raises(AuthError):
            world.auth.set_session_lifetime(world.admin, minutes, reauth_password=GOOD_LOGIN)


def test_the_stored_hash_is_never_written_to_the_audit_log(world: World) -> None:
    world.add_user("carol", "operator")
    stored = world.database.query_one("SELECT pwd_hash FROM app_users WHERE name = 'carol'")["pwd_hash"]
    dump = repr([tuple(row) for row in world.database.query_all("SELECT * FROM audit_log")])
    assert stored not in dump
    assert GOOD_LOGIN not in dump
