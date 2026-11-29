#!/usr/bin/env python3
#
# tests/adapters/test_v17_logcursor.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Incremental mail.log counting: classification, rotation, truncation, partial lines, unreadable file."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from app.adapters.base import TechnicalError
from app.adapters.v17.logcursor import IncrementalLogCounter, SqliteCursorStore, classify
from tests.services.doubles import fresh_database

CONNECT = "Nov 28 10:00:00 mail postfix/smtpd[1]: AB12: client=host.example[192.0.2.1]\n"
SUBMIT = "Nov 28 10:00:01 mail postfix/submission/smtpd[2]: CD34: client=pc[192.0.2.2], sasl_username=a@example.org\n"


def counter(tmp_path: Path, **kwargs) -> tuple[IncrementalLogCounter, Path]:
    log = tmp_path / "mail.log"
    log.write_text("old line postfix/smtpd[9]: ZZ: client=old[1.1.1.1]\n")
    return IncrementalLogCounter(log, SqliteCursorStore(fresh_database()), **kwargs), log


def append(log: Path, *lines: str) -> None:
    with log.open("a") as handle:
        handle.writelines(lines)


def test_classification_counts_connections_and_submissions_only() -> None:
    assert [classify(line.encode()) for line in (CONNECT, SUBMIT)] == ["connections", "submitted"]
    assert classify(b"garbage \xff\xfe postfix/smtp[1]: to=<") is None
    assert classify(b"postfix/smtp[4]: CD34: to=<b@example.net>, relay=mx[1.2.3.4]:25, status=sent") is None


def test_history_before_the_first_poll_is_not_counted_and_appends_are(tmp_path: Path) -> None:
    reader, log = counter(tmp_path)
    assert reader.poll()["connections"] == 0
    append(log, CONNECT, SUBMIT)
    after = reader.poll()
    assert (after["connections"], after["submitted"]) == (1, 1)
    assert reader.poll() == after


def test_partial_last_line_is_counted_once_after_it_is_completed(tmp_path: Path) -> None:
    reader, log = counter(tmp_path)
    reader.poll()
    append(log, SUBMIT, CONNECT[:40])
    assert reader.poll()["connections"] == 0
    append(log, CONNECT[40:])
    assert reader.poll()["connections"] == 1
    assert reader.poll()["submitted"] == 1


def test_rotation_counts_the_unread_tail_of_the_old_file_and_the_new_file_without_loss(tmp_path: Path) -> None:
    reader, log = counter(tmp_path)
    reader.poll()
    append(log, CONNECT)
    reader.poll()
    append(log, CONNECT, CONNECT)
    log.rename(tmp_path / "mail.log.1")
    log.write_text(CONNECT + SUBMIT)
    after = reader.poll()
    assert (after["connections"], after["submitted"]) == (4, 1)
    assert reader.poll() == after


def test_rotation_counts_an_unterminated_last_line_of_the_old_file_once(tmp_path: Path) -> None:
    reader, log = counter(tmp_path)
    reader.poll()
    append(log, CONNECT, SUBMIT.rstrip("\n"))
    log.rename(tmp_path / "mail.log.1")
    log.write_text(CONNECT)
    result: list[dict[str, int]] = []
    # A daemon thread lets a drain that never advances fail the test instead of hanging it.
    worker = threading.Thread(target=lambda: result.append(reader.poll()), daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert result, "rotated tail drain does not advance"
    after = result[0]
    assert (after["connections"], after["submitted"]) == (2, 1)
    assert reader.poll() == after


def test_truncation_continues_from_the_start_and_never_decreases(tmp_path: Path) -> None:
    reader, log = counter(tmp_path)
    reader.poll()
    append(log, CONNECT, CONNECT, CONNECT)
    before = reader.poll()["connections"]
    log.write_text(CONNECT)
    assert reader.poll()["connections"] == before + 1


def test_copytruncate_with_a_longer_new_file_is_detected_by_the_head_fingerprint(tmp_path: Path) -> None:
    reader, log = counter(tmp_path)
    reader.poll()
    append(log, CONNECT)
    before = reader.poll()["connections"]
    log.write_text(SUBMIT * 5 + CONNECT * 3)
    after = reader.poll()
    assert (after["connections"], after["submitted"]) == (before + 3, 5)


def test_unreadable_log_raises_and_resumes_later_without_double_counting(tmp_path: Path) -> None:
    reader, log = counter(tmp_path)
    reader.poll()
    append(log, CONNECT)
    assert reader.poll()["connections"] == 1
    if os.geteuid() == 0:
        hidden = tmp_path / "hidden"
        log.rename(hidden)
    else:
        log.chmod(0)
    with pytest.raises(TechnicalError):
        reader.poll()
    if os.geteuid() == 0:
        hidden.rename(log)
    else:
        log.chmod(0o644)
    append(log, CONNECT)
    assert reader.poll()["connections"] == 2  # noqa: PLR2004


def test_state_survives_a_new_reader_instance_and_reads_are_bounded(tmp_path: Path) -> None:
    database = fresh_database()
    log = tmp_path / "mail.log"
    log.write_text("")
    first = IncrementalLogCounter(log, SqliteCursorStore(database), max_read=len(CONNECT) * 2)
    first.poll()
    append(log, *[CONNECT] * 5)
    assert first.poll()["connections"] == 2  # noqa: PLR2004
    second = IncrementalLogCounter(log, SqliteCursorStore(database), max_read=len(CONNECT) * 2)
    assert second.poll()["connections"] == 4  # noqa: PLR2004
    assert second.poll()["connections"] == 5  # noqa: PLR2004


def test_state_holds_positions_and_counts_only(tmp_path: Path) -> None:
    database = fresh_database()
    reader = IncrementalLogCounter(tmp_path / "mail.log", SqliteCursorStore(database))
    (tmp_path / "mail.log").write_text("")
    reader.poll()
    append(tmp_path / "mail.log", SUBMIT)
    reader.poll()
    dump = str([tuple(row) for row in database.query_all("SELECT * FROM log_cursor_state")])
    assert "example" not in dump
