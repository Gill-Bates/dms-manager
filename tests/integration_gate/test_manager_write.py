#!/usr/bin/env python3
#
# tests/integration_gate/test_manager_write.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

import os
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "tools" / "integration-gate"))

from runner import manager_write
from runner.manager_write import ExternalChangeError, Ledger

_NAME = "postfix-accounts.cf"
_FAULT = "injected fault"
_WORKERS, _COUNT = 4, 8


@pytest.fixture
def ledger(tmp_path):
    (tmp_path / _NAME).write_text("a@example.test|x\n", encoding="utf-8")
    instance = Ledger(tmp_path)
    instance.adopt(_NAME)
    return instance


def _leftovers(directory):
    return sorted(path.name for path in directory.glob(".mgr-*"))


def _add(line):
    return lambda lines: [*lines, line]


def test_update_appends_and_leaves_no_temporary_file(ledger, tmp_path):
    ledger.update(_NAME, _add("b@example.test|x"))
    assert (tmp_path / _NAME).read_text(encoding="utf-8").splitlines()[-1] == "b@example.test|x"
    assert _leftovers(tmp_path) == []


def test_failing_before_commit_removes_the_temporary_file(ledger, tmp_path):
    def broken():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        ledger.update(_NAME, _add("b@example.test|x"), before_commit=broken)
    assert _leftovers(tmp_path) == []
    assert (tmp_path / _NAME).read_text(encoding="utf-8") == "a@example.test|x\n"


def test_failing_exchange_removes_the_temporary_file(ledger, tmp_path, monkeypatch):
    def broken(_first, _second):
        raise OSError(_FAULT)

    monkeypatch.setattr(manager_write, "_exchange", broken)
    with pytest.raises(OSError, match=_FAULT):
        ledger.update(_NAME, _add("b@example.test|x"))
    assert _leftovers(tmp_path) == []
    assert (tmp_path / _NAME).read_text(encoding="utf-8") == "a@example.test|x\n"


def test_failing_fsync_removes_the_temporary_file(ledger, tmp_path, monkeypatch):
    def broken(_fd):
        raise OSError(_FAULT)

    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(OSError, match=_FAULT):
        ledger.update(_NAME, _add("b@example.test|x"))
    assert _leftovers(tmp_path) == []


def test_failing_replace_in_commit_removes_the_temporary_file(ledger, tmp_path, monkeypatch):
    def broken(_self, _target):
        raise OSError(_FAULT)

    monkeypatch.setattr(Path, "replace", broken)
    with pytest.raises(OSError, match=_FAULT):
        ledger.commit(_NAME, ["c@example.test|x"])
    assert _leftovers(tmp_path) == []


def test_foreign_write_before_the_swap_is_detected_and_restored(ledger, tmp_path):
    def foreign():
        (tmp_path / _NAME).write_text("a@example.test|x\nforeign@example.test|x\n", encoding="utf-8")

    with pytest.raises(ExternalChangeError):
        ledger.update(_NAME, _add("b@example.test|x"), before_commit=foreign)
    assert "foreign@example.test" in (tmp_path / _NAME).read_text(encoding="utf-8")
    assert "b@example.test" not in (tmp_path / _NAME).read_text(encoding="utf-8")
    assert _leftovers(tmp_path) == []


def test_threads_sharing_one_ledger_lose_no_update(ledger, tmp_path):
    def work(index):
        for number in range(10):
            ledger.update(_NAME, _add(f"t{index}-{number}@example.test|x"))

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stored = (tmp_path / _NAME).read_text(encoding="utf-8").splitlines()
    assert len([line for line in stored if line.startswith("t")]) == 4 * 10


@pytest.mark.usefixtures("ledger")
def test_processes_with_independent_ledgers_lose_no_accepted_update(tmp_path):
    accepted, refused = manager_write.run_independent_writers(tmp_path, _NAME, tag="p", workers=_WORKERS, count=_COUNT)
    stored = {line for line in (tmp_path / _NAME).read_text(encoding="utf-8").splitlines() if line.startswith("p-")}
    assert stored == accepted
    assert len(accepted) == _WORKERS * _COUNT
    assert refused >= 0
