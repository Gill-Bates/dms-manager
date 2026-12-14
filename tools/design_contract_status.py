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
LAYERS = {"A": "static gate", "P": "static gate (partial)", "B": "tests outside the gate", "M": "manual acceptance"}
NOT_DECIDED = "not decided by the gate"
NOT_YET = "not yet verified"
TEST_SUFFIXES = (".py", ".mjs")
COPIED = ("DESIGN.md", "app/static/css", "app/static/js", "app/templates", "tools/stylelint.config.mjs")
_RULE_REFERENCE = re.compile(r"DMS-([A-Z0-9]+-\d{3})")
_NOTE_REFERENCE = re.compile(r"(?:reported (?:as|through)|applied by)\s+DMS-([A-Z0-9]+-\d{3})")


@dataclass(frozen=True)
class Demonstration:
    """One deliberate violation applied to a temporary copy: text appended to a file, a file created,
    two names swapped, or one text replaced (`mode` append, create, swap, replace; for swap and replace
    `append` holds "first|second"). `reports` names the gate rule that must report it when the rule
    is reported through another one."""

    rule: str
    file: str
    append: str
    mode: str = "append"
    reports: str = ""


MODES = frozenset({"append", "create", "swap", "replace"})


def demonstration_problem(demo: Demonstration) -> str | None:
    """Why a demonstration cannot be applied: unknown mode or a swap/replace value without its separator."""
    if not all(isinstance(value, str) for value in (demo.file, demo.append, demo.mode, demo.reports)):
        return f"demonstration of {demo.file!r} has a non-text field"
    if demo.mode not in MODES:
        return f"demonstration mode {demo.mode!r} of {demo.file} is unknown"
    if demo.mode in {"swap", "replace"} and "|" not in demo.append:
        return f"demonstration {demo.mode} of {demo.file} needs a value of the form first|second"
    return None


def load_demonstrations(path: Path) -> tuple[dict[str, Demonstration], str | None]:
    """Demonstrations by rule ID (without DMS-), and a problem text when the file or an entry is unusable.
    An invalid entry stays in the result, so the status shows it as unknown evidence under its ID."""
    if not path.is_file():
        return {}, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        found = {
            key.removeprefix("DMS-"): Demonstration(
                key.removeprefix("DMS-"),
                item["file"],
                item["append"],
                item.get("mode", "append"),
                item.get("reports", "").removeprefix("DMS-"),
            )
            for key, item in data.items()
        }
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        return {}, f"{path.name} is unusable: {error}"
    invalid = [f"DMS-{rule}: {text}" for rule, demo in found.items() if (text := demonstration_problem(demo))]
    if invalid:
        return found, f"{path.name} holds invalid demonstrations: " + "; ".join(invalid)
    return found, None


def safe_files(base: Path, pattern: str, root: Path) -> list[Path]:
    """Regular files below ``base`` that stay inside ``root``; symlinks are not followed."""
    if not base.is_dir():
        return []
    return sorted(
        path
        for path in base.rglob(pattern)
        if path.is_file() and not path.is_symlink() and root in path.resolve().parents
    )


def _copy_safe(source: Path, destination: Path, root: Path) -> None:
    """Copy the files of ``source`` (a file or a directory) that stay inside ``root``; others are left out."""
    if source.is_dir():
        files = safe_files(source, "*", root)
    else:
        files = [source] if source.is_file() and not source.is_symlink() and root in source.resolve().parents else []
    for path in files:
        target = destination / path.relative_to(source) if source.is_dir() else destination
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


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


def apply_demonstration(copy: Path, demo: Demonstration) -> str | None:
    """Apply the violation to the tree at ``copy``; the problem text, or None when it was applied."""
    if problem := demonstration_problem(demo):
        return problem
    target = (copy / demo.file).resolve()
    if copy.resolve() not in target.parents or (demo.mode != "create" and not target.is_file()):
        return f"demonstration file {demo.file} is not part of the copied tree"
    if demo.mode == "create":
        target.write_text(demo.append + "\n", encoding="utf-8")
    elif demo.mode in {"swap", "replace"}:
        first, second = demo.append.split("|", 1)
        text = target.read_text(encoding="utf-8")
        if first not in text:
            return f"demonstration text of {demo.file} is not found"
        if demo.mode == "replace":
            target.write_text(text.replace(first, second), encoding="utf-8")
        else:
            target.write_text(text.replace(first, "\0").replace(second, first).replace("\0", second), encoding="utf-8")
    else:
        with target.open("a", encoding="utf-8") as handle:
            handle.write("\n" + demo.append + "\n")
    return None


def _demonstrate(root: Path, demo: Demonstration, run: Callable[[Path], list[Any]]) -> tuple[bool, str]:
    """Apply one violation to a temporary copy outside the repository and run the gate on it."""
    counted = f"DMS-{demo.reports or demo.rule}"
    with tempfile.TemporaryDirectory(prefix="dcg-demo-") as scratch:
        copy = Path(scratch)
        base = root.resolve()
        for name in COPIED:
            _copy_safe(root / name, copy / name, base)
        for vendor in safe_files(root / "app/static/vendor", "*.css", base):
            _copy_safe(vendor, copy / vendor.relative_to(base), base)
        # The copy lacks tests/ and tools/, so its own baseline (not the repository's) is the reference.
        before = sum(1 for f in run(copy) if f.rule == counted)
        if problem := apply_demonstration(copy, demo):
            return False, problem
        after = sum(1 for f in run(copy) if f.rule == counted)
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
    # A bare ID mention in a test file is no proof for a manual rule.
    if level == "M":
        return "manual", "human acceptance"
    if rule in cited:
        return "test", ", ".join(cited[rule])
    if level == "N":
        return "not applicable", "not a testable requirement"
    return "unknown", "no gate rule and no test or spec naming this ID was found"


def _may_report(reports: str, rule: str, note: str, emitted: set[str]) -> bool:
    """A demonstration may count another gate rule only when the classification note names it."""
    return reports in emitted and (reports == rule or reports in _RULE_REFERENCE.findall(note))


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
            elif demo.reports and not _may_report(demo.reports, rule, note, emitted):
                verified, reason = "unknown", f"DMS-{demo.reports} is not a rule this one is reported through"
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


SETTLED = frozenset({"verified", "not applicable", NOT_DECIDED})


def open_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rules nobody has settled yet: unknown and not yet verified. Rules owned by another layer are not open."""
    return [item for item in records if item["verified"] not in SETTLED]


def _summary(records: list[dict[str, Any]], pending: int) -> str:
    elsewhere = [item for item in records if item["verified"] == NOT_DECIDED]
    layers = ", ".join(
        f"{sum(1 for item in elsewhere if item['layer'] == layer)} {layer}"
        for layer in sorted({i["layer"] for i in elsewhere})
    )
    verified = sum(1 for item in records if item["verified"] == "verified")
    other = len(records) - pending - len(elsewhere) - verified
    return (
        f"{pending} of {len(records)} rules are open (unknown or not yet verified). "
        f"{len(elsewhere)} rules are decided by another layer ({layers}); "
        f"{verified} are verified; {other} are not applicable."
    )


def render_markdown(records: list[dict[str, Any]], *, only_open: bool = False) -> str:
    """Markdown table; unknown and not-yet-verified states are spelled out, never marked as passing."""
    if only_open:
        pending = open_records(records)
        lines = [
            _summary(records, len(pending)),
            "",
            "| Rule | Layer | Implemented | Verified | Reason |",
            "| --- | --- | --- | --- | --- |",
        ]
        lines += [
            f"| {item['rule']} | {item['layer']} | {item['implemented']} | {item['verified']} | {item['reason']} |"
            for item in pending
        ]
        return "\n".join(lines)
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
