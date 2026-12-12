#!/usr/bin/env python3
#
# tests/integration/conftest.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shares the throwaway DMS stack fixture of test_dms_adapter.py with the other real-image test modules."""

from collections.abc import Iterator

import pytest
from test_dms_adapter import stack

from app.adapters import registry
from tests.fake_installer import fake_installer

__all__ = ["stack"]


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
        registry.ManagedInstaller, "from_link", classmethod(lambda _cls, _link, _names: fake_installer(managed))
    )
    yield
