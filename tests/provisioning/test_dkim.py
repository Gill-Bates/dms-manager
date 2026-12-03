#!/usr/bin/env python3
#
# tests/provisioning/test_dkim.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DKIM selector map: root-owned map behind a link, idempotent, never replacing foreign entries."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest

from app.provisioning import dkim as dkim_module
from app.provisioning.dkim import (
    LINK_TARGET,
    MAP_NAME,
    DkimProvisioningError,
    MapOutcome,
    provision_selector_map,
)

_MAP_MODE = 0o644


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path]:
    config, managed = tmp_path / "config", tmp_path / "config" / "managed"
    managed.mkdir(parents=True)
    managed.chmod(0o1775)
    return config, managed


def test_map_and_link_are_created_once_and_resolve(roots: tuple[Path, Path]) -> None:
    config, managed = roots
    assert provision_selector_map(managed, config) is MapOutcome.CREATED
    map_file = managed / "rspamd" / MAP_NAME
    info = map_file.stat()
    assert stat.S_IMODE(info.st_mode) == _MAP_MODE
    assert info.st_uid == os.geteuid()
    assert stat.S_IMODE((managed / "rspamd").stat().st_mode) & 0o022 == 0
    assert str((config / "rspamd" / MAP_NAME).readlink()) == LINK_TARGET
    assert (config / "rspamd" / MAP_NAME).resolve() == map_file.resolve()
    assert not [path for path in (managed / "rspamd").iterdir() if path.name.endswith(".tmp")]

    map_file.write_text("example.org mail\n")
    assert provision_selector_map(managed, config) is MapOutcome.VERIFIED
    assert map_file.read_text() == "example.org mail\n"


@pytest.mark.parametrize("kind", ["file", "other-link"])
def test_foreign_entry_in_the_config_root_stays_unchanged(roots: tuple[Path, Path], kind: str) -> None:
    config, managed = roots
    (config / "rspamd").mkdir()
    entry = config / "rspamd" / MAP_NAME
    if kind == "file":
        entry.write_text("operator.org dkim\n")
    else:
        entry.symlink_to("/etc/operator.map")
    assert provision_selector_map(managed, config) is MapOutcome.FOREIGN
    assert not (managed / "rspamd").exists()
    if kind == "file":
        assert entry.read_text() == "operator.org dkim\n"
    else:
        assert str(entry.readlink()) == "/etc/operator.map"


def test_unsafe_managed_subdir_or_map_is_refused_without_a_link(roots: tuple[Path, Path], tmp_path: Path) -> None:
    config, managed = roots
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (managed / "rspamd").symlink_to(elsewhere)
    with pytest.raises(DkimProvisioningError):
        provision_selector_map(managed, config)
    assert not any(elsewhere.iterdir())

    (managed / "rspamd").unlink()
    (managed / "rspamd").mkdir(mode=0o755)
    (managed / "rspamd").chmod(0o775)
    with pytest.raises(DkimProvisioningError):
        provision_selector_map(managed, config)

    (managed / "rspamd").chmod(0o755)
    (managed / "rspamd" / MAP_NAME).symlink_to("/etc/passwd")
    with pytest.raises(DkimProvisioningError):
        provision_selector_map(managed, config)
    assert not (config / "rspamd" / MAP_NAME).is_symlink()


def test_failed_fchmod_leaves_no_map_and_no_temporary_file(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config, managed = roots

    def refuse(*_: object) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(dkim_module.os, "fchmod", refuse)
    with pytest.raises(DkimProvisioningError, match="could not be created"):
        provision_selector_map(managed, config)
    monkeypatch.undo()
    assert list((managed / "rspamd").iterdir()) == []
    assert not (config / "rspamd" / MAP_NAME).is_symlink()


def test_a_concurrently_created_map_is_checked_not_replaced(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config, managed = roots
    real_link = os.link

    def race(source: str, target: str, **kwargs: Any) -> None:
        if target == MAP_NAME:
            (managed / "rspamd" / MAP_NAME).write_text("raced.org mail\n")
            (managed / "rspamd" / MAP_NAME).chmod(_MAP_MODE)
        real_link(source, target, **kwargs)

    monkeypatch.setattr(dkim_module.os, "link", race)
    assert provision_selector_map(managed, config) is MapOutcome.CREATED
    monkeypatch.undo()
    assert (managed / "rspamd" / MAP_NAME).read_text() == "raced.org mail\n"
    assert [path.name for path in (managed / "rspamd").iterdir()] == [MAP_NAME]

    (managed / "rspamd" / MAP_NAME).unlink()

    def unsafe_race(source: str, target: str, **kwargs: Any) -> None:
        if target == MAP_NAME:
            (managed / "rspamd" / MAP_NAME).write_text("raced.org mail\n")
            (managed / "rspamd" / MAP_NAME).chmod(0o666)
        real_link(source, target, **kwargs)

    monkeypatch.setattr(dkim_module.os, "link", unsafe_race)
    with pytest.raises(DkimProvisioningError, match="left as it is"):
        provision_selector_map(managed, config)
    monkeypatch.undo()
    assert (managed / "rspamd" / MAP_NAME).read_text() == "raced.org mail\n"
