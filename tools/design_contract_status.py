#!/usr/bin/env python3
#
# tools/design_contract_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Per-rule Specified / Implemented / Verified status for the design-contract gate (--rule-status).

Verified is claimed only for a rule the gate decides statically: the gate is clean on the checked
tree and a recorded demonstration (see `Demonstration`) makes the gate fail on a deliberate
violation. Browser and manual rules are reported as not decided by the gate; anything the inputs
do not settle is `unknown`, never a passing state.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STATIC_LEVELS = frozenset({"A", "P"})
LAYERS = {"A": "static gate", "P": "static gate (partial)", "B": "browser layer", "M": "manual acceptance"}
NOT_DECIDED = "not decided by the gate"
NOT_YET = "not yet verified"
TEST_SUFFIXES = (".py", ".mjs")
COPIED = ("DESIGN.md", "app/static/css", "app/static/js", "app/templates")
_RULE_REFERENCE = re.compile(r"DMS-([A-Z0-9]+-\d{3})")
_NOTE_REFERENCE = re.compile(r"(?:reported (?:as|through)|applied by)\s+DMS-([A-Z0-9]+-\d{3})")


@dataclass(frozen=True)
class Demonstration:
    """One deliberate violation applied to a temporary copy: text appended to a file, a file created,
    or two names swapped (`mode` append, create, swap; for swap `append` holds "first|second")."""

    rule: str
    file: str
    append: str
    mode: str = "append"


def load_demonstrations(path: Path) -> tuple[dict[str, Demonstration], str | None]:
    """Demonstrations by rule ID (without DMS-), and a problem text when the file is unusable."""
    if not path.is_file():
        return {}, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        found = {
            key.removeprefix("DMS-"): Demonstration(
                key.removeprefix("DMS-"), item["file"], item["append"], item.get("mode", "append")
            )
            for key, item in data.items()
        }
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        return {}, f"{path.name} is unusable: {error}"
    return found, None


def cited_by_tests(root: Path, rule_ids: list[str]) -> dict[str, list[str]]:
    """Test files below tests/ that name a rule ID as DMS-<ID>."""
    base = root / "tests"
    cited: dict[str, list[str]] = {}
    if not base.is_dir():
        return cited
    for path in sorted(base.rglob("*")):
        if path.suffix not in TEST_SUFFIXES or path.is_symlink() or not path.is_file():
            continue
        if root.resolve() not in path.resolve().parents:
            continue
        mentioned = set(_RULE_REFERENCE.findall(path.read_text(encoding="utf-8", errors="replace")))
        for rule in rule_ids:
            if rule in mentioned:
                cited.setdefault(rule, []).append(path.relative_to(root).as_posix())
    return cited


def _demonstrate(root: Path, demo: Demonstration, run: Callable[[Path], list[Any]]) -> tuple[bool, str]:
    """Apply one violation to a temporary copy outside the repository and run the gate on it."""
    with tempfile.TemporaryDirectory(prefix="dcg-demo-") as scratch:
        copy = Path(scratch)
        for name in COPIED:
            source = root / name
            if source.is_dir():
                shutil.copytree(source, copy / name, symlinks=False)
            elif source.is_file():
                shutil.copy2(source, copy / name)
        for vendor in (root / "app/static/vendor").rglob("*.css"):
            target = copy / vendor.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(vendor, target)
        target = (copy / demo.file).resolve()
        if copy.resolve() not in target.parents or demo.mode not in {"append", "create", "swap"}:
            return False, f"demonstration file {demo.file} is not part of the copied tree"
        if demo.mode != "create" and not target.is_file():
            return False, f"demonstration file {demo.file} is not part of the copied tree"
        # The copy lacks tests/ and tools/, so its own baseline (not the repository's) is the reference.
        before = sum(1 for f in run(copy) if f.rule == f"DMS-{demo.rule}")
        if demo.mode == "create":
            target.write_text(demo.append + "\n", encoding="utf-8")
        elif demo.mode == "swap":
            first, second = demo.append.split("|", 1)
            text = target.read_text(encoding="utf-8")
            target.write_text(text.replace(first, "\0").replace(second, first).replace("\0", second), encoding="utf-8")
        else:
            with target.open("a", encoding="utf-8") as handle:
                handle.write("\n" + demo.append + "\n")
        after = sum(1 for f in run(copy) if f.rule == f"DMS-{demo.rule}")
    if after > before:
        return True, f"gate failed on a deliberate violation in {demo.file}"
    return False, f"gate stayed silent on the deliberate violation in {demo.file}"


def _implemented(
    rule: str,
    level: str,
    note: str,
    emitted: set[str],
    cited: dict[str, list[str]],
) -> tuple[str, str]:
    if level in STATIC_LEVELS:
        if rule in emitted:
            return "gate", "tools/check_design_contract.py"
        via = [other for other in _NOTE_REFERENCE.findall(note) if other in emitted]
        if via:
            return "gate", f"reported as DMS-{via[0]}"
    if rule in cited:
        return "test", ", ".join(cited[rule])
    if level == "M":
        return "manual", "human acceptance"
    if level == "N":
        return "not applicable", "not a testable requirement"
    return "unknown", "no gate rule and no test or spec naming this ID was found"


@dataclass(frozen=True)
class StatusInputs:
    root: Path
    design_ids: dict[str, int]
    rules: dict[str, tuple[str, str]]
    emitted: set[str]
    findings: list[Any]
    run: Callable[[Path], list[Any]]
    demonstrations: dict[str, Demonstration]


def build_status(inputs: StatusInputs) -> list[dict[str, Any]]:
    """One record per rule ID of DESIGN.md or of the classification."""
    root, design_ids, rules = inputs.root, inputs.design_ids, inputs.rules
    emitted, findings, run, demonstrations = inputs.emitted, inputs.findings, inputs.run, inputs.demonstrations
    cited = cited_by_tests(root, sorted(set(design_ids) | set(rules)))
    clean = not findings
    records = []
    for rule in sorted(set(design_ids) | set(rules)):
        level, note = rules.get(rule, ("?", "no classification"))
        implemented, evidence = _implemented(rule, level, note, emitted, cited)
        layer = LAYERS.get(level, "unknown")
        verified, reason = "unknown", "no classification, so the layer is not known"
        if level in STATIC_LEVELS and implemented == "gate":
            demo = demonstrations.get(rule)
            if demo is None:
                verified, reason = NOT_YET, "no demonstration of a deliberate violation recorded"
            elif not clean:
                verified, reason = NOT_YET, f"gate reports {len(findings)} finding(s) on the checked tree"
            else:
                shown, reason = _demonstrate(root, demo, run)
                verified = "verified" if shown else "unknown"
        elif level in {"B", "M"}:
            verified, reason = NOT_DECIDED, f"owning layer: {layer}"
        elif level == "N":
            verified, reason = "not applicable", "not a testable requirement"
        elif level in STATIC_LEVELS:
            verified, reason = "unknown", "gate does not implement this rule"
        records.append(
            {
                "rule": f"DMS-{rule}",
                "specified": rule in design_ids,
                "level": level,
                "layer": layer,
                "implemented": implemented,
                "implemented_by": evidence,
                "verified": verified,
                "verified_scope": "static part only" if level == "P" and verified == "verified" else "",
                "reason": reason,
            }
        )
    return records


def render_markdown(records: list[dict[str, Any]]) -> str:
    """Markdown table; unknown and not-yet-verified states are spelled out, never marked as passing."""
    lines = [
        "| Rule | Specified | Layer | Implemented | Verified |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in records:
        scope = f" ({item['verified_scope']})" if item["verified_scope"] else ""
        lines.append(
            f"| {item['rule']} | {'yes' if item['specified'] else 'no'} | {item['layer']} "
            f"| {item['implemented']} | {item['verified']}{scope} |"
        )
    return "\n".join(lines)


def render_json(records: list[dict[str, Any]], *, source: str) -> str:
    return json.dumps({"source": source, "rules": records}, indent=2, sort_keys=True)
