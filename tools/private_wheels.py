#!/usr/bin/env python3
#
# tools/private_wheels.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Ties the private gillbates-* wheels to uv.lock.

``requirements`` prints one pip requirement per locked gillbates-* package, pinned to the locked commit,
and fails when pyproject.toml pins another tag than the lock. ``verify DIR`` fails unless DIR holds exactly
one wheel per locked package at the locked version.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path
from typing import NoReturn
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
PREFIX = "gillbates-"
WHEEL_NAME = re.compile(r"(?P<name>gillbates_[A-Za-z0-9_]+)-(?P<version>[^-]+)-[^-]+-[^-]+-[^-]+\.whl")


def _fail(message: str) -> NoReturn:
    raise ValueError(message)


def locked_packages(lock: Path) -> dict[str, dict[str, str]]:
    """Return name -> version, repository URL, subdirectory, tag and commit of every locked gillbates-* package."""
    found: dict[str, dict[str, str]] = {}
    for package in tomllib.loads(lock.read_text(encoding="utf-8")).get("package", []):
        name = package["name"]
        if not name.startswith(PREFIX):
            continue
        git = package.get("source", {}).get("git")
        if git is None:
            _fail(f"{name} is not locked from a git source")
        url, _, commit = git.partition("#")
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        if not commit or "subdirectory" not in query or "rev" not in query:
            _fail(f"{name}: git source lacks a commit, a subdirectory or a tag: {git}")
        found[name] = {
            "version": package["version"],
            "repository": f"{parts.scheme}://{parts.netloc}{parts.path}",
            "subdirectory": query["subdirectory"][0],
            "tag": query["rev"][0],
            "commit": commit,
        }
    return found


def pinned_tags(pyproject: Path) -> dict[str, str]:
    """Return the tag each gillbates-* package is pinned to in [tool.uv.sources]."""
    sources = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {}).get("uv", {}).get("sources", {})
    return {name: source["rev"] for name, source in sources.items() if name.startswith(PREFIX)}


def requirements(lock: Path, pyproject: Path) -> list[str]:
    packages = locked_packages(lock)
    if not packages:
        _fail("uv.lock holds no gillbates-* package")
    pins = pinned_tags(pyproject)
    stale = sorted(name for name, data in packages.items() if pins.get(name) != data["tag"])
    if stale or set(pins) != set(packages):
        _fail(
            f"pyproject.toml and uv.lock disagree on the gillbates-* tags: {stale or sorted(set(pins) ^ set(packages))}"
        )
    return [
        f"{name} @ git+{data['repository']}@{data['commit']}#subdirectory={data['subdirectory']}"
        for name, data in sorted(packages.items())
    ]


def verify(directory: Path, lock: Path) -> list[str]:
    """Return the wheel files of DIRECTORY; raise unless they are exactly the locked set."""
    expected = {name: data["version"] for name, data in locked_packages(lock).items()}
    seen: dict[str, tuple[str, Path]] = {}
    problems: list[str] = []
    for path in sorted(directory.glob("*.whl")):
        match = WHEEL_NAME.fullmatch(path.name)
        if match is None:
            problems.append(f"unexpected file {path.name}")
            continue
        name = match["name"].replace("_", "-")
        if name in seen:
            problems.append(f"duplicate wheel for {name}")
        seen[name] = (match["version"], path)
    for name, version in expected.items():
        if name not in seen:
            problems.append(f"missing wheel for {name}=={version}")
        elif seen[name][0] != version:
            problems.append(f"{name}: wheel {seen[name][0]} but uv.lock locks {version}")
    problems += [f"wheel for {name} is not in uv.lock" for name in sorted(set(seen) - set(expected))]
    if problems:
        _fail("; ".join(problems))
    return [str(path) for _, path in sorted(seen.values(), key=lambda item: item[1].name)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lock", type=Path, default=ROOT / "uv.lock")
    parser.add_argument("--pyproject", type=Path, default=ROOT / "pyproject.toml")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("requirements")
    check = commands.add_parser("verify")
    check.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    try:
        lines = (
            requirements(args.lock, args.pyproject)
            if args.command == "requirements"
            else verify(args.directory, args.lock)
        )
    except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
