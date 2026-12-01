#!/usr/bin/env python3
#
# tests/integration_gate/test_external.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "tools" / "integration-gate"))

from runner import core, external
from runner.report import Status

_ANSWER_WAIT = 5.0
_NO_REQUEST = "no request was written"


@pytest.fixture(autouse=True)
def _fast_protocol(monkeypatch):
    monkeypatch.setattr(external, "_MARGIN", 0.1)
    monkeypatch.setattr(external, "_POLL_SECONDS", 0.01)


def _context(tmp_path, seconds=1.0):
    ctx = core.Context("dms", "17.0.0", tmp_path, tmp_path)
    ctx.deadline = time.monotonic() + seconds
    return ctx


def _next_request(directory):
    end = time.monotonic() + _ANSWER_WAIT
    while time.monotonic() < end:
        found = sorted(directory.glob(".gate-req-*"))
        if found:
            return found[0]
        time.sleep(0.01)
    raise TimeoutError(_NO_REQUEST)


def _administrator(directory, answer):
    """Play run.sh once: claim the request by renaming it, then answer with ``answer``."""

    def play():
        request = _next_request(directory)
        request_id = request.name.split("-")[2]
        request.rename(directory / f".gate-run-{request_id}")
        if answer is not None:
            (directory / f".gate-{answer}-{request_id}").touch()

    thread = threading.Thread(target=play)
    thread.start()
    return thread


@pytest.mark.parametrize(("answer", "expected"), [("ok", True), ("fail", False)])
def test_explicit_answer_is_returned(tmp_path, answer, expected):
    thread = _administrator(tmp_path, answer)
    assert external.external_action(_context(tmp_path, 3), "restart") is expected
    thread.join()
    assert not any(path.name.startswith((".gate-ok", ".gate-fail")) for path in tmp_path.iterdir())


def test_unknown_action_is_never_success(tmp_path):
    thread = _administrator(tmp_path, "unknown")
    with pytest.raises(external.ExternalUnknownActionError):
        external.external_action(_context(tmp_path, 3), "no-such-action")
    thread.join()


def test_disappearing_request_without_answer_is_no_success(tmp_path):
    thread = _administrator(tmp_path, None)
    with pytest.raises(external.ExternalTimeoutError):
        external.external_action(_context(tmp_path, 0.5), "restart")
    thread.join()


def test_timeout_before_claim_withdraws_the_request(tmp_path):
    ctx = _context(tmp_path, 0.2)
    with pytest.raises(external.ExternalTimeoutError, match="withdrawn"):
        external.external_action(ctx, "restart")
    assert not list(tmp_path.glob(".gate-req-*"))
    assert not ctx.state.get("external-unresolved")


def test_claimed_request_stays_unresolved_and_blocks_the_next_action(tmp_path):
    ctx = _context(tmp_path, 0.3)
    thread = _administrator(tmp_path, None)
    with pytest.raises(external.ExternalTimeoutError, match="may still be running"):
        external.external_action(ctx, "recreate")
    thread.join()
    (request_id,) = ctx.state["external-unresolved"]

    ctx.deadline = time.monotonic() + 0.2
    with pytest.raises(external.ExternalUnresolvedError):
        external.external_action(ctx, "check-links")
    assert not list(tmp_path.glob(".gate-req-*"))

    (tmp_path / f".gate-ok-{request_id}").touch()
    ctx.deadline = time.monotonic() + 3
    thread = _administrator(tmp_path, "ok")
    assert external.external_action(ctx, "check-links") is True
    thread.join()
    assert not ctx.state["external-unresolved"]


def _status_of(error, tmp_path):
    def handler(_ctx):
        raise error

    operation = replace(core.OPERATIONS[0], timeout_seconds=5)
    case = core.Case(
        operation=operation.id, run=handler, interface="i", permissions="p", security_boundaries="s", apply_behavior="a"
    )
    return core.run_case(operation, case, core.Context("dms", "17.0.0", tmp_path, tmp_path)).status


def test_external_errors_are_failed_or_timeout_not_unsupported(tmp_path):
    assert _status_of(external.ExternalFailedError("x"), tmp_path) is Status.FAILED
    assert _status_of(external.ExternalUnknownActionError("x"), tmp_path) is Status.FAILED
    assert _status_of(external.ExternalUnresolvedError(["x"]), tmp_path) is Status.FAILED
    assert _status_of(external.ExternalTimeoutError("x", started=True), tmp_path) is Status.TIMEOUT
