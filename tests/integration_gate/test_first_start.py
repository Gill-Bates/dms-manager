#!/usr/bin/env python3
#
# tests/integration_gate/test_first_start.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Static checks of the first-start gate scripts; the run against Docker is a separate, local step."""

import importlib.util
import os
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).parents[2]
_GATE = _ROOT / "tools" / "integration-gate" / "first-start"
_RUN_SH = _GATE / "run.sh"
# One in the required-results list and one at the call after the mail round trip.
STATISTICS_CHECK_MENTIONS = 2
_SETUP_ERROR = 2
_MIN_PAYLOADS = 5


def _spawn(argv, tmp_path):
    """Exit code, stdout and stderr; the limited-runner marker is removed so a test never starts the real stack."""
    environment = {key: value for key, value in os.environ.items() if key != "DMS_MANAGER_RUN_LIMITED"}
    out, err = tmp_path / "out", tmp_path / "err"
    actions = [
        (os.POSIX_SPAWN_OPEN, 1, str(out), os.O_WRONLY | os.O_CREAT, 0o600),
        (os.POSIX_SPAWN_OPEN, 2, str(err), os.O_WRONLY | os.O_CREAT, 0o600),
    ]
    pid = os.posix_spawn(argv[0], argv, environment, file_actions=actions)
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return code, out.read_text(encoding="utf-8"), err.read_text(encoding="utf-8")


def _load_probe():
    spec = importlib.util.spec_from_file_location("first_start_probe", _GATE / "probe.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_without_arguments_prints_usage_and_exits_two(tmp_path):
    code, stdout, _ = _spawn([str(_RUN_SH)], tmp_path)
    assert code == _SETUP_ERROR
    assert "Usage:" in stdout


def test_unsupported_version_has_no_digest_and_exits_two(tmp_path):
    code, _, stderr = _spawn([str(_RUN_SH), "0.0.0"], tmp_path)
    assert code == _SETUP_ERROR
    assert "no pinned digest" in stderr


def test_start_requires_the_limited_runner(tmp_path):
    code, _, stderr = _spawn([str(_RUN_SH), "17.0.0"], tmp_path)
    assert code == _SETUP_ERROR
    assert stderr


def test_script_parses(tmp_path):
    assert _spawn(["/usr/bin/env", "bash", "-n", str(_RUN_SH)], tmp_path)[0] == 0


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck is not installed")
def test_shellcheck_is_clean(tmp_path):
    assert _spawn(["/usr/bin/env", "shellcheck", "-x", str(_RUN_SH)], tmp_path)[0] == 0


def test_the_digest_matches_the_one_the_compose_file_pins():
    compose = (_ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    digests = set(re.findall(r"sha256:[0-9a-f]{64}", _RUN_SH.read_text(encoding="utf-8")))
    assert digests
    assert all(digest in compose for digest in digests)


def test_overlay_isolates_every_service_without_touching_the_unit_under_test():
    # The compose-only !reset tag marks "clear the inherited value"; the structure is what this test reads.
    overlay = yaml.safe_load((_GATE / "compose.override.yaml").read_text(encoding="utf-8").replace("!reset ", ""))
    compose = yaml.safe_load((_ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8"))
    assert set(overlay["services"]) == set(compose["services"])
    for service in overlay["services"].values():
        assert service["pull_policy"] == "never"
        assert "container_name" in service
    assert {"image", "volumes", "env_file", "cap_add", "entrypoint"}.isdisjoint(
        {key for service in overlay["services"].values() for key in service}
    )


def test_the_gate_drives_the_wizard_flow_without_removed_mechanisms():
    script = _RUN_SH.read_text(encoding="utf-8")
    for removed in ("activate-dms", "--profile dms", "dms-bootstrap", "verify-start-artifact", "bootstrap-mailbox"):
        assert removed not in script
    assert "wizard.py" in script
    assert "up --detach --no-build >&2" in script


def _load_wizard():
    spec = importlib.util.spec_from_file_location("first_start_wizard", _GATE / "wizard.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _progress(*, running, ready):
    item = {"name": "postmaster_authentication", "state": "passed", "detail": ""}
    return {
        "finished": True,
        "phase": "succeeded",
        "error": None,
        "technical": None,
        "message": "done",
        "mail_server": "running",
        "mail_server_running": running,
        "production_ready": ready,
        "production_blockers": ["self-signed certificate"],
        "items": [item],
        "checks": [],
    }


def test_wizard_report_keeps_running_and_production_ready_apart():
    wizard = _load_wizard()
    separate = {item[0]: item[1] for item in wizard.report_results(_progress(running=True, ready=False))}
    assert separate["wizard-production-readiness-separate"] == "pass"
    assert separate["wizard-mail-server-running"] == "pass"
    merged = {item[0]: item[1] for item in wizard.report_results(_progress(running=True, ready=True))}
    assert merged["wizard-production-readiness-separate"] == "fail"


def test_wizard_requires_its_environment(monkeypatch):
    wizard = _load_wizard()
    monkeypatch.delenv("WIZARD_BASE", raising=False)
    with pytest.raises(SystemExit):
        wizard.main()


def test_probe_prints_results_and_signals_failure(capsys):
    probe = _load_probe()
    assert probe.run_checks(lambda: iter([("a", True, "fine")])) == 0
    assert probe.run_checks(lambda: iter([("b", False, "broken")])) == 1
    assert capsys.readouterr().out.splitlines() == ["a\tpass\tfine", "b\tfail\tbroken"]


def test_probe_requires_its_environment(monkeypatch):
    probe = _load_probe()
    monkeypatch.delenv("PROBE_HOST", raising=False)
    with pytest.raises(SystemExit):
        probe.main(["tls"])
    monkeypatch.setenv("PROBE_HOST", "mailserver")
    monkeypatch.delenv("PROBE_USER", raising=False)
    with pytest.raises(SystemExit):
        probe.main(["auth"])
    monkeypatch.setenv("PROBE_USER", "user@example.test")
    monkeypatch.setenv("PROBE_PASSWORD", "secret")
    with pytest.raises(SystemExit):
        probe.main(["send"])


def _gate_shell(tmp_path, body):
    """Run ``body`` in bash with run.sh sourced (its functions only, nothing starts); returns code, stdout, stderr."""
    files = f'WORK="{tmp_path}"; RESULTS="{tmp_path}/results.tsv"; REQUIRED_FILE="{tmp_path}/required.tsv"'
    script = f'source "{_RUN_SH}"; {files}; : >"$RESULTS"; {body}'
    return _spawn(["/bin/bash", "-c", script], tmp_path)


def _report_with(tmp_path, rows, required):
    (tmp_path / "required.tsv").write_text("".join(f"{name}\n" for name in required), encoding="utf-8")
    body = "".join(f"printf '%s\\t%s\\t%s\\n' {a} {b} {c} >>\"$RESULTS\"; " for a, b, c in rows)
    return _gate_shell(tmp_path, f"{body} emit_report 17.0.0 sha256:x")


def test_the_report_fails_closed_on_a_missing_a_repeated_or_an_invalid_required_result(tmp_path):
    ok = [("A", "pass", "d"), ("B", "info", "d")]
    code, _, _ = _report_with(tmp_path, ok, ["A", "B"])
    assert code == 0
    code, out, _ = _report_with(tmp_path, ok, ["A", "B", "C"])
    assert code == 1
    assert "required result is missing" in out
    code, out, _ = _report_with(tmp_path, [*ok, ("A", "pass", "d")], ["A", "B"])
    assert code == 1
    assert "reported 2 times" in out
    code, out, _ = _report_with(tmp_path, [("A", "ok", "d"), ("B", "pass", "d")], ["A", "B"])
    assert code == 1
    assert "invalid status" in out


def test_a_result_with_an_unknown_status_is_recorded_as_a_failure(tmp_path):
    code, _, _ = _gate_shell(tmp_path, "record X-1 skipped 'not run'")
    assert code == 0
    assert (tmp_path / "results.tsv").read_text(encoding="utf-8").startswith("X-1\tfail\tinvalid status 'skipped'")


def test_a_probe_that_reports_nothing_fails_every_expected_result(tmp_path):
    (tmp_path / "empty.out").write_text("", encoding="utf-8")
    body = 'ingest_results "$WORK/empty.out" "T/"; expect_results "T/" ${PROBE_IDS[relay]}'
    code, _, _ = _gate_shell(tmp_path, body)
    assert code == 0
    rows = (tmp_path / "results.tsv").read_text(encoding="utf-8").splitlines()
    assert [row.split("\t")[:2] for row in rows] == [
        ["T/relay-denied", "fail"],
        ["T/unknown-local-recipient-rejected", "fail"],
    ]


def test_a_garbled_result_line_does_not_pass(tmp_path):
    (tmp_path / "probe.out").write_text("auth-x\tmaybe\tdetail\nmail-fetch\tpass\tok\n", encoding="utf-8")
    body = 'ingest_results "$WORK/probe.out" "T/"; expect_results "T/" ${PROBE_IDS[fetch]}; echo "$INGESTED_FAILS"'
    code, out, _ = _gate_shell(tmp_path, body)
    assert code == 0
    assert out.strip() == "1"


def test_every_stage_that_can_skip_its_scenarios_records_a_failure():
    script = _RUN_SH.read_text(encoding="utf-8")
    for marker in ("STAGE-lifecycle", "STAGE-quota-file", "FS-09-dms-healthy", "FS-21-existing-data-intact"):
        assert f"record {marker} fail" in script
    assert "|| return 0\n" not in script.split("function stage_lifecycle")[1].split("function backup_and_restore")[0]


def test_the_rspamd_statistics_check_is_required_and_follows_the_mail_round_trip():
    script = _RUN_SH.read_text(encoding="utf-8")
    assert script.count("FS-22-rspamd-statistics") == STATISTICS_CHECK_MENTIONS
    stage = script.split("function stage_mail")[1].split("function manager_rspamd_statistics")[0]
    assert stage.index("FS-11-fetch") < stage.index("check FS-22-rspamd-statistics")


def test_the_rspamd_statistics_check_passes_and_fails_with_the_manager_command(tmp_path):
    for exit_code, expected in ((0, "pass"), (1, "fail")):
        check = 'check FS-22-rspamd-statistics "d" manager_rspamd_statistics; cat "$RESULTS"'
        body = f"mc() {{ return {exit_code}; }}; {check}"
        code, out, _ = _gate_shell(tmp_path, body)
        assert code == 0
        assert out.split("\t")[1] == expected


def test_the_manager_image_override_changes_only_the_image_reference_of_the_gate_copy(tmp_path):
    original = (_ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    body = (
        f'WORK={tmp_path}/w; mkdir -p "$WORK"; REPO_ROOT={_ROOT}; SCRIPT_DIR={_GATE}; PROJECTS=(); STACKS=(); '
        'GATE_MANAGER_IMAGE=dms-manager:0.2.0-registry; new_stack t; cat "$STACK/docker-compose.yml"'
    )
    code, out, _ = _gate_shell(tmp_path, body)
    assert code == 0
    assert "dms-manager:0.2.0-registry" in out
    assert re.search(r"dms-manager:0\.2\.0\s*$", out, re.MULTILINE) is None
    swapped = re.sub(r"(?<![\w-])(?:[\w.-]+/)?dms-manager:\S+", "IMG", out)
    assert swapped == re.sub(r"(?<![\w-])(?:[\w.-]+/)?dms-manager:\S+", "IMG", original)
