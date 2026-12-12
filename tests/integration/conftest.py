#!/usr/bin/env python3
#
# tests/integration/conftest.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shares the throwaway DMS stack fixture of test_dms_adapter.py with the other real-image test modules."""

import dataclasses
import hashlib
import os
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from test_dms_adapter import _privileged, stack

from app.adapters import registry
from app.adapters.v17 import QUOTAS_FILE
from app.config import inplace
from app.config.volume import ManagedInstaller
from tests.fake_installer import fake_installer

__all__ = ["stack"]


def _root_like_installer(managed: Path) -> ManagedInstaller:
    """Under a non-root runner the root-owned quota file is rewritten in place through sudo, as the executor does."""
    installer = fake_installer(managed)
    if os.geteuid() == 0:
        return installer

    def install(name: str) -> Mapping[str, Any]:
        if name != QUOTAS_FILE:
            return installer.install(name)
        staged = installer.staging / name
        data = staged.read_bytes()
        inplace.validate_content(name, data)
        _privileged("cp", str(staged), str(managed / name))
        staged.unlink()
        return {"sha256": hashlib.sha256(data).hexdigest()}

    return dataclasses.replace(installer, install=install)


@pytest.fixture(autouse=True)
def _managed_files_through_fake_installer(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """These tests have no executor; managed files reach the real DMS mount through the test installer."""
    if "stack" in request.fixturenames:
        managed = request.getfixturevalue("stack").managed
    elif "quota_stack" in request.fixturenames:
        managed = request.getfixturevalue("quota_stack")[0].managed
    else:
        yield
        return
    monkeypatch.setattr(
        registry.ManagedInstaller, "from_link", classmethod(lambda _cls, _link, _names: _root_like_installer(managed))
    )
    yield
