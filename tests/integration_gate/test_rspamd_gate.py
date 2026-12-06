#!/usr/bin/env python3
#
# tests/integration_gate/test_rspamd_gate.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

import os
import shlex
import shutil
from pathlib import Path

_ROOT = Path(__file__).parents[2]
_RSPAMD = _ROOT / "tools" / "integration-gate" / "rspamd" / "run.sh"
_START_SETTINGS = _ROOT / "tools" / "integration-gate" / "start-settings" / "run.sh"
_PROVISIONING_FAILURE = 19
_GATE_SETUP_ERROR = 2


def _run_bash(command: str, environment: dict[str, str], tmp_path: Path) -> tuple[int, str, str]:
    bash = shutil.which("bash")
    assert bash is not None
    tmp_path.mkdir(parents=True, exist_ok=True)
    stdout_path = tmp_path / "stdout"
    stderr_path = tmp_path / "stderr"
    actions = [
        (os.POSIX_SPAWN_OPEN, 1, str(stdout_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
        (os.POSIX_SPAWN_OPEN, 2, str(stderr_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
    ]
    pid = os.posix_spawn(bash, [bash, "-c", command], environment, file_actions=actions)
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return code, stdout_path.read_text(encoding="utf-8"), stderr_path.read_text(encoding="utf-8")


def _bin(directory: Path, name: str, body: str) -> None:
    executable = directory / name
    executable.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    executable.chmod(0o755)


def _environment(bin_dir: Path) -> dict[str, str]:
    environment = os.environ.copy()
    environment["PATH"] = f"{bin_dir}:/usr/bin:/bin"
    return environment


def test_prepare_pipeline_propagates_provisioning_failure(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _bin(bin_dir, "uv", f"printf 'provisioning failed\\n'; exit {_PROVISIONING_FAILURE}")
    command = f"source {shlex.quote(str(_RSPAMD))}; WORK={shlex.quote(str(tmp_path))}; prepare_job"

    code, _, _ = _run_bash(command, _environment(bin_dir), tmp_path)

    assert code == _PROVISIONING_FAILURE


def test_rspamd_negative_checks_reject_only_http_client_errors(tmp_path: Path) -> None:
    command = (
        f"source {shlex.quote(str(_RSPAMD))}; is_http_rejection 401 "
        "&& ! is_http_rejection 500 && ! is_http_rejection 000"
    )

    code, _, _ = _run_bash(command, os.environ.copy(), tmp_path)

    assert code == 0


def test_network_isolation_requires_a_failed_probe_and_a_successful_control_probe(tmp_path: Path) -> None:
    script = shlex.quote(str(_RSPAMD))
    command = f"""source {script}
NET_OTHER=other-network
NAME=mailserver
docker() {{
    if [[ "$1 $2" == "inspect mailserver" ]]; then printf 'other-ip'; return 0; fi
    [[ "$1 $2" == "network connect" || "$1 $2" == "network disconnect" ]]
}}
code() {{
    if [[ "$2" == "management-ip" ]]; then printf '%s' "$INITIAL_CODE"; return "$INITIAL_STATUS"; fi
    printf '200'
}}
network_isolation_check management-ip
"""
    for initial_code, initial_status, expected in (("000", "7", 0), ("500", "0", 1)):
        environment = os.environ.copy()
        environment.update(INITIAL_CODE=initial_code, INITIAL_STATUS=initial_status)
        code, _, _ = _run_bash(command, environment, tmp_path / initial_code)
        assert code == expected


def test_rspamadm_passphrase_is_not_an_argument_to_the_python_process(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _bin(bin_dir, "uv", 'printf "%s\\n" "$@" >"$ARGS_LOG"; exit 0')
    command = f"source {shlex.quote(str(_RSPAMD))}; rspamadm_check '$1$hash' private-passphrase 0"
    environment = _environment(bin_dir)
    argument_log = tmp_path / "python-args"
    environment["ARGS_LOG"] = str(argument_log)

    code, _, _ = _run_bash(command, environment, tmp_path)

    assert code == 0
    assert "private-passphrase" not in argument_log.read_text(encoding="utf-8")


def test_gate_work_directory_creation_failure_stops_before_writing(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("docker", "curl", "timeout"):
        _bin(bin_dir, name, "exit 0")
    _bin(bin_dir, "uv", "printf 'ghcr.io/docker-mailserver/docker-mailserver:17.0.0@sha256:%064d\\n' 0")
    _bin(bin_dir, "mktemp", "exit 1")

    for script, arguments in ((_RSPAMD, ""), (_START_SETTINGS, "17.0.0 SS-01")):
        command = (
            f"source {shlex.quote(str(script))}; if main {arguments}; then rc=0; else rc=$?; fi; "
            'printf \'rc=%s work=<%s>\\n\' "$rc" "$WORK"; exit "$rc"'
        )
        code, stdout, _ = _run_bash(command, _environment(bin_dir), tmp_path / script.parent.name)
        assert code == _GATE_SETUP_ERROR
        assert "work=<>" in stdout
