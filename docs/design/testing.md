# Design contract: testing procedures

`DESIGN.md` in the repository root is the sole normative source of the GUI design contract. This page contains no independent or contradicting design rules; it explains how to run and report the checks that the rules name. Where this page and the contract differ, the contract wins and this page is corrected (DMS-CHG-006). Rules are referenced by ID only.

The reader is a developer or reviewer who changes templates, stylesheets or scripts and has to show that the contract still holds.

## Check layers

Each rule has a row in the rule map of the contract (DMS-MAP-001) with its owner, check and state. The layers below are the mechanisms those rows name.

| Layer | Command | Proves | Does not prove |
| --- | --- | --- | --- |
| Static gate (GATE) | `python3 tools/check_design_contract.py` | Rule IDs match their classification (GATE-MAP); statically decidable CSS, template and token rules | Rendered layout, behaviour |
| Template and macro tests (T-TPL, T-MAC) | `uv run --no-sync pytest tests/layout/test_templates.py tests/layout/test_macros.py` | Token pairs, static CSS and template checks, macro markup | Rendered layout |
| Script tests (T-JS) | `npm test` | Script logic | Rendering |
| Browser specs (PW) | `npx playwright test <spec>` | Computed layout, geometry, keyboard and focus behaviour in the engines run | Real mobile browsers, assistive technology |
| Manual procedures (MP-n) | Section 10.3 of the contract | What the procedure names, with its evidence | Anything without a record |

`python3 tools/check_design_contract.py --list-rules` prints the machine-readable classification (levels A, P, B, M, N) that mirrors the rule map.

## Running the checks

Run the narrowest check that covers the change. Heavy suites go through the wrapper (DMS-GATE-006):

```bash
# static gate (light, no wrapper needed)
python3 tools/check_design_contract.py

# layout template and macro tests
uv run --no-sync pytest tests/layout/test_templates.py tests/layout/test_macros.py

# one browser spec in one engine
DMS_MANAGER_BROWSERS=chromium tools/run-limited.sh npx playwright test tests/layout/browser/dialog.spec.mjs

# the complete browser matrix and complete Node run, once, before the final commit
tools/run-limited.sh npx playwright test
tools/run-limited.sh npm test
```

- `DMS_MANAGER_BROWSERS=<list>` selects engines (`chromium`, `firefox`, `webkit`); the default runs all three. `DMS_MANAGER_E2E_PORT` separates parallel sessions, one run per port.
- Print the current resource budget with `node tools/test-budget.mjs`. Never end another session's browser or test processes.
- Wait on state signals (`expect.poll`, `waitForFunction`); do not add `waitForTimeout` or raise timeouts to turn a run green. Disposable output (traces, screenshots, reports) stays outside the repository except the folders the configuration owns.

## Test matrix in practice

The engine, width and theme combinations of the contract (DMS-GATE-004) are defined in `tools/browser_matrix.py`; `tools/browser_shards.py` splits them into CI jobs, and `tests/tools/test_browser_matrix.py` tests the definition.

| Dimension | Values |
| --- | --- |
| Engines | Chromium, Firefox, WebKit (Playwright projects named after the engine) |
| Widths (CSS px) | 320, 360, 375, 768, 1024, 1280, 1440, 1920 |
| Themes | Light, Dark, System (with emulated light and dark OS preference) |
| Suites | functional (stateful workflows), responsive (shell and design-contract specs) |

Targeted checks that the viewport matrix does not replace are touch input, landscape (640x360), text scale 100 % and 200 %, and browser zoom (DMS-GATE-004). Dashboard viewport fit has its own criteria in `tests/README.md` in the repository.

Known gaps between the contract and the repository (status when this page was written): `WIDTHS` in `tests/layout/browser/support.mjs` lists five widths, not the eight of the matrix; the rule map marks which browser checks are `to add` or `none`. A rule in one of these states is an open item, not a covered rule (DMS-EVID-004).

## Evidence levels in practice

The levels and the claims each supports are defined in DMS-EVID-002, DMS-EVID-005 and DMS-EVID-006; the terms (CSS viewport, browser zoom, text scale, browser emulation, simulator, real device) are in section 7.3 of the contract. Practical consequences:

- This repository's browser specs run desktop engines with the viewport, touch and theme parameters the spec sets. They are E-ENGINE evidence. A Playwright WebKit run is not Safari on iOS.
- Name the profile for what it configures: `webkit-390x844-touch`, not "iPhone". The words "iPhone", "iOS" and "Safari" belong only to simulator or real-device records (DMS-MEAS-003).
- Keyboard-under-fixed-UI, safe-area insets, dynamic toolbars and scroll lock behind a dialog on iOS are closed only by a real-device record (MP-4). A simulator run may reproduce a defect and does not close the rule.
- A check that did not run, or was skipped, is reported as not run (DMS-EVID-001).

## Report template

A report that claims evidence lists, per claim (the rows below are illustrative, not a record of a run):

| Rule ID | Check (spec or command) | Configuration (engine, CSS viewport, theme, text scale, input) | Level | Result | State |
| --- | --- | --- | --- | --- | --- |
| DMS-DASH-004 | `dashboard.spec.mjs` (Edit dashboard cases) | chromium, 1280x720, light | E-ENGINE | passed | present |
| DMS-VP-003 | MP-4 | not run | E-IOS | unverified | manual |

Report baseline findings that the change did not cause separately from defects the change introduced. Findings are never hidden by narrowing a check (DMS-EXC-004, DMS-CHG-004).

## Manual procedures

MP-1 to MP-7 (design review, colour independence, assistive-technology pass, iPhone acceptance, hover review, report and title review, change and exception review) are defined in section 10.3 of the contract with who performs them, when and which evidence they leave. A manual check without that evidence counts as not run (DMS-MAP-003).
