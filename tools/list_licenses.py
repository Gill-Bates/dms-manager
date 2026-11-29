#!/usr/bin/env python3
#
# tools/list_licenses.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""List the license of every runtime dependency of the project from the installed metadata (Requirement 35.6)."""

from __future__ import annotations

import re
import sys
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_LICENSE_CLASSIFIER = "License :: "
_UNKNOWN = "UNKNOWN"
_MAX_LICENSE_FIELD = 100


class DependencyNameError(ValueError):
    def __init__(self, entry: str) -> None:
        super().__init__(f"cannot read the dependency name from {entry!r}")


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def declared_runtime(pyproject: Path) -> list[str]:
    """Names of the runtime dependencies declared in ``[project].dependencies``."""
    with pyproject.open("rb") as handle:
        entries = tomllib.load(handle)["project"]["dependencies"]
    names = []
    for entry in entries:
        match = _NAME.match(entry)
        if match is None:
            raise DependencyNameError(entry)
        names.append(match.group(0))
    return names


def runtime_closure(roots: list[str]) -> dict[str, metadata.Distribution]:
    """Installed distributions reachable from the declared runtime dependencies.

    A declared dependency must be installed. A transitive one that is missing is skipped: it is gated by an
    environment marker or an extra that this environment does not select.
    """
    found: dict[str, metadata.Distribution] = {}
    pending = [(normalize(name), True) for name in roots]
    while pending:
        name, required = pending.pop()
        if name in found:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            if required:
                raise
            continue
        found[name] = dist
        for requirement in dist.requires or []:
            if "extra ==" in requirement:
                continue
            match = _NAME.match(requirement)
            if match is not None:
                pending.append((normalize(match.group(0)), False))
    return found


def license_of(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return str(expression)
    classifiers = [
        c.removeprefix(_LICENSE_CLASSIFIER)
        for c in meta.get_all("Classifier") or []
        if c.startswith(_LICENSE_CLASSIFIER)
    ]
    if classifiers:
        return "; ".join(classifiers)
    text = meta.get("License")
    if text and len(text) < _MAX_LICENSE_FIELD:
        return str(text)
    return _UNKNOWN


def main() -> int:
    closure = runtime_closure(declared_runtime(ROOT / "pyproject.toml"))
    unknown = []
    for name in sorted(closure):
        dist = closure[name]
        license_name = license_of(dist)
        print(f"{dist.metadata['Name']} {dist.version}: {license_name}")
        if license_name == _UNKNOWN:
            unknown.append(name)
    if unknown:
        print(f"ERROR: no license metadata for: {', '.join(unknown)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
