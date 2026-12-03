#!/usr/bin/env python3
#
# tests/security/test_utc_guard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Guard: application code must stay timezone-aware UTC (no naive or local time)."""

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"

NAIVE_CALLS = {"utcnow", "utcfromtimestamp", "today", "localtime", "tzset", "ctime", "asctime"}
AWARE_ONLY = {"now", "fromtimestamp"}


def _import_names(tree: ast.Module) -> tuple[set[str], set[str], set[str], set[str]]:
    datetime_modules = {"datetime"}
    datetime_classes = {"datetime"}
    utc_values = {"UTC"}
    timezones = {"timezone"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            datetime_modules.update(
                alias.asname or alias.name.partition(".")[0] for alias in node.names if alias.name == "datetime"
            )
        elif isinstance(node, ast.ImportFrom) and node.module == "datetime":
            for alias in node.names:
                imported_name = alias.asname or alias.name
                if alias.name == "datetime":
                    datetime_classes.add(imported_name)
                elif alias.name == "UTC":
                    utc_values.add(imported_name)
                elif alias.name == "timezone":
                    timezones.add(imported_name)
    return datetime_modules, datetime_classes, utc_values, timezones


def _is_datetime_call_target(node: ast.expr, modules: set[str], classes: set[str]) -> bool:
    return (isinstance(node, ast.Name) and node.id in classes) or (
        isinstance(node, ast.Attribute)
        and node.attr == "datetime"
        and isinstance(node.value, ast.Name)
        and node.value.id in modules
    )


def _is_utc(node: ast.expr, modules: set[str], values: set[str], timezones: set[str]) -> bool:
    if isinstance(node, ast.Name) and node.id in values:
        return True
    if not isinstance(node, ast.Attribute):
        return False
    if node.attr == "UTC" and isinstance(node.value, ast.Name) and node.value.id in modules:
        return True
    return node.attr == "utc" and (
        (isinstance(node.value, ast.Name) and node.value.id in timezones)
        or (
            isinstance(node.value, ast.Attribute)
            and node.value.attr == "timezone"
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id in modules
        )
    )


def _timezone_argument(call: ast.Call, name: str) -> ast.expr | None:
    position = 1 if name == "fromtimestamp" else 0
    if len(call.args) > position:
        return call.args[position]
    return next((keyword.value for keyword in call.keywords if keyword.arg == "tz"), None)


def _violations(source: str, path: str) -> list[str]:
    found: list[str] = []
    tree = ast.parse(source)
    modules, classes, utc_values, timezones = _import_names(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        name = node.func.attr
        where = f"{path}:{node.lineno} {name}()"
        if name in NAIVE_CALLS:
            found.append(where)
        elif name in AWARE_ONLY and _is_datetime_call_target(node.func.value, modules, classes):
            timezone = _timezone_argument(node, name)
            if timezone is None or not _is_utc(timezone, modules, utc_values, timezones):
                found.append(where)
    return found


def test_app_code_uses_aware_utc_only() -> None:
    violations = [
        violation
        for path in sorted(APP.rglob("*.py"))
        for violation in _violations(path.read_text(encoding="utf-8"), str(path.relative_to(APP.parent)))
    ]
    assert violations == []


@pytest.mark.parametrize(
    "source",
    [
        "import datetime as dt\ndt.datetime.now()",
        "from datetime import datetime as DateTime\nDateTime.now(tz=None)",
        "import datetime as dt\ndt.datetime.fromtimestamp(0, tz=None)",
        "from datetime import datetime as DateTime\nDateTime.now(ZoneInfo('Europe/Berlin'))",
    ],
)
def test_non_utc_datetime_aliases_are_rejected(source: str) -> None:
    assert _violations(source, "sample.py")


@pytest.mark.parametrize(
    "source",
    [
        "from datetime import UTC, datetime\ndatetime.now(UTC)",
        "import datetime as dt\ndt.datetime.fromtimestamp(0, dt.UTC)",
        "from datetime import datetime as DateTime, timezone as tz\nDateTime.now(tz.utc)",
    ],
)
def test_utc_datetime_aliases_are_accepted(source: str) -> None:
    assert _violations(source, "sample.py") == []
