#!/usr/bin/env python3
#
# app/__init__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DMS Manager management application."""

import os
import re
from pathlib import Path

from gillbates_github_release_checker import project_version

__all__ = ["__build__", "__version__", "resolve_build"]

# The image runs the app from source, so pyproject.toml is read from the directory above the package.
_PYPROJECT_PATH = Path(__file__).resolve().parent.parent / "pyproject.toml"
_BUILD_RE = re.compile(r"[0-9a-fA-F]{7,40}")


def resolve_build(raw: str | None) -> str:
    """Short commit hash from a raw GIT_SHA value, or 'dev' when absent or not hex."""
    value = (raw or "").strip()
    return value[:7].lower() if _BUILD_RE.fullmatch(value) else "dev"


__version__ = project_version(_PYPROJECT_PATH) or "0.0.0"
# GIT_SHA is a build argument of docker/Dockerfile; git is never queried at runtime.
__build__ = resolve_build(os.environ.get("GIT_SHA"))
