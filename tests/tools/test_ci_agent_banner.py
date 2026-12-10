#!/usr/bin/env python3
#
# tests/tools/test_ci_agent_banner.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""tools/ci_agent_banner.py and tools/pipeline_output.py: address masking, neutralized output, commit lookup."""

from pathlib import Path

import ci_agent_banner as banner
import pipeline_output as output
import pytest

SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize(
    ("address", "printed"),
    [
        ("10.1.2.3", True),
        ("172.16.0.9", True),
        ("172.32.0.1", False),
        ("192.168.1.1", True),
        ("100.64.0.1", False),
        ("169.254.1.1", False),
        ("127.0.0.1", False),
        ("203.0.113.7", False),
    ],
)
def test_only_rfc1918_addresses_are_printed_and_all_others_are_masked(address: str, printed: bool) -> None:
    assert banner.outbound_line(address) == (address if printed else banner.MASKED)


def test_a_missing_default_route_reads_not_available() -> None:
    assert banner.outbound_line(None) == "not available"


def test_untrusted_text_cannot_start_a_platform_command_or_a_second_line() -> None:
    text = output.neutralize("::error::boom\n##vso[task.setvariable variable=x]1 ##[warning]y")
    assert "\n" not in text
    assert not text.startswith("::")
    assert "##vso[" not in text and "##[" not in text


@pytest.mark.parametrize(("level", "line"), [("info", "hello"), ("warning", "WARNING: hello")])
def test_a_local_run_prints_plain_text_with_the_level_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], level: str, line: str
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("TF_BUILD", raising=False)
    output.log(level, "hello")
    assert capsys.readouterr().out == f"{line}\n"


def test_on_github_a_warning_is_one_workflow_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    output.log("warning", "disk almost full")
    assert capsys.readouterr().out == "::warning::disk almost full\n"


def _repo(tmp_path: Path, head: str) -> Path:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text(head + "\n", encoding="utf-8")
    return tmp_path


def test_head_commit_reads_a_detached_head_a_loose_ref_and_a_packed_ref(tmp_path: Path) -> None:
    detached = tmp_path / "detached"
    detached.mkdir()
    assert output.head_commit(_repo(detached, SHA)) == SHA

    loose = tmp_path / "loose"
    loose.mkdir()
    _repo(loose, "ref: refs/heads/main")
    (loose / ".git" / "refs" / "heads").mkdir(parents=True)
    (loose / ".git" / "refs" / "heads" / "main").write_text(SHA + "\n", encoding="utf-8")
    assert output.head_commit(loose) == SHA

    packed = tmp_path / "packed"
    packed.mkdir()
    _repo(packed, "ref: refs/heads/main")
    (packed / ".git" / "packed-refs").write_text(f"# pack-refs\n{SHA} refs/heads/main\n", encoding="utf-8")
    assert output.head_commit(packed) == SHA


def test_head_commit_is_none_for_an_unreadable_or_unresolvable_head(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    missing.mkdir()
    (missing / ".git").mkdir()
    assert output.head_commit(missing) is None
    unresolved = tmp_path / "unresolved"
    unresolved.mkdir()
    assert output.head_commit(_repo(unresolved, "ref: refs/heads/gone")) is None


def test_the_header_falls_back_to_the_platform_commit_and_prints_every_field(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    script = tmp_path / "tool.py"
    script.write_text("", encoding="utf-8")
    for name in output.COMMIT_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_SHA", SHA)
    output.print_header(str(script), "Does a thing", "Someone", "https://example.invalid/help")
    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":", 1)[0] for line in lines] == ["Script", "Description", "Version", "Source", "Author", "Help"]
    assert lines[2] == f"Version: {SHA} (from GITHUB_SHA)"
    assert lines[3] == "Source: unknown"
