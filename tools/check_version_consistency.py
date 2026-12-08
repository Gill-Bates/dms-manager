#!/usr/bin/env python3
#
# tools/check_version_consistency.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Check that uv.lock records the pyproject.toml version and the release Compose file runs the manager image."""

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
_ANCHOR = re.compile(r"^x-[\w-]+:\s*&([\w-]+)\s+(.+)$", re.MULTILINE)
_MANAGER_REF = re.compile(r"(?:[\w.-]+(?::\d+)?/)*dms-manager:[^\s]+")
# The release file runs the manager image in exactly these services (the one-shot preparation job and the manager).
_MANAGER_SERVICES = frozenset({"dms-prepare", "manager"})
# The image tag is free (end users may follow `latest`); only pyproject.toml carries the version.
_RELEASE_COMPOSE = "docker-compose.yml"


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


def _image_value(raw: str) -> str:
    return re.sub(r"\s+#.*$", "", raw).strip().strip("\"'")


def manager_services(compose: Path) -> list[str]:
    """Names of the services whose image, after resolving ``*anchor`` references, is a ``dms-manager`` image."""
    text = compose.read_text(encoding="utf-8")
    anchors = {name: _image_value(value) for name, value in _ANCHOR.findall(text)}
    found: list[str] = []
    in_services, service = False, None
    for line in text.splitlines():
        if re.match(r"^\S", line):
            in_services = line.startswith("services:")
            continue
        if not in_services:
            continue
        if header := re.match(r"^  ([\w-]+):\s*(?:#.*)?$", line):
            service = header[1]
        elif service and (image := re.match(r"^    image:\s*(.+)$", line)):
            value = _image_value(image[1])
            if value.startswith("*"):
                value = anchors.get(value[1:], "")
            if _MANAGER_REF.fullmatch(value):
                found.append(service)
    return found


def problems(root: Path = ROOT) -> list[str]:
    """A stale uv.lock version and a release Compose file that does not run the manager image."""
    name, version = project_version(root / "pyproject.toml")
    found = []
    locked = locked_version(root / "uv.lock", name)
    if locked != version:
        found.append(f"uv.lock records {name} {locked}, pyproject.toml declares {version}; run `uv lock`")
    release = root / "docker" / _RELEASE_COMPOSE
    if not release.is_file() or not compose_tags(release):
        found.append(f"{release.relative_to(root)} names no dms-manager image")
    elif missing := sorted(_MANAGER_SERVICES - set(manager_services(release))):
        found.append(f"{release.relative_to(root)} must run the dms-manager image in the services {', '.join(missing)}")
    return found


def main() -> int:
    found = problems()
    for line in found:
        print(f"::error::{line}")
    if not found:
        print(f"Version {project_version(ROOT / 'pyproject.toml')[1]} is consistent in uv.lock.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
