#!/usr/bin/env python3
#
# tools/check_version_consistency.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Check that the project version in pyproject.toml matches uv.lock and the Compose image tags."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Stdlib only: the CI job runs before any dependency is installed, so PyYAML is not available there.
# A manager image is named by an `image:` line or by a YAML anchor (`x-name: &anchor <registry>/dms-manager:<tag>`).
_IMAGE = re.compile(
    r"""^\s*(?:image:|x-[\w-]+:\s*&[\w-]+)\s*(["']?)(?:[\w.-]+(?::\d+)?/)*dms-manager:([^\s"']+)\1\s*(?:#.*)?$""",
    re.MULTILINE,
)
# `image: *anchor` reuses an anchored image; the release file needs one such reference per manager service.
_IMAGE_ALIAS = re.compile(r"^\s*image:\s*\*[\w-]+\s*(?:#.*)?$", re.MULTILINE)
_MANAGER_SERVICES = 2
# The release Compose file must pin the manager image; the other files may use a dev build.
_RELEASE_COMPOSE = "docker-compose.yml"
# Tags of local development builds are not release versions.
_DEV_TAGS = frozenset({"dev", "latest"})


def project_version(pyproject: Path) -> tuple[str, str]:
    """Name and version from ``[project]``."""
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    return project["name"], project["version"]


def locked_version(lockfile: Path, name: str) -> str | None:
    """Version the lockfile records for the project itself, or None without such a package."""
    packages = tomllib.loads(lockfile.read_text(encoding="utf-8")).get("package", [])
    return next((entry.get("version") for entry in packages if entry.get("name") == name), None)


def compose_tags(compose: Path) -> list[str]:
    """Tags of the ``dms-manager`` images a Compose file names."""
    return [match[1] for match in _IMAGE.findall(compose.read_text(encoding="utf-8"))]


def problems(root: Path = ROOT) -> list[str]:
    """Every place whose version differs from the one in pyproject.toml."""
    name, version = project_version(root / "pyproject.toml")
    found = []
    locked = locked_version(root / "uv.lock", name)
    if locked != version:
        found.append(f"uv.lock records {name} {locked}, pyproject.toml declares {version}; run `uv lock`")
    release = root / "docker" / _RELEASE_COMPOSE
    if not release.is_file() or not compose_tags(release):
        found.append(f"{release.relative_to(root)} names no dms-manager image tag to compare with {version}")
    elif 0 < len(_IMAGE_ALIAS.findall(release.read_text(encoding="utf-8"))) < _MANAGER_SERVICES:
        found.append(f"{release.relative_to(root)} must give both manager services the same release image")
    found.extend(
        f"{compose.relative_to(root)} uses image tag {tag}, pyproject.toml declares {version}"
        for compose in sorted((root / "docker").glob("docker-compose*.yml"))
        for tag in compose_tags(compose)
        if tag != version and not (compose.name != _RELEASE_COMPOSE and tag in _DEV_TAGS)
    )
    return found


def main() -> int:
    found = problems()
    for line in found:
        print(f"::error::{line}")
    if not found:
        print(f"Version {project_version(ROOT / 'pyproject.toml')[1]} is consistent in uv.lock and the Compose files.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
