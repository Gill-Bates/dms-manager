#!/usr/bin/env python3
#
# tests/config/test_parsers.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Parsers and printers of the DMS configuration files, including Property 1 (round trip)."""

from __future__ import annotations

import string
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.adapters.formats import (
    ACCOUNTS_FORMAT,
    FORMATS_BY_FILE,
    QUOTAS_FORMAT,
    REGEXP_FORMAT,
    VIRTUAL_FORMAT,
    AccountEntry,
    ConfigFile,
    ConfigFormatError,
    QuotaEntry,
    RawLine,
    RegexAliasEntry,
    VirtualAliasEntry,
)

MIN_EXAMPLES = 200
NEW_HASH = "{SHA512-CRYPT}$6$new$hash"

# strategies
_NAME_ALPHABET = st.characters(categories=("L", "N"))
atoms = st.text(alphabet=_NAME_ALPHABET | st.sampled_from("._%+-"), min_size=1, max_size=10)
domains = st.builds(lambda a, b: f"{a}.{b}", atoms, atoms)
addresses = st.builds(lambda local, domain: f"{local}@{domain}", atoms, domains)
hashes = st.text(alphabet=string.ascii_letters + string.digits + "{}$./+=-", min_size=1, max_size=40)
free_text = st.text(alphabet=st.characters(blacklist_categories=("Cc", "Cs", "Zl", "Zp")), max_size=30)
comment_lines = st.builds(lambda indent, text: f"{indent}#{text}", st.sampled_from(["", " ", "\t"]), free_text)
blank_lines = st.sampled_from(["", " ", "\t", "  \t"])
quotas = st.one_of(st.just("0"), st.builds(lambda n, u: f"{n}{u}", st.integers(1, 10_000), st.sampled_from("BkMGT")))
sources = st.one_of(addresses, atoms, st.builds(lambda d: f"@{d}", domains))
target_lists = st.lists(st.one_of(addresses, atoms), min_size=1, max_size=4).map(tuple)
patterns = st.text(
    alphabet=st.characters(blacklist_categories=("Cc", "Cs", "Zl", "Zp"), blacklist_characters="/\\"),
    min_size=1,
    max_size=20,
)
regex_targets = st.lists(st.one_of(addresses, st.just("$1@example.org")), min_size=1, max_size=3).map(tuple)

entries_by_format: dict[str, st.SearchStrategy[Any]] = {
    "postfix-accounts.cf": st.builds(
        AccountEntry,
        addresses,
        hashes,
        st.one_of(st.none(), free_text),
        comments=st.lists(comment_lines, max_size=2).map(tuple),
    ),
    "postfix-virtual.cf": st.builds(
        VirtualAliasEntry, sources, target_lists, comments=st.lists(comment_lines, max_size=2).map(tuple)
    ),
    "postfix-regexp.cf": st.builds(
        RegexAliasEntry,
        patterns,
        st.text(alphabet="ims", max_size=3),
        regex_targets,
        comments=st.lists(comment_lines, max_size=2).map(tuple),
    ),
    "dovecot-quotas.cf": st.builds(
        QuotaEntry, addresses, quotas, comments=st.lists(comment_lines, max_size=2).map(tuple)
    ),
}


@st.composite
def files(draw: st.DrawFn, file_name: str) -> ConfigFile[Any]:
    """Canonical models: a comment run only stands alone before a blank line or at the end of the file."""
    items: list[Any] = []
    for kind in draw(st.lists(st.sampled_from(["entry", "blank", "orphan"]), max_size=8)):
        if kind == "entry":
            items.append(draw(entries_by_format[file_name]))
        elif kind == "blank":
            items.append(RawLine(draw(blank_lines)))
        else:
            items.extend(RawLine(line) for line in draw(st.lists(comment_lines, min_size=1, max_size=2)))
            items.append(RawLine(draw(blank_lines)))
    items.extend(RawLine(line) for line in draw(st.lists(comment_lines, max_size=2)))
    trailing = draw(st.booleans()) if items else False
    trailing = trailing or bool(items and items[-1] == RawLine(""))
    return ConfigFile(tuple(items), trailing)


# Property 1
@pytest.mark.parametrize("file_name", sorted(FORMATS_BY_FILE))
def test_round_trip_property(file_name: str) -> None:
    """Property 1: print, parse and print again give an equivalent model and an identical file (14.4)."""
    codec = FORMATS_BY_FILE[file_name]

    @settings(max_examples=MIN_EXAMPLES, deadline=None)
    @given(files(file_name))
    def check(model: ConfigFile[Any]) -> None:
        text = codec.print(model)
        parsed = codec.parse(text)
        assert parsed == model
        assert codec.print(parsed) == text

    check()


_spaces = st.text(alphabet=" \t", min_size=1, max_size=3)


@st.composite
def virtual_text(draw: st.DrawFn) -> str:
    """Hand-written style lines: any whitespace, space- or comma-separated targets."""
    lines = []
    for _ in range(draw(st.integers(0, 5))):
        targets = draw(st.lists(addresses, min_size=1, max_size=3))
        joiner = draw(st.sampled_from([",", " ", ", "]))
        lines.append(f"{draw(sources)}{draw(_spaces)}{joiner.join(targets)}{draw(st.sampled_from(['', ' ']))}")
    return "\n".join(lines) + draw(st.sampled_from(["", "\n"])) if lines else ""


@settings(max_examples=MIN_EXAMPLES, deadline=None)
@given(virtual_text())
def test_untouched_entries_keep_their_original_text(text: str) -> None:
    assert VIRTUAL_FORMAT.print(VIRTUAL_FORMAT.parse(text)) == text


# examples
ACCOUNTS = (
    "# managed by hand\n"
    "\n"
    "# the postmaster\n"
    "postmaster@example.org|{SHA512-CRYPT}$6$abc$def\n"
    "info@example.org|{SHA512-CRYPT}$6$x$y|userdb_quota_rule=*:bytes=1G\n"
    "# end\n"
)


def test_accounts_are_typed_and_unmanaged_lines_stay() -> None:
    parsed = ACCOUNTS_FORMAT.parse(ACCOUNTS)
    assert [entry.address for entry in parsed.entries] == ["postmaster@example.org", "info@example.org"]
    assert parsed.entries[0].comments == ("# the postmaster",)
    assert parsed.entries[1].attributes == "userdb_quota_rule=*:bytes=1G"
    assert ACCOUNTS_FORMAT.print(parsed) == ACCOUNTS


def test_changing_one_entry_leaves_everything_else_untouched() -> None:
    parsed = ACCOUNTS_FORMAT.parse(ACCOUNTS)
    changed = ConfigFile(
        tuple(
            replace(item, password_hash=NEW_HASH) if getattr(item, "address", "").startswith("info") else item
            for item in parsed.items
        ),
        parsed.trailing_newline,
    )
    expected = ACCOUNTS.replace("{SHA512-CRYPT}$6$x$y", "{SHA512-CRYPT}$6$new$hash")
    assert ACCOUNTS_FORMAT.print(changed) == expected


def test_entry_with_odd_spacing_keeps_its_text_until_it_changes() -> None:
    text = "# forward\nsales@example.org\t a@example.org b@example.org\nother@example.org  c@example.org\n"
    parsed = VIRTUAL_FORMAT.parse(text)
    assert parsed.entries[0].targets == ("a@example.org", "b@example.org")
    assert VIRTUAL_FORMAT.print(parsed) == text

    items = tuple(
        replace(i, targets=("z@example.org",)) if getattr(i, "source", "") == "other@example.org" else i
        for i in parsed.items
    )
    assert VIRTUAL_FORMAT.print(ConfigFile(items, True)) == text.replace(
        "other@example.org  c@example.org", "other@example.org z@example.org"
    )


def test_regex_and_quota_examples() -> None:
    regex = REGEXP_FORMAT.parse("/^bounce\\+.*@example\\.org$/ postmaster@example.org\n")
    assert regex.entries[0] == RegexAliasEntry("^bounce\\+.*@example\\.org$", "", ("postmaster@example.org",))
    quotas_file = QUOTAS_FORMAT.parse("a@example.org:5G\nb@example.org:0\n")
    assert [entry.quota for entry in quotas_file.entries] == ["5G", "0"]


@pytest.mark.parametrize(
    ("rest", "targets"),
    [
        ("a@x.org", ("a@x.org",)),
        ("a@x.org,b@x.org", ("a@x.org", "b@x.org")),
        ("a@x.org,,b@x.org,", ("a@x.org", "b@x.org")),
        ("a@x.org \t b@x.org", ("a@x.org", "b@x.org")),
        ("a@x.org, b@x.org ,c@x.org", ("a@x.org", "b@x.org", "c@x.org")),
        ("a@x.org  ", ("a@x.org",)),
    ],
)
def test_alias_targets_split_on_commas_and_blanks_in_both_alias_files(rest: str, targets: tuple[str, ...]) -> None:
    assert VIRTUAL_FORMAT.parse(f"s@x.org {rest}\n").entries[0].targets == targets
    assert REGEXP_FORMAT.parse(f"/^s$/ {rest}\n").entries[0].targets == targets


@pytest.mark.parametrize(("codec", "text"), [(VIRTUAL_FORMAT, "s@x.org ,\n"), (REGEXP_FORMAT, "/^s$/ , ,\n")])
def test_an_alias_of_only_separators_has_no_target(codec: Any, text: str) -> None:
    with pytest.raises(ConfigFormatError, match="at least one target"):
        codec.parse(text)


@pytest.mark.parametrize(
    ("codec", "text", "line", "reason"),
    [
        (ACCOUNTS_FORMAT, "ok@example.org|hash\nbroken line\n", 2, "expected address|password-hash"),
        (ACCOUNTS_FORMAT, "no-at|hash\n", 1, "not an address"),
        (ACCOUNTS_FORMAT, "a@example.org|\n", 1, "password hash"),
        (VIRTUAL_FORMAT, "# c\n\nalias@example.org\n", 3, "at least one target"),
        (VIRTUAL_FORMAT, "a@example.org b@example.org\n continued@example.org\n", 2, "start with whitespace"),
        (REGEXP_FORMAT, "/ok/ a@example.org\nnot a regex line\n", 2, "/pattern/flags"),
        (QUOTAS_FORMAT, "a@example.org:12X\n", 1, "quota"),
        (QUOTAS_FORMAT, "a@example.org:1G:2\n", 1, "address:quota"),
        (ACCOUNTS_FORMAT, "a@example.org|hash\r\n", 1, "control character"),
    ],
)
def test_invalid_lines_name_file_line_and_reason(codec: Any, text: str, line: int, reason: str) -> None:
    with pytest.raises(ConfigFormatError) as caught:
        codec.parse(text)
    assert caught.value.file_name == codec.file_name
    assert caught.value.line == line
    assert reason in caught.value.reason
    assert str(caught.value).startswith(f"{codec.file_name}:{line}: ")


@pytest.mark.parametrize("parse", [f.parse for f in FORMATS_BY_FILE.values()])
def test_empty_and_blank_files(parse: Callable[[str], ConfigFile[Any]]) -> None:
    assert parse("") == ConfigFile()
    assert parse("\n") == ConfigFile((RawLine(""),), True)
    assert parse("# only a comment") == ConfigFile((RawLine("# only a comment"),), False)


def test_an_unchanged_comment_line_keeps_its_control_characters_verbatim() -> None:
    text = "# note\x00 with NUL\na@example.org|hash\n"
    assert ACCOUNTS_FORMAT.print(ACCOUNTS_FORMAT.parse(text)) == text
