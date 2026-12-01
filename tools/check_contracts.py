#!/usr/bin/env python3
#
# tools/check_contracts.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Check that the contract artifacts under .agents/contracts match the code (Requirement 10.6 to 10.9).

The expected files are enumerated explicitly: a missing or empty file, an empty registry or an empty
operation list fails the check instead of passing over zero files. Each deviation names the file and the
path, key or operation. The check also asks Git whether every expected file is tracked and not ignored.
"""

from __future__ import annotations

import argparse
import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# The repository root is not on sys.path when the file is started as a script.
sys.path.insert(0, str(ROOT))

_MAX_DIFFS = 20
_GIT_TIMEOUT_SECONDS = 30


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run git with a fixed argument list and no shell."""
    git = shutil.which("git")
    if git is None:
        raise FileNotFoundError("git")
    return subprocess.run(  # noqa: S603 resolved git executable; fixed internal subcommands, no shell
        [git, "-C", str(root), *args], capture_output=True, text=True, check=False, timeout=_GIT_TIMEOUT_SECONDS
    )


def deep_diff(expected: Any, actual: Any, path: str = "$") -> list[str]:
    """Name the JSON paths at which two documents differ."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        found: list[str] = []
        for key in sorted(expected.keys() | actual.keys()):
            if key not in actual:
                found.append(f"{path}.{key} is missing in the file")
            elif key not in expected:
                found.append(f"{path}.{key} is not produced by the code")
            else:
                found.extend(deep_diff(expected[key], actual[key], f"{path}.{key}"))
        return found
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        return [
            d for i, (e, a) in enumerate(zip(expected, actual, strict=True)) for d in deep_diff(e, a, f"{path}[{i}]")
        ]
    return [] if expected == actual else [f"{path} differs"]


def _keyed(items: list[Any], key: str, label: str, origin: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Index items by key; a missing, non-string or duplicate key is a finding, never a silent overwrite."""
    keyed: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    for position, item in enumerate(items):
        value = item.get(key) if isinstance(item, dict) else None
        if not isinstance(value, str) or not value:
            problems.append(f"{label}: {origin} entry {position} has no valid '{key}'")
        elif value in keyed:
            problems.append(f"{label}: setting '{value}' appears more than once in {origin}")
        else:
            keyed[value] = item
    return keyed, problems


def _compare(label: str, expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    return [f"{label}: {line}" for line in deep_diff(expected, actual)[:_MAX_DIFFS]]


def _compare_settings(label: str, expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Compare per setting key so that a deviation names the key."""
    if not isinstance(actual.get("settings"), list):
        return [f"{label}: $.settings is not a list"]
    wanted, wanted_problems = _keyed(expected["settings"], "key", label, "the code")
    found, found_problems = _keyed(actual["settings"], "key", label, "the file")
    problems = [*wanted_problems, *found_problems]
    problems += [f"{label}: setting '{key}' is missing in the file" for key in sorted(wanted.keys() - found.keys())]
    problems += [
        f"{label}: setting '{key}' is not in the Settings_Registry" for key in sorted(found.keys() - wanted.keys())
    ]
    problems += [
        f"{label}: setting '{key}': {line}"
        for key in sorted(wanted.keys() & found.keys())
        for line in deep_diff(wanted[key], found[key])[:_MAX_DIFFS]
    ]
    rest = {k: v for k, v in expected.items() if k != "settings"}
    return problems + _compare(label, rest, {k: v for k, v in actual.items() if k != "settings"})


def _read_json(path: Path, label: str, problems: list[str]) -> dict[str, Any] | None:
    if not path.is_file():
        problems.append(f"{label}: file is missing")
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(f"{label}: cannot be read ({type(exc).__name__})")
        return None
    if not text.strip():
        problems.append(f"{label}: file is empty")
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        problems.append(f"{label}: not valid JSON ({exc.msg} at line {exc.lineno})")
        return None
    if not isinstance(data, dict) or not data:
        problems.append(f"{label}: expected a non-empty JSON object")
        return None
    return data


def check_content(root: Path) -> tuple[list[str], list[str]]:
    """Compare the files with the code; return the deviations and the expected relative paths."""
    export = importlib.import_module("app.contract_export")
    matrix_module = importlib.import_module("app.adapters.capability_matrix")
    registry = importlib.import_module("app.settings.registry")
    contract = importlib.import_module("app.adapters.contract")
    base = root / export.CONTRACTS_DIR
    problems: list[str] = []
    if not registry.default_registry().definitions:
        problems.append("settings registry: no settings are defined")
    if not contract.OPERATIONS:
        problems.append("dms adapter contract: no operations are defined")
    generated = export.generated_artifacts()
    expected_paths = [export.OPENAPI_PATH, export.CAPABILITY_MATRIX_PATH, *generated]
    stored = {rel: _read_json(base / rel, rel, problems) for rel in expected_paths}

    for rel, wanted in {**generated, export.OPENAPI_PATH: export.openapi_document()}.items():
        actual = stored[rel]
        if actual is None:
            continue
        if rel == export.SETTINGS_PATH:
            problems += _compare_settings(rel, wanted, actual)
        else:
            problems += _compare(rel, wanted, actual)

    expected_names = {Path(rel) for rel in generated} | {Path(export.OPENAPI_PATH)}
    for directory in sorted({Path(rel).parent for rel in expected_names}):
        if (base / directory).is_dir():
            problems += [
                f"{(directory / path.name).as_posix()}: not an expected contract artifact"
                for path in sorted((base / directory).glob("*.json"))
                if directory / path.name not in expected_names
            ]
    matrix = stored[export.CAPABILITY_MATRIX_PATH]
    if matrix is not None:
        try:
            matrix_module.CapabilityMatrix.model_validate(matrix)
        except ValueError as exc:
            problems.append(f"{export.CAPABILITY_MATRIX_PATH}: {str(exc).splitlines()[0]}")
        else:
            known_operations = {op.name for op in contract.OPERATIONS}
            problems += [
                f"{export.CAPABILITY_MATRIX_PATH}: function '{entry['id']}' names unknown operation '{name}'"
                for entry in matrix.get("functions", [])
                for name in entry.get("operations", [])
                if name not in known_operations
            ]
    return problems, expected_paths


def check_git(root: Path, expected_paths: list[str]) -> list[str]:
    """Every expected file must be tracked by Git and not ignored (Requirement 10.9)."""
    contracts = importlib.import_module("app.contract_export").CONTRACTS_DIR
    try:
        listing = run_git(root, "ls-files", "--", str(contracts))
    except FileNotFoundError:
        return ["git: the git executable was not found"]
    if listing.returncode != 0:
        return [f"git: not a usable repository ({listing.stderr.strip()})"]
    tracked = set(listing.stdout.splitlines())
    problems: list[str] = []
    for rel in expected_paths:
        path = (contracts / rel).as_posix()
        if (root / path).exists() and run_git(root, "check-ignore", "--no-index", "-q", "--", path).returncode == 0:
            problems.append(f"{rel}: ignored by .gitignore")
        elif path not in tracked:
            problems.append(f"{rel}: not captured by Git (pending until it is committed)")
    return problems


def check(root: Path) -> list[str]:
    """All deviations of the contract artifacts below ``root``."""
    problems, expected_paths = check_content(root)
    return problems + check_git(root, expected_paths)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root (default: this repository)")
    args = parser.parse_args(argv)
    problems = check(args.root)
    for line in problems:
        print(line, file=sys.stderr)
    if problems:
        print(f"{len(problems)} contract deviation(s)", file=sys.stderr)
        return 1
    print("contracts are consistent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
