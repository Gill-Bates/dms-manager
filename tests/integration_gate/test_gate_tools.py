#!/usr/bin/env python3
#
# tests/integration_gate/test_gate_tools.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Checks of the digest resolver and the wizard client that the single-image gate reuses."""

import http.server
import importlib.util
import os
import re
import sys
import threading
from pathlib import Path

import pytest

from app.adapters.version_declaration import REVIEWED_RELEASES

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
        '<article data-overview-state="partially_verified"><p>Core checks: 2 of 3 confirmed · Sample data</p></article>'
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
