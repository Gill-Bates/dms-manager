#!/usr/bin/env python3
#
# tests/tools/test_browser_fixture_usage.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Every regular browser spec takes `test` from the shared diagnostics fixture."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

BROWSER_DIR = Path(__file__).resolve().parents[1] / "layout" / "browser"
# The login setup runs before the diagnostics matter and must stay on the plain Playwright `test`.
SETUP_FILES = {"auth.setup.mjs"}
COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.DOTALL)
# `test` is bound directly, or as `test as <alias>` that the file rebinds via `const test = <alias>.extend(`.
BINDS_TEST = r"(?:[^}]*[,\s])?test\s*(?=[,}])"
ALIASED_TEST = r"\{[^}]*\btest\s+as\s+(\w+)[^}]*\}"


def _imports_test_from(source: str, module: str) -> bool:
    active = COMMENT.sub("", source)
    tail = rf"""\s*from\s*["']{re.escape(module)}["']"""
    if re.search(rf"import\s*\{{{BINDS_TEST}[^}}]*\}}{tail}", active):
        return True
    return any(
        re.search(rf"\bconst\s+test\s*=\s*{match.group(1)}\.extend\(", active)
        for match in re.finditer(rf"import\s*{ALIASED_TEST}{tail}", active)
    )


SPECS = sorted(BROWSER_DIR.glob("*.spec.mjs"))


def test_the_specs_are_found() -> None:
    assert SPECS
    assert {path.name for path in BROWSER_DIR.glob("*.mjs")} >= SETUP_FILES


@pytest.mark.parametrize("spec", SPECS, ids=lambda path: path.name)
def test_spec_uses_the_shared_fixture(spec: Path) -> None:
    source = spec.read_text(encoding="utf-8")
    assert _imports_test_from(source, "./fixtures.mjs"), f"{spec.name} must import test from ./fixtures.mjs"
    assert not _imports_test_from(source, "@playwright/test"), f"{spec.name} must not import test from @playwright/test"


@pytest.mark.parametrize(
    "source",
    [
        'import { test } from "./fixtures.mjs";',
        'import { expect, test } from "./fixtures.mjs";',
        'import { base as test } from "./fixtures.mjs";',
        '/* x */ import {\n  test,\n} from "./fixtures.mjs";',
        'import { test as base } from "./fixtures.mjs";\nconst test = base.extend({});',
    ],
)
def test_active_import_binding_test_is_accepted(source: str) -> None:
    assert _imports_test_from(source, "./fixtures.mjs")


@pytest.mark.parametrize(
    "source",
    [
        '// import { test } from "./fixtures.mjs";',
        '/* import { test } from "./fixtures.mjs"; */',
        'import { test as hidden } from "./fixtures.mjs";',
        'import { test as base } from "./fixtures.mjs";\nconst other = base.extend({});',
        'import { testing } from "./fixtures.mjs";',
    ],
)
def test_commented_out_or_aliased_import_is_rejected(source: str) -> None:
    assert not _imports_test_from(source, "./fixtures.mjs")
