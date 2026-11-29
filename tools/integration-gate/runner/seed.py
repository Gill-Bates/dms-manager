#!/usr/bin/env python3
#
# tools/integration-gate/runner/seed.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""One-shot setup of the gate's rights model, run as root before DMS starts."""

import os
import sys
from pathlib import Path

RUNNER_UID = 2000
MANAGED_FILES = (
    "postfix-accounts.cf",
    "postfix-virtual.cf",
    "postfix-regexp.cf",
    "dovecot-quotas.cf",
)
# DMS shuts down without any account; "!" is not a valid hash, so nobody can log in.
SEED_ACCOUNT = "gate-seed@example.test|{SHA512-CRYPT}!\n"


def seed(config_dir: Path) -> None:
    managed = config_dir / "managed"
    config_dir.chmod(0o755)
    for name in MANAGED_FILES:
        target = managed / name
        target.write_text(SEED_ACCOUNT if name == "postfix-accounts.cf" else "")
        target.chmod(0o644)
        # Relative link: DMS finds the file at its documented path, the runner sees only managed/.
        (config_dir / name).symlink_to(Path("managed") / name)
        os.chown(target, RUNNER_UID, RUNNER_UID)
    # Outside managed/, so the runner cannot change the controller settings.
    password = os.environ.get("GATE_RSPAMD_PASSWORD", "")
    if password:
        overrides = config_dir / "rspamd" / "override.d"
        overrides.mkdir(parents=True)
        controller = overrides / "worker-controller.inc"
        controller.write_text(f'password = "{password}";\n')
        controller.chmod(0o644)
        overrides.chmod(0o755)
        overrides.parent.chmod(0o755)
    managed.chmod(0o755)
    os.chown(managed, RUNNER_UID, RUNNER_UID)


if __name__ == "__main__":
    seed(Path(sys.argv[1]))
