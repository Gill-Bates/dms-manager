#!/usr/bin/env python3
#
# tests/adapters/test_log_tail_file.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""tail_file: baseline, appended lines, partial lines, rotation, truncation, bursts and unreadable sources."""

from __future__ import annotations

from pathlib import Path

from app.adapters.contract import LogSourceState, LogTail
from app.adapters.log_tail import tail_file

BURST = 50


def everything(_text: str) -> bool:
    return True


def read(path: Path, position: str | None, *, max_lines: int = 500, max_bytes: int = 1024 * 1024) -> LogTail:
    return tail_file(path, position, everything, max_lines=max_lines, max_bytes=max_bytes)


def append(path: Path, text: str) -> None:
    with path.open("ab") as handle:
        handle.write(text.encode())


def test_the_first_read_is_a_baseline_without_history(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("old one\nold two\n")
    baseline = read(log, None)
    assert baseline.source is LogSourceState.READABLE and baseline.lines == [] and baseline.position
    append(log, "new\n")
    assert read(log, baseline.position).lines == ["new"]


def test_a_partial_line_waits_for_its_newline_and_selected_lines_only(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("a\n")
    position = read(log, None).position
    append(log, "keep one\nskip\nkeep tw")
    first = tail_file(log, position, lambda text: text.startswith("keep"), max_lines=10)
    assert first.lines == ["keep one"]
    append(log, "o\r\n")
    second = tail_file(log, first.position, lambda text: text.startswith("keep"), max_lines=10)
    assert second.lines == ["keep two"] and not second.gap


def test_rotation_drains_complete_lines_and_reports_an_unterminated_remainder_as_a_gap(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("before\n")
    position = read(log, None).position
    append(log, "last of old\nunterminated")
    log.rename(tmp_path / "mail.log.1")
    log.write_text("first of new\n")
    result = read(log, position)
    assert result.lines == ["last of old", "first of new"]
    assert result.restarted and result.gap
    assert read(log, result.position).lines == []


def test_rotation_without_the_old_file_is_a_visible_gap(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("before\n")
    position = read(log, None).position
    log.unlink()
    log.write_text("fresh\n")
    result = read(log, position)
    assert result.lines == ["fresh"] and result.restarted and result.gap


def test_truncation_restarts_from_the_beginning(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("one\ntwo\nthree\n")
    position = read(log, None).position
    log.write_text("x\n")
    result = read(log, position)
    assert result.lines == ["x"] and result.restarted and result.gap


def test_a_burst_is_bounded_by_lines_and_by_bytes(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("")
    position = read(log, None).position
    append(log, "".join(f"line {number}\n" for number in range(BURST)))
    by_lines = read(log, position, max_lines=5)
    assert by_lines.lines == [f"line {number}" for number in range(BURST - 5, BURST)] and by_lines.gap
    by_bytes = read(log, position, max_bytes=40)
    assert by_bytes.gap and by_bytes.lines[-1] == f"line {BURST - 1}" and len(by_bytes.lines) < BURST
    assert all(line.startswith("line ") for line in by_bytes.lines)


def test_a_chunk_without_any_newline_is_skipped_and_reported(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("")
    position = read(log, None).position
    append(log, "x" * 100)
    skipped = read(log, position, max_bytes=50)
    assert skipped.lines == [] and skipped.gap
    append(log, "\nnext\n")
    assert read(log, skipped.position, max_bytes=50).lines == ["next"]


def test_a_malformed_position_is_a_new_baseline(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("old\n")
    result = read(log, "garbage")
    assert result.lines == [] and result.restarted and result.position


def test_invalid_utf8_is_replaced_not_raised(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("")
    position = read(log, None).position
    append(log, "bad  byte\n")
    with log.open("ab") as handle:
        handle.write(b"raw \xff\xfe\n")
    assert read(log, position).lines == ["bad  byte", "raw \ufffd\ufffd"]


def test_missing_and_unreadable_sources_are_states_not_errors(tmp_path: Path) -> None:
    missing = read(tmp_path / "absent.log", None)
    assert missing.source is LogSourceState.MISSING and missing.position is None and missing.lines == []
    unreadable = read(tmp_path, None)
    assert unreadable.source is LogSourceState.UNREADABLE and unreadable.position is None
