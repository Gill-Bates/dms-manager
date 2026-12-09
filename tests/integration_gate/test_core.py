#!/usr/bin/env python3
#
# tests/integration_gate/test_core.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

import contextlib
import struct
import sys
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / "tools" / "integration-gate"))

from runner import core
from runner.cases import optional
from runner.report import Evidence, Status


def _run(handler, *, timeout=5):
    operation = replace(core.OPERATIONS[0], timeout_seconds=timeout)
    case = core.Case(
        operation=operation.id,
        run=handler,
        interface="probe",
        permissions="none",
        security_boundaries="none",
        apply_behavior="none",
    )
    context = core.Context("dms", "17.0.0", Path("/nonexistent"), Path("/nonexistent"))
    context.secrets.add("s3cret-value")
    return core.run_case(operation, case, context)


def test_success_without_observation_is_not_proof():
    result = _run(lambda _context: core.Outcome(observations=()))
    assert result.status is Status.FAILED
    assert result.evidence is Evidence.UNVERIFIED


def test_time_limit_cannot_be_swallowed_by_a_case():
    def handler(_context):
        with contextlib.suppress(Exception):
            time.sleep(10)
        return core.Outcome(observations=("late",))

    result = _run(handler, timeout=1)
    assert result.status is Status.TIMEOUT
    assert result.evidence is Evidence.UNVERIFIED


_LEAKY_ERROR = "login s3cret-value {SHA512-CRYPT}$6$abc$def password=hunter2"


def test_secrets_and_hashes_are_removed_from_errors():
    def handler(_context):
        raise core.CaseFailedError(_LEAKY_ERROR)

    error = _run(handler).error
    for leaked in ("s3cret-value", "$6$", "hunter2"):
        assert leaked not in error


def test_every_operation_is_reported_without_cases():
    context = core.Context("dms", "17.0.0", Path("/nonexistent"), Path("/nonexistent"))
    results = core.run_all([], context)
    assert [r.operation for r in results] == [op.id for op in core.OPERATIONS]
    assert all(r.evidence is Evidence.UNVERIFIED for r in results)


def test_acl_text_decodes_the_access_acl_entries_with_the_mask(monkeypatch) -> None:
    entries = [(1, 6, 0xFFFFFFFF), (2, 4, 10001), (4, 0, 0xFFFFFFFF), (0x10, 4, 0xFFFFFFFF), (0x20, 0, 0xFFFFFFFF)]
    raw = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)
    monkeypatch.setattr(optional.os, "getxattr", lambda *_args: raw)
    assert optional.acl_text(Path("mail.log")) == "acl user::rw-,user:10001:r--,group::---,mask::r--,other::---"
