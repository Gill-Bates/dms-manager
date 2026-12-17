#!/usr/bin/env python3
#
# tests/tools/test_ci_tools_syntax.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""CI steps run some tools with the runner's system python3, not the project's Python 3.14."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
WORKFLOWS = ROOT / ".github" / "workflows"
ACTIONS = ROOT / ".github" / "actions"
# System python3 of ubuntu-24.04, the oldest image ubuntu-latest still resolves to.
RUNNER_PYTHON = (3, 12)
_CALL = re.compile(r'\bpython3\s+"?(?:[^"\s]*/)?tools/(\w+)\.py\b')


def _called_by_the_runner_python() -> set[str]:
    called = set()
    for workflow in [*sorted(WORKFLOWS.glob("*.y*ml")), *sorted(ACTIONS.glob("*/action.y*ml"))]:
        called.update(_CALL.findall(workflow.read_text(encoding="utf-8")))
    return called


def _with_local_imports(names: set[str]) -> set[str]:
    """The called tools plus every tools/ module they import, because those load under the same Python."""
    known = {path.stem for path in TOOLS.glob("*.py")}
    found, pending = set(), sorted(names)
    while pending:
        name = pending.pop()
        if name in found or name not in known:
            continue
        found.add(name)
        tree = ast.parse((TOOLS / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                pending.extend(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                pending.append(node.module.split(".")[0])
    return found


def test_the_workflows_call_tools_with_the_system_python() -> None:
    assert {
        "browser_shards",
        "browser_coverage",
        "check_design_contract",
        "check_visual_baselines",
        "ci_agent_banner",
    } <= (_called_by_the_runner_python())


@pytest.mark.parametrize("name", sorted(_with_local_imports(_called_by_the_runner_python())))
def test_a_tool_run_by_the_runner_python_parses_with_the_runner_grammar(name: str) -> None:
    source = (TOOLS / f"{name}.py").read_text(encoding="utf-8")
    try:
        ast.parse(source, filename=f"tools/{name}.py", feature_version=RUNNER_PYTHON)
    except SyntaxError as error:
        pytest.fail(f"tools/{name}.py needs a newer Python than {RUNNER_PYTHON} on line {error.lineno}: {error.msg}")
