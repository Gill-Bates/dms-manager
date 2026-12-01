#!/usr/bin/env python3
#
# tests/tools/test_list_licenses.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""tools/list_licenses.py: the runtime closure follows markers and extras and never hides a missing dependency."""

from __future__ import annotations

from importlib import metadata

import list_licenses
import pytest
from packaging.requirements import Requirement


class _Dist:
    def __init__(self, requires: list[str]) -> None:
        self.requires = requires


def _install(monkeypatch: pytest.MonkeyPatch, installed: dict[str, list[str]]) -> None:
    def distribution(name: str) -> _Dist:
        if name not in installed:
            raise metadata.PackageNotFoundError(name)
        return _Dist(installed[name])

    monkeypatch.setattr(list_licenses.metadata, "distribution", distribution)


def test_a_missing_required_transitive_dependency_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, {"app": ["lib>=1"]})
    with pytest.raises(metadata.PackageNotFoundError):
        list_licenses.runtime_closure([Requirement("app")])


def test_extras_and_markers_decide_what_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    requires = ["opt; extra == 'fast'", "never; python_version < '3'"]
    _install(monkeypatch, {"app": requires, "opt": []})
    assert set(list_licenses.runtime_closure([Requirement("app")])) == {"app"}
    assert set(list_licenses.runtime_closure([Requirement("app[fast]")])) == {"app", "opt"}
