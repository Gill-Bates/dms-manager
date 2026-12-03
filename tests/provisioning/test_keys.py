#!/usr/bin/env python3
#
# tests/provisioning/test_keys.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""First-start generation of the session and backup key (Requirements 27.2, 27.4, 27.5, decision D5)."""

from __future__ import annotations

import logging
import os
import secrets
import stat
from pathlib import Path

import pytest

from app.provisioning import keys
from app.provisioning.__main__ import EXIT_OK, EXIT_STATE, main
from app.provisioning.keys import (
    BACKUP_KEY_FILE,
    MARKER_FILE,
    SESSION_KEY_FILE,
    KeysInvalidError,
    KeysMissingError,
    installation_is_new,
    provision_keys,
)
from app.security.crypto import KEY_FILE_ENV, generate_key_text, load_keyring
from app.startup import MIN_SESSION_KEY_LENGTH, load_session_key

OWNER_ONLY = 0o400
KEY_HANDOVER_CALL = 2
UID = os.getuid()
GID = os.getgid()


@pytest.fixture
def secrets_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "manager-secrets"
    directory.mkdir()
    return directory


def generate(directory: Path, *, fresh: bool) -> list[str]:
    return provision_keys(directory, fresh=fresh, uid=UID, gid=GID)


SESSION_TEXT = "operator-chosen-session-key-0123456789abcdef\n"


def place_key(directory: Path, name: str, text: str, mode: int = OWNER_ONLY) -> Path:
    path = directory / name
    path.unlink(missing_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def place_valid_keys(directory: Path) -> dict[str, bytes]:
    place_key(directory, SESSION_KEY_FILE, SESSION_TEXT)
    place_key(directory, BACKUP_KEY_FILE, generate_key_text() + "\n")
    return {p.name: p.read_bytes() for p in directory.iterdir()}


def test_empty_fresh_installation_gets_both_keys_the_manager_accepts(secrets_dir: Path) -> None:
    assert sorted(generate(secrets_dir, fresh=True)) == [BACKUP_KEY_FILE, SESSION_KEY_FILE]
    for name in (SESSION_KEY_FILE, BACKUP_KEY_FILE):
        assert stat.S_IMODE((secrets_dir / name).stat().st_mode) == OWNER_ONLY
    session = load_session_key({"DMS_MANAGER_SESSION_KEY_FILE": str(secrets_dir / SESSION_KEY_FILE)})
    ring = load_keyring({"DMS_MANAGER_BACKUP_KEY_FILE": str(secrets_dir / BACKUP_KEY_FILE)})
    assert len(session) >= MIN_SESSION_KEY_LENGTH
    assert ring.active.key_id
    assert (secrets_dir / SESSION_KEY_FILE).read_bytes() != (secrets_dir / BACKUP_KEY_FILE).read_bytes()
    assert not (secrets_dir / MARKER_FILE).exists()


def test_rerun_keeps_every_byte_and_creates_nothing(secrets_dir: Path) -> None:
    generate(secrets_dir, fresh=True)
    before = {p.name: p.read_bytes() for p in secrets_dir.iterdir()}
    assert generate(secrets_dir, fresh=False) == []
    assert generate(secrets_dir, fresh=True) == []
    assert {p.name: p.read_bytes() for p in secrets_dir.iterdir()} == before


def test_existing_valid_keys_are_never_overwritten(secrets_dir: Path) -> None:
    before = place_valid_keys(secrets_dir)
    assert generate(secrets_dir, fresh=True) == []
    assert {p.name: p.read_bytes() for p in secrets_dir.iterdir()} == before


@pytest.mark.parametrize("name", [SESSION_KEY_FILE, BACKUP_KEY_FILE])
@pytest.mark.parametrize("content", ["", "\n", "short\n", "not base64 at all !!\n", "aGVsbG8=\n"])
def test_an_empty_or_corrupt_existing_key_is_refused_and_left_alone(secrets_dir: Path, name: str, content: str) -> None:
    place_valid_keys(secrets_dir)
    place_key(secrets_dir, name, content)
    before = {p.name: p.read_bytes() for p in secrets_dir.iterdir()}
    with pytest.raises(KeysInvalidError, match=rf"{name}.*recovery copy"):
        generate(secrets_dir, fresh=True)
    assert {p.name: p.read_bytes() for p in secrets_dir.iterdir()} == before


@pytest.mark.parametrize("mode", [0o200, 0o000])
def test_an_existing_key_the_manager_cannot_read_is_refused(secrets_dir: Path, mode: int) -> None:
    before = place_valid_keys(secrets_dir)
    (secrets_dir / SESSION_KEY_FILE).chmod(mode)
    with pytest.raises(KeysInvalidError, match=rf"{SESSION_KEY_FILE}.*unreadable"):
        generate(secrets_dir, fresh=False)
    (secrets_dir / SESSION_KEY_FILE).chmod(OWNER_ONLY)
    assert {p.name: p.read_bytes() for p in secrets_dir.iterdir()} == before


def test_a_key_the_job_may_not_read_but_the_manager_owns_gives_no_unusable_warning(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # The job runs as root with only CAP_CHOWN: it cannot open a 0600 file of uid 10001, which is no defect of the key.
    before = place_valid_keys(secrets_dir)
    monkeypatch.setattr(keys.os, "access", lambda *_a, **_k: False)
    with caplog.at_level("WARNING"):
        assert generate(secrets_dir, fresh=False) == []
    assert "unusable" not in caplog.text
    assert {p.name: p.read_bytes() for p in secrets_dir.iterdir()} == before


@pytest.mark.parametrize("mode", [0o400, 0o440, 0o600])
def test_existing_keys_with_an_accepted_mode_stay_valid(secrets_dir: Path, mode: int) -> None:
    before = place_valid_keys(secrets_dir)
    for name in (SESSION_KEY_FILE, BACKUP_KEY_FILE):
        (secrets_dir / name).chmod(mode)
    assert generate(secrets_dir, fresh=False) == []
    assert {p.name: p.read_bytes() for p in secrets_dir.iterdir()} == before


@pytest.mark.parametrize("name", [SESSION_KEY_FILE, BACKUP_KEY_FILE])
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660, 0o666, 0o640 | stat.S_ISUID, 0o700, 0o500])
def test_an_existing_key_with_an_unsafe_mode_is_refused_with_a_recovery_hint_and_left_alone(
    secrets_dir: Path, name: str, mode: int
) -> None:
    before = place_valid_keys(secrets_dir)
    (secrets_dir / name).chmod(mode)
    recorded = snapshot(secrets_dir)
    with pytest.raises(KeysInvalidError, match=rf"{name}.*unsafe permissions.*chmod 0400 .*{name}.*rotate"):
        generate(secrets_dir, fresh=True)
    assert snapshot(secrets_dir) == recorded
    assert {p.name: p.read_bytes() for p in secrets_dir.iterdir()} == before


def test_a_key_of_a_foreign_owner_is_refused_even_with_an_accepted_mode(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place_valid_keys(secrets_dir)
    foreign = os.stat_result((stat.S_IFREG | 0o440, 1, 1, 1, UID + 1, GID, 1, 0, 0, 0))
    monkeypatch.setattr(keys.os, "lstat", lambda _path: foreign)
    with pytest.raises(KeysInvalidError, match=rf"unsafe permissions.*owner {UID + 1}"):
        generate(secrets_dir, fresh=False)


def test_a_group_readable_key_of_a_foreign_group_is_refused_and_left_alone(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place_valid_keys(secrets_dir)
    recorded = snapshot(secrets_dir)
    foreign_group = os.stat_result((stat.S_IFREG | 0o440, 1, 1, 1, UID, GID + 1, 1, 0, 0, 0))
    monkeypatch.setattr(keys.os, "lstat", lambda _path: foreign_group)
    with pytest.raises(KeysInvalidError, match=rf"unsafe permissions.*group {GID + 1}"):
        generate(secrets_dir, fresh=False)
    monkeypatch.undo()
    assert snapshot(secrets_dir) == recorded


def write_like_the_first_provisioning(path: Path, text: str) -> None:
    # The first version created each key with O_EXCL, mode 0400 and "<token>\n" as ASCII.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, OWNER_ONLY)
    with os.fdopen(descriptor, "wb") as stream:
        os.fchmod(stream.fileno(), OWNER_ONLY)
        stream.write((text + "\n").encode("ascii"))


def snapshot(directory: Path) -> dict[str, tuple[bytes, int, int, int, int, int]]:
    result = {}
    for path in directory.iterdir():
        info = path.stat()
        owner = (info.st_uid, info.st_gid, info.st_ino, info.st_mtime_ns)
        result[path.name] = (path.read_bytes(), stat.S_IMODE(info.st_mode), *owner)
    return result


def test_keys_written_by_the_first_provisioning_version_pass_unchanged(secrets_dir: Path) -> None:
    write_like_the_first_provisioning(secrets_dir / SESSION_KEY_FILE, secrets.token_urlsafe(48))
    write_like_the_first_provisioning(secrets_dir / BACKUP_KEY_FILE, generate_key_text())
    before = snapshot(secrets_dir)
    assert generate(secrets_dir, fresh=False) == []
    assert snapshot(secrets_dir) == before
    assert {name: values[1] for name, values in before.items()} == dict.fromkeys(before, OWNER_ONLY)
    load_session_key({"DMS_MANAGER_SESSION_KEY_FILE": str(secrets_dir / SESSION_KEY_FILE)})
    load_keyring({KEY_FILE_ENV: str(secrets_dir / BACKUP_KEY_FILE)})


def test_a_key_only_another_owner_can_read_is_refused(secrets_dir: Path) -> None:
    place_valid_keys(secrets_dir)
    with pytest.raises(KeysInvalidError, match=rf"{SESSION_KEY_FILE}.*unreadable"):
        provision_keys(secrets_dir, fresh=False, uid=UID + 1, gid=GID + 1)


def test_a_failed_handover_withdraws_the_published_key_and_a_rerun_completes(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = keys.os.fchown
    calls: list[int] = []

    def failing(descriptor: int, uid: int, gid: int) -> None:
        calls.append(descriptor)
        if len(calls) == KEY_HANDOVER_CALL:
            raise PermissionError(1, "Operation not permitted")
        real(descriptor, uid, gid)

    monkeypatch.setattr(keys.os, "fchown", failing)
    with pytest.raises(keys.StorageError, match=SESSION_KEY_FILE):
        generate(secrets_dir, fresh=True)
    assert sorted(p.name for p in secrets_dir.iterdir()) == [MARKER_FILE]
    monkeypatch.setattr(keys.os, "fchown", real)
    assert sorted(generate(secrets_dir, fresh=False)) == [BACKUP_KEY_FILE, SESSION_KEY_FILE]
    assert not (secrets_dir / MARKER_FILE).exists()


def test_a_failed_handover_never_removes_a_foreign_key_at_the_target(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = secrets_dir / SESSION_KEY_FILE
    real = keys.os.fchown
    calls: list[int] = []

    def swapping(descriptor: int, uid: int, gid: int) -> None:
        calls.append(descriptor)
        if len(calls) != KEY_HANDOVER_CALL:
            real(descriptor, uid, gid)
            return
        target.unlink()
        target.write_text("foreign\n")
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(keys.os, "fchown", swapping)
    with pytest.raises(keys.StorageError):
        generate(secrets_dir, fresh=True)
    assert target.read_text() == "foreign\n"
    assert not [p for p in secrets_dir.iterdir() if p.name.endswith(".tmp")]


def test_a_key_appearing_during_generation_is_not_replaced(secrets_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = keys.secrets.token_urlsafe

    def racing(size: int) -> str:
        (secrets_dir / SESSION_KEY_FILE).write_text("written-by-someone-else-0123456789abcdef\n")
        return original(size)

    monkeypatch.setattr(keys.secrets, "token_urlsafe", racing)
    generate(secrets_dir, fresh=True)
    assert (secrets_dir / SESSION_KEY_FILE).read_text() == "written-by-someone-else-0123456789abcdef\n"
    assert not [p for p in secrets_dir.iterdir() if p.name.endswith(".tmp")]


def test_interrupted_first_start_resumes_without_replacing_the_first_key(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = keys.generate_key_text
    monkeypatch.setattr(keys, "generate_key_text", lambda: (_ for _ in ()).throw(OSError("interrupted")))
    with pytest.raises(OSError, match="interrupted"):
        generate(secrets_dir, fresh=True)
    first = (secrets_dir / SESSION_KEY_FILE).read_bytes()
    assert (secrets_dir / MARKER_FILE).exists()
    monkeypatch.setattr(keys, "generate_key_text", original)
    # The resume must not need a new proof of a fresh installation: the data directories are in use by now.
    assert generate(secrets_dir, fresh=False) == [BACKUP_KEY_FILE]
    assert (secrets_dir / SESSION_KEY_FILE).read_bytes() == first
    assert not (secrets_dir / MARKER_FILE).exists()


def test_existing_installation_without_keys_gets_none_and_is_refused(secrets_dir: Path) -> None:
    with pytest.raises(KeysMissingError, match="existing installation"):
        generate(secrets_dir, fresh=False)
    assert list(secrets_dir.iterdir()) == []


def test_a_key_lost_on_a_completed_installation_is_not_recreated(secrets_dir: Path) -> None:
    generate(secrets_dir, fresh=True)
    (secrets_dir / BACKUP_KEY_FILE).unlink()
    with pytest.raises(KeysMissingError, match=BACKUP_KEY_FILE):
        generate(secrets_dir, fresh=False)
    assert not (secrets_dir / BACKUP_KEY_FILE).exists()


def test_a_symbolic_link_in_place_of_a_key_is_refused(secrets_dir: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.write_text("x")
    (secrets_dir / SESSION_KEY_FILE).symlink_to(target)
    with pytest.raises(keys.StorageError, match="symbolic link"):
        generate(secrets_dir, fresh=True)
    assert target.read_text() == "x"


def test_new_installation_needs_missing_or_empty_readable_directories(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    used = tmp_path / "used"
    used.mkdir()
    (used / "manager.sqlite").write_text("")
    assert installation_is_new([tmp_path / "missing", empty])
    assert not installation_is_new([empty, used])
    link = tmp_path / "link"
    link.symlink_to(empty)
    assert not installation_is_new([link])


def test_an_unreadable_directory_is_no_proof_of_a_new_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()

    def denied(_path: object) -> object:
        raise PermissionError

    monkeypatch.setattr(keys.os, "scandir", denied)
    assert not installation_is_new([locked])


def test_provision_logs_names_but_never_the_key_values(secrets_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    generate(secrets_dir, fresh=True)
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert SESSION_KEY_FILE in text
    for name in (SESSION_KEY_FILE, BACKUP_KEY_FILE):
        assert (secrets_dir / name).read_text().strip() not in text


def test_cli_main_keeps_a_cli_error_code_for_an_existing_installation(
    secrets_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    used = tmp_path / "data"
    used.mkdir()
    (used / "manager.sqlite").write_text("")
    monkeypatch.setenv("DMS_MANAGER_OWNED_DIRS", str(used))
    assert main(["keys", "--directory", str(secrets_dir)]) == EXIT_STATE
    assert list(secrets_dir.iterdir()) == []


def test_cli_main_generates_for_a_new_installation(
    secrets_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fresh = tmp_path / "fresh-data"
    monkeypatch.setenv("DMS_MANAGER_OWNED_DIRS", str(fresh))
    assert main(["keys", "--directory", str(secrets_dir)]) == EXIT_OK
    assert (secrets_dir / SESSION_KEY_FILE).is_file()


@pytest.mark.parametrize("owned", ["fresh", "used"])
def test_cli_never_replaces_existing_keys(
    secrets_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owned: str
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    if owned == "used":
        (data / "manager.sqlite").write_text("")
    monkeypatch.setenv("DMS_MANAGER_OWNED_DIRS", str(data))
    before = place_valid_keys(secrets_dir)
    assert main(["keys", "--directory", str(secrets_dir)]) == EXIT_OK
    assert {p.name: p.read_bytes() for p in secrets_dir.iterdir()} == before
