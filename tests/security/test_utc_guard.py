#!/usr/bin/env python3
#
# tests/security/test_utc_guard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Guard: application code must stay timezone-aware UTC (no naive or local time)."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"

NAIVE_CALLS = {"utcnow", "utcfromtimestamp", "today", "localtime", "tzset", "ctime", "asctime"}
AWARE_ONLY = {"now", "fromtimestamp"}


def _is_datetime(node: ast.expr) -> bool:
    return isinstance(node, ast.Name) and node.id == "datetime"


def _violations(path: Path) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        name = node.func.attr
        where = f"{path.relative_to(APP.parent)}:{node.lineno} {name}()"
        if name in NAIVE_CALLS or (
            name in AWARE_ONLY
            and _is_datetime(node.func.value)
            and len(node.args) + len(node.keywords) < (2 if name == "fromtimestamp" else 1)
        ):
            found.append(where)
    return found


def test_app_code_uses_aware_utc_only() -> None:
    violations = [v for path in sorted(APP.rglob("*.py")) for v in _violations(path)]
    assert violations == []
