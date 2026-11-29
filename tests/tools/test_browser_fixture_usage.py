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
FIXTURE_IMPORT = re.compile(r"""import\s*\{[^}]*\btest\b[^}]*\}\s*from\s*["']\./fixtures\.mjs["']""")
PLAIN_TEST_IMPORT = re.compile(r"""import\s*\{[^}]*\btest\b[^}]*\}\s*from\s*["']@playwright/test["']""")
SPECS = sorted(BROWSER_DIR.glob("*.spec.mjs"))


def test_the_specs_are_found() -> None:
    assert SPECS
    assert {path.name for path in BROWSER_DIR.glob("*.mjs")} >= SETUP_FILES


@pytest.mark.parametrize("spec", SPECS, ids=lambda path: path.name)
def test_spec_uses_the_shared_fixture(spec: Path) -> None:
    source = spec.read_text(encoding="utf-8")
    assert FIXTURE_IMPORT.search(source), f"{spec.name} must import test from ./fixtures.mjs"
    assert not PLAIN_TEST_IMPORT.search(source), f"{spec.name} must not import test from @playwright/test"
