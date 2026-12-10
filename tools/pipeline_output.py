#!/usr/bin/env python3
#
# tools/pipeline_output.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shared output helper for scripts that CI pipelines call: script header and level markers."""

import os
import re
import sys
from pathlib import Path

# Each variable names the pipeline repository's commit only when the script comes from that repository.
COMMIT_VARIABLES = ("BUILD_SOURCEVERSION", "GITHUB_SHA", "CI_COMMIT_SHA")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _platform() -> str:
    if os.environ.get("TF_BUILD", "").lower() == "true":
        return "azure"
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return "github"
    return "plain"


def neutralize(text: str) -> str:
    """Keep untrusted text on one line and break the command tokens of Azure Pipelines and GitHub."""
    text = " ".join(str(text).splitlines())
    text = text.replace("##vso[", "## vso[").replace("##[", "## [")
    return re.sub(r"^(\s*)::", r"\1: :", text)


def log(level: str, message: str, *, report: bool = False) -> None:
    """Print one line that carries its level once; level is 'info', 'warning' or 'error'."""
    text = neutralize(message)
    platform = _platform()
    if level == "info":
        line = text
    elif platform == "azure":
        line = f"##vso[task.logissue type={level}]{text}" if report else f"##[{level}]{text}"
    elif platform == "github":
        line = f"::{level}::{text}"
    else:
        line = f"{level.upper()}: {text}"
    print(line, flush=True)


def repository_root(script: Path) -> Path | None:
    """Closest ancestor directory that holds a `.git` entry."""
    return next((parent for parent in script.parents if (parent / ".git").exists()), None)


def head_commit(root: Path) -> str | None:
    """Commit of HEAD read from the repository files; None for a worktree, a missing ref or unreadable files."""
    git_dir = root / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
        if _SHA.fullmatch(head):
            return head
        if not head.startswith("ref: "):
            return None
        ref = head.removeprefix("ref: ")
        loose = git_dir / ref
        if loose.is_file():
            value = loose.read_text(encoding="utf-8", errors="replace").strip()
            return value if _SHA.fullmatch(value) else None
        for line in (git_dir / "packed-refs").read_text(encoding="utf-8", errors="replace").splitlines():
            value, _, name = line.partition(" ")
            if name == ref and _SHA.fullmatch(value):
                return value
    except OSError:
        return None
    return None


def _commit(root: Path | None) -> str:
    commit = head_commit(root) if root else None
    if commit:
        return commit
    for name in COMMIT_VARIABLES:
        if os.environ.get(name):
            return f"{os.environ[name]} (from {name})"
    return "unknown"


def print_header(script_file: str, description: str, author: str, help_url: str) -> None:
    """Print the script header; it names no parameter value and no secret."""
    script = Path(script_file).resolve()
    root = repository_root(script)
    sys.stdout.reconfigure(line_buffering=True)
    log("info", f"Script: {script.name}")
    log("info", f"Description: {description}")
    log("info", f"Version: {_commit(root)}")
    log("info", f"Source: {script.relative_to(root).as_posix() if root else 'unknown'}")
    log("info", f"Author: {author}")
    log("info", f"Help: {help_url}")
