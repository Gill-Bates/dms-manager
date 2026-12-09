#!/usr/bin/env python3
#
# tools/integration-gate/runner/seed.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""One-shot setup of the gate's rights model, run as root before DMS starts."""

import os
import sys
from pathlib import Path
from uuid import UUID

DEFAULT_RUNNER_UID = 2000
MANAGED_FILES = (
    "postfix-accounts.cf",
    "postfix-virtual.cf",
    "postfix-regexp.cf",
    "dovecot-quotas.cf",
)
# DMS shuts down without any account; "!" is not a valid hash, so nobody can log in.
SEED_ACCOUNT = "gate-seed@example.test|{SHA512-CRYPT}!\n"
_INVALID_CREDENTIAL_MESSAGE = "Rspamd controller credential must use the canonical UUIDv4 format."
_UUID_VERSION = 4


def seed(config_dir: Path) -> None:
    runner_uid = int(os.environ.get("GATE_RUNNER_UID", DEFAULT_RUNNER_UID))
    password = os.environ.get("GATE_RSPAMD_PASSWORD", "")
    if password:
        try:
            parsed_password = UUID(password)
        except ValueError:
            raise ValueError(_INVALID_CREDENTIAL_MESSAGE) from None
        if str(parsed_password) != password or parsed_password.version != _UUID_VERSION:
            raise ValueError(_INVALID_CREDENTIAL_MESSAGE)

    managed = config_dir / "managed"
    config_dir.chmod(0o755)
    for name in MANAGED_FILES:
        target = managed / name
        target.write_text(SEED_ACCOUNT if name == "postfix-accounts.cf" else "")
        target.chmod(0o600 if name == "postfix-accounts.cf" else 0o644)
        # Relative link: DMS finds the file at its documented path, the runner sees only managed/.
        (config_dir / name).symlink_to(Path("managed") / name)
        os.chown(target, runner_uid, runner_uid)
    # Outside managed/, so the runner cannot change the controller settings.
    if password:
        overrides = config_dir / "rspamd" / "override.d"
        overrides.mkdir(parents=True)
        controller = overrides / "worker-controller.inc"
        controller.write_text(f'password = "{password}";\n')
        controller.chmod(0o644)
        overrides.chmod(0o755)
        overrides.parent.chmod(0o755)
    managed.chmod(0o755)
    os.chown(managed, runner_uid, runner_uid)


if __name__ == "__main__":
    seed(Path(sys.argv[1]))
