#!/usr/bin/env python3
#
# tests/integration_gate/test_run_sh.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

import os
from pathlib import Path

import pytest

_RUN_SH = Path(__file__).parents[2] / "tools" / "integration-gate" / "run.sh"
_ID = "0123456789abcdef0123456789abcdef"


def _serve(tmp_path, request_name, *, compose_status=0, create=True):
    managed = tmp_path / "managed"
    managed.mkdir(exist_ok=True)
    stub = tmp_path / "compose-stub"
    stub.write_text(f"#!/usr/bin/env bash\nexit {compose_status}\n", encoding="utf-8")
    stub.chmod(0o755)
    if create:
        (managed / request_name).touch()
    driver = tmp_path / "driver"
    driver.write_text(
        f'#!/usr/bin/env bash\nsource "{_RUN_SH}"\nHOST_DIR="{tmp_path}"\nCOMPOSE=("{stub}")\n'
        f'handle_request "{request_name}"\n',
        encoding="utf-8",
    )
    driver.chmod(0o755)
    pid = os.posix_spawn(str(driver), [str(driver)], os.environ)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
    return sorted(path.name for path in managed.iterdir())


def test_known_action_that_succeeds_is_answered_ok(tmp_path):
    assert _serve(tmp_path, f".gate-req-{_ID}-restart") == [f".gate-ok-{_ID}"]


def test_known_action_that_fails_is_answered_fail(tmp_path):
    assert _serve(tmp_path, f".gate-req-{_ID}-restart", compose_status=1) == [f".gate-fail-{_ID}"]


def test_unknown_action_is_answered_unknown_and_not_run(tmp_path):
    assert _serve(tmp_path, f".gate-req-{_ID}-no-such-action") == [f".gate-unknown-{_ID}"]


def test_withdrawn_request_is_not_run_and_not_answered(tmp_path):
    assert _serve(tmp_path, f".gate-req-{_ID}-host-append", create=False) == []
    assert not (tmp_path / "managed" / "postfix-accounts.cf").exists()


@pytest.mark.parametrize("name", [".gate-req-restart", ".gate-req-XYZ-restart"])
def test_malformed_request_is_dropped_without_running(tmp_path, name):
    assert _serve(tmp_path, name) == []
