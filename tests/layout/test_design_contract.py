#!/usr/bin/env python3
#
# tests/layout/test_design_contract.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Static DMS-DESIGN-001 architecture checks on parsed CSS structure and templates.

The rules and their documented exceptions are read from DESIGN.md by tools/check_design_contract.py.
The tree tests run that gate and group its findings per defect class. The mutation tests append one
violation to a copy of the project and assert the gate reports it, so the checks are shown to fail.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import check_design_contract as gate
import pytest
from design_contract_css import Block, parse_css
from design_contract_status import (
    Demonstration,
    StatusInputs,
    _demonstrate,
    apply_demonstration,
    build_status,
    load_demonstrations,
    open_records,
    render_markdown,
)
from layout_css import ROOT, own_blocks, stylesheet

# Defect classes of the architecture checks and the DESIGN.md rules each one enforces.
CLASSES = {
    "undefined or fallback-masked custom property": {"DMS-TOK-001", "DMS-TOK-004"},
    "undocumented !important": {"DMS-TOK-007"},
    "page stylesheet restyles a shared component": {"DMS-PAGE-002", "DMS-MODAL-004", "DMS-TAB-001"},
    "literal where a token exists": {
        "DMS-TOK-002",
        "DMS-TYPE-001",
        "DMS-TYPE-002",
        "DMS-PRIN-005",
        "DMS-SPACE-001",
        "DMS-SIZE-003",
        "DMS-ELEV-001",
        "DMS-ELEV-002",
    },
    "inline style or undocumented variant in templates": {"DMS-EXT-003", "DMS-VAR-001", "DMS-VAR-002"},
    "shared control geometry and focus": {"DMS-BTN-001", "DMS-SIZE-001", "DMS-FOCUS-001"},
}
# Heights of controls are tokens (DMS-SIZE-001); width tokens are not compared, because a width such as
# the brand mark can equal a control height by coincidence.
SIZE_PROPERTIES = frozenset({"height", "min-height", "max-height"})
SIZE_TOKENS = ("--control-height-compact", "--control-height", "--control-height-large", "--target-min")
COPIED = ("app/static/css", "app/static/js", "app/templates")


def _describe(findings: list[gate.Finding]) -> str:
    return "\n".join(f"[{item.rule}] {item.path}:{item.line}: {item.message}" for item in findings)


@pytest.fixture(scope="module")
def tree_findings() -> list[gate.Finding]:
    findings, project = gate.run(ROOT)
    assert project is not None, _describe(findings)
    return findings


def _copy_project(target: Path) -> Path:
    shutil.copy2(ROOT / "DESIGN.md", target / "DESIGN.md")
    for relative in COPIED:
        shutil.copytree(ROOT / relative, target / relative)
    config = target / gate.STYLELINT_CONFIG
    config.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / gate.STYLELINT_CONFIG, config)
    for stylesheet_path in (ROOT / "app/static/vendor").rglob("*.css"):
        destination = target / stylesheet_path.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(stylesheet_path, destination)
    return target


@pytest.fixture(scope="module")
def pristine_findings(tmp_path_factory: pytest.TempPathFactory) -> list[gate.Finding]:
    """Findings of an unchanged copy, so that copy artefacts (files outside the copy) cancel out."""
    project = _copy_project(tmp_path_factory.mktemp("pristine"))
    findings, loaded = gate.run(project)
    assert loaded is not None, _describe(findings)
    return findings


def _new_since(project: Path, baseline: list[gate.Finding]) -> list[gate.Finding]:
    """Findings of the gate on ``project`` that the pristine ``baseline`` does not have."""
    findings, loaded = gate.run(project)
    assert loaded is not None, _describe(findings)
    known = {(item.rule, item.path, item.message) for item in baseline}
    return [item for item in findings if (item.rule, item.path, item.message) not in known]


def _new_findings(tmp_path: Path, baseline: list[gate.Finding], relative: str, appended: str) -> list[gate.Finding]:
    """Findings that appear only after ``appended`` is added to the end of ``relative`` in a copy."""
    project = _copy_project(tmp_path)
    target = project / relative
    target.write_text(target.read_text(encoding="utf-8") + "\n" + appended + "\n", encoding="utf-8")
    return _new_since(project, baseline)


@pytest.mark.parametrize("defect_class", sorted(CLASSES))
def test_tree_has_no_findings_of_the_defect_class(tree_findings: list[gate.Finding], defect_class: str) -> None:
    offending = [item for item in tree_findings if item.rule in CLASSES[defect_class]]
    assert not offending, f"{defect_class}:\n{_describe(offending)}"


def test_every_gate_rule_of_the_classes_is_classified_by_the_gate() -> None:
    classified = {f"DMS-{rule}" for rule in gate.RULES}
    unknown = set().union(*CLASSES.values()) - classified
    assert not unknown, f"rule IDs of the architecture checks without a gate classification: {sorted(unknown)}"


def test_gate_rejects_a_rule_id_with_a_suffix_after_its_number(tmp_path: Path) -> None:
    project = _copy_project(tmp_path)
    design = project / "DESIGN.md"
    text = design.read_text(encoding="utf-8").replace("DMS-FORM-005", "DMS-FORM-002a")
    design.write_text(text, encoding="utf-8")
    findings, loaded = gate.run(project)
    assert loaded is not None, _describe(findings)
    assert any(item.rule == "GATE-MAP" and "FORM-002a has an invalid rule ID" in item.message for item in findings)


QUEUE = "app/static/css/queue.css"
TILES = "app/static/css/tiles.css"
BASE = "app/templates/base.html"
MUTATIONS = {
    "fallback masks an undefined token": (
        TILES,
        ".tile-x { border-radius: var(--radius-2, 0.5rem); }",
        "DMS-TOK-004",
        "--radius-2",
    ),
    "undefined token reference": (QUEUE, ".queue-x { margin: var(--space-nope); }", "DMS-TOK-004", "--space-nope"),
    "undocumented important": (
        TILES,
        ".tile-x { color: var(--color-text) !important; }",
        "DMS-TOK-007",
        "!important",
    ),
    "page overrides a shared component": (
        QUEUE,
        ".queue-x .ui-button { background: var(--color-surface); }",
        "DMS-PAGE-002",
        "ui-button",
    ),
    "page override inside a media query": (
        QUEUE,
        "@media (min-width: 48rem) { .queue-x .ui-modal { padding: var(--space-4); } }",
        "DMS-MODAL-004",
        "ui-modal",
    ),
    "literal spacing": (QUEUE, ".queue-x { padding: 13px; }", "DMS-SPACE-001", "13px"),
    "literal radius": (QUEUE, ".queue-x { border-radius: 7px; }", "DMS-SIZE-003", "7px"),
    "literal font size": (QUEUE, ".queue-x { font-size: 15px; }", "DMS-TYPE-001", "15px"),
    "raw colour": (QUEUE, ".queue-x { color: #336699; }", "DMS-TOK-002", "#336699"),
    "literal z-index": (QUEUE, ".queue-x { z-index: 5; }", "DMS-ELEV-002", "z-index"),
    "local shadow": (QUEUE, ".queue-x { box-shadow: 0 1px 2px var(--color-text); }", "DMS-ELEV-001", "box-shadow"),
    "inline style in a template": (BASE, '<div style="color: red"></div>', "DMS-EXT-003", "inline style"),
    "undocumented variant in a template": (
        BASE,
        '<button class="ui-button ui-button-neon">x</button>',
        "DMS-VAR-002",
        "ui-button-neon",
    ),
}


@pytest.mark.parametrize("case", MUTATIONS.values(), ids=MUTATIONS.keys())
def test_gate_reports_each_violation_of_the_architecture_rules(
    tmp_path: Path, pristine_findings: list[gate.Finding], case: tuple[str, str, str, str]
) -> None:
    relative, appended, rule, fragment = case
    new = _new_findings(tmp_path, pristine_findings, relative, appended)
    matching = [item for item in new if item.rule == rule and fragment in item.message]
    assert matching, f"{rule} did not report {fragment!r}; new findings:\n{_describe(new)}"


LOGIN = "app/static/css/login.css"
EX_002_AGREEMENT = (
    "Agreed by the user on 2026-12-02 for Firefox and Chromium; extended by the user on 2026-12-06 only for WebKit "
    "`Load request cancelled` when the fixture marks that exact request open at persisted `pagehide`"
)
# Rules the gate decides through another gate rule or through a table row: one deliberate violation each.
# The rule status replays the same violation from tools/design_contract_demonstrations.json.
REPORTED_THROUGH = {
    demo.rule: demo
    for demo in (
        Demonstration("CARD-001", LOGIN, ".ui-card{padding:3px}", reports="PAGE-002"),
        Demonstration("CASC-002", LOGIN, ".demo{color:red !important}", reports="TOK-007"),
        Demonstration("COLOR-001", "app/static/css/tokens.css", ":root{--color-text:#fdfdfd}", reports="A11Y-001"),
        Demonstration("DESIGN-001", LOGIN, ".ui-card{padding:3px}", reports="PAGE-002"),
        Demonstration("EX-001", TILES, ".demo{color:red !important}", reports="TOK-007"),
        Demonstration("EXC-001", "DESIGN.md", f"{EX_002_AGREEMENT}|-", mode="replace"),
        Demonstration("EXT-001", LOGIN, ".demo{color:#123456}", reports="TOK-002"),
        Demonstration("KPI-001", LOGIN, ".demo{font-size:17px}", reports="TYPE-001"),
        Demonstration("PRIN-001", LOGIN, ".ui-card{padding:3px}", reports="PAGE-002"),
        Demonstration("PRIN-004", LOGIN, ".demo{border-radius:7px}", reports="SIZE-003"),
        Demonstration("THEME-005", LOGIN, ".demo{color:var(--color-does-not-exist)}", reports="TOK-004"),
    )
}


@pytest.mark.parametrize("rule", sorted(REPORTED_THROUGH))
def test_gate_reports_the_deliberate_violation_of_each_rule_it_reports_through_another(
    tmp_path: Path, pristine_findings: list[gate.Finding], rule: str
) -> None:
    demo = REPORTED_THROUGH[rule]
    project = _copy_project(tmp_path)
    assert (problem := apply_demonstration(project, demo)) is None, problem
    reported = f"DMS-{demo.reports or demo.rule}"
    new = _new_since(project, pristine_findings)
    assert any(item.rule == reported for item in new), f"{reported} stayed silent; new findings:\n{_describe(new)}"


def test_rule_status_replays_the_violations_tested_here() -> None:
    recorded, problem = load_demonstrations(gate.DEMONSTRATIONS)
    assert problem is None, problem
    assert {rule: recorded.get(rule) for rule in REPORTED_THROUGH} == REPORTED_THROUGH


# Rules with their own gate check: one deliberate violation each, replayed by the rule status.
OWN_CHECK_DEMONSTRATIONS = {
    demo.rule: demo
    for demo in (
        Demonstration("EXC-005", LOGIN, "/* stylelint-disable color-no-hex */"),
        Demonstration(
            "EXC-006",
            "DESIGN.md",
            "Until the listed browsers no longer report this abort on stream closure|2000-01-01",
            mode="replace",
        ),
        Demonstration("TABLE-004", "app/static/css/components.css", ".ui-table th{font-size:var(--font-size-caption)}"),
    )
}


@pytest.mark.parametrize("rule", sorted(OWN_CHECK_DEMONSTRATIONS))
def test_gate_reports_the_deliberate_violation_of_the_rule_with_its_own_check(
    tmp_path: Path, pristine_findings: list[gate.Finding], rule: str
) -> None:
    project = _copy_project(tmp_path)
    assert (problem := apply_demonstration(project, OWN_CHECK_DEMONSTRATIONS[rule])) is None, problem
    new = _new_since(project, pristine_findings)
    assert any(item.rule == f"DMS-{rule}" for item in new), f"DMS-{rule} stayed silent:\n{_describe(new)}"


def test_rule_status_replays_the_violations_of_the_rules_with_their_own_check() -> None:
    recorded, problem = load_demonstrations(gate.DEMONSTRATIONS)
    assert problem is None, problem
    assert {rule: recorded.get(rule) for rule in OWN_CHECK_DEMONSTRATIONS} == OWN_CHECK_DEMONSTRATIONS


_CONFIG_END = "\t],\n};"
UNDOCUMENTED_OVERRIDE = '\t\t{ files: ["login.css"], rules: { "color-no-hex": null } },\n'


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        pytest.param(UNDOCUMENTED_OVERRIDE, "names no DMS-EX-<nnn> row", id="relaxing-override-without-row"),
        pytest.param(
            "\t\t// DMS-EX-099 does not exist\n" + UNDOCUMENTED_OVERRIDE,
            "DMS-EX-099, which has no row",
            id="relaxing-override-names-unknown-row",
        ),
        pytest.param(
            "\t\t// DMS-EX-001 covers this override\n" + UNDOCUMENTED_OVERRIDE, None, id="relaxing-override-with-row"
        ),
        pytest.param(
            '\t\t{ files: ["login.css"], rules: { "color-no-hex": true } },\n', None, id="override-that-adds-a-rule"
        ),
        pytest.param(
            '\t\t{ files: ["tokens.css"], rules: { "color-no-hex": null, "color-named": null } },\n',
            None,
            id="tokens-override-of-the-two-colour-rules",
        ),
        pytest.param(
            '\t\t{ files: ["tokens.css"], rules: { "color-no-hex": null, "z-index": null } },\n',
            "names no DMS-EX-<nnn> row",
            id="tokens-override-of-a-further-rule",
        ),
        pytest.param(
            '\t\t{ files: ["tokens.css"], rules: { "function-disallowed-list": null } },\n',
            "names no DMS-EX-<nnn> row",
            id="tokens-override-of-another-rule-only",
        ),
        pytest.param(
            '\t\t{ files: ["login.css"], rules: { "color-no-hex": null, "color-named": null } },\n',
            "names no DMS-EX-<nnn> row",
            id="colour-rules-override-for-another-file",
        ),
        pytest.param(
            '\t\t{ files: ["tokens.css", "login.css"], rules: { "color-no-hex": null } },\n',
            "names no DMS-EX-<nnn> row",
            id="colour-rules-override-for-a-wider-file-scope",
        ),
    ],
)
def test_gate_reports_a_stylelint_config_override_that_names_no_exception_row(
    tmp_path: Path, pristine_findings: list[gate.Finding], entry: str, problem: str | None
) -> None:
    project = _copy_project(tmp_path)
    config = project / gate.STYLELINT_CONFIG
    text = config.read_text(encoding="utf-8")
    assert _CONFIG_END in text
    config.write_text(text.replace(_CONFIG_END, entry + _CONFIG_END), encoding="utf-8")
    new = [item for item in _new_since(project, pristine_findings) if item.rule == "DMS-EXC-005"]
    if problem is None:
        assert not new, _describe(new)
    else:
        assert any(problem in item.message for item in new), _describe(new)


@pytest.mark.parametrize(
    ("comment", "reported"),
    [
        pytest.param("/* stylelint-disable-next-line color-no-hex */", True, id="without-row"),
        pytest.param("/* stylelint-disable color-no-hex -- DMS-EX-099 */", True, id="unknown-row"),
        pytest.param("/* stylelint-disable-next-line color-no-hex -- DMS-EX-001: GridStack */", False, id="with-row"),
        pytest.param("/* stylelint-enable */", False, id="enable-is-no-suppression"),
    ],
)
def test_gate_reads_stylelint_disable_comments_against_the_exception_rows(
    tmp_path: Path, pristine_findings: list[gate.Finding], comment: str, reported: bool
) -> None:
    new = _new_findings(tmp_path, pristine_findings, LOGIN, comment)
    assert any(item.rule == "DMS-EXC-005" for item in new) is reported, _describe(new)


@pytest.mark.parametrize(
    ("expiry", "reported"),
    [
        pytest.param("2000-01-01", True, id="past-date"),
        pytest.param("Until 2000-01-01 or the layer change", True, id="past-date-in-a-condition"),
        pytest.param("9999-12-31", False, id="future-date"),
        pytest.param("Until the layer change of DMS-CASC-003 re-verifies it", False, id="named-condition"),
    ],
)
def test_gate_treats_an_iso_expiry_date_in_the_past_as_a_finding(
    tmp_path: Path, pristine_findings: list[gate.Finding], expiry: str, reported: bool
) -> None:
    project = _copy_project(tmp_path)
    design = project / "DESIGN.md"
    design.write_text(_exception_row_with(design.read_text(encoding="utf-8"), 6, expiry), encoding="utf-8")
    new = _new_since(project, pristine_findings)
    assert any(item.rule == "DMS-EXC-006" for item in new) is reported, _describe(new)
    assert not any(item.rule == "DMS-EXC-001" for item in new), "an empty-expiry finding belongs to DMS-EXC-001"


def test_empty_expiry_is_reported_by_exc_001_and_not_by_exc_006(
    tmp_path: Path, pristine_findings: list[gate.Finding]
) -> None:
    project = _copy_project(tmp_path)
    design = project / "DESIGN.md"
    design.write_text(_exception_row_with(design.read_text(encoding="utf-8"), 6, ""), encoding="utf-8")
    rules = {item.rule for item in _new_since(project, pristine_findings)}
    assert "DMS-EXC-001" in rules
    assert "DMS-EXC-006" not in rules


def test_gate_reports_a_table_header_without_the_label_size_token(
    tmp_path: Path, pristine_findings: list[gate.Finding]
) -> None:
    project = _copy_project(tmp_path)
    components = project / "app/static/css/components.css"
    text = components.read_text(encoding="utf-8")
    stripped = re.sub(r"(\.ui-table th \{[^}]*?)\n\s*font-size: var\(--font-size-label\);", r"\1", text, count=1)
    assert stripped != text
    components.write_text(stripped, encoding="utf-8")
    new = _new_since(project, pristine_findings)
    assert any(item.rule == "DMS-TABLE-004" and "sets no font-size" in item.message for item in new), _describe(new)


def _exception_row_with(text: str, index: int, value: str | None) -> str:
    """DESIGN.md text with cell ``index`` of the DMS-EX-001 row set to ``value`` (None drops it and all after)."""
    lines = text.splitlines()
    number = next(n for n, line in enumerate(lines) if line.startswith("| DMS-EX-001 |"))
    cells = lines[number].strip().strip("|").split("|")
    cells = cells[:index] if value is None else [*cells[:index], f" {value} ", *cells[index + 1 :]]
    lines[number] = "|" + "|".join(cells) + "|"
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize(
    ("index", "value", "missing"),
    [
        pytest.param(4, "", "check", id="empty-check"),
        pytest.param(5, "", "agreement", id="empty-agreement"),
        pytest.param(5, "TBD", "agreement", id="placeholder-agreement"),
        pytest.param(6, "", "expiry", id="empty-expiry"),
        pytest.param(5, None, "agreement", id="agreement-and-expiry-columns-dropped"),
    ],
)
def test_gate_reports_an_exception_row_without_check_agreement_or_expiry(
    tmp_path: Path, pristine_findings: list[gate.Finding], index: int, value: str | None, missing: str
) -> None:
    project = _copy_project(tmp_path)
    design = project / "DESIGN.md"
    design.write_text(_exception_row_with(design.read_text(encoding="utf-8"), index, value), encoding="utf-8")
    new = _new_since(project, pristine_findings)
    assert any(item.rule == "DMS-EXC-001" and f"no {missing}" in item.message for item in new), _describe(new)


@pytest.mark.parametrize(
    "appended",
    [
        pytest.param("/* .queue-x { padding: 13px; color: #336699; margin: var(--nope); } */", id="comment"),
        pytest.param(".queue-x { padding: var(--space-3); border-radius: var(--radius-md); }", id="tokens"),
    ],
)
def test_gate_reads_css_structure_and_not_text(
    tmp_path: Path, pristine_findings: list[gate.Finding], appended: str
) -> None:
    new = _new_findings(tmp_path, pristine_findings, "app/static/css/queue.css", appended)
    assert not new, _describe(new)


def _literal_of(token: str) -> str:
    values = [d.value for block in stylesheet("tokens.css") for d in block.decls if d.name == token]
    assert len(values) == 1, f"{token} must be defined once in tokens.css, found {values}"
    assert "var(" not in values[0], f"{token} is not a literal"
    return values[0]


def _repeated_size_literals(blocks: list[tuple[str, Block]]) -> list[str]:
    token_of: dict[str, list[str]] = {}
    for token in SIZE_TOKENS:
        token_of.setdefault(_literal_of(token), []).append(token)
    return [
        f"{name}:{decl.line} {decl.name}: {decl.value} repeats {' or '.join(token_of[part])}"
        for name, block in blocks
        if name != "tokens.css"
        for decl in block.decls
        if decl.name in SIZE_PROPERTIES
        for part in re.split(r"[\s(),]+", decl.value)
        if part in token_of
    ]


def test_size_tokens_are_not_repeated_as_literals() -> None:
    assert not (repeats := _repeated_size_literals(own_blocks())), "\n".join(repeats)


def test_repeated_size_literal_check_reads_values_and_not_comments() -> None:
    control = _literal_of("--control-height")
    css = f".a {{ min-height: {control}; }} /* .b {{ height: {control}; }} */ .c {{ width: 3px; }}"
    flagged = _repeated_size_literals([("queue.css", block) for block in parse_css(css)])
    assert len(flagged) == 1
    assert "--control-height" in flagged[0]


MAP_ROW_CELLS = 5
MAP_STATES = frozenset({"present", "partial", "to add", "manual", "none", "n/a"})
# States that name a gap; a rule that is due carries a check or a manual procedure instead (DMS-MAP-004).
MAP_OPEN = frozenset({"to add", "none"})
# Mechanisms of DESIGN.md 10.1 that stand for one fixed file.
MAP_FILES = {
    "GATE": "tools/check_design_contract.py",
    "LINT": "tools/stylelint.config.mjs",
    "AXE": "tests/layout/browser/accessibility.spec.mjs",
    "T-TPL": "tests/layout/test_templates.py",
    "T-MAC": "tests/layout/test_macros.py",
    "T-SAFE": "tests/layout/test_template_safety.py",
    "T-THEME": "tests/layout/test_theme_contrast.py",
    "T-ARCH": "tests/layout/test_css_architecture.py",
    "T-FONT": "tests/layout/test_typography_assets.py",
    "T-DC": "tests/layout/test_design_contract.py",
    "T-SCR": "tests/layout/test_scroll_and_pinned.py",
}
_MAP_FIXED = re.compile(r"\b(?:GATE|LINT|AXE|T-(?:TPL|MAC|SAFE|THEME|ARCH|FONT|DC|SCR))\b")
_MAP_NAMED = re.compile(r"\b(PW|T-JS|T-WEB) ([a-z][\w-]*)")
_MAP_ANY = re.compile(r"\b(?:GATE|LINT|AXE|T-[A-Z]+|PW [a-z])")
_MAP_PROCEDURE = re.compile(r"\bMP-(\d+)\b")
_MAP_GENERIC = frozenset({"specs", "spec"})


def _named_check_exists(root: Path, kind: str, name: str) -> bool:
    if kind == "PW":
        return any((root / "tests/layout/browser").rglob(f"{name}.spec.mjs"))
    folder, pattern = ("tests/js", f"{name}.test.mjs") if kind == "T-JS" else ("tests/web", f"{name}.py")
    return any((root / folder).rglob(pattern))


def map_problems(text: str, root: Path = ROOT) -> list[str]:
    """Problems of the rule map in DESIGN.md 10.2 against the defined rules, the gate classification and 10.3."""
    design = gate.Design(text)
    defined = design.rule_ids()
    procedures = {cells[0] for _, cells in design.table_rows("10.3") if re.fullmatch(r"MP-\d+", cells[0])}
    problems: list[str] = []
    mapped: set[str] = set()
    for line, cells in design.table_rows("10.2"):
        if not cells[0].startswith("DMS-"):
            continue
        rule = cells[0].removeprefix("DMS-")
        where = f"DESIGN.md:{line} DMS-{rule}"
        if len(cells) != MAP_ROW_CELLS:
            problems.append(f"{where}: the row has {len(cells)} cells, not {MAP_ROW_CELLS}")
            continue
        _, _, level, check, state = cells
        if rule in mapped:
            problems.append(f"{where}: second row for the rule")
        mapped.add(rule)
        if rule not in defined:
            problems.append(f"{where}: the rule is not defined")
        elif rule in gate.RULES and level != gate.RULES[rule][0]:
            problems.append(f"{where}: level {level} differs from the gate classification {gate.RULES[rule][0]}")
        if state not in MAP_STATES:
            problems.append(f"{where}: state '{state}' is not one of {sorted(MAP_STATES)}")
        if state in MAP_OPEN and level != "N":
            problems.append(f"{where}: state '{state}' leaves a due rule without a check or a manual procedure")
        if state == "n/a" and level != "N":
            problems.append(f"{where}: only a rule of level N has the state n/a")
        named = {f"MP-{number}" for number in _MAP_PROCEDURE.findall(check)}
        problems.extend(f"{where}: names {name}, which 10.3 does not define" for name in sorted(named - procedures))
        if (level == "M" or state == "manual") and not named:
            problems.append(f"{where}: a manual check names no procedure of 10.3")
        if state in {"present", "partial"} and level != "N" and not _MAP_ANY.search(check):
            problems.append(f"{where}: state {state} names no check mechanism")
        problems.extend(
            f"{where}: {token} resolves to {MAP_FILES[token]}, which does not exist"
            for token in sorted(set(_MAP_FIXED.findall(check)))
            if not (root / MAP_FILES[token]).is_file()
        )
        problems.extend(
            f"{where}: {kind} {name} resolves to no file"
            for kind, name in sorted(set(_MAP_NAMED.findall(check)))
            if name not in _MAP_GENERIC and not _named_check_exists(root, kind, name)
        )
    problems.extend(
        f"DMS-{rule}: the rule has no row in the rule map of 10.2" for rule in sorted(set(defined) - mapped)
    )
    return problems


def test_every_rule_has_one_valid_map_row_with_resolvable_checks() -> None:
    """DMS-MAP-001: every rule has exactly one valid map row; the negative cases are MAP_MUTATIONS below."""
    problems = map_problems((ROOT / "DESIGN.md").read_text(encoding="utf-8"))
    assert not problems, "\n".join(problems)


def _edit_row(text: str, rule: str, old: str, new: str) -> str:
    prefix = f"| DMS-{rule} |"
    lines = text.split("\n")
    index = next(i for i, line in enumerate(lines) if line.startswith(prefix))
    assert old in lines[index], f"{old!r} not in the row of DMS-{rule}"
    lines[index] = lines[index].replace(old, new, 1)
    return "\n".join(lines)


MAP_MUTATIONS = {
    "a rule without a row": (
        lambda t: t.replace("| DMS-TOK-004 |", "| DMS-TOK-004x |", 1),
        "DMS-TOK-004: the rule has no row",
    ),
    "a row of an undefined rule": (
        lambda t: t.replace("| DMS-TOK-004 |", "| DMS-TOK-999 |", 1),
        "DMS-TOK-999: the rule is not defined",
    ),
    "a level that differs from the gate": (
        lambda t: _edit_row(t, "TOK-004", "| A |", "| M |"),
        "differs from the gate classification",
    ),
    "an unknown state": (lambda t: _edit_row(t, "TOK-004", "| present |", "| done |"), "state 'done'"),
    "a present state without a mechanism": (
        lambda t: _edit_row(t, "TOK-004", "GATE", "review"),
        "names no check mechanism",
    ),
    "a manual check without a procedure": (lambda t: _edit_row(t, "PRIN-006", "MP-1", "review"), "names no procedure"),
    "an undefined procedure": (
        lambda t: _edit_row(t, "PRIN-006", "MP-1", "MP-99"),
        "MP-99, which 10.3 does not define",
    ),
    "a due rule whose check is still to add": (
        lambda t: _edit_row(t, "SIZE-004", "| present |", "| to add |"),
        "leaves a due rule without a check",
    ),
    "a browser spec that does not exist": (
        lambda t: _edit_row(t, "VP-004", "PW reflow", "PW landscapes"),
        "PW landscapes resolves to no file",
    ),
    "a unit test that does not exist": (
        lambda t: _edit_row(t, "SCROLL-005", "T-JS live", "T-JS lives"),
        "T-JS lives resolves to no file",
    ),
}


@pytest.mark.parametrize("case", MAP_MUTATIONS.values(), ids=MAP_MUTATIONS.keys())
def test_rule_map_check_reports_each_defect_of_the_map(case) -> None:
    mutate, expected = case
    problems = map_problems(mutate((ROOT / "DESIGN.md").read_text(encoding="utf-8")))
    assert any(expected in problem for problem in problems), f"expected {expected!r} in {problems}"


def test_open_only_rule_status_lists_just_rules_the_gate_does_not_show_as_verified() -> None:
    records = [
        {
            "rule": "DMS-A-001",
            "layer": "static gate",
            "implemented": "gate",
            "verified": "verified",
            "reason": "ok",
            "specified": True,
            "verified_scope": "",
        },
        {
            "rule": "DMS-A-002",
            "layer": "manual acceptance",
            "implemented": "manual",
            "verified": "not decided by the gate",
            "reason": "owning layer",
            "specified": True,
            "verified_scope": "",
        },
        {
            "rule": "DMS-A-003",
            "layer": "unknown",
            "implemented": "n/a",
            "verified": "not applicable",
            "reason": "n/a",
            "specified": True,
            "verified_scope": "",
        },
        {
            "rule": "DMS-A-004",
            "layer": "static gate",
            "implemented": "gate",
            "verified": "unknown",
            "reason": "silent",
            "specified": True,
            "verified_scope": "",
        },
    ]
    assert [item["rule"] for item in open_records(records)] == ["DMS-A-004"]
    table = render_markdown(records, only_open=True)
    assert "1 of 4 rules are open" in table and "1 rules are decided by another layer (1 manual acceptance)" in table
    assert "DMS-A-004" in table and not {"DMS-A-001", "DMS-A-002", "DMS-A-003"} & set(table.split())


@pytest.mark.parametrize(
    ("level", "implemented"),
    [
        pytest.param("M", "manual", id="manual-rule-ignores-an-id-mention"),
        pytest.param("B", "test", id="test-rule-cites"),
    ],
)
def test_rule_status_attributes_a_manual_rule_to_the_manual_layer_not_to_a_test_that_mentions_it(
    tmp_path: Path, level: str, implemented: str
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_mention.py").write_text(
        '"""A new element needs its row (DMS-ZZZ-001)."""\n', encoding="utf-8"
    )
    inputs = StatusInputs(tmp_path, {"ZZZ-001": 1}, {"ZZZ-001": (level, "note")}, set(), [], lambda _: [], {})
    (record,) = build_status(inputs)
    assert record["implemented"] == implemented, record


def test_demonstration_copy_leaves_out_symlinks_that_leave_the_project(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    project = tmp_path / "project"
    css = project / "app/static/css"
    css.mkdir(parents=True)
    (project / "DESIGN.md").write_text("design", encoding="utf-8")
    (css / "a.css").write_text("a{}", encoding="utf-8")
    (css / "leak.css").symlink_to(outside)
    (project / "app/static/vendor").mkdir()
    (project / "app/static/vendor/v.css").symlink_to(outside)
    seen: list[set[str]] = []

    def run(copy: Path) -> list[gate.Finding]:
        seen.append({path.relative_to(copy).as_posix() for path in copy.rglob("*") if path.is_file()})
        return []

    demo = Demonstration("TOK-001", "app/static/css/a.css", "b{}")
    _demonstrate(project, demo, run)
    assert seen[0] == {"DESIGN.md", "app/static/css/a.css"}


@pytest.mark.parametrize(
    ("entry", "id_text"),
    [
        pytest.param({"file": "a", "append": "no separator", "mode": "replace"}, "needs a value", id="replace-no-bar"),
        pytest.param({"file": "a", "append": "x", "mode": "swap"}, "needs a value", id="swap-no-bar"),
        pytest.param({"file": "a", "append": "x", "mode": "bogus"}, "is unknown", id="unknown-mode"),
    ],
)
def test_invalid_demonstration_is_reported_with_its_id_and_never_crashes(
    tmp_path: Path, entry: dict[str, str], id_text: str
) -> None:
    path = tmp_path / "demos.json"
    path.write_text(json.dumps({"DMS-TOK-001": entry}), encoding="utf-8")
    recorded, problem = load_demonstrations(path)
    assert problem is not None
    assert "DMS-TOK-001" in problem
    assert id_text in problem
    assert id_text in (apply_demonstration(tmp_path, recorded["TOK-001"]) or "")
