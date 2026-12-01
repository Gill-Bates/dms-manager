#!/usr/bin/env python3
#
# tests/layout/test_typography_assets.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The font files of the active typography (DMS-PRIN-005, 3.2) are referenced, present and the only families in use."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "app" / "static"
TEMPLATES = ROOT / "app" / "templates"
SANS = "IBM Plex Sans"
MONO = "JetBrains Mono"
# The weight tokens of DESIGN.md 3.2 that the sans face has to provide: regular, medium, semibold, bold.
SANS_WEIGHTS = {400, 500, 600, 700}
MONO_WEIGHTS = {400}
FONT_STYLESHEETS = {
    SANS: STATIC / "vendor" / "ibm-plex-sans" / "ibm-plex-sans.css",
    MONO: STATIC / "vendor" / "jetbrains-mono" / "jetbrains-mono.css",
}
REQUIRED_WEIGHTS = {SANS: SANS_WEIGHTS, MONO: MONO_WEIGHTS}
RETIRED_FAMILIES = ("Inter", "Plus Jakarta Sans")
FACE = re.compile(r"@font-face\s*\{(?P<body>[^}]*)\}", re.DOTALL)


def _declaration(body: str, name: str) -> str:
    match = re.search(rf"{name}\s*:\s*([^;]+);", body)
    assert match, f"@font-face without {name}"
    return match.group(1).strip()


def _faces(stylesheet: Path) -> list[dict[str, str]]:
    return [
        {
            "family": _declaration(match["body"], "font-family").strip("'\""),
            "weight": _declaration(match["body"], "font-weight"),
            "src": _declaration(match["body"], "src"),
        }
        for match in FACE.finditer(stylesheet.read_text(encoding="utf-8"))
    ]


def _stylesheet_links(markup: str) -> list[str]:
    return re.findall(r'<link[^>]*rel="stylesheet"[^>]*href="([^"]+)"', markup)


def test_base_template_links_the_active_font_stylesheets_before_the_own_stylesheets() -> None:
    links = _stylesheet_links((TEMPLATES / "base.html").read_text(encoding="utf-8"))
    for stylesheet in FONT_STYLESHEETS.values():
        assert "/static/" + stylesheet.relative_to(STATIC).as_posix() in links
    own = links.index("/static/css/tokens.css")
    assert all(
        links.index("/static/" + stylesheet.relative_to(STATIC).as_posix()) < own
        for stylesheet in FONT_STYLESHEETS.values()
    )


@pytest.mark.parametrize("family", sorted(FONT_STYLESHEETS))
def test_font_stylesheet_declares_the_family_and_every_required_weight(family: str) -> None:
    faces = _faces(FONT_STYLESHEETS[family])
    assert faces
    assert {face["family"] for face in faces} == {family}
    assert {int(face["weight"]) for face in faces} >= REQUIRED_WEIGHTS[family]


@pytest.mark.parametrize("family", sorted(FONT_STYLESHEETS))
def test_every_declared_font_file_exists_and_is_a_woff2_font(family: str) -> None:
    stylesheet = FONT_STYLESHEETS[family]
    for face in _faces(stylesheet):
        urls = re.findall(r"url\(\s*['\"]?([^'\")\s]+)['\"]?\s*\)", face["src"])
        assert urls, f"{family} {face['weight']} names no font file"
        for url in urls:
            assert not url.startswith(("http:", "https:", "//")), f"{url} is not served locally"
            font = (stylesheet.parent / url).resolve()
            assert font.is_relative_to(STATIC), f"{url} leaves the static root"
            assert font.is_file(), f"{url} is missing"
            assert font.read_bytes()[:4] == b"wOF2", f"{url} is not a woff2 file"


@pytest.mark.parametrize("family", sorted(FONT_STYLESHEETS))
def test_font_licence_ships_with_the_font_files(family: str) -> None:
    assert (FONT_STYLESHEETS[family].parent / "LICENSE").is_file()


def test_tokens_define_the_two_families_and_the_display_alias() -> None:
    tokens = (STATIC / "css" / "tokens.css").read_text(encoding="utf-8")
    sans = re.search(r"--font-sans\s*:\s*([^;]+);", tokens)
    mono = re.search(r"--font-mono\s*:\s*([^;]+);", tokens)
    display = re.search(r"--font-display\s*:\s*([^;]+);", tokens)
    assert sans and sans[1].split(",")[0].strip().strip("'\"") == SANS
    assert mono and mono[1].split(",")[0].strip().strip("'\"") == MONO
    assert display and display[1].strip() == "var(--font-sans)"


def test_no_own_stylesheet_or_template_names_a_family_directly() -> None:
    # Only the tokens name a family (DMS-TOK-001); every other rule reads --font-sans, --font-display or --font-mono.
    offenders = []
    for path in [*sorted((STATIC / "css").glob("*.css")), *sorted(TEMPLATES.rglob("*.html"))]:
        if path.name == "tokens.css":
            continue
        values = re.findall(r"font-family\s*:\s*([^;}\n]+)", path.read_text(encoding="utf-8"))
        allowed = r"\s*(var\(--font-(sans|display|mono)\)|inherit)\s*(!important)?\s*$"
        offenders.extend(
            f"{path.relative_to(ROOT)}: {value.strip()}" for value in values if not re.match(allowed, value)
        )
    assert offenders == []


def test_retired_families_are_not_referenced_by_the_application() -> None:
    markup = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert "/vendor/inter/" not in markup
    assert "/vendor/plus-jakarta-sans/" not in markup
    sources = [
        *sorted((STATIC / "css").glob("*.css")),
        *sorted((STATIC / "js").glob("*.js")),
        *sorted(TEMPLATES.rglob("*.html")),
    ]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for family in RETIRED_FAMILIES:
            assert not re.search(rf"['\"]{family}['\"]", text), (
                f"{path.relative_to(ROOT)} names the retired family {family}"
            )
