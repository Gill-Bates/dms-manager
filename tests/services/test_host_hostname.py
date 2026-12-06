#!/usr/bin/env python3
#
# tests/services/test_host_hostname.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The host name suggestion reads one small regular file and returns only a name the wizard accepts."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.runtime_defaults import HOST_HOSTNAME_FILE_ENV, PRODUCTIVE_DEFAULTS
from app.services.host_hostname import suggested_hostname

if TYPE_CHECKING:
    from pathlib import Path


def _suggest(path: Path) -> str | None:
    return suggested_hostname({HOST_HOSTNAME_FILE_ENV: str(path)})


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"mail.mailhost.net\n", "mail.mailhost.net"),
        (b"Mail.MailHost.Net", "mail.mailhost.net"),
        (b"  mail.mailhost.net  \nsecond-line\n", "mail.mailhost.net"),
        (b"a-b.c1.mailhost.net\r\n", "a-b.c1.mailhost.net"),
    ],
)
def test_a_valid_name_is_returned_lowercase_from_the_first_line(tmp_path: Path, content: bytes, expected: str) -> None:
    path = tmp_path / "hostname"
    path.write_bytes(content)
    assert _suggest(path) == expected


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\n",
        b"mailhost\n",
        b"mail.example.org\n",
        b"localhost\n",
        b"-bad.mailhost.net\n",
        b"bad-.mailhost.net\n",
        b"bad_label.mailhost.net\n",
        b"a..mailhost.net\n",
        b"mail host.mailhost.net\n",
        b"m\xc3\xa4il.mailhost.net\n",
        b"\x00\x01\x02\xff",
        b"mail.mailhost.net\x00\n",
        (b"a" * 64) + b".mailhost.net\n",
        b".".join([b"a" * 60] * 5) + b".net\n",
        b"mail.mailhost.net\n" + b"#" * 600,
    ],
)
def test_names_the_wizard_would_refuse_give_no_suggestion(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "hostname"
    path.write_bytes(content)
    assert _suggest(path) is None


def test_a_directory_instead_of_a_file_gives_no_suggestion(tmp_path: Path) -> None:
    # Docker creates a missing bind-mount source as a directory.
    (tmp_path / "hostname").mkdir()
    assert _suggest(tmp_path / "hostname") is None


def test_a_missing_file_gives_no_suggestion(tmp_path: Path) -> None:
    assert _suggest(tmp_path / "absent") is None


def test_a_symlink_is_not_followed(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("mail.mailhost.net\n", encoding="ascii")
    link = tmp_path / "hostname"
    link.symlink_to(target)
    assert _suggest(link) is None


def test_an_unreadable_path_gives_no_suggestion(tmp_path: Path) -> None:
    path = tmp_path / "hostname"
    path.write_text("mail.mailhost.net\n", encoding="ascii")
    path.chmod(0)
    try:
        # A privileged test user can still read the file; the contract only requires "never raises".
        assert _suggest(path) in {None, "mail.mailhost.net"}
    finally:
        path.chmod(0o600)


def test_the_default_location_is_the_fixed_mount_path() -> None:
    assert PRODUCTIVE_DEFAULTS[HOST_HOSTNAME_FILE_ENV] == "/srv/host-hostname"
