#!/usr/bin/env python3
#
# tools/browser_matrix.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Single source of truth for the required Playwright matrix of the browser gate.

It holds the engines, the two suites with their spec classification, the job combinations (engine x suite
x shard) and the required executed cases of the responsive matrix of DESIGN.md (design-contract-v1,
DMS-GATE-004 and the System theme of DMS-MEAS-002). browser_shards.py and the CI workflow read these data;
tools/run-browser-engines.sh keeps its own copy of the engine list.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

BROWSERS: Final = ("chromium", "firefox", "webkit")
FUNCTIONAL: Final = "functional"
RESPONSIVE: Final = "responsive"
SUITES: Final = (FUNCTIONAL, RESPONSIVE)
SHARDS: Final = 2

# Shell and design-contract specs form the responsive suite; every other spec is a stateful workflow.
RESPONSIVE_FILES: Final = (
    "responsive.spec.mjs",
    "shell-layout.spec.mjs",
    "responsive-matrix.spec.mjs",
    "reflow.spec.mjs",
    "layout-measure.spec.mjs",
)
RESPONSIVE_DIRS: Final = ("design-contract",)
# Reference images exist for Chromium only, so these layers run on no other engine.
ENGINES_OF_DIR: Final = {"visual": ("chromium",)}
# Layers that stay out of the required set until the user's baseline release exists (Amendment 5 item 3).
# A clean CI checkout sees the release only through this tracked marker.
HELD_LAYERS: Final = ("visual",)
RELEASE_MARKERS: Final = (".agents/reference/visual-baseline-release.md",)
REPO_ROOT: Final = Path(__file__).resolve().parent.parent
WAITING_STATE: Final = "waiting for approved baselines"

WIDTHS: Final = (320, 360, 375, 768, 1024, 1280, 1440, 1920)
THEMES: Final = ("light", "dark", "system")
OS_SCHEMES: Final = ("light", "dark")
# Combinations a suite legitimately lacks on an engine; empty because every suite has specs for every engine.
ABSENT_JOBS: Final[dict[tuple[str, str], str]] = {}
ANY_TITLE: Final = "*"
_WEBKIT_ABORT: Final = "a WebKit stream abort is tolerated only when that request was open at persisted pagehide"
_LIVE_TAIL_ABORT: Final = (
    "a live-tail fetch aborted on its own is reported at once by Chromium even when a navigation follows directly"
)
_PAGEHIDE_ABORTS: Final = (
    "is not recorded after a persisted pagehide with the request in flight",
    "is recorded when the stream is closed without a pagehide or a navigation",
    "a refused connection and an HTTP 503 are recorded",
)
# (spec file, engine, test title) of tests that skip because Playwright cannot emulate the feature on that engine;
# any other skip fails the gate. The title is ANY_TITLE for a whole spec file.
DECLARED_SKIPS: Final = frozenset(
    {
        ("design-contract/layout-rules.spec.mjs", "firefox", ANY_TITLE),
        ("design-contract/layout-rules.spec.mjs", "webkit", ANY_TITLE),
        # Engine-specific diagnostics tests report navigation aborts differently and skip on the other engines.
        ("diagnostics.spec.mjs", "chromium", _WEBKIT_ABORT),
        ("diagnostics.spec.mjs", "firefox", _WEBKIT_ABORT),
        ("diagnostics.spec.mjs", "firefox", _LIVE_TAIL_ABORT),
        ("diagnostics.spec.mjs", "webkit", _LIVE_TAIL_ABORT),
        *(("diagnostics.spec.mjs", engine, title) for engine in ("firefox", "webkit") for title in _PAGEHIDE_ABORTS),
    }
)


@dataclass(frozen=True, order=True)
class Job:
    browser: str
    suite: str
    shard: int
    total: int

    @property
    def name(self) -> str:
        return f"playwright-{self.browser}-{self.suite}-shard-{self.shard}-of-{self.total}"


@dataclass(frozen=True, order=True)
class Case:
    """A required executed case; os_scheme is set only where the theme is System."""

    browser: str
    width: int
    theme: str
    os_scheme: str | None


def _norm(file: str) -> str:
    return file.replace("\\", "/").removeprefix("./")


def in_dir(file: str, directory: str) -> bool:
    """Whether a spec file given relative to the test root lies below the directory."""
    return _norm(file).startswith(f"{directory}/")


def is_declared_skip(file: str, browser: str, title: str) -> bool:
    spec = _norm(file)
    return (spec, browser, title) in DECLARED_SKIPS or (spec, browser, ANY_TITLE) in DECLARED_SKIPS


def suite_of(file: str) -> str:
    """Suite of a spec file given relative to the test root."""
    if _norm(file) in RESPONSIVE_FILES or any(in_dir(file, directory) for directory in RESPONSIVE_DIRS):
        return RESPONSIVE
    return FUNCTIONAL


def runs_on(file: str, browser: str) -> bool:
    return all(browser in engines for directory, engines in ENGINES_OF_DIR.items() if in_dir(file, directory))


def baselines_released(root: Path = REPO_ROOT) -> bool:
    """True once a release marker file exists; a missing marker means the visual layer is not required yet."""
    return any((root / marker).is_file() for marker in RELEASE_MARKERS)


def held_layers(hold_unreleased: bool, root: Path = REPO_ROOT) -> tuple[str, ...]:
    """Layers kept out of the required set: HELD_LAYERS while unreleased and the hold is requested."""
    return HELD_LAYERS if hold_unreleased and not baselines_released(root) else ()


def spec_files(spec_root: Path, browser: str, suite: str, held: tuple[str, ...] = ()) -> list[str]:
    """Sorted spec files below the test root that belong to the suite and run on the engine, minus held layers."""
    files = (path.relative_to(spec_root).as_posix() for path in spec_root.rglob("*.spec.mjs"))
    return sorted(
        file
        for file in files
        if suite_of(file) == suite and runs_on(file, browser) and not any(in_dir(file, d) for d in held)
    )


def jobs(browsers: tuple[str, ...] = BROWSERS, suites: tuple[str, ...] = SUITES, total: int = SHARDS) -> list[Job]:
    return [
        Job(browser, suite, shard, total)
        for browser in browsers
        for suite in suites
        for shard in range(1, total + 1)
        if (browser, suite) not in ABSENT_JOBS
    ]


def responsive_cases(browsers: tuple[str, ...] = BROWSERS) -> list[Case]:
    """Light and Dark once per width; System under both OS preferences, which makes 24 extra cases of 96."""
    cases = [
        Case(browser, width, theme, scheme)
        for browser in browsers
        for width in WIDTHS
        for theme in THEMES
        for scheme in (OS_SCHEMES if theme == "system" else (None,))
    ]
    return sorted(cases)


def base_combinations() -> int:
    """The 72 combinations the freeze counts: engines x widths x theme choices."""
    return len(BROWSERS) * len(WIDTHS) * len(THEMES)
