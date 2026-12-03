#!/usr/bin/env python3
#
# tests/integration_gate/test_first_start.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Static checks of the first-start gate scripts; the run against Docker is a separate, local step."""

import http.server
import imaplib
import importlib.util
import os
import re
import shutil
import smtplib
import ssl
import sys
import threading
from pathlib import Path

import pytest
import yaml

from app.adapters.version_declaration import REVIEWED_RELEASES
from app.services.onboarding_progress import ItemName

_ROOT = Path(__file__).parents[2]
_GATE = _ROOT / "tools" / "integration-gate" / "first-start"
_RUN_SH = _GATE / "run.sh"
# One in the required-results list and one at the call after the mail round trip.
STATISTICS_CHECK_MENTIONS = 2
_SETUP_ERROR = 2
_MIN_PAYLOADS = 5
HTTP_OK = 200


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


def _load(name):
    spec = importlib.util.spec_from_file_location(f"first_start_{name}", _GATE / f"{name}.py")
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


def test_both_gates_resolve_the_digest_of_the_release_metadata_the_compose_file_pins(tmp_path):
    compose = (_ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    assert REVIEWED_RELEASES
    for version, digest in REVIEWED_RELEASES.items():
        assert digest in compose
        for script in (_RUN_SH, _GATE.parent / "run.sh"):
            code, out, _ = _spawn(["/bin/bash", "-c", f'source "{script}"; resolve_digest {version}'], tmp_path)
            assert (code, out.strip()) == (0, digest)
    code, _, stderr = _spawn(["/bin/bash", "-c", f'source "{_RUN_SH}"; resolve_digest 0.0.0'], tmp_path)
    assert code == 1
    assert "no pinned digest" in stderr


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
    wizard = _load("wizard")
    separate = {item[0]: item[1] for item in wizard.report_results(_progress(running=True, ready=False))}
    assert separate["wizard-production-readiness-separate"] == "pass"
    assert separate["wizard-mail-server-running"] == "pass"
    merged = {item[0]: item[1] for item in wizard.report_results(_progress(running=True, ready=True))}
    assert merged["wizard-production-readiness-separate"] == "fail"


def test_the_dashboard_core_checks_are_a_separate_result_from_the_onboarding_items():
    wizard = _load("wizard")
    page = (
        '<article data-overview-state="partially_verified"><p>Core checks: 2 of 3 confirmed · Sample data</p></article>'
    )
    assert wizard.parse_core_checks(page) == ("2 of 3 confirmed", "partially_verified")
    assert wizard.parse_core_checks("<p>nothing</p>") == (None, None)
    full = {item[0]: item[1] for item in wizard.core_check_results(wizard.CORE_CHECKS_FULL, "healthy")}
    assert full["wizard-dashboard-core-checks"] == "pass"
    partial = {item[0]: item[1] for item in wizard.core_check_results("2 of 3 confirmed", "partially_verified")}
    assert partial["wizard-dashboard-core-checks"] == "fail"
    missing = {item[0]: item[1] for item in wizard.core_check_results(None, None)}
    assert missing["wizard-dashboard-core-checks"] == "fail"


def test_wizard_requires_its_environment(monkeypatch):
    wizard = _load("wizard")
    monkeypatch.delenv("WIZARD_BASE", raising=False)
    with pytest.raises(SystemExit):
        wizard.main()


def test_probe_prints_results_and_signals_failure(capsys):
    probe = _load("probe")
    assert probe.run_checks(lambda: iter([("a", True, "fine")])) == 0
    assert probe.run_checks(lambda: iter([("b", False, "broken")])) == 1
    assert capsys.readouterr().out.splitlines() == ["a\tpass\tfine", "b\tfail\tbroken"]


def test_probe_requires_its_environment(monkeypatch):
    probe = _load("probe")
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
    ok = [("A", "pass", "d"), ("B", "pass", "d")]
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


def test_quota_control_recreate_failure_is_reported_before_testing_its_effect(tmp_path):
    body = """
mc() { return 0; }
wait_healthy() { return 1; }
control_plant() { return 0; }
control_effect() { echo effect-ran; return 0; }
control_restore() { return 0; }
stage_quota_control
cat "$RESULTS"
"""
    code, out, _ = _gate_shell(tmp_path, body)
    assert code == 0
    rows = out.splitlines()
    assert any(row.startswith("Q-12-control-recreate\tfail\t") for row in rows)
    assert not any(row.startswith("Q-12-control-effect\t") for row in rows)


def test_wiped_data_checks_every_bind_mount_root(tmp_path):
    body = """
STACK="$WORK/stack"
mkdir -p "$STACK/mailserver/managed" "$STACK/mailserver/config" "$STACK/mailserver/mail" \
    "$STACK/mailserver/state" "$STACK/mailserver/certs" "$STACK/manager/secrets" "$STACK/manager/data"
touch "$STACK/manager/secrets/backup-key"
if wiped_data; then echo clean; else echo dirty; fi
rm "$STACK/manager/secrets/backup-key"
if wiped_data; then echo clean; else echo dirty; fi
"""
    code, out, _ = _gate_shell(tmp_path, body)
    assert code == 0
    assert out.splitlines() == ["dirty", "clean"]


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


def test_a_required_result_only_counts_as_a_pass(tmp_path):
    def verdict(rows):
        code, out, _ = _report_with(tmp_path, rows, ["A"])
        return code, out

    assert verdict([("A", "pass", "d")])[0] == 0
    assert verdict([("A", "fail", "d")])[0] == 1
    code, out = verdict([("A", "info", "d")])
    assert code == 1
    assert "only pass counts" in out
    assert verdict([])[0] == 1
    assert verdict([("A", "pass", "d"), ("A", "pass", "d")])[0] == 1
    # An optional result outside the required set may stay informational.
    assert _report_with(tmp_path, [("A", "pass", "d"), ("B", "info", "d")], ["A"])[0] == 0


def _complete_progress():
    items = [{"name": name.value, "state": "passed", "detail": ""} for name in ItemName]
    return {**_progress(running=True, ready=False), "items": items}


def _wizard_failures(tmp_path, progress):
    """Failures the gate counts for a wizard answer: results ingested from the driver plus the missing required ones."""
    wizard = _load("wizard")
    results = (*wizard.report_results(progress), *wizard.core_check_results(wizard.CORE_CHECKS_FULL, "healthy"))
    lines = [f"{check_id}\t{status}\t{detail}\n" for check_id, status, detail in results]
    (tmp_path / "wizard.out").write_text("".join(lines), encoding="utf-8")
    body = 'ingest_results "$WORK/wizard.out" ""; expect_results "" $WIZARD_IDS; echo "$INGESTED_FAILS"'
    code, out, _ = _gate_shell(tmp_path, body)
    assert code == 0
    return int(out.strip())


def test_every_activation_item_is_a_required_wizard_result(tmp_path):
    code, out, _ = _gate_shell(tmp_path, 'printf "%s\\n" $WIZARD_IDS')
    assert code == 0
    assert {f"wizard-item-{name.value}" for name in ItemName} <= set(out.split())
    code, _, _ = _gate_shell(tmp_path, f'declare_required; cp "$REQUIRED_FILE" "{tmp_path}/declared"')
    assert code == 0
    declared = (tmp_path / "declared").read_text(encoding="utf-8").split()
    assert {f"wizard-item-{name.value}" for name in ItemName} <= set(declared)


def test_a_wizard_answer_without_its_items_fails_the_gate(tmp_path):
    complete = _complete_progress()
    assert _wizard_failures(tmp_path, complete) == 0
    assert _wizard_failures(tmp_path, {**complete, "items": []}) == len(ItemName)
    assert _wizard_failures(tmp_path, {**complete, "items": complete["items"][1:]}) == 1


def test_a_repeated_wizard_item_fails_the_report(tmp_path):
    wizard = _load("wizard")
    progress = _complete_progress()
    progress["items"].append(progress["items"][0])
    rows = [(check_id, status, "d") for check_id, status, _ in wizard.report_results(progress)]
    code, out, _ = _report_with(tmp_path, rows, [f"wizard-item-{progress['items'][0]['name']}"])
    assert code == 1
    assert "reported 2 times" in out


def _dms_path_absent(tmp_path, stub):
    """Exit code of ``dms_path_absent`` with ``mc`` replaced by ``stub`` (the exec'd command line follows ``mc``)."""
    code, _, _ = _gate_shell(tmp_path, f"mc() {{ {stub}; }}; dms_path_absent /etc/hostname")
    return code


def test_a_failed_exec_is_not_an_absent_path(tmp_path):
    run_locally = 'shift 3; "$@"'
    assert _dms_path_absent(tmp_path, run_locally) == 1
    assert _dms_path_absent(tmp_path, "return 1") == 1
    assert _dms_path_absent(tmp_path, "return 0") == 1
    code, _, _ = _gate_shell(tmp_path, f"mc() {{ {run_locally}; }}; dms_path_absent {tmp_path}/missing")
    assert code == 0


class _FakeSubmission:
    """A submission server: AUTH is advertised before and after STARTTLS as configured."""

    def __init__(self, *, starttls=True, auth_before=False, auth_after=True):
        self._features = {"starttls": starttls, "auth": auth_before}
        self._after = auth_after

    def __call__(self, *_args, **_kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def ehlo(self):
        return 250, b""

    def has_extn(self, name):
        return self._features[name]

    def starttls_as(self, *_args):
        self._features["auth"] = self._after


def _submission_results(monkeypatch, **features):
    probe = _load("probe")
    monkeypatch.setattr(probe, "_NamedSMTP", _FakeSubmission(**features))
    return {check_id: ok for check_id, ok, _ in probe.check_submission("h", "mail.example.test", None)}


@pytest.mark.parametrize(
    ("features", "passes"),
    [
        ({"auth_before": False, "auth_after": True}, True),
        ({"auth_before": True, "auth_after": True}, False),
        ({"auth_before": False, "auth_after": False}, False),
        ({"starttls": False, "auth_before": False, "auth_after": False}, False),
        ({"starttls": False, "auth_before": True, "auth_after": True}, False),
    ],
)
def test_submission_must_offer_auth_only_after_starttls(monkeypatch, features, passes):
    assert _submission_results(monkeypatch, **features)["smtp-587-auth-only-after-tls"] is passes


class _FakeLogin:
    def __init__(self, error):
        self._error = error

    def __call__(self, *_args, **_kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def starttls_as(self, *_args):
        return None

    def login(self, *_args):
        if self._error is not None:
            raise self._error


_REFUSED = smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication failed")
_IMAP_REFUSED = imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Authentication failed.")
_NOT_ANSWERED = [
    smtplib.SMTPServerDisconnected("connection lost"),
    smtplib.SMTPAuthenticationError(454, b"4.7.0 Temporary authentication failure"),
    ConnectionResetError("reset"),
    ssl.SSLError("handshake failure"),
    TimeoutError("timed out"),
]


def test_smtp_login_distinguishes_accepted_rejected_and_not_testable(monkeypatch):
    probe = _load("probe")
    outcomes = {}
    for label, error in [("ok", None), ("refused", _REFUSED), *[(repr(e), e) for e in _NOT_ANSWERED]]:
        monkeypatch.setattr(probe, "_NamedSMTP", _FakeLogin(error))
        outcomes[label] = probe.login_smtp("h", "n", "u", "p", None)
    assert outcomes.pop("ok") is probe.Login.ACCEPTED
    assert outcomes.pop("refused") is probe.Login.REJECTED
    assert set(outcomes.values()) == {probe.Login.UNTESTABLE}


def test_imap_login_distinguishes_accepted_rejected_and_not_testable(monkeypatch):
    probe = _load("probe")
    not_answered = [imaplib.IMAP4.abort("socket error"), imaplib.IMAP4.error("BAD parse error"), *_NOT_ANSWERED[2:]]
    results = []
    for error in (None, _IMAP_REFUSED, *not_answered):
        monkeypatch.setattr(probe, "_NamedIMAP", _FakeLogin(error))
        results.append(probe.login_imap("h", "n", "u", "p", None))
    assert results[0] is probe.Login.ACCEPTED
    assert results[1] is probe.Login.REJECTED
    assert set(results[2:]) == {probe.Login.UNTESTABLE}


@pytest.mark.parametrize(
    ("smtp_result", "imap_result", "negatives_pass"),
    [("REJECTED", "REJECTED", True), ("ACCEPTED", "ACCEPTED", False), ("UNTESTABLE", "UNTESTABLE", False)],
)
def test_negative_authentication_checks_pass_only_on_an_observed_rejection(
    monkeypatch, smtp_result, imap_result, negatives_pass
):
    probe = _load("probe")
    monkeypatch.setattr(probe, "_fetch_certificate", lambda *_: "")
    monkeypatch.setattr(probe, "_trusting", lambda *_: None)
    monkeypatch.setattr(probe, "login_smtp", lambda *_: probe.Login[smtp_result])
    monkeypatch.setattr(probe, "login_imap", lambda *_: probe.Login[imap_result])
    results = {check_id: ok for check_id, ok, _ in probe.check_auth("h", "n", "user@example.test", "pw")}
    for check_id in ("auth-smtp-negative", "auth-imap-negative", "auth-unknown-user"):
        assert results[check_id] is negatives_pass


class _FakeRelay:
    """An MTA with scripted replies to EHLO, MAIL FROM and RCPT TO."""

    def __init__(self, mail=250, rcpt=554, ehlo=250):
        self._replies = {"ehlo": (ehlo, b""), "mail": (mail, b"mail"), "rcpt": (rcpt, b"rcpt")}
        self.senders = []

    def __call__(self, *_args, **_kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def ehlo(self):
        return self._replies["ehlo"]

    def mail(self, sender):
        self.senders.append(sender)
        return self._replies["mail"]

    def rcpt(self, *_args):
        return self._replies["rcpt"]


@pytest.mark.parametrize(
    ("replies", "passes"),
    [
        ({"mail": 250, "rcpt": 554}, True),
        ({"mail": 250, "rcpt": 550}, True),
        ({"mail": 250, "rcpt": 250}, False),
        ({"mail": 250, "rcpt": 450}, False),
        ({"mail": 250, "rcpt": 503}, False),
        ({"mail": 550, "rcpt": 503}, False),
        ({"mail": 554, "rcpt": 554}, False),
        ({"ehlo": 554, "mail": 250, "rcpt": 554}, False),
    ],
)
def test_relay_checks_pass_only_on_a_recipient_specific_rejection(monkeypatch, replies, passes):
    probe = _load("probe")
    monkeypatch.setattr(probe.smtplib, "SMTP", _FakeRelay(**replies))
    results = {check_id: ok for check_id, ok, _ in probe.check_relay("h", "example.test")}
    assert results == {"relay-denied": passes, "unknown-local-recipient-rejected": passes}


def test_relay_probes_use_a_resolvable_local_sender(monkeypatch):
    probe = _load("probe")
    relay = _FakeRelay()
    monkeypatch.setattr(probe.smtplib, "SMTP", relay)
    list(probe.check_relay("h", "example.test"))
    assert relay.senders == ["outsider@example.test"] * 2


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
