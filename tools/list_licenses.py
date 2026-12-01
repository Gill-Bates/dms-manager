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

from packaging.requirements import InvalidRequirement, Requirement

ROOT = Path(__file__).resolve().parents[1]
_LICENSE_CLASSIFIER = "License :: "
_UNKNOWN = "UNKNOWN"
_MAX_LICENSE_FIELD = 100


class DependencyNameError(ValueError):
    def __init__(self, entry: str) -> None:
        super().__init__(f"cannot parse the dependency requirement {entry!r}")


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def declared_runtime(pyproject: Path) -> list[Requirement]:
    """Runtime requirements declared in ``[project].dependencies``, with their extras and markers."""
    with pyproject.open("rb") as handle:
        entries = tomllib.load(handle)["project"]["dependencies"]
    requirements = []
    for entry in entries:
        try:
            requirements.append(Requirement(entry))
        except InvalidRequirement as error:
            raise DependencyNameError(entry) from error
    return requirements


def _applies(requirement: Requirement, extras: frozenset[str]) -> bool:
    if requirement.marker is None:
        return True
    return any(requirement.marker.evaluate({"extra": extra}) for extra in extras or {""})


def runtime_closure(roots: list[Requirement]) -> dict[str, metadata.Distribution]:
    """Installed distributions reachable from the declared runtime dependencies.

    Every requirement whose marker holds in this environment, with the extras requested for its parent,
    must be installed; a missing one raises PackageNotFoundError instead of shrinking the list.
    """
    found: dict[str, metadata.Distribution] = {}
    seen_extras: dict[str, frozenset[str]] = {}
    pending = [r for r in roots if _applies(r, frozenset())]
    while pending:
        requirement = pending.pop()
        name = normalize(requirement.name)
        extras = frozenset(normalize(extra) for extra in requirement.extras)
        if name in found and extras <= seen_extras[name]:
            continue
        dist = found.get(name) or metadata.distribution(name)
        found[name] = dist
        seen_extras[name] = seen_extras.get(name, frozenset()) | extras
        for text in dist.requires or []:
            child = Requirement(text)
            if _applies(child, seen_extras[name]):
                pending.append(child)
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
