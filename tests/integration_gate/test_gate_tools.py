#!/usr/bin/env python3
#
# tests/integration_gate/test_gate_tools.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Checks of the digest resolver and the wizard client that the single-image gate reuses."""

import http.server
import importlib.util
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from app.adapters.version_declaration import REVIEWED_RELEASES
from app.executor_link import _PROBE_TIMEOUT, PROBE_INTERVAL_SECONDS

_ROOT = Path(__file__).parents[2]
_GATE = _ROOT / "tools" / "integration-gate" / "single-image"
HTTP_OK = 200


def _spawn(argv, tmp_path):
    """Exit code, stdout and stderr; the limited-runner markers are removed so a test never starts the real stack."""
    environment = {
        key: value for key, value in os.environ.items() if key not in {"DMS_MANAGER_RUN_LIMITED", "GITHUB_ACTIONS"}
    }
    out, err = tmp_path / "out", tmp_path / "err"
    actions = [
        (os.POSIX_SPAWN_OPEN, 1, str(out), os.O_WRONLY | os.O_CREAT, 0o600),
        (os.POSIX_SPAWN_OPEN, 2, str(err), os.O_WRONLY | os.O_CREAT, 0o600),
    ]
    pid = os.posix_spawn(argv[0], argv, environment, file_actions=actions)
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return code, out.read_text(encoding="utf-8"), err.read_text(encoding="utf-8")


def _load(name):
    spec = importlib.util.spec_from_file_location(f"first_start_{name}", _GATE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_resolve_digest_returns_the_digest_of_every_reviewed_release_and_rejects_others(tmp_path):
    script = _GATE.parent / "resolve-digest.sh"
    assert REVIEWED_RELEASES
    for version, digest in REVIEWED_RELEASES.items():
        code, out, _ = _spawn(["/bin/bash", "-c", f'source "{script}"; resolve_digest {version}'], tmp_path)
        assert (code, out.strip()) == (0, digest)
    code, _, stderr = _spawn(["/bin/bash", "-c", f'source "{script}"; resolve_digest 0.0.0'], tmp_path)
    assert code == 1
    assert "no pinned digest" in stderr


def test_gate_requires_the_limited_runner_except_in_github_actions(tmp_path):
    script = _GATE / "run.sh"
    code, _, stderr = _spawn(["/bin/bash", "-c", f'source "{script}"; require_limited_run'], tmp_path)
    assert code == 1
    assert "tools/run-limited.sh" in stderr
    code, _, _ = _spawn(["/bin/bash", "-c", f'source "{script}"; GITHUB_ACTIONS=true require_limited_run'], tmp_path)
    assert code == 0
    code, _, _ = _spawn(["/bin/bash", "-c", f'source "{script}"; GITHUB_ACTIONS=false require_limited_run'], tmp_path)
    assert code == 1


def test_gate_reaches_container_created_files_only_through_the_container():
    sources = "".join((_GATE / name).read_text(encoding="utf-8") for name in ("run.sh", "handlers.sh"))
    host_access = re.findall(
        r"\$\{(?:S_DATA|data|source_data|source)\}/(?:data|secrets|managed|config|logs|certs)\b", sources
    )
    assert host_access == []
    run_sh = (_GATE / "run.sh").read_text(encoding="utf-8")
    cleanup = run_sh.split("function cleanup()")[1].split("\n}\n")[0]
    assert "remove_container_data" in cleanup
    assert cleanup.index("remove_container_data") < cleanup.index('rm -rf "${WORK_DIR}"')
    assert "docker run --rm --user 0 --entrypoint find" in run_sh
    checks = run_sh.split("function image_runtime_checks()")[1]
    assert checks.index('docker pull --quiet "${dms_image}"') < checks.index("docker image inspect")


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


def _outcomes(results):
    return {name: outcome for name, outcome, *_ in results}


def test_wizard_report_keeps_running_and_production_ready_apart():
    wizard = _load("wizard")
    separate = _outcomes(wizard.report_results(_progress(running=True, ready=False)))
    assert separate["wizard-production-readiness-separate"] == "pass"
    assert separate["wizard-mail-server-running"] == "pass"
    merged = _outcomes(wizard.report_results(_progress(running=True, ready=True)))
    assert merged["wizard-production-readiness-separate"] == "fail"


def test_the_dashboard_core_checks_are_a_separate_result_from_the_onboarding_items():
    wizard = _load("wizard")
    page = (
        '<article data-overview-state="partially_verified">'
        "<p>Core checks: 2 of 3 confirmed · Simulated data</p></article>"
    )
    assert wizard.parse_core_checks(page) == ("2 of 3 confirmed", "partially_verified")
    assert wizard.parse_core_checks("<p>nothing</p>") == (None, None)
    full = _outcomes(wizard.core_check_results(wizard.CORE_CHECKS_FULL, "healthy"))
    assert full["wizard-dashboard-core-checks"] == "pass"
    partial = _outcomes(wizard.core_check_results("2 of 3 confirmed", "partially_verified"))
    assert partial["wizard-dashboard-core-checks"] == "fail"
    missing = _outcomes(wizard.core_check_results(None, None))
    assert missing["wizard-dashboard-core-checks"] == "fail"


def test_wizard_requires_its_environment(monkeypatch):
    wizard = _load("wizard")
    monkeypatch.delenv("WIZARD_BASE", raising=False)
    with pytest.raises(SystemExit):
        wizard.main()


class _Redirects:
    """What a local server saw and what it answers to /start."""

    def __init__(self):
        self.seen = []
        self.status = 302
        self.location = "/next?a=1&b=2"


def _redirecting_handler(state):
    def answer(handler):
        length = int(handler.headers.get("Content-Length") or 0)
        body = handler.rfile.read(length).decode()
        if handler.path.startswith("/start"):
            handler.send_response(state.status)
            handler.send_header("Location", state.location)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        state.seen.append((handler.command, handler.path, body))
        handler.send_response(HTTP_OK)
        handler.send_header("Content-Length", "2")
        handler.end_headers()
        handler.wfile.write(b"ok")

    members = {"do_GET": answer, "do_POST": answer, "log_message": lambda *_: None}
    return type("RedirectHandler", (http.server.BaseHTTPRequestHandler,), members)


@pytest.fixture
def redirecting_server():
    state = _Redirects()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _redirecting_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (301, ("GET", "/next?a=1&b=2", "")),
        (302, ("GET", "/next?a=1&b=2", "")),
        (303, ("GET", "/next?a=1&b=2", "")),
        (307, ("POST", "/next?a=1&b=2", "name=v")),
        (308, ("POST", "/next?a=1&b=2", "name=v")),
    ],
)
def test_the_wizard_client_follows_redirects_like_a_browser(redirecting_server, status, expected):
    handler, base = redirecting_server
    handler.status, handler.location = status, "/next?a=1&b=2"
    code, _ = _load("wizard").Browser(base).call("POST", "/start?x=9", {"name": "v"})
    assert code == HTTP_OK
    assert handler.seen == [expected]


def test_the_wizard_client_refuses_a_redirect_to_another_origin(redirecting_server):
    handler, base = redirecting_server
    handler.status, handler.location = 302, "http://other.example.invalid/next?a=1"
    wizard = _load("wizard")
    with pytest.raises(wizard.WizardError, match="leaves the manager origin"):
        wizard.Browser(base).call("GET", "/start")
    assert handler.seen == []


def _run_gate_snippet(tmp_path, snippet):
    """Source run.sh with docker stubbed out, run the snippet and return exit code and stderr."""
    script = _GATE / "run.sh"
    prelude = (
        f'source "{script}"; docker() {{ :; }}; WORK_DIR="{tmp_path}"; EVIDENCE_DIR="{tmp_path}"; '
        f'CHECKS_FILE="{tmp_path}/checks.jsonl"; : >"$CHECKS_FILE"; '
    )
    code, _, stderr = _spawn(["/bin/bash", "-c", prelude + snippet], tmp_path)
    return code, stderr


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('{"checks":[{"id":"A","status":"passed"},{"id":"B","status":"not_executed"}]}', 0),
        ('{"checks":[{"id":"A","status":"passed"},{"id":"B","status":"failed"}]}', 1),
        ('{"checks":[]}', 1),
        ('{"other":1}', 1),
        ('{"checks":[{"id":"A","status":"unknown"}]}', 1),
        ('{"checks":[{"status":"passed"}]}', 1),
        ("not json", 1),
        ("", 1),
    ],
)
def test_the_gate_exit_code_is_zero_only_for_a_valid_report_without_failed_checks(tmp_path, content, expected):
    report = tmp_path / "evidence.json"
    report.write_text(content, encoding="utf-8")
    assert _run_gate_snippet(tmp_path, f'evidence_exit_code "{report}"')[0] == expected


def test_the_gate_exit_code_fails_for_a_missing_report(tmp_path):
    assert _run_gate_snippet(tmp_path, f'evidence_exit_code "{tmp_path}/absent.json"')[0] == 1


def test_a_selected_group_without_checks_fails_and_an_unselected_one_is_only_reported(tmp_path):
    code, _ = _run_gate_snippet(tmp_path, 'GROUPS_TO_RUN="START,SECURITY"; record_not_executed "group not run"')
    assert code == 0
    status = {}
    for line in (tmp_path / "checks.jsonl").read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        status[entry["id"].split(".")[0]] = entry["status"]
    assert status["SECURITY"] == "failed"
    assert {status[group] for group in ("LIFECYCLE", "HANDLERS", "CLAMAV", "VARIANT_R")} == {"not_executed"}


def _unit_repo(tmp_path):
    """A repository with one committed required test file per unit-test kind; returns it."""
    repo = tmp_path / "repo"
    for path in ("tests/executor", "tools/integration-gate/single-image/probe/tests"):
        (repo / path).mkdir(parents=True)
        (repo / path / "test_x.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    git = f'git -C "{repo}" -c user.name=t -c user.email=t@example.invalid'
    code, _, _ = _spawn(
        ["/bin/bash", "-c", f'git -C "{repo}" init -q && git -C "{repo}" add -A && {git} commit -q -m init'], tmp_path
    )
    assert code == 0
    return repo


def _unit_results(tmp_path):
    return {
        json.loads(line)["id"]: json.loads(line)["status"]
        for line in (tmp_path / "checks.jsonl").read_text(encoding="utf-8").splitlines()
    }


@pytest.mark.parametrize(
    ("uv_result", "dirty", "expected"),
    [("true", False, "passed"), ("false", False, "failed"), ("true", True, "failed")],
)
def test_unit_tests_are_regular_checks_and_fail_when_tests_fail_or_the_tree_differs_from_the_built_revision(
    tmp_path, uv_result, dirty, expected
):
    repo = _unit_repo(tmp_path)
    if dirty:
        (repo / "app").mkdir()
        (repo / "app" / "new.py").write_text("x = 1\n", encoding="utf-8")
    snippet = (
        f'REPO_ROOT="{repo}"; MANAGER_REVISION=$(git -C "{repo}" rev-parse HEAD); uv() {{ {uv_result}; }}; unit_tests'
    )
    assert _run_gate_snippet(tmp_path, snippet)[0] == 0
    assert _unit_results(tmp_path) == {"UNIT.executor": expected, "UNIT.probe": expected}


def test_a_required_unit_test_run_that_finds_no_tests_fails(tmp_path):
    repo = _unit_repo(tmp_path)
    (repo / "tests/executor/test_x.py").unlink()
    snippet = f'REPO_ROOT="{repo}"; MANAGER_REVISION=$(git -C "{repo}" rev-parse HEAD); uv() {{ true; }}; unit_tests'
    _run_gate_snippet(tmp_path, snippet)
    assert _unit_results(tmp_path)["UNIT.executor"] == "failed"


def _statuses(tmp_path):
    return {
        json.loads(line)["id"]: json.loads(line)["status"]
        for line in (tmp_path / "checks.jsonl").read_text(encoding="utf-8").splitlines()
    }


def _probe_check_ids(function):
    """Check ids the security probe emits inside one of its functions, read from its source."""
    source = (_GATE / "security_probe.py").read_text(encoding="utf-8")
    body = source.split(f"def {function}(", 1)[1].split("\ndef ", 1)[0]
    return set(re.findall(r'check\(\s*"([^"]+)"', body))


def _probe_inventory_names():
    source = (_GATE / "security_probe.py").read_text(encoding="utf-8")
    block = source.split("INVENTORY: list", 1)[1].split("\n]", 1)[0]
    return set(re.findall(r'\(\s*"([^"]+)",', block))


def _shell_list(name):
    text = (_GATE / "run.sh").read_text(encoding="utf-8")
    return set(re.search(rf'^{name}="([^"]+)"', text, re.MULTILINE).group(1).split(","))


def test_the_mandatory_security_ids_match_what_the_probe_reports():
    assert _shell_list("SEC_NEGATIVE_IDS") == _probe_check_ids("negative")
    assert _shell_list("SEC_HOSTILE_IDS") == _probe_check_ids("hostile")
    assert _shell_list("SEC_INVENTORY_NAMES") <= _probe_inventory_names()


def test_the_antispam_rows_the_gate_demands_are_in_the_probe_inventory():
    text = (_GATE / "run.sh").read_text(encoding="utf-8")
    rows = set(re.search(r'^SEC_SPAM_ROWS="([^"]+)"', text, re.MULTILINE).group(1).split(","))
    assert rows <= _probe_inventory_names()


def test_the_gate_waits_for_the_abort_display_at_least_one_probe_interval_plus_the_probe_read():
    wait = int(re.search(r"^ABORT_SHOW_WAIT_SECONDS=(\d+)$", (_GATE / "run.sh").read_text("utf-8"), re.MULTILINE)[1])
    assert wait >= PROBE_INTERVAL_SECONDS + _PROBE_TIMEOUT


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('{"checks":[{"id":"a","ok":true},{"id":"b","ok":false}]}', 0),
        ('{"checks":[{"id":"a","ok":true}]}', 1),
        ('{"checks":[]}', 1),
        ('{"checks":[{"id":"a"},{"id":"b","ok":true}]}', 1),
        ('{"error":"boom"}', 1),
        ("not json", 1),
        ("", 1),
    ],
)
def test_probe_checks_are_accepted_only_when_valid_and_complete(tmp_path, content, expected):
    code, _ = _run_gate_snippet(tmp_path, f"sec_checks_complete '{content}' 'a,b'")
    assert code == expected


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('{"rows":[{"name":"a","verdict":"as designed"},{"name":"b","verdict":"UNEXPECTED"}]}', 0),
        ('{"rows":[{"name":"a","verdict":"as designed"}]}', 1),
        ('{"rows":[]}', 1),
        ('{"rows":[{"name":"a"},{"name":"b","verdict":"x"}]}', 1),
        ('{"error":"boom"}', 1),
        ("not json", 1),
    ],
)
def test_an_inventory_must_list_the_expected_locations(tmp_path, content, expected):
    report = tmp_path / "inventory.json"
    report.write_text(content, encoding="utf-8")
    code, _ = _run_gate_snippet(tmp_path, f'SEC_INVENTORY_NAMES="a,b"; inventory_complete "{report}"')
    assert code == expected


@pytest.mark.parametrize(
    ("docker_body", "canary", "expected"),
    [
        ("true", "return 2", "passed"),
        ("true", "return 0", "failed"),
        ("true", "return 1", "failed"),
        ('[[ "$1" != restart ]]', "return 2", "failed"),
        ("true", "return 125", "failed"),
    ],
)
def test_the_missing_canary_counts_only_after_the_restart_and_the_dms_start(tmp_path, docker_body, canary, expected):
    snippet = (
        f"docker() {{ {docker_body}; }}; refresh_scenario() {{ :; }}; poll() {{ true; }}; "
        "scenario_dms_up() { true; }; "
        f"root_exec() {{ {canary}; }}; user_patches_verdict"
    )
    _run_gate_snippet(tmp_path, snippet)
    assert _statuses(tmp_path) == {"SECURITY.root-code-via-user-patches": expected}


@pytest.mark.parametrize(("healthy", "dms_up"), [("false", "true"), ("true", "false")])
def test_the_canary_is_no_proof_when_the_manager_or_dms_did_not_come_up(tmp_path, healthy, dms_up):
    snippet = (
        f"refresh_scenario() {{ :; }}; poll() {{ {healthy}; }}; scenario_dms_up() {{ {dms_up}; }}; "
        "root_exec() { return 2; }; user_patches_verdict"
    )
    _run_gate_snippet(tmp_path, snippet)
    assert _statuses(tmp_path) == {"SECURITY.root-code-via-user-patches": "failed"}


@pytest.mark.parametrize(
    ("save", "grep_hit", "expected"),
    [
        ("write", "absent", "passed"),
        ("write", "present", "failed"),
        ("fail", "absent", "failed"),
        ("empty", "absent", "failed"),
    ],
)
def test_the_token_scan_needs_a_complete_image_archive(tmp_path, save, grep_hit, expected):
    content = "layer SECRETVALUE data" if grep_hit == "present" else "layer data"
    docker = {
        "write": f'[[ "$1" == save ]] && printf "%s" "{content}" >"$3"',
        "fail": "return 1",
        "empty": '[[ "$1" == save ]] && : >"$3"',
    }[save]
    snippet = f"RELEASE_TOKEN=SECRETVALUE; IMAGE_TAG=x; docker() {{ {docker}; }}; scan_image_for_token"
    _run_gate_snippet(tmp_path, snippet)
    assert _statuses(tmp_path) == {"BUILD.no-token-in-layers": expected}
    assert not (tmp_path / "image-save.tar").exists()


def test_the_token_scan_fails_without_a_token(tmp_path):
    _run_gate_snippet(
        tmp_path,
        'RELEASE_TOKEN=""; IMAGE_TAG=x; docker() { [[ "$1" == save ]] && printf data >"$3"; }; scan_image_for_token',
    )
    assert _statuses(tmp_path) == {"BUILD.no-token-in-layers": "failed"}


_STEP_OK = '{"wrapper":"clamav-on","exit_code":0,"deviations":[]}'
_STEP_FAILED = '{"wrapper":"clamav-on","exit_code":3,"deviations":[]}'
_STEP_COUNTER = '{"wrapper":"clamav-off","exit_code":0,"deviations":[]}'
_STEP_DEVIATING = '{"wrapper":"clamav-on","exit_code":0,"deviations":["x changed"]}'


@pytest.mark.parametrize(
    ("steps", "wrappers", "mode", "expected"),
    [
        (f"[{_STEP_OK}]", "clamav-on", "ok", 0),
        ("[]", "clamav-on", "ok", 1),
        (f"[{_STEP_COUNTER}]", "clamav-on", "ok", 1),
        (f"[{_STEP_FAILED}]", "clamav-on", "ok", 1),
        (f"[{_STEP_DEVIATING}]", "clamav-on", "ok", 1),
        ('[{"wrapper":"clamav-on"}]', "clamav-on", "ok", 1),
        (f"[{_STEP_FAILED},{_STEP_COUNTER}]", "clamav-on,clamav-off", "fail", 0),
        (f"[{_STEP_FAILED}]", "clamav-on,clamav-off", "fail", 1),
        (f"[{_STEP_OK},{_STEP_COUNTER}]", "clamav-on,clamav-off", "fail", 1),
    ],
)
def test_effects_need_measured_steps_for_every_expected_wrapper(tmp_path, steps, wrappers, mode, expected):
    report = tmp_path / "effect.json"
    report.write_text(f'{{"step":"s","steps":{steps}}}', encoding="utf-8")
    code, _ = _run_gate_snippet(tmp_path, f'effects_verdict "{report}" "{wrappers}" "{mode}"')
    assert code == expected


@pytest.mark.parametrize(
    ("logs", "marker", "expected"),
    [
        ('x\\napply steps: [{"wrapper":"clamav-on","exit_code":0,"deviations":[]}]', "since", 0),
        ("no apply here", "since", 1),
        ('apply steps: [{"wrapper":"clamav-on","exit_code":0,"deviations":[]}]', "", 1),
    ],
)
def test_effects_use_only_the_log_of_the_apply_under_test(tmp_path, logs, marker, expected):
    snippet = f"S_CONTAINER=c; docker() {{ printf '{logs}\\n'; }}; effects_of_step s '{marker}' clamav-on"
    assert _run_gate_snippet(tmp_path, snippet)[0] == expected


def test_an_unreadable_container_log_gives_no_effect_measurement(tmp_path):
    code, _ = _run_gate_snippet(tmp_path, "S_CONTAINER=c; docker() { return 1; }; effects_of_step s since clamav-on")
    assert code == 1


@pytest.mark.parametrize(
    ("result", "logs", "expected"),
    [
        ('{"ok":true,"change_set":"cs1"}', "clamav-on failed with exit code 3; clamav-off ran", 0),
        ('{"ok":false,"error":"refused"}', "clamav-on failed with exit code 3; clamav-off ran", 1),
        ('{"ok":true,"change_set":"cs1"}', "nothing happened", 1),
        ('{"ok":true,"change_set":"cs1"}', "clamav-on failed with exit code 3", 1),
        ("", "clamav-on failed with exit code 3; clamav-off ran", 1),
    ],
)
def test_a_failed_apply_needs_the_apply_the_wrapper_failure_and_the_compensation(tmp_path, result, logs, expected):
    snippet = f"S_CONTAINER=c; docker() {{ echo '{logs}'; }}; failed_apply_started since '{result}'"
    assert _run_gate_snippet(tmp_path, snippet)[0] == expected


@pytest.mark.parametrize(("absent", "expected"), [("", 0), ("dovecot-masters.cf", 1), ("postfix-accounts.cf", 1)])
def test_managed_rights_need_every_expected_file(tmp_path, absent, expected):
    stub = (
        'docker() { case "$*" in *"${ABSENT:-@@}"*) return 1;; *executor-staging*) echo "10001:10001 700";; '
        '*) echo "0:10001 640";; esac; }'
    )
    code, _ = _run_gate_snippet(tmp_path, f'ABSENT="{absent}"; {stub}; managed_rights_ok c')
    assert code == expected


@pytest.mark.parametrize(
    "failing",
    ["open_scenario", "run_wizard", "scenario_dms_up"],
)
def test_every_early_failure_of_the_main_lifecycle_scenario_closes_its_scenario(tmp_path, failing):
    closed = tmp_path / "closed"
    snippet = (
        "open_scenario() { return 0; }; run_wizard() { return 0; }; scenario_dms_up() { return 0; }; "
        f"{failing}() {{ return 1; }}; "
        f'close_scenario() {{ echo closed >>"{closed}"; }}; '
        "docker() { echo 2026-01-01T00:00:00Z; }; lifecycle_main; exit 0"
    )
    code, _ = _run_gate_snippet(tmp_path, snippet)
    assert code == 0
    assert closed.read_text(encoding="utf-8").count("closed") == 1
    assert _statuses(tmp_path) == {"LIFECYCLE.wizard-and-dms-start": "failed"}


def test_the_security_group_judges_the_real_manager_process_privileges(tmp_path):
    text = (_GATE / "run.sh").read_text(encoding="utf-8")
    assert "manager-process-privileges" in text.split("[SECURITY]=", 1)[1].split("\n", 1)[0]
    snippet = (
        "proc_privileges() { PRIVILEGES_JSON='{}'; return 1; }; wizard_with_dms() { return 0; }; sec() { echo '{}'; }; "
        "close_scenario() { :; }; security_inventory_scenario; exit 0"
    )
    code, _ = _run_gate_snippet(tmp_path, snippet)
    assert code == 0
    assert _statuses(tmp_path)["SECURITY.manager-process-privileges"] == "failed"


@pytest.fixture
def security_module(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_MANAGER_DMS_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("DMS_MANAGER_DMS_MANAGED_DIR", f"{tmp_path}/managed")
    return _load("security_probe")


def _serve(path, behaviour):
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen(1)

    def accept():
        connection, _ = server.accept()
        behaviour(connection)
        connection.close()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    return server, thread


@pytest.mark.parametrize("behaviour", ["silent", "oversized"])
def test_an_executor_call_without_a_usable_answer_is_neither_a_refusal_nor_unbounded(
    security_module, monkeypatch, behaviour
):
    directory = tempfile.mkdtemp(dir="/tmp")
    try:
        path = f"{directory}/s"

        def respond(connection):
            if behaviour == "silent":
                connection.recv(65536)
                threading.Event().wait(3)
            else:
                connection.sendall(b"x" * (security_module.MAX_REPLY_BYTES + 70000))

        server, thread = _serve(path, respond)
        monkeypatch.setattr(security_module, "EXECUTOR_SOCKET", path)
        monkeypatch.setattr(security_module, "EXECUTOR_TIMEOUT", 0.5)
        answer = security_module.executor_call({"operation": "read-state"})
        server.close()
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    assert answer["probe_error"]
    assert security_module.refused(answer) is False
    thread.join(timeout=5)


def test_a_child_that_never_answers_is_killed_and_reported_as_an_error(security_module, monkeypatch):
    monkeypatch.setattr(security_module, "_drop", lambda *_: None)
    monkeypatch.setattr(security_module, "CHILD_TIMEOUT", 0.5)
    answer = security_module.run_as(0, 0, "none", threading.Event().wait, 30)
    assert "did not answer" in answer["error"]


def test_a_failed_prctl_call_stops_the_identity_drop(security_module, monkeypatch):
    class Libc:
        def prctl(self, *_):
            return -1

    monkeypatch.setattr(security_module.ctypes, "CDLL", lambda *_, **__: Libc())
    monkeypatch.setattr(security_module.ctypes, "get_errno", lambda: 1)
    answer = security_module.run_as(10001, 10001, "none", int)
    assert "bounding set" in answer["error"]


def test_the_dkim_command_skips_missing_directories_and_reads_present_ones(tmp_path):
    spec = importlib.util.spec_from_file_location("image_probe_dkim", _GATE / "probe" / "probe.py")
    probe = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = probe
    spec.loader.exec_module(probe)
    command = probe.BASELINE_COMMANDS["dkim"][:-2]
    paths = [str(tmp_path / "keys"), str(tmp_path / "absent")]
    absent_code, absent_out, _ = _spawn(["/bin/sh", "-c", command[2], "dkim-keys", *paths], tmp_path)
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "key").write_text("k", encoding="utf-8")
    present_code, present_out, _ = _spawn(["/bin/sh", "-c", command[2], "dkim-keys", *paths], tmp_path)
    assert (absent_code, absent_out) == (0, "")
    assert present_code == 0
    assert str(tmp_path / "keys" / "key") in present_out


def test_driver_passwords_come_from_the_environment_of_the_child(monkeypatch):
    value = "".join(["from", "-env"])
    monkeypatch.setenv("GATE_ADMIN_PASSWORD", value)
    driver = _load("lifecycle_driver")
    arguments = driver.build_parser().parse_args(["signin", "--base", "http://x", "--credentials", "c"])
    assert arguments.admin_password == value
    monkeypatch.delenv("GATE_ADMIN_PASSWORD")
    with pytest.raises(SystemExit):
        driver.build_parser().parse_args(["signin", "--base", "http://x", "--credentials", "c"])


@pytest.mark.parametrize(
    "value",
    ['<span class="local-number" data-number="3">3</span>', "3"],
)
def test_the_queue_total_is_read_with_or_without_the_local_number_span(value):
    driver = _load("lifecycle_driver")
    body = f'<div data-queue-figure="total"><dd class="queue-figure-value" data-queue-value>{value}</dd></div>'
    match = vars(driver)["_QUEUE_TOTAL"].search(body)
    assert match is not None
    assert match.group(1) == "3"
