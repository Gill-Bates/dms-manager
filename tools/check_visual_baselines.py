#!/usr/bin/env python3
#
# tools/check_visual_baselines.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Check that nothing CI can reach regenerates visual reference images (DMS-GATE-005).

Scans the workflows, composite actions, tools, package.json and the Playwright config for an
update-snapshots flag or setting. The local update command stays a deliberate manual command.
Stdlib only, no server, so fork runs are gated too. Exit 1 lists every finding.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN = (".github", "tools", "package.json", "playwright.config.mjs", "setup.conf")
SUFFIXES = {".yml", ".yaml", ".json", ".mjs", ".js", ".sh", ".py", ".toml", ".conf"}
# A flag on a Playwright command line: --update-snapshots[=mode], --update-source-mode, or the short -u.
_FLAG = re.compile(r"playwright\b.*?(?:--update-(?:snapshots|source-mode)\b|\s-u\b)")
# The only config value that never writes a reference image: "missing" would create absent ones.
# Any other form, such as a variable or a conditional expression, cannot be proven safe statically.
_SETTING = re.compile(r"""updateSnapshots["'`]?\s*[:=]""")
_SAFE_VALUE = re.compile(r"""\s*(["'`])none\1\s*(?:[,;})]|//|$)""")
# This file names the patterns it searches for.
_SELF = Path(__file__).resolve()


def _files(root: Path) -> Iterator[Path]:
    for name in SCAN:
        path = root / name
        candidates = path.rglob("*") if path.is_dir() else [path]
        for candidate in sorted(candidates):
            if (
                candidate.is_file()
                and not candidate.is_symlink()
                and candidate.suffix in SUFFIXES
                and candidate.resolve() != _SELF
            ):
                yield candidate


def _line(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _commands(lines: list[str]) -> Iterator[tuple[int, str]]:
    """Logical lines: a line that ends with a backslash continues on the next one."""
    parts: list[str] = []
    start = 1
    for number, line in enumerate(lines, 1):
        if not parts:
            start = number
        if line.rstrip().endswith("\\"):
            parts.append(line.rstrip()[:-1])
            continue
        parts.append(line)
        yield start, " ".join(parts)
        parts = []
    if parts:
        yield start, " ".join(parts)


def check(root: Path) -> list[str]:
    findings: list[str] = []
    for path in _files(root):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as error:
            findings.append(
                f"{path.relative_to(root)}: unreadable, cannot prove that it does not update reference images: {error}"
            )
            continue
        text = "\n".join(lines)
        found = [
            at for at, command in _commands(lines) if _FLAG.search(command) or "PLAYWRIGHT_UPDATE_SNAPSHOTS" in command
        ]
        # The setting may be written over several lines, so it is searched in the whole text.
        found += [_line(text, m.start()) for m in _SETTING.finditer(text) if not _SAFE_VALUE.match(text, m.end())]
        findings += [f"{path.relative_to(root)}:{at}: updates visual reference images" for at in found]
    return findings


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]).resolve() if args else ROOT
    if not (root / ".github").is_dir():
        print(f"ERROR: {root} holds no .github directory; nothing could be checked", file=sys.stderr)
        return 2
    findings = check(root)
    for finding in findings:
        print(f"ERROR: [DMS-GATE-005] {finding}", file=sys.stderr)
    if findings:
        return 1
    print("No CI-reachable path updates visual reference images")
    return 0


if __name__ == "__main__":
    sys.exit(main())
