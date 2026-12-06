#!/usr/bin/env python3
#
# tools/integration-gate/queue/orchestrate.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Queue-monitoring proof against the pinned official DMS image (Phase B); report JSON on stdout.

Start through tools/integration-gate/run-queue.sh. Only this harness may act inside DMS (sendmail,
postqueue -f, postsuper, find): that is the test's own privilege. The readers it starts are the
manager stand-in (the container configuration of the manager in docker-compose.yml: group 106, read-only
state mount) and a reader without the group; they run showq.py,
which only connects and receives. All resources are temporary and removed on exit.
"""

import json
import os
import re
import runpy
import secrets
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

import yaml

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[2]
sys.path.insert(0, str(ROOT))

import selftest  # noqa: E402 path set above, the module lives next to this file

PROJECT = f"dms-queue-gate-{os.getpid()}"
COMPOSE = ["docker", "compose", "--project-name", PROJECT, "--file", str(ROOT / "compose.yaml"), "--profile", "sinks"]
LABEL = f"dms-queue-gate={PROJECT}"
VOLUME = f"{PROJECT}_state"


def manager_service() -> dict[str, object]:
    return yaml.safe_load((REPO / "docker" / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["manager"]


# The reader runs with the manager's container configuration, read from the shipped Compose file.
MANAGER = manager_service()
(POSTDROP_GID,) = MANAGER["group_add"]
# The socket path is the productive default of the manager; the Compose file mounts the whole state directory.
SOCKET_PATH = str(
    runpy.run_path(str(REPO / "app" / "runtime_defaults.py"))["PRODUCTIVE_DEFAULTS"]["DMS_MANAGER_SHOWQ_SOCKET"]
)
(STATE_MOUNT,) = (str(v) for v in MANAGER["volumes"] if str(v).startswith("./mailserver/state:"))
STATE_DIR = STATE_MOUNT.split(":")[1]
SPOOL = "/var/spool/postfix"
QUEUES = ("incoming", "active", "deferred", "hold", "maildrop")
SENDER = "user@example.test"
COUNT_KEYS = ("total", "deferred", "active", "hold")
READER_FLAGS = (
    "--user", str(MANAGER["user"]), "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--read-only",
    "--network", "none", "--memory", "64m", "--pids-limit", "16", "--label", LABEL, "-e", "PYTHONDONTWRITEBYTECODE=1",
    "-e", f"DMS_MANAGER_SHOWQ_SOCKET={SOCKET_PATH}",
    "--mount", f"type=bind,src={ROOT},dst=/app,readonly",
)  # fmt: skip
COMPOSE_FILES = ("docker-compose.yml", "docker-compose-dev.yml")
STEP_TIMEOUT = 60
POLL_SECONDS = 1.0
MANAGER_UID, POSTDROP = 10001, 106
SETTLE_LINES, READ_REPEATS, FLUSH_SECONDS, MULTI_RECIPIENTS = 3, 10, 10, 3

checks: list[dict[str, object]] = []
observations: dict[str, object] = {}
known_ids: set[str] = set()


class ReaderStartError(Exception):
    """The reader container did not run; this is not an Unknown reading and not a 0."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(f"exit {exit_code}")


class ProofError(Exception):
    """A proof step observed something other than what the design requires."""


class SetupError(Exception):
    """The proof stack could not be prepared; no check ran."""


def abort_setup(step: str) -> NoReturn:
    raise SetupError(step)


def fail(message: str) -> NoReturn:
    raise ProofError(message)


def require(condition: object, message: str) -> None:
    if not condition:
        fail(message)


def log(text: str) -> None:
    print(f"queue-gate: {text}", file=sys.stderr, flush=True)


def run(argv: list[str], *, timeout: float = 300, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=stdin, check=False)  # noqa: S603 fixed argv, no shell


def dms(*argv: str, stdin: str | None = None, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return run([*COMPOSE, "exec", "-T", "dms", *argv], stdin=stdin, timeout=timeout)


def image_python() -> str:
    return yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["x-py-image"]


def reader_argv(*, group: bool = True, mount: str | None = "") -> list[str]:
    argv = [*READER_FLAGS]
    if group:
        argv += ["--group-add", POSTDROP_GID]
    if mount is not None:
        subpath = f",volume-subpath={mount}" if mount else ""
        argv += ["--mount", f"type=volume,src={VOLUME},dst={STATE_DIR},readonly{subpath}"]
    return argv


def read_once(**options) -> dict[str, object]:
    result = run(
        [
            "docker",
            "run",
            "--rm",
            *reader_argv(**options),
            image_python(),
            "python",
            "/app/showq.py",
            "once",
            SOCKET_PATH,
        ],
        timeout=60,
    )
    lines = result.stdout.strip().splitlines()
    if result.returncode not in (0, 3) or not lines:
        raise ReaderStartError(result.returncode)
    return json.loads(lines[-1])


def start_watcher() -> str:
    name = f"{PROJECT}-watch"
    result = run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            *reader_argv(),
            image_python(),
            "python",
            "/app/showq.py",
            "watch",
            SOCKET_PATH,
            "1",
        ]
    )
    if result.returncode != 0:
        raise ReaderStartError(result.returncode)
    return name


def watcher_lines(name: str) -> list[dict[str, object]]:
    result = run(["docker", "logs", name])
    return [json.loads(line) for line in (result.stdout + result.stderr).splitlines() if line.startswith("{")]


def disk_truth() -> dict[str, int]:
    """Independent count: queue files per directory, read by the harness as root inside DMS."""
    script = (
        f'for q in {" ".join(QUEUES)} corrupt; do printf "%s %s\\n" "$q" "$(find {SPOOL}/$q -type f | wc -l)"; done'
    )
    result = dms("bash", "-c", script)
    if result.returncode != 0:
        raise ReaderStartError(result.returncode)
    per = {name: int(count) for name, count in (line.split() for line in result.stdout.splitlines())}
    return {"total": sum(per.values()), "deferred": per["deferred"], "active": per["active"], "hold": per["hold"]}


def queue_records() -> list[dict[str, object]]:
    result = dms("postqueue", "-j")
    records = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    known_ids.update(str(record["queue_id"]) for record in records)
    return records


def counts(state: dict[str, object]) -> dict[str, int] | None:
    return {key: int(state[key]) for key in COUNT_KEYS} if state.get("state") == "ok" else None  # type: ignore[call-overload]


def wait_state(
    description: str,
    predicate: Callable[[dict[str, object]], bool],
    timeout: float = 120,
    reader: Callable[[], dict[str, object]] = read_once,
) -> dict[str, object]:
    deadline, last = time.monotonic() + timeout, "no reading"
    while time.monotonic() < deadline:
        try:
            state = reader()
            last = json.dumps(state)
            if predicate(state):
                return state
        except (ReaderStartError, subprocess.SubprocessError) as error:
            last = type(error).__name__
        time.sleep(POLL_SECONDS)
    fail(f"timeout waiting for {description}; last {last}")


def matches_disk(state: dict[str, object]) -> bool:
    return counts(state) == disk_truth()


def expect_counts(description: str, expected: dict[str, int], timeout: float = 120) -> dict[str, object]:
    def predicate(state: dict[str, object]) -> bool:
        return counts(state) == expected and matches_disk(state)

    return wait_state(f"{description} {expected}", predicate, timeout)


def record(point: str, name: str, passed: bool, detail: str) -> None:
    checks.append({"point": point, "name": name, "passed": passed, "detail": detail})
    log(f"{'PASS' if passed else 'FAIL'} [{point}] {name}: {detail}")


def check(point: str, name: str) -> Callable[[Callable[[], str]], Callable[[], None]]:
    """Run one proof step; a ProofError message carries counts only, other errors only their class."""

    def decorate(function: Callable[[], str]) -> Callable[[], None]:
        def wrapper() -> None:
            try:
                record(point, name, True, function() or "ok")
            except ProofError as error:
                record(point, name, False, str(error))
            except (OSError, subprocess.SubprocessError, ReaderStartError, ValueError, KeyError) as error:
                record(point, name, False, type(error).__name__)

        return wrapper

    return decorate


def submit(*recipients: str) -> None:
    message = f"From: {SENDER}\nTo: {recipients[0]}\nSubject: queue gate\n\nqueue gate probe\n"
    result = dms("sendmail", "-f", SENDER, *recipients, stdin=message)
    require(result.returncode == 0, f"sendmail exit {result.returncode}")


def start_sink(service: str) -> None:
    require(
        run([*COMPOSE, "up", "--detach", "--no-deps", "--wait", service]).returncode == 0, f"{service} did not start"
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if "ready" in run([*COMPOSE, "logs", service]).stdout:
            return
        time.sleep(POLL_SECONDS)
    fail(f"{service} not ready")


def sink_delivered() -> int:
    numbers = re.findall(
        r"^delivered (\d+)$", run([*COMPOSE, "logs", "--no-log-prefix", "sink-ok"]).stdout, re.MULTILINE
    )
    return max(map(int, numbers), default=0)


# --- setup ---------------------------------------------------------------------------------


def setup() -> None:
    password = secrets.token_urlsafe(12)
    seed = (
        f'printf "%s|%s\\n" {SENDER} "$(doveadm pw -s SHA512-CRYPT -p "$GATE_PW")"'
        " > /tmp/docker-mailserver/postfix-accounts.cf"
    )
    result = run(
        [
            *COMPOSE,
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "-e",
            f"GATE_PW={password}",
            "--entrypoint",
            "bash",
            "dms",
            "-c",
            seed,
        ]
    )
    if result.returncode != 0:
        abort_setup("seeding the account")
    up = run([*COMPOSE, "up", "--detach", "--wait", "--wait-timeout", "300", "dms"], timeout=330)
    if up.returncode != 0:
        abort_setup("DMS did not become healthy")


# --- points --------------------------------------------------------------------------------


@check("0", "default ONE_DIR layout: variable unset, spool lives in the state volume")
def check_one_dir() -> str:
    container = run([*COMPOSE, "ps", "--quiet", "dms"]).stdout.strip()
    env = json.loads(run(["docker", "inspect", "--format", "{{json .Config.Env}}", container]).stdout)
    require(not any(item.startswith("ONE_DIR=") for item in env), "ONE_DIR is set in the container environment")
    target = dms("readlink", "-f", SPOOL).stdout.strip()
    require(target == "/var/mail-state/spool-postfix", f"spool resolves to {target}")
    require(dms("test", "-S", f"{SPOOL}/public/showq").returncode == 0, "no showq socket")
    return "ONE_DIR unset, spool in /var/mail-state, showq socket present"


@check("1", "empty queue: complete empty stream reads as ok with total 0")
def check_empty() -> str:
    state = wait_state("an ok reading", lambda s: s.get("state") == "ok", 90)
    require(disk_truth() == dict.fromkeys(COUNT_KEYS, 0), f"queue not empty before the test: {disk_truth()}")
    require(counts(state) == dict.fromkeys(COUNT_KEYS, 0), f"reader {counts(state)}")
    return "ok, all counts 0, disk count 0"


@check("1", "0 is not Unknown: both are distinct, structurally different readings")
def check_zero_vs_unknown() -> str:
    zero, unknown = read_once(), read_once(mount=None)
    require(zero["state"] == "ok" and "reason" not in zero, "zero reading malformed")
    require(
        unknown["state"] == "unknown" and not set(COUNT_KEYS) & set(unknown),
        f"unknown reading carries counts: {sorted(unknown)}",
    )
    return "ok reading has counts, unknown reading has a reason and no counts"


@check("2", "accepted but undeliverable outgoing message is visible as deferred (exact 1/1)")
def check_deferred() -> str:
    submit("rcpt@gone.example.test")
    state = expect_counts("one deferred message", {"total": 1, "deferred": 1, "active": 0, "hold": 0})
    return f"counts {counts(state)}"


@check("2", "one message with three recipients counts once (per message, not per recipient)")
def check_per_message() -> str:
    before = {str(r["queue_id"]) for r in queue_records()}
    submit("a@gone-a.example.test", "b@gone-b.example.test", "c@gone-c.example.test")
    expect_counts("two deferred messages", {"total": 2, "deferred": 2, "active": 0, "hold": 0})
    new = [r for r in queue_records() if str(r["queue_id"]) not in before]
    recipients = sum(len(r["recipients"]) for r in new)  # type: ignore[arg-type]
    require(
        len(new) == 1 and recipients == MULTI_RECIPIENTS,
        f"expected 1 message / 3 recipients, saw {len(new)} / {recipients}",
    )
    return "1 new message with 3 recipients raised total by exactly 1"


@check("2", "hold is exact: hold and release of one message move exactly one count")
def check_hold() -> str:
    identifier = str(queue_records()[0]["queue_id"])
    require(dms("postsuper", "-h", identifier).returncode == 0, "postsuper -h failed")
    held = expect_counts("one held message", {"total": 2, "deferred": 1, "active": 0, "hold": 1})
    require(dms("postsuper", "-H", identifier).returncode == 0, "postsuper -H failed")
    released = wait_state(
        "hold back to 0", lambda s: counts(s) is not None and counts(s)["hold"] == 0 and matches_disk(s)
    )
    return f"held {counts(held)}, released {counts(released)}"


@check("2", "active is exact: a message held in delivery by a stalling peer reads as active")
def check_active() -> str:
    start_sink("sink-stall")
    total = disk_truth()["total"] + 1
    submit("rcpt@stall.example.test")
    state = wait_state(
        "one active message", lambda s: counts(s) is not None and counts(s)["active"] == 1 and matches_disk(s), 90
    )
    require(counts(state)["total"] == total, f"total {counts(state)['total']} != disk {total}")  # type: ignore[index]
    require(run([*COMPOSE, "stop", "sink-stall"]).returncode == 0, "stop sink-stall failed")
    settled = wait_state(
        "active back to 0", lambda s: counts(s) is not None and counts(s)["active"] == 0 and matches_disk(s), 120
    )
    return f"active {counts(state)}, after peer loss {counts(settled)}"


@check("3", "after successful delivery the count drops by exactly one and the peer saw the message")
def check_delivery() -> str:
    start = disk_truth()
    submit("rcpt@sink.example.test")
    queued = {**start, "total": start["total"] + 1, "deferred": start["deferred"] + 1}
    wait_state("the new message deferred", lambda s: counts(s) == queued and matches_disk(s), 90)
    start_sink("sink-ok")
    deadline, last_flush = time.monotonic() + 180, 0.0
    while time.monotonic() < deadline:
        if time.monotonic() - last_flush > FLUSH_SECONDS:
            dms("postqueue", "-f")
            last_flush = time.monotonic()
        state = read_once()
        if counts(state) is not None and counts(state)["total"] == start["total"] and matches_disk(state):
            delivered = sink_delivered()
            require(delivered == 1, f"peer delivered count {delivered}")
            return f"total {queued['total']} -> {start['total']}, peer received 1"
        time.sleep(POLL_SECONDS)
    fail(f"count did not drop from {queued['total']}")


@check("4", "restart and recreate: long-lived reader reads Unknown while DMS is away, exact counts after")
def check_restart_recreate() -> str:
    wait_state("no message in transient active state", lambda _s: disk_truth()["active"] == 0, 60, reader=dict)
    expected = disk_truth()
    require(expected["total"] >= 1, "queue empty, a wrongly read 0 would not be detectable")
    watcher = start_watcher()
    wait_state("watcher ok", lambda _s: any(x.get("state") == "ok" for x in watcher_lines(watcher)), 60, reader=dict)
    notes = []
    for label, down, up in (
        (
            "restart",
            ["stop", "dms"],
            ["up", "--detach", "--no-deps", "--no-recreate", "--wait", "--wait-timeout", "200", "dms"],
        ),
        (
            "recreate",
            ["rm", "--stop", "--force", "dms"],
            ["up", "--detach", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "200", "dms"],
        ),
    ):
        require(run([*COMPOSE, *down]).returncode == 0, f"{label}: down step failed")
        mark = len(watcher_lines(watcher))
        wait_state(
            "lines while down",
            lambda _s, m=mark: len(watcher_lines(watcher)) >= m + SETTLE_LINES,
            30,
            reader=dict,
        )
        away = watcher_lines(watcher)[mark:]
        require(all(x["state"] == "unknown" for x in away), f"{label}: a reading was not unknown while DMS was away")
        require(run([*COMPOSE, *up], timeout=300).returncode == 0, f"{label}: DMS did not come back")
        mark = len(watcher_lines(watcher))

        def recovered(_s, m=mark) -> bool:
            return any(counts(x) == expected for x in watcher_lines(watcher)[m:])

        try:
            wait_state(f"{label} recovery", recovered, 90, reader=dict)
        except ProofError as error:
            tail = [{k: v for k, v in x.items() if k != "id"} for x in watcher_lines(watcher)[-3:]]
            fail(f"{label}: {error}; expected {expected} disk {disk_truth()}; watcher tail {tail}")
        after = [x for x in watcher_lines(watcher)[mark:] if x["state"] == "ok"]
        require(all(counts(x) == expected for x in after), f"{label}: an ok reading differed from {expected}")
        require(disk_truth() == expected, f"{label}: queue on disk changed")
        notes.append(f"{label}: {len(away)} unknown while away, {len(after)} exact ok after")
    observations["watcher_container"] = watcher
    return "; ".join(notes)


@check("5", "missing access reads Unknown, never an invented 0 (queue holds messages)")
def check_unknown_access() -> str:
    require(disk_truth()["total"] >= 1, "queue empty, an invented 0 would not be detectable")
    no_group, no_mount = read_once(group=False), read_once(mount=None)
    require(no_group == {"state": "unknown", "reason": "permission"}, f"no group: {no_group}")
    require(no_mount == {"state": "unknown", "reason": "missing"}, f"no mount: {no_mount}")
    return "no group -> unknown/permission, no mount -> unknown/missing"


@check("5", "empty state volume: mounted read-only it reads Unknown and nothing is created in it")
def check_empty_state_mount() -> str:
    empty = f"{PROJECT}_empty"
    require(run(["docker", "volume", "create", "--label", LABEL, empty]).returncode == 0, "volume create failed")
    flags = ["--label", LABEL, "--network", "none", "--read-only", "--user", "10001:10001"]
    mount = ["--mount", f"type=volume,src={empty},dst={STATE_DIR},readonly"]
    probe = f"import os;print(len(os.listdir('{STATE_DIR}')))"
    env = ["-e", f"DMS_MANAGER_SHOWQ_SOCKET={SOCKET_PATH}"]
    app = ["--mount", f"type=bind,src={ROOT},dst=/app,readonly"]
    command = [image_python(), "python", "/app/showq.py", "once", SOCKET_PATH]
    reading = run(["docker", "run", "--rm", *flags, *mount, *env, *app, *command])
    state = json.loads(reading.stdout.strip().splitlines()[-1])
    require(state == {"state": "unknown", "reason": "missing"}, f"empty state read as {state}")
    listing = run(["docker", "run", "--rm", *flags, *mount, image_python(), "python", "-c", probe])
    require(listing.stdout.split() == ["0"], f"entries created: {listing.stdout.strip()}")
    return "unknown/missing, volume still empty"


@check("5", "offline reader cases: truncated, cut, wrong header, stalled, oversized, stale socket all Unknown")
def check_selftest() -> str:
    results = selftest.run_selftest()
    failed = [name for name, ok, _ in results if not ok]
    require(not failed, f"selftest failed: {failed}")
    return f"{len(results)} selftest cases passed"


@check(
    "6", "manager stand-in rights: no caps, no new privileges, ro root, no network, no Docker socket, groups 10001+106"
)
def check_sidecar_rights() -> str:
    result = run(["docker", "run", "--rm", *reader_argv(), image_python(), "python", "/app/introspect.py"])
    facts = json.loads(result.stdout.strip().splitlines()[-1])
    observations["sidecar_introspection"] = facts
    require(
        facts["uid"] == MANAGER_UID and POSTDROP in facts["groups"] and set(facts["groups"]) <= {POSTDROP, MANAGER_UID},
        f"identity {facts['groups']}",
    )
    require(set(facts["cap_eff"] + facts["cap_bnd"]) == {"0"}, "capabilities present")
    require(facts["no_new_privs"] == "1", "no-new-privileges not set")
    require(facts["interfaces"] == ["lo"], f"network interfaces {facts['interfaces']}")
    require(facts["docker_socket"] is False, "docker socket present")
    require(facts["root_write"] == "EROFS" and facts["mount_write"] == "EROFS", "writable path")
    mounts = {m["target"]: m["read_only"] for m in facts["mounts"]}
    require(all(mounts.get(t) for t in ("/", "/app", STATE_DIR)), f"mounts not read-only {mounts}")
    require(
        set(mounts) <= {"/", "/app", STATE_DIR, "/etc/hostname", "/etc/hosts", "/etc/resolv.conf"},
        f"extra mounts {sorted(mounts)}",
    )
    require(facts["connect"]["showq"] == "ok", f"showq connect {facts['connect']['showq']}")
    return "rights as designed; reach of the group recorded under observations.sidecar_introspection"


@check(
    "6",
    "manager container definition: not privileged, cap_drop ALL, ro rootfs, no network, no devices, no Docker socket",
)
def check_sidecar_inspect() -> str:
    name = str(observations.get("watcher_container", ""))
    require(name, "watcher missing")
    host = json.loads(run(["docker", "inspect", "--format", "{{json .HostConfig}}", name]).stdout)
    binds = (
        json.dumps(host.get("Binds"))
        + json.dumps(host.get("Mounts"))
        + json.dumps(json.loads(run(["docker", "inspect", "--format", "{{json .Mounts}}", name]).stdout))
    )
    require(host["Privileged"] is False and host["ReadonlyRootfs"] is True, "privileged or writable rootfs")
    require(host["CapDrop"] == ["ALL"] and not host["CapAdd"], f"caps {host['CapDrop']} {host['CapAdd']}")
    require(host["NetworkMode"] == "none" and not host["Devices"], "network or devices")
    require(
        host["GroupAdd"] == [POSTDROP_GID] and "no-new-privileges:true" in host["SecurityOpt"],
        "group or security option",
    )
    require("docker.sock" not in binds and STATE_DIR in binds and "volume-subpath" not in binds, "unexpected mount set")
    return "definition matches the manager limits of the shipped Compose file"


@check(
    "6",
    "what the postdrop group reaches (recorded, not assumed): showq, cleanup, qmgr, flush, pickup, others",
)
def check_group_reach() -> str:
    facts = observations["sidecar_introspection"]
    reach = {**facts["connect"], **{f"{k} (fifo write open)": v for k, v in facts["fifo_open_write"].items()}}  # type: ignore[index,union-attr]
    observations["group_reach"] = reach
    return json.dumps(reach)


@check("6", "manager stand-in without group: every public/ endpoint is denied, nothing reachable")
def check_manager_standin() -> str:
    result = run(["docker", "run", "--rm", *reader_argv(group=False), image_python(), "python", "/app/introspect.py"])
    facts = json.loads(result.stdout.strip().splitlines()[-1])
    denied = {**facts["connect"], **facts["fifo_open_write"]}
    require(set(denied.values()) == {"EACCES"}, f"endpoint results {denied}")
    require(set(facts["groups"]) <= {MANAGER_UID}, f"groups {facts['groups']}")
    return "all endpoints EACCES, no supplementary group"


@check("6", "reads do not alter the queue; the reader exposes no manipulation operation")
def check_no_manipulation() -> str:
    before = sorted(str(r["queue_id"]) for r in queue_records()), disk_truth()
    for _ in range(READ_REPEATS):
        read_once()
    run(["docker", "run", "--rm", *reader_argv(), image_python(), "python", "/app/introspect.py"])
    after = sorted(str(r["queue_id"]) for r in queue_records()), disk_truth()
    require(before == after, "queue changed during reads and endpoint probes")
    require(not selftest.source_violations(), f"reader source: {selftest.source_violations()}")
    return "10 reads and the endpoint probes left ids and counts unchanged; reader source has no send/write/exec path"


@check(
    "6",
    "manager service rights in both shipped stacks: group_add 106, one read-only state directory mount, nothing else",
)
def check_compose_rights() -> str:
    require(SOCKET_PATH.startswith(STATE_DIR + "/"), "showq socket is not below the manager state mount")
    notes = []
    for name in COMPOSE_FILES:
        if not (REPO / "docker" / name).exists() and name != COMPOSE_FILES[0]:
            # The dev stack is Git-ignored; its absence is an evidence gap, not a pass.
            notes.append(f"{name} absent, not compared")
            continue
        services = yaml.safe_load((REPO / "docker" / name).read_text(encoding="utf-8"))["services"]
        manager = services["manager"]
        require(manager.get("group_add") == [POSTDROP_GID], f"{name}: group_add {manager.get('group_add')}")
        require("cap_add" not in manager and not manager.get("privileged"), f"{name}: cap_add or privileged")
        require(manager.get("cap_drop") == ["ALL"] and manager.get("read_only") is True, f"{name}: cap_drop or ro root")
        require("no-new-privileges:true" in manager.get("security_opt", []), f"{name}: no-new-privileges")
        volumes = [str(v) for v in manager.get("volumes", [])]
        queue = [v for v in volumes if "mailserver/state" in v or "mail-state" in v or "/var/spool" in v]
        require(queue == [f"./mailserver/state:{STATE_DIR}:ro"], f"{name}: queue mounts {queue}")
        require(not any("docker.sock" in v for v in volumes), f"{name}: docker socket")
        others = [n for n, s in services.items() if n != "manager" and ("group_add" in s or STATE_DIR in str(s))]
        require(not others, f"{name}: queue access on {others}")
        require(set(services) == {"manager", "mailserver", "dms-prepare"}, f"{name}: services {sorted(services)}")
        notes.append(name)
    return "as designed: " + ", ".join(notes)


@check("1", "after the queue is purged by the harness the reader reads 0 again")
def check_purged_zero() -> str:
    require(dms("postsuper", "-d", "ALL").returncode == 0, "purge failed")
    state = wait_state("empty queue", lambda s: counts(s) == dict.fromkeys(COUNT_KEYS, 0) and matches_disk(s), 60)
    return f"counts {counts(state)}"


def check_privacy(text: str) -> None:
    leaked = [i for i in known_ids if i in text]
    passed = "@" not in text and "example.test" not in text and not leaked
    record(
        "7",
        "result carries no addresses, hostnames or queue ids",
        passed,
        "counts, states and errno names only" if passed else "leak found",
    )


# --- run -----------------------------------------------------------------------------------


STEPS = (
    check_one_dir,
    check_empty,
    check_zero_vs_unknown,
    check_deferred,
    check_per_message,
    check_hold,
    check_active,
    check_delivery,
    check_restart_recreate,
    check_unknown_access,
    check_empty_state_mount,
    check_selftest,
    check_sidecar_rights,
    check_sidecar_inspect,
    check_group_reach,
    check_manager_standin,
    check_no_manipulation,
    check_compose_rights,
    check_purged_zero,
)


def cleanup() -> None:
    leftovers = run(["docker", "ps", "-aq", "--filter", f"label={LABEL}"]).stdout.split()
    if leftovers:
        run(["docker", "rm", "--force", *leftovers])
    run(["docker", "volume", "rm", "--force", f"{PROJECT}_empty"])
    subprocess.run(  # noqa: S603 own session so a terminal signal does not abort compose
        [*COMPOSE, "down", "--volumes", "--remove-orphans", "--timeout", "20"],
        check=False,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def main() -> int:
    if not os.environ.get("DMS_MANAGER_RUN_LIMITED"):
        print("queue-gate: start through tools/integration-gate/run-queue.sh", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        setup()
        for step in STEPS:
            step()
    except SetupError as error:
        print(f"queue-gate: setup failed: {error}", file=sys.stderr)
        return 2
    finally:
        cleanup()
    report = {
        "dms_version": os.environ["DMS_VERSION"],
        "dms_digest": os.environ["DMS_DIGEST"],
        "checks": checks,
        "observations": {k: v for k, v in observations.items() if k != "watcher_container"},
    }
    check_privacy(json.dumps(report))
    report["passed"] = all(c["passed"] for c in checks)
    json.dump(report, sys.stdout, indent=2)
    print()
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
