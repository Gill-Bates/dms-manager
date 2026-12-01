#!/usr/bin/env python3
#
# tests/test_english_only.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shipped sources, docs and contract artifacts (not tests) hold no German text; other languages are not detected."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

APP_SUFFIXES = {".py", ".html", ".js", ".json", ".css"}
TOOL_SUFFIXES = {".sh", ".py"}
DOC_SUFFIXES = {".md"}
SKIPPED_PARTS = {"node_modules", "__pycache__", "vendor", ".venv"}

# Umlauts and sharp s never occur in English text; stop-words count only when two distinct ones share a line.
UMLAUT = re.compile("[äöüÄÖÜß]")
WORD = re.compile(r"[A-Za-z]+")
STOP_WORDS = frozenset(
    {
        "der",
        "die",
        "das",
        "und",
        "nicht",
        "ist",
        "wird",
        "werden",
        "keine",
        "kein",
        "mit",
        "von",
        "zu",
        "auf",
        "bei",
        "eine",
        "einen",
        "nach",
        "wurde",
        "kann",
        "oder",
        "aber",
        "nur",
        "noch",
        "sind",
        "wenn",
        "dass",
        "aus",
        "dem",
        "des",
        "fehler",
        "konfiguration",
    }
)
MIN_DISTINCT_STOP_WORDS = 2

# Proper names that legitimately contain an umlaut: "path:line-text fragment" -> reason.
ALLOWED_NAMES: dict[str, str] = {}


def _shipped_files() -> list[Path]:
    found: list[Path] = []
    for root, suffixes in (
        (ROOT / "app", APP_SUFFIXES),
        (ROOT / "docs", DOC_SUFFIXES),
        (ROOT / "tools", TOOL_SUFFIXES),
        (ROOT / ".agents" / "contracts", {".json", ".md", ".yaml", ".yml"}),
    ):
        for path in sorted(root.rglob("*")):
            relative_parts = set(path.relative_to(ROOT).parts)
            if not path.is_file() or path.suffix not in suffixes or relative_parts & SKIPPED_PARTS:
                continue
            if path.name.startswith("gate-result-"):
                continue
            found.append(path)
    found.extend(ROOT / name for name in ("README.md", "CHANGELOG.md") if (ROOT / name).is_file())
    return found


def _german_lines(path: Path) -> list[int]:
    hits: list[int] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        relative = f"{path.relative_to(ROOT)}:{line.strip()}"
        if any(fragment in relative for fragment in ALLOWED_NAMES):
            continue
        words = {word.lower() for word in WORD.findall(line)}
        if UMLAUT.search(line) or len(words & STOP_WORDS) >= MIN_DISTINCT_STOP_WORDS:
            hits.append(number)
    return hits


def test_shipped_sources_contain_no_german_text() -> None:
    offenders = {str(path.relative_to(ROOT)): hits for path in _shipped_files() if (hits := _german_lines(path))}
    assert not offenders, "German text found (English is mandatory):\n" + "\n".join(
        f"{name}:{line}" for name, lines in sorted(offenders.items()) for line in lines
    )


# Former German status values; they live on only where stored data of the first release is read or converted.
FORMER_STATUS_VALUES = re.compile(
    r"[\"'](vorgemerkt|in_pruefung|in_anwendung|erfolgreich|teilweise|fehlgeschlagen|konfliktbehaftet|verworfen"
    r"|verweigert|unbekannt|nachgewiesen)[\"']"
)
# This UI reader translates immutable audit values for display without rewriting stored rows.
LEGACY_DATA_READERS = {"app/db/sqlite/schema.py", "app/services/dms_backup.py", "app/web/text.py"}


def test_former_german_status_values_only_remain_where_stored_data_is_converted() -> None:
    found = [
        str(path.relative_to(ROOT))
        for path in sorted((ROOT / "app").rglob("*"))
        if path.is_file()
        and path.suffix in APP_SUFFIXES
        and "__pycache__" not in path.parts
        and str(path.relative_to(ROOT)) not in LEGACY_DATA_READERS
        and FORMER_STATUS_VALUES.search(path.read_text(encoding="utf-8"))
    ]
    assert not found, f"German status values in shipped code: {found}"
