#!/usr/bin/env python3
#
# tools/integration-gate/queue/introspect.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Report, from inside a reader container, what its identity and mount can reach.

Probes connect to or open an endpoint and close it again without sending anything. The output is
facts about rights (ids, capability masks, errno names), never queue content.
"""

import errno
import json
import os
import socket
import sys
from collections.abc import Callable
from pathlib import Path

MOUNT = Path(os.environ.get("DMS_MANAGER_SHOWQ_SOCKET", "/q/showq")).parent
SOCKETS = ("showq", "cleanup", "qmgr", "flush", "sender-cleanup", "postlog")
FIFOS = ("pickup",)
TIMEOUT = 2.0


def status_field(name: str) -> str:
    for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
        if line.startswith(f"{name}:"):
            return line.split(":", 1)[1].strip()
    return ""


def outcome(action: Callable[[], object]) -> str:
    try:
        action()
    except OSError as error:
        return errno.errorcode.get(error.errno or 0, type(error).__name__)
    return "ok"


def connect(name: str) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(TIMEOUT)
        client.connect(str(MOUNT / name))


def open_fifo(name: str) -> None:
    os.close(os.open(MOUNT / name, os.O_WRONLY | os.O_NONBLOCK))


def create_file(directory: str) -> None:
    os.close(os.open(Path(directory) / "gate-probe", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def mounts() -> list[dict[str, object]]:
    found = []
    for line in Path("/proc/self/mountinfo").read_text(encoding="ascii").splitlines():
        fields = line.split()
        target, options = fields[4], fields[5].split(",")
        if target.startswith(("/proc", "/sys", "/dev")):
            continue
        found.append({"target": target, "read_only": "ro" in options})
    return found


def interfaces() -> list[str]:
    lines = Path("/proc/net/dev").read_text(encoding="ascii").splitlines()[2:]
    return sorted(line.split(":", 1)[0].strip() for line in lines)


def main() -> int:
    report = {
        "uid": os.getuid(),
        "gid": os.getgid(),
        "groups": sorted(os.getgroups()),
        "cap_eff": status_field("CapEff"),
        "cap_bnd": status_field("CapBnd"),
        "no_new_privs": status_field("NoNewPrivs"),
        "interfaces": interfaces(),
        "docker_socket": Path("/var/run/docker.sock").exists() or Path("/run/docker.sock").exists(),
        "mounts": mounts(),
        "root_write": outcome(lambda: create_file("/etc")),
        "mount_write": outcome(lambda: create_file(str(MOUNT))),
        "list_mount": outcome(lambda: list(MOUNT.iterdir())),
        "connect": {name: outcome(lambda n=name: connect(n)) for name in SOCKETS},
        "fifo_open_write": {name: outcome(lambda n=name: open_fifo(n)) for name in FIFOS},
    }
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
