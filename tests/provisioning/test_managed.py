#!/usr/bin/env python3
#
# tests/provisioning/test_managed.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Model M2b in the first-start provisioning: managed directory, relative links and adopt-managed."""

from __future__ import annotations

import errno
import logging
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from app.adapters.formats import ACCOUNTS_FORMAT
from app.adapters.v17 import MANAGED_FILES
from app.config.volume import ManagedVolume
from app.provisioning import adopt, service
from app.provisioning.__main__ import EXIT_OK, EXIT_STATE, EXIT_STORAGE, main
from app.provisioning.adopt import BACKUP_DIR, adopt_managed
from app.provisioning.inputs import ProvisioningInputs
from app.provisioning.service import Outcome, ProvisioningError, StorageError, provision

if TYPE_CHECKING:
    from collections.abc import Callable

HOST = "mail.mail-test.org"
DOMAIN = "mail-test.org"
ACCOUNTS = "postfix-accounts.cf"
LEGACY = "old@old.example.test|{SHA512-CRYPT}$6$x$y\n"
PUBLIC_MODE = 0o644
BACKUP_MODE = 0o700


class _NoJournal:
    """A journal without a recorded manager write, as on the first start."""

    def last_known(self, *_args: object) -> str | None:
        return None

    def record_before(self, *_args: object) -> None:
        return None

    def record_after(self, *_args: object) -> None:
        return None

    def last_change_set(self, *_args: object) -> int | None:
        return None


@pytest.fixture
def dirs(tmp_path: Path) -> dict[str, Path]:
    result = {name: tmp_path / name for name in ("config", "tls", "secrets", "managed")}
    for directory in result.values():
        directory.mkdir()
    return result


def make_inputs(dirs: dict[str, Path]) -> ProvisioningInputs:
    return ProvisioningInputs(
        HOST, DOMAIN, "self-signed", dirs["config"], dirs["tls"], dirs["secrets"], managed_dir=dirs["managed"]
    )


def snapshot(*roots: Path) -> dict[str, tuple[str, int]]:
    result = {}
    for root in roots:
        for path in sorted(root.rglob("*")):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                kind = f"link:{path.readlink()}"
            else:
                kind = path.read_bytes().hex() if path.is_file() else "dir"
            result[str(path)] = (kind, stat.S_IMODE(info.st_mode))
    return result


def legacy_installation(dirs: dict[str, Path]) -> None:
    """Real files in the config root, as written by a bootstrap from before model M2b."""
    for name in MANAGED_FILES:
        (dirs["config"] / name).write_text(LEGACY if name == ACCOUNTS else "")


def test_a_fresh_start_writes_the_managed_files_and_links_the_config_root(dirs: dict[str, Path]) -> None:
    assert provision(make_inputs(dirs)) is Outcome.PROVISIONED
    entries = ACCOUNTS_FORMAT.parse((dirs["managed"] / ACCOUNTS).read_text()).entries
    assert [entry.address for entry in entries] == [f"postmaster@{DOMAIN}"]
    for name in MANAGED_FILES:
        assert (dirs["config"] / name).is_symlink()
        assert (dirs["config"] / name).readlink() == Path("managed") / name
        assert stat.S_IMODE((dirs["managed"] / name).stat().st_mode) == PUBLIC_MODE
        if name != ACCOUNTS:
            assert (dirs["managed"] / name).read_bytes() == b""
    assert (dirs["config"] / "managed").is_dir()
    assert not (dirs["managed"] / service.STAGING_DIR).exists()
    assert not (dirs["config"] / service.STAGING_DIR).exists()
    assert sorted(path.name for path in dirs["managed"].iterdir()) == sorted(MANAGED_FILES)


def test_the_manager_adopts_the_bootstrap_state_as_its_baseline_and_writes(dirs: dict[str, Path]) -> None:
    provision(make_inputs(dirs))
    volume = ManagedVolume(dirs["managed"], MANAGED_FILES, journal=_NoJournal())
    assert f"postmaster@{DOMAIN}" in volume.read(ACCOUNTS)
    with volume.change_set(1):
        volume.update(ACCOUNTS, lambda text: text + "later@mail-test.org|{SHA512-CRYPT}$6$s$h\n")
        volume.update("postfix-virtual.cf", lambda text: text + "info@mail-test.org later@mail-test.org\n")
    assert volume.external_changes() == []
    assert "later@mail-test.org" in (dirs["managed"] / ACCOUNTS).read_text()


def test_a_rerun_changes_nothing_and_a_manager_owned_managed_directory_is_not_a_failure(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    provision(make_inputs(dirs))
    before = snapshot(*dirs.values())
    real_open = os.open

    def unreadable(path: str | Path, *args: int, **kwargs: int) -> int:
        if Path(path).parent == dirs["managed"]:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(service.os, "open", unreadable)
    assert provision(make_inputs(dirs)) is Outcome.ALREADY_PROVISIONED
    assert snapshot(*dirs.values()) == before


def test_a_fresh_config_with_leftovers_in_the_managed_directory_stops_before_writing(dirs: dict[str, Path]) -> None:
    (dirs["managed"] / ACCOUNTS).write_text(LEGACY)
    before = snapshot(*dirs.values())
    with pytest.raises(ProvisioningError, match="already holds"):
        provision(make_inputs(dirs))
    assert snapshot(*dirs.values()) == before


def test_a_resume_installs_into_the_managed_directory(dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_install", lambda *_: (_ for _ in ()).throw(OSError(5, "I/O error")))
    with pytest.raises(StorageError):
        provision(make_inputs(dirs))
    assert (dirs["managed"] / service.STAGING_DIR / ACCOUNTS).is_file()
    monkeypatch.undo()
    assert provision(make_inputs(dirs)) is Outcome.RESUMED
    assert (dirs["config"] / ACCOUNTS).readlink() == Path("managed") / ACCOUNTS
    assert not (dirs["managed"] / service.STAGING_DIR).exists()


def test_an_existing_installation_stays_untouched_and_names_the_adopt_command(
    dirs: dict[str, Path], caplog: pytest.LogCaptureFixture
) -> None:
    legacy_installation(dirs)
    before = snapshot(*dirs.values())
    with caplog.at_level(logging.WARNING):
        assert provision(make_inputs(dirs)) is Outcome.EXISTING_INSTALLATION
    assert "adopt-managed" in caplog.text
    assert snapshot(*dirs.values()) == before


def test_an_installation_provisioned_before_model_m2b_is_verified_and_pointed_to_adopt(
    dirs: dict[str, Path], caplog: pytest.LogCaptureFixture
) -> None:
    provision(make_inputs(dirs))
    for name in MANAGED_FILES:
        (dirs["config"] / name).unlink()
        (dirs["config"] / name).write_bytes((dirs["managed"] / name).read_bytes())
        (dirs["managed"] / name).unlink()
    with caplog.at_level(logging.WARNING):
        assert provision(make_inputs(dirs)) is Outcome.ALREADY_PROVISIONED
    assert "adopt-managed" in caplog.text
    assert "no longer lists" not in caplog.text
    assert sorted(adopt_managed(dirs["config"], dirs["managed"]).moved) == sorted(MANAGED_FILES)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert provision(make_inputs(dirs)) is Outcome.ALREADY_PROVISIONED
    assert "adopt-managed" not in caplog.text


def test_adopt_moves_the_files_links_them_and_keeps_a_backup(dirs: dict[str, Path]) -> None:
    legacy_installation(dirs)
    (dirs["config"] / "postfix-virtual.cf").write_text("a@b.test c@d.test\n")
    (dirs["config"] / "postfix-regexp.cf").unlink()
    original = {
        name: (dirs["config"] / name).read_bytes() for name in MANAGED_FILES if (dirs["config"] / name).exists()
    }
    report = adopt_managed(dirs["config"], dirs["managed"])
    assert sorted(report.moved) == sorted(original)
    for name in MANAGED_FILES:
        assert (dirs["config"] / name).readlink() == Path("managed") / name
        assert stat.S_IMODE((dirs["managed"] / name).stat().st_mode) == PUBLIC_MODE
    assert (dirs["managed"] / ACCOUNTS).read_text() == LEGACY
    assert (dirs["managed"] / "postfix-regexp.cf").read_bytes() == b""
    assert report.backup is not None
    assert stat.S_IMODE(report.backup.stat().st_mode) == BACKUP_MODE
    assert {path.name: path.read_bytes() for path in report.backup.iterdir()} == original
    assert not list(dirs["config"].glob(".*.adopt.lnk"))


def test_adopt_is_idempotent(dirs: dict[str, Path]) -> None:
    legacy_installation(dirs)
    adopt_managed(dirs["config"], dirs["managed"])
    before = snapshot(*dirs.values())
    report = adopt_managed(dirs["config"], dirs["managed"])
    assert (report.moved, report.linked, sorted(report.unchanged)) == ([], [], sorted(MANAGED_FILES))
    assert snapshot(*dirs.values()) == before
    assert len(list((dirs["config"] / BACKUP_DIR).iterdir())) == 1


def test_adopt_resumes_after_an_interrupted_run(dirs: dict[str, Path]) -> None:
    legacy_installation(dirs)
    (dirs["managed"] / ACCOUNTS).write_text(LEGACY)
    report = adopt_managed(dirs["config"], dirs["managed"])
    assert ACCOUNTS in report.moved
    assert (dirs["config"] / ACCOUNTS).is_symlink()


def test_adopt_hands_the_files_to_the_manager_user(dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    legacy_installation(dirs)
    calls: list[tuple[str, int, int]] = []
    monkeypatch.setattr(adopt.os, "chown", lambda path, uid, gid: calls.append((Path(path).name, uid, gid)))
    adopt_managed(dirs["config"], dirs["managed"], owner=(10001, 10001))
    assert sorted(calls) == sorted((name, 10001, 10001) for name in MANAGED_FILES)


def _symlink_elsewhere(dirs: dict[str, Path]) -> None:
    (dirs["config"] / "postfix-virtual.cf").unlink()
    (dirs["config"] / "postfix-virtual.cf").symlink_to("/etc/passwd")


def _managed_symlink(dirs: dict[str, Path]) -> None:
    (dirs["managed"] / ACCOUNTS).symlink_to("/etc/passwd")


def _managed_directory_in_the_way(dirs: dict[str, Path]) -> None:
    (dirs["managed"] / "postfix-regexp.cf").mkdir()


def _hard_link(dirs: dict[str, Path]) -> None:
    os.link(dirs["config"] / "dovecot-quotas.cf", dirs["config"] / "quotas-twin")


def _other_content(dirs: dict[str, Path]) -> None:
    (dirs["managed"] / ACCOUNTS).write_text("other@else.test|{SHA512-CRYPT}$6$x$y\n")


def _link_without_file(dirs: dict[str, Path]) -> None:
    (dirs["config"] / "postfix-regexp.cf").unlink()
    (dirs["config"] / "postfix-regexp.cf").symlink_to("managed/postfix-regexp.cf")


@pytest.mark.parametrize(
    "setup",
    [
        _symlink_elsewhere,
        _managed_symlink,
        _managed_directory_in_the_way,
        _hard_link,
        _other_content,
        _link_without_file,
    ],
)
def test_adopt_refuses_unsafe_entries_before_changing_anything(
    dirs: dict[str, Path], setup: Callable[[dict[str, Path]], None]
) -> None:
    legacy_installation(dirs)
    setup(dirs)
    before = snapshot(*dirs.values())
    with pytest.raises(ProvisioningError, match="Nothing was changed"):
        adopt_managed(dirs["config"], dirs["managed"])
    assert snapshot(*dirs.values()) == before


def test_adopt_names_the_missing_permission_of_the_managed_directory(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_installation(dirs)
    before = snapshot(*dirs.values())
    monkeypatch.setattr(adopt.os, "access", lambda *_a, **_k: False)
    with pytest.raises(StorageError, match="DAC_OVERRIDE"):
        adopt_managed(dirs["config"], dirs["managed"])
    assert snapshot(*dirs.values()) == before


def test_the_adopt_command_maps_results_to_exit_codes(dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_MANAGER_BOOTSTRAP_CONFIG_DIR", str(dirs["config"]))
    monkeypatch.setenv("DMS_MANAGER_BOOTSTRAP_MANAGED_DIR", str(dirs["managed"]))
    monkeypatch.setattr(adopt.os, "chown", lambda *_a, **_k: None)
    legacy_installation(dirs)
    assert main(["adopt-managed"]) == EXIT_OK
    assert (dirs["config"] / ACCOUNTS).is_symlink()
    assert main(["adopt-managed"]) == EXIT_OK
    _symlink_elsewhere(dirs)
    assert main(["adopt-managed"]) == EXIT_STATE
    monkeypatch.setenv("DMS_MANAGER_BOOTSTRAP_MANAGED_DIR", str(dirs["managed"] / "missing"))
    assert main(["adopt-managed"]) == EXIT_STORAGE
