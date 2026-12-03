#!/usr/bin/env python3
#
# tests/layout/html_structure.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""A small structural HTML reader for template tests: elements, attributes and id and ARIA reference resolution."""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})
# Attributes whose value is a space separated list of ids of other elements.
ID_LIST_REFERENCES = (
    "aria-labelledby",
    "aria-describedby",
    "aria-controls",
    "aria-owns",
    "aria-flowto",
    "aria-details",
)
# Attributes whose value is one id of another element.
ID_REFERENCES = ("for", "aria-activedescendant", "list")


def template_environment() -> Environment:
    """Jinja2 environment over the application templates with the application's HTML autoescaping."""
    templates = Path(__file__).resolve().parents[2] / "app" / "templates"
    return Environment(loader=FileSystemLoader(templates), autoescape=select_autoescape(("html", "xml")))


@dataclass(eq=False)
class Element:
    tag: str
    attrs: dict[str, str | None]
    parent: Element | None = None
    children: list[Element] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)

    def get(self, name: str) -> str | None:
        return self.attrs.get(name)

    def has(self, name: str) -> bool:
        return name in self.attrs

    @property
    def classes(self) -> set[str]:
        return set((self.get("class") or "").split())

    @property
    def text(self) -> str:
        """Own text and the text of every descendant, whitespace normalised."""
        parts = [*self.text_parts, *(child.text for child in self.children)]
        return " ".join(" ".join(parts).split())

    @property
    def name_text(self) -> str:
        """Like text, but without subtrees hidden from assistive technology (aria-hidden="true")."""
        parts = list(self.text_parts)
        parts.extend(child.name_text for child in self.children if child.get("aria-hidden") != "true")
        return " ".join(" ".join(parts).split())

    def descendants(self) -> list[Element]:
        found: list[Element] = []
        for child in self.children:
            found.append(child)
            found.extend(child.descendants())
        return found

    def ancestors(self) -> list[Element]:
        chain: list[Element] = []
        node = self.parent
        while node is not None:
            chain.append(node)
            node = node.parent
        return chain


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("#document", {})
        self._open = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = Element(tag, dict(attrs), parent=self._open[-1])
        self._open[-1].children.append(element)
        if tag not in VOID:
            self._open.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = Element(tag, dict(attrs), parent=self._open[-1])
        self._open[-1].children.append(element)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._open) - 1, 0, -1):
            if self._open[index].tag == tag:
                del self._open[index:]
                return

    def handle_data(self, data: str) -> None:
        self._open[-1].text_parts.append(data)


class Document:
    def __init__(self, markup: str) -> None:
        builder = _Builder()
        builder.feed(markup)
        builder.close()
        self.root = builder.root
        self.elements = self.root.descendants()

    def find_all(self, tag: str | None = None, **attrs: str | bool) -> list[Element]:
        """Elements by tag and attribute; an attribute value of True only requires presence."""
        matches = []
        for element in self.elements:
            if tag and element.tag != tag:
                continue
            if all(element.has(name) if value is True else element.get(name) == value for name, value in attrs.items()):
                matches.append(element)
        return matches

    def one(self, tag: str | None = None, **attrs: str | bool) -> Element:
        found = self.find_all(tag, **attrs)
        assert len(found) == 1, f"expected exactly one <{tag}> with {attrs}, found {len(found)}"
        return found[0]

    def by_id(self, element_id: str) -> Element | None:
        found = [element for element in self.elements if element.get("id") == element_id]
        return found[0] if found else None

    def duplicate_ids(self) -> list[str]:
        seen: dict[str, int] = {}
        for element in self.elements:
            element_id = element.get("id")
            if element_id:
                seen[element_id] = seen.get(element_id, 0) + 1
        return sorted(name for name, count in seen.items() if count > 1)

    def unresolved_references(self) -> list[str]:
        """Every id reference (ARIA lists, for, list, aria-activedescendant) that names no element of the fragment."""
        ids = {element.get("id") for element in self.elements if element.get("id")}
        missing = []
        for element in self.elements:
            targets = [(name, target) for name in ID_LIST_REFERENCES for target in (element.get(name) or "").split()]
            targets += [(name, element.get(name)) for name in ID_REFERENCES if element.get(name)]
            missing.extend(f"<{element.tag}> {name}={target!r}" for name, target in targets if target not in ids)
        return missing


def accessible_text(document: Document, element: Element) -> str:
    """The name an element gets from aria-labelledby, else aria-label (static approximation of the accessible name)."""
    labelled = [document.by_id(target) for target in (element.get("aria-labelledby") or "").split()]
    if labelled:
        return " ".join(item.text for item in labelled if item is not None)
    return (element.get("aria-label") or "").strip()
