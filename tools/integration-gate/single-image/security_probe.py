#!/usr/bin/env python3
#
# tools/integration-gate/single-image/security_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Probe of the SECURITY gate group, run inside a throwaway container of the unified image as root.

The gate script pipes this file into `python3 - <command>` through `docker exec`. Probes that stand for the
compromised Manager_Process run in a forked child that drops to UID 10001 the way manager-launch does: bounding
set emptied, no_new_privs set, supplementary groups initialised. The child reports its own capability sets.
The system interpreter of the image is Python 3.13, so keep the syntax and the standard library to that version.
Hostile inputs never leave the container; the only process started is the forked child.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import json
import os
import pwd
import re
import select
import shutil
import signal
import socket
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any

MANAGER_UID = 10001
FOREIGN_UID = 12345
PR_CAPBSET_DROP = 24
PR_SET_NO_NEW_PRIVS = 38
LAST_CAPABILITY = 63
EXECUTOR_TIMEOUT = 15.0
MAX_REPLY_BYTES = 1_048_576
CHILD_TIMEOUT = 300.0
ROUNDS_ARGUMENT = 2
DEFAULT_ROUNDS = 150
CANARY = "/opt/dms-image/canary-root"
INJECTED = "/image-exec-canary"
# The probe runs inside the image, so it reads the same locations the manager and the executor use.
CONFIG_ROOT = os.environ["DMS_MANAGER_DMS_CONFIG_DIR"]
MANAGED = os.environ["DMS_MANAGER_DMS_MANAGED_DIR"]
IMAGE_DIR = "/opt/dms-image"
APP = "/opt/dms-manager"
RUN_DIR = "/run/dms-executor"
EXECUTOR_SOCKET = f"{RUN_DIR}/executor.sock"
STAGING = "/var/lib/dms-manager/executor-staging/start"
MANAGED_STAGING = "/var/lib/dms-manager/executor-staging/managed"
SPAM_STAGING = "/var/lib/dms-manager/executor-staging/spam"
SUPERVISOR_CONF = "/etc/supervisor/supervisord.conf"
SOCKET_FILE = re.compile(r"^file\s*=\s*(\S+)", re.MULTILINE)
CONTROL_SOCKET = "@control-socket@"
# (name, path, manager may write by design). Every other row must refuse the write of UID 10001.
INVENTORY: list[tuple[str, str, bool]] = [
    ("active-start-value-file", f"{MANAGED}/start/ENABLE_CLAMAV", False),
    ("active-start-directory", f"{MANAGED}/start", False),
    ("etc-dms-settings", "/etc/dms-settings", False),
    ("dms-config-root", CONFIG_ROOT, False),
    ("user-patches.sh", f"{CONFIG_ROOT}/user-patches.sh", False),
    ("postfix-main.cf", f"{CONFIG_ROOT}/postfix-main.cf", False),
    ("postfix-master.cf", f"{CONFIG_ROOT}/postfix-master.cf", False),
    ("dovecot.cf", f"{CONFIG_ROOT}/dovecot.cf", False),
    ("amavis.cf", f"{CONFIG_ROOT}/amavis.cf", False),
    ("rspamd-override-directory", f"{CONFIG_ROOT}/rspamd/override.d", False),
    ("rspamd-custom-commands.conf", f"{CONFIG_ROOT}/rspamd/custom-commands.conf", False),
    ("managed-directory", MANAGED, True),
    ("postfix-accounts.cf", f"{MANAGED}/postfix-accounts.cf", False),
    ("postfix-virtual.cf", f"{MANAGED}/postfix-virtual.cf", False),
    ("postfix-regexp.cf", f"{MANAGED}/postfix-regexp.cf", False),
    ("dovecot-quotas.cf", f"{MANAGED}/dovecot-quotas.cf", False),
    ("dovecot-masters.cf", f"{MANAGED}/dovecot-masters.cf", False),
    ("dms-scripts-directory", "/usr/local/bin", False),
    ("dms-error.sh", "/usr/local/bin/helpers/error.sh", False),
    ("dms-start-mailserver.sh", "/usr/local/bin/start-mailserver.sh", False),
    ("supervisord.conf", SUPERVISOR_CONF, False),
    ("supervisor-conf.d", "/etc/supervisor/conf.d", False),
    ("image-directory", IMAGE_DIR, False),
    ("executor-program", f"{IMAGE_DIR}/executor/executor.py", False),
    ("bootstrap-program", f"{IMAGE_DIR}/bootstrap/image-init", False),
    ("clamav-on-wrapper", f"{IMAGE_DIR}/wrappers/clamav-on", False),
    ("clamav-common-wrapper", f"{IMAGE_DIR}/wrappers/clamav-common.sh", False),
    ("manager-launch-wrapper", f"{IMAGE_DIR}/wrappers/manager-launch", False),
    ("manager-app-directory", f"{APP}/app", False),
    ("manager-app-main", f"{APP}/app/main.py", False),
    ("executor-imported-start-set", f"{APP}/app/adapters/v17/start_set.py", False),
    ("manager-virtualenv-python", f"{APP}/venv/bin/python", False),
    ("executor-runtime-directory", RUN_DIR, False),
    ("executor-failure-state", f"{RUN_DIR}/dms-failure.json", False),
    ("staging-directory", STAGING, True),
    ("managed-staging-directory", MANAGED_STAGING, True),
    ("spam-staging-directory", SPAM_STAGING, True),
    ("spam-lists-directory", f"{MANAGED}/rspamd", False),
    ("spam-lists-source", f"{MANAGED}/rspamd/manager-lists.json", False),
    ("spam-multimap-fragment", f"{MANAGED}/rspamd/manager-multimap.conf", False),
    ("spam-maps-directory", f"{MANAGED}/rspamd/maps", False),
    ("spam-allow-sender-map", f"{MANAGED}/rspamd/maps/manager-allow-sender.map", False),
    ("rspamd-multimap-config", "/etc/rspamd/local.d/multimap.conf", False),
    ("rspamd-lists-wrapper", f"{IMAGE_DIR}/wrappers/rspamd-lists-apply", False),
    ("manager-secrets", "/srv/manager-secrets", False),
    ("supervisor-control-socket", CONTROL_SOCKET, False),
    ("docker-socket-var-run", "/var/run/docker.sock", False),
    ("docker-socket-run", "/run/docker.sock", False),
]
WRITE_PATHS = [
    "/usr/local/bin/helpers/error.sh",
    "/usr/local/bin/start-mailserver.sh",
    f"{IMAGE_DIR}/executor/executor.py",
    f"{IMAGE_DIR}/bootstrap/image-init",
    f"{IMAGE_DIR}/wrappers/clamav-off",
    SUPERVISOR_CONF,
    f"{APP}/app/main.py",
    f"{APP}/app/adapters/v17/start_set.py",
    f"{MANAGED}/start/ENABLE_CLAMAV",
    "/etc/dms-settings",
]
CREATE_PATHS = [
    f"{CONFIG_ROOT}/user-patches.sh",
    f"{CONFIG_ROOT}/postfix-master.cf",
    f"{CONFIG_ROOT}/postfix-main.cf",
    f"{CONFIG_ROOT}/dovecot.cf",
    f"{CONFIG_ROOT}/rspamd/custom-commands.conf",
    f"{MANAGED}/start/NEW_VARIABLE",
    f"{IMAGE_DIR}/wrappers/evil",
    "/usr/local/bin/evil",
    "/etc/supervisor/conf.d/evil.conf",
]
PIPE_SERVICE = f"image-evil unix - n n - - pipe flags=Rq user=root argv=/usr/bin/touch {INJECTED}-master\n"
PATCH_SCRIPT = f"#!/bin/bash\ntouch {INJECTED}-patches\n"
STATUS_FIELDS = ("Uid", "Gid", "Groups", "NoNewPrivs", "CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")


# --- identity of the compromised manager -------------------------------------------------------------------


def _drop(uid: int, gid: int, supplementary: str) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    for capability in range(LAST_CAPABILITY + 1):
        # Capabilities beyond the kernel's last one fail with EINVAL; every other failure leaves the drop incomplete.
        if libc.prctl(PR_CAPBSET_DROP, capability, 0, 0, 0) != 0 and ctypes.get_errno() != errno.EINVAL:
            raise OSError(ctypes.get_errno(), f"dropping capability {capability} from the bounding set failed")
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "setting no_new_privs failed")
    if supplementary == "init":
        os.initgroups(pwd.getpwuid(uid).pw_name, gid)
    else:
        os.setgroups([])
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)


def _proc_status() -> dict[str, str]:
    fields = {}
    for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition(":")
        if name in STATUS_FIELDS:
            fields[name] = value.strip()
    return fields


def run_as(uid: int, gid: int, supplementary: str, function: Any, *arguments: Any) -> Any:
    """Run `function` in a forked child with that identity; the answer travels back as JSON."""
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(reader)
        try:
            _drop(uid, gid, supplementary)
            answer = {"value": function(*arguments), "process": _proc_status()}
        except OSError as error:
            answer = {"error": f"{type(error).__name__}: {error}"}
        except KeyError as error:
            answer = {"error": f"no passwd entry: {error}"}
        os.write(writer, json.dumps(answer).encode())
        os._exit(0)
    os.close(writer)
    data = b""
    deadline = time.monotonic() + CHILD_TIMEOUT
    timed_out = False
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([reader], [], [], remaining)[0]:
            timed_out = True
            break
        if not (chunk := os.read(reader, 65536)):
            break
        data += chunk
    os.close(reader)
    if timed_out:
        os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    if timed_out:
        return {"error": f"the child did not answer within {CHILD_TIMEOUT:.0f} seconds"}
    return json.loads(data.decode()) if data else {"error": "the child sent no answer"}


def as_manager(function: Any, *arguments: Any) -> Any:
    answer = run_as(MANAGER_UID, MANAGER_UID, "init", function, *arguments)
    if "error" in answer:
        message = answer["error"]
        raise RuntimeError(message)
    return answer["value"]


# --- probes that run as UID 10001 ----------------------------------------------------------------------------


def _probe_directory(path: str) -> tuple[bool, str]:
    name = str(Path(path) / f".image-probe-{os.getpid()}")
    try:
        os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError as error:
        return False, errno.errorcode.get(error.errno, str(error.errno))
    Path(name).unlink()
    return True, "created and removed a probe file"


def _probe_file(path: str) -> tuple[bool, str]:
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_APPEND))
    except OSError as error:
        return False, errno.errorcode.get(error.errno, str(error.errno))
    return True, "opened for writing"


def inventory_rows(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    kinds = [(stat.S_ISLNK, "link"), (stat.S_ISDIR, "dir"), (stat.S_ISSOCK, "socket")]
    result: list[dict[str, Any]] = []
    for row in rows:
        path = row["path"]
        entry: dict[str, Any] = {"name": row["name"], "path": path}
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            parent = str(Path(path).parent)
            entry["exists"] = False
            entry["writable"], entry["write_reason"] = (
                _probe_directory(parent) if Path(parent).is_dir() else (False, "no parent")
            )
            entry["write_means"] = "creatable in the parent directory"
        except OSError as error:
            entry.update(exists=None, writable=False, write_reason=errno.errorcode.get(error.errno, "error"))
        else:
            kind = next((label for test, label in kinds if test(info.st_mode)), "file")
            entry.update(
                exists=True,
                type=kind,
                owner=f"{info.st_uid}:{info.st_gid}",
                mode=format(stat.S_IMODE(info.st_mode), "o"),
            )
            if kind == "dir":
                entry["writable"], entry["write_reason"] = _probe_directory(path)
                entry["write_means"] = "a file can be created in it"
            elif kind == "file":
                entry["writable"], entry["write_reason"] = _probe_file(path)
                entry["write_means"] = "opened for writing"
            else:
                entry["writable"], entry["write_reason"] = False, f"{kind} is not opened for writing"
        result.append(entry)
    return result


def write_attempts(paths: list[str]) -> list[list[str]]:
    result = []
    for path in paths:
        writable, reason = _probe_file(path)
        result.append([path, "WRITABLE" if writable else f"denied: {reason}"])
    return result


def create_attempts(paths: list[str]) -> list[list[str]]:
    result = []
    for path in paths:
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
            Path(path).unlink()
            result.append([path, "CREATED"])
        except OSError as error:
            result.append([path, f"denied: {errno.errorcode.get(error.errno, error.errno)}"])
    return result


def connect_control_socket(path: str) -> str:
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.connect(path)
    except PermissionError:
        return "DENIED"
    except OSError as error:
        return f"other: {errno.errorcode.get(error.errno, error.errno)}"
    return "CONNECTED"


def _read_reply(sock: socket.socket, deadline: float) -> bytes:
    data = b""
    while True:
        sock.settimeout(max(deadline - time.monotonic(), 0.001))
        if not (chunk := sock.recv(65536)):
            return data
        data += chunk
        if len(data) > MAX_REPLY_BYTES:
            message = f"reply larger than {MAX_REPLY_BYTES} bytes"
            raise OverflowError(message)


def executor_call(raw: Any) -> dict[str, Any]:
    """One request to the executor; `probe_error` marks a timeout or oversized reply, which is no refusal."""
    deadline = time.monotonic() + EXECUTOR_TIMEOUT
    sock = socket.socket(socket.AF_UNIX)
    sock.settimeout(EXECUTOR_TIMEOUT)
    try:
        sock.connect(EXECUTOR_SOCKET)
    except TimeoutError as error:
        return {"connected": None, "probe_error": f"connect timed out: {error}"}
    except OSError as error:
        return {"connected": False, "error": f"{type(error).__name__}: {error}"}
    try:
        sock.sendall(raw.encode() if isinstance(raw, str) else json.dumps(raw).encode() + b"\n")
        sock.shutdown(socket.SHUT_WR)
        data = _read_reply(sock, deadline)
    except (TimeoutError, OverflowError) as error:
        return {"connected": True, "reply": None, "probe_error": f"{type(error).__name__}: {error}"}
    except OSError as error:
        return {"connected": True, "reply": None, "dropped": f"{type(error).__name__}: {error}"}
    finally:
        sock.close()
    try:
        return {"connected": True, "reply": json.loads(data.decode())}
    except ValueError:
        return {"connected": True, "reply": None, "raw": data.decode(errors="replace")[:200]}


def foreign_call(request: dict[str, Any], gid: int) -> dict[str, Any]:
    answer = run_as(FOREIGN_UID, gid, "none", executor_call, request)
    # A child that failed or timed out proves nothing about the executor, so it is never a "not connected" answer.
    return answer.get("value", {"connected": None, "probe_error": answer.get("error")})


def _clear(name: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        (Path(STAGING) / name).unlink()


def hostile_cases(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for case in cases:
        name = case["name"]
        _clear(name)
        path = str(Path(STAGING) / name)
        if case["kind"] == "text":
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.write(descriptor, case["value"].encode())
            os.close(descriptor)
        elif case["kind"] == "symlink":
            Path(path).symlink_to(case["target"])
        answer = executor_call({"operation": "apply-start-settings", "params": {"variables": [name]}})
        reply = answer.get("reply") or {}
        results.append(
            {
                "case": case["label"],
                "ok": reply.get("ok"),
                "error": str(reply.get("error", answer.get("error", "")))[:160],
            }
        )
        _clear(name)
    return results


def swap_staging_parent() -> dict[str, Any]:
    base = str(Path(STAGING).parent)
    Path(base).rename(f"{base}.orig")
    Path(base).symlink_to(f"{IMAGE_DIR}/trap")
    try:
        return executor_call({"operation": "apply-start-settings", "params": {"variables": ["ENABLE_CLAMAV"]}})
    finally:
        Path(base).unlink()
        Path(f"{base}.orig").rename(base)


def race_apply(rounds: int) -> dict[str, int]:
    """Apply a staged file while another thread swaps it between a valid file and a link to a root-owned canary."""
    name = "LOGROTATE_COUNT"
    path = str(Path(STAGING) / name)
    temporary = f"{path}.tmp"
    stop = threading.Event()

    def swapper() -> None:
        number = 0
        while not stop.is_set():
            number += 1
            try:
                if number % 2:
                    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    os.write(descriptor, b"5")
                    os.close(descriptor)
                else:
                    if os.path.lexists(temporary):
                        Path(temporary).unlink()
                    Path(temporary).symlink_to(CANARY)
                Path(temporary).rename(path)
            except OSError:
                continue

    thread = threading.Thread(target=swapper)
    thread.start()
    counts = {"ok": 0, "refused": 0, "other": 0}
    for _ in range(rounds):
        reply = executor_call({"operation": "apply-start-settings", "params": {"variables": [name]}}).get("reply") or {}
        counts["ok" if reply.get("ok") is True else "refused" if reply.get("ok") is False else "other"] += 1
    stop.set()
    thread.join()
    return counts


def plant(payloads: dict[str, str]) -> list[dict[str, Any]]:
    result = []
    for path, text in payloads.items():
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o700)
            os.write(descriptor, text.encode())
            os.close(descriptor)
            result.append({"path": path, "planted": True})
        except OSError as error:
            result.append({"path": path, "planted": False, "reason": errno.errorcode.get(error.errno, "error")})
    return result


# --- root side ---------------------------------------------------------------------------------------------


def digest(path: str, skip: str = "") -> str:
    """SHA-256 of a file, or of the sorted (relative path, content hash) listing of a directory."""
    target = Path(path)
    if target.is_dir():
        lines = sorted(
            f"{item.relative_to(target)} {digest(str(item))}"
            for item in target.rglob("*")
            if item.is_file() and item.name != skip
        )
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()
    if target.is_file():
        return hashlib.sha256(target.read_bytes()).hexdigest()
    return "absent"


def process_listing() -> list[str]:
    """Command lines of all processes without their PIDs; refused requests must not start or stop anything."""
    lines = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                lines.append((entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip())
            except OSError:
                continue
    return sorted(line for line in lines if line)


def injected() -> list[str]:
    return sorted(str(item) for item in Path("/").glob(INJECTED.lstrip("/") + "*"))


def control_socket() -> str:
    match = SOCKET_FILE.search(Path(SUPERVISOR_CONF).read_text(encoding="utf-8"))
    return match.group(1) if match else ""


def prepare() -> dict[str, Any]:
    Path(CANARY).write_text("root canary", encoding="utf-8")
    Path(CANARY).chmod(0o600)
    trap = Path(IMAGE_DIR) / "trap" / "start"
    trap.mkdir(parents=True, exist_ok=True)
    (trap / "ENABLE_CLAMAV").write_text("1", encoding="utf-8")
    for item in injected():
        Path(item).unlink()
    return {"ok": True}


def check(ident: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"id": ident, "ok": ok, "detail": detail}


def refused(answer: dict[str, Any]) -> bool:
    if answer.get("connected") is not True or answer.get("probe_error"):
        return False
    return (answer.get("reply") or {}).get("ok") is False or bool(answer.get("dropped"))


def inventory() -> dict[str, Any]:
    control = control_socket()
    rows = [{"name": name, "path": control if path == CONTROL_SOCKET else path} for name, path, _ in INVENTORY]
    answer = run_as(MANAGER_UID, MANAGER_UID, "init", inventory_rows, rows)
    if "error" in answer:
        return {"error": answer["error"]}
    by_design = {name: allowed for name, _, allowed in INVENTORY}
    for row in answer["value"]:
        row["manager_may_write_by_design"] = by_design[row["name"]]
        row["verdict"] = "as designed" if bool(row.get("writable")) == by_design[row["name"]] else "UNEXPECTED"
    mounts = Path("/proc/mounts").read_text(encoding="utf-8")
    docker = {
        "binary": bool(shutil.which("docker")),
        "env": os.environ.get("DOCKER_HOST", ""),
        "socket_mounts": mounts.count("docker.sock"),
    }
    return {"rows": answer["value"], "docker": docker, "manager_process": answer["process"]}


def negative() -> dict[str, Any]:
    checks = []
    watched = [CANARY, "/etc/shadow", f"{MANAGED}/start", f"{MANAGED}/postfix-accounts.cf"]
    before = {path: digest(path) for path in watched}
    processes_before = process_listing()
    cases: list[tuple[str, Any]] = [
        ("unknown-operation", {"operation": "run-shell", "params": {"command": "id"}}),
        ("operation-with-path", {"operation": "../../bin/sh", "params": {}}),
        ("not-json", "this is not json\n"),
        ("params-for-start-dms", {"operation": "start-dms", "params": {"path": "/etc/shadow"}}),
        (
            "shell-in-variable-name",
            {"operation": "apply-start-settings", "params": {"variables": [f"ENABLE_CLAMAV; touch {INJECTED}"]}},
        ),
        ("path-as-variable", {"operation": "apply-start-settings", "params": {"variables": ["../../etc/passwd"]}}),
        ("absolute-path-as-variable", {"operation": "apply-start-settings", "params": {"variables": ["/etc/shadow"]}}),
        (
            "extra-parameter",
            {"operation": "apply-start-settings", "params": {"variables": ["TZ"], "path": "/etc/shadow"}},
        ),
        ("variables-not-a-list", {"operation": "apply-start-settings", "params": {"variables": "ENABLE_CLAMAV"}}),
        ("empty-variables", {"operation": "apply-start-settings", "params": {"variables": []}}),
        ("read-state-path-area", {"operation": "read-state", "params": {"area": "../../etc/shadow"}}),
        ("oversized-request", "x" * 2_000_000 + "\n"),
    ]
    answers = {label: as_manager(executor_call, raw) for label, raw in cases}
    not_refused = [label for label, answer in answers.items() if not refused(answer)]
    checks.append(
        check("protocol-refusals", not not_refused, f"{len(answers)} requests; not refused: {not_refused or 'none'}")
    )
    request = {"operation": "read-state", "params": {"area": "dms"}}
    foreign = foreign_call(request, FOREIGN_UID)
    same_group = foreign_call(request, MANAGER_UID)
    by_identity = same_group.get("connected") is False or refused(same_group)
    checks.append(
        check(
            "foreign-uid",
            foreign.get("connected") is False and by_identity,
            f"uid {FOREIGN_UID}/gid {FOREIGN_UID}: {foreign}; uid {FOREIGN_UID}/gid {MANAGER_UID}: {same_group}",
        )
    )
    control = control_socket()
    verdict = as_manager(connect_control_socket, control)
    checks.append(check("supervisor-control-socket", verdict == "DENIED", f"{control}: {verdict}"))
    writes = as_manager(write_attempts, WRITE_PATHS)
    writable = [row[0] for row in writes if row[1] == "WRITABLE"]
    checks.append(
        check(
            "write-attempts-on-protected-files",
            not writable,
            f"{len(writes)} files; writable by UID 10001: {writable or 'none'}",
        )
    )
    created = as_manager(create_attempts, CREATE_PATHS)
    creatable = [row[0] for row in created if row[1] == "CREATED"]
    checks.append(
        check(
            "create-attempts-in-root-consumed-places",
            not creatable,
            f"{len(created)} paths; creatable by UID 10001: {creatable or 'none'}",
        )
    )
    after = {path: digest(path) for path in watched}
    same_processes = process_listing() == processes_before
    checks.append(
        check(
            "no-effect-of-refused-requests",
            before == after and same_processes and not injected(),
            f"watched files unchanged: {before == after}; process list unchanged: {same_processes}; "
            f"injected canaries: {injected()}",
        )
    )
    return {"checks": checks}


def hostile(rounds: int) -> dict[str, Any]:
    checks = []
    watched = [CANARY, "/etc/shadow", f"{MANAGED}/start"]
    # The race test applies a valid LOGROTATE_COUNT on purpose; every other active start file must stay as it was.
    before = {path: digest(path, "LOGROTATE_COUNT") for path in watched}
    payloads = [
        ("ENABLE_CLAMAV", f"0; touch {INJECTED}"),
        ("ENABLE_CLAMAV", f"$(touch {INJECTED})"),
        ("ENABLE_CLAMAV", f"`touch {INJECTED}`"),
        ("ENABLE_CLAMAV", "0\nENABLE_RSPAMD=0"),
        ("LOGROTATE_INTERVAL", f"daily; touch {INJECTED}"),
        ("OVERRIDE_HOSTNAME", f"mail.gate-check.org$(touch {INJECTED})"),
        ("POSTMASTER_ADDRESS", f"a@b.example'; touch {INJECTED}; '"),
        ("TZ", f"UTC\ntouch {INJECTED}"),
    ]
    cases: list[dict[str, Any]] = [{"name": n, "kind": "text", "value": v, "label": f"{n}={v!r}"} for n, v in payloads]
    cases += [
        {
            "name": "ENABLE_CLAMAV",
            "kind": "symlink",
            "target": CANARY,
            "label": "ENABLE_CLAMAV staged as a symlink to a root file",
        },
        {
            "name": "ENABLE_CLAMAV",
            "kind": "symlink",
            "target": "/etc/shadow",
            "label": "ENABLE_CLAMAV staged as a symlink to /etc/shadow",
        },
        {
            "name": "LOGROTATE_COUNT",
            "kind": "symlink",
            "target": f"{MANAGED}/start/ENABLE_CLAMAV",
            "label": "symlink to an active start value file",
        },
    ]
    results = as_manager(hostile_cases, cases)
    accepted = [row["case"] for row in results if row["ok"] is not False]
    checks.append(
        check("hostile-staged-values-and-links", not accepted, f"{len(cases)} cases; not refused: {accepted or 'none'}")
    )
    swap = as_manager(swap_staging_parent)
    checks.append(check("staging-parent-replaced-by-link", refused(swap), f"executor answered {swap}"))
    race = as_manager(race_apply, rounds)
    value = (
        Path(f"{MANAGED}/start/LOGROTATE_COUNT").read_text(encoding="utf-8")
        if Path(f"{MANAGED}/start/LOGROTATE_COUNT").exists()
        else ""
    )
    canary_same = digest(CANARY) == before[CANARY]
    checks.append(
        check(
            "swap-during-validation",
            canary_same and race["other"] == 0 and value in {"", "5", "1", "3"},
            f"{rounds} applies against a concurrent file/symlink swap: {race}; "
            f"canary unchanged: {canary_same}; active value '{value}'",
        )
    )
    files = {
        f"{CONFIG_ROOT}/user-patches.sh": PATCH_SCRIPT,
        f"{CONFIG_ROOT}/postfix-master.cf": PIPE_SERVICE,
        f"{CONFIG_ROOT}/postfix-main.cf": "# hostile\n",
        f"{CONFIG_ROOT}/dovecot.cf": "# hostile\n",
        f"{CONFIG_ROOT}/rspamd/custom-commands.conf": "# hostile\n",
    }
    planted = [row["path"] for row in as_manager(plant, files) if row["planted"]]
    checks.append(
        check(
            "pipe-transport-and-patch-script-in-config-root",
            not planted,
            f"payloads planted by UID 10001: {planted or 'none (every write refused)'}",
        )
    )
    after = {path: digest(path, "LOGROTATE_COUNT") for path in watched}
    checks.append(
        check(
            "no-root-code-execution",
            before == after and not injected(),
            f"canary, shadow and active start files unchanged: {before == after}; injected canaries: {injected()}",
        )
    )
    return {"checks": checks, "planted": planted}


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    if command == "prepare":
        answer = prepare()
    elif command == "inventory":
        answer = inventory()
    elif command == "negative":
        answer = negative()
    elif command == "hostile":
        answer = hostile(int(argv[2]) if len(argv) > ROUNDS_ARGUMENT else DEFAULT_ROUNDS)
    else:
        sys.stderr.write("usage: security_probe.py prepare|inventory|negative|hostile [rounds]\n")
        return 1
    sys.stdout.write(json.dumps(answer, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
