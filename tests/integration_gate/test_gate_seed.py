#!/usr/bin/env python3
#
# tests/integration_gate/test_gate_seed.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "tools" / "integration-gate"))

from runner import seed as gate_seed

_UUID_V4 = "550e8400-e29b-41d4-a716-446655440000"


def test_seed_writes_the_generated_controller_password_as_a_single_value(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GATE_RSPAMD_PASSWORD", _UUID_V4)
    monkeypatch.setattr(gate_seed.os, "chown", lambda *_args: None)
    (tmp_path / "managed").mkdir()

    gate_seed.seed(tmp_path)

    controller = tmp_path / "rspamd" / "override.d" / "worker-controller.inc"
    assert controller.read_text(encoding="utf-8") == f'password = "{_UUID_V4}";\n'


@pytest.mark.parametrize("password", ['bad";\nworker { bind_socket = "0.0.0.0:11334"; }', "not-a-uuid"])
def test_seed_rejects_non_uuid_controller_password_before_writing_files(tmp_path, monkeypatch, password) -> None:
    monkeypatch.setenv("GATE_RSPAMD_PASSWORD", password)

    with pytest.raises(ValueError, match="canonical UUIDv4 format"):
        gate_seed.seed(tmp_path)

    assert not (tmp_path / "managed").exists()
    assert not (tmp_path / "rspamd").exists()


def test_seed_hands_the_managed_directory_to_the_configured_runner_uid(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GATE_RUNNER_UID", "10001")
    owners = []
    monkeypatch.setattr(gate_seed.os, "chown", lambda path, uid, _gid: owners.append((Path(path).name, uid)))
    (tmp_path / "managed").mkdir()
    gate_seed.seed(tmp_path)
    assert {uid for _, uid in owners} == {10001}
