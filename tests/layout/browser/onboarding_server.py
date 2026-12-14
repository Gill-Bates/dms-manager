#!/usr/bin/env python3
#
# tests/layout/browser/onboarding_server.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Test server of the onboarding specs: the real application on an empty data directory, the way a first start finds it.
Test infrastructure only. The spec owns the data directory and can restart the server on it.
"""

from __future__ import annotations

import atexit
import importlib
import json
import os
import shutil
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import app.container
import app.main
from app.__main__ import main
from app.adapters.version_declaration import SHIPPED_RELEASE
from app.container import Services, build_services_from_environment
from app.executor_link import DATA_DIR_ENV, RUN_DIR_ENV
from app.provisioning.keys import BACKUP_KEY_FILE, SESSION_KEY_FILE, provision_keys
from app.services.onboarding_activation import ActivationOptions, ActivationService
from app.services.onboarding_verification import DeploymentObservation, ProbeError, ProbeTarget
from app.services.tls_probe import CertificateInfo

ROOT_ENV = "DMS_MANAGER_E2E_ROOT"
EXISTING_ENV = "DMS_MANAGER_E2E_EXISTING"
GRACE_ENV = "DMS_MANAGER_E2E_GRACE_SECONDS"
SECRETS_DIR = "secrets"
CONFIG_DIR = "dms-config"
DATA_DIR = "data"
MANAGED_DIR = "managed"
PROBE_FILE = "probe.json"
DECLARED_VERSION = SHIPPED_RELEASE.version
DECLARED_DIGEST = SHIPPED_RELEASE.digest


def prepare(root: Path) -> None:
    """Create the empty directories and the keys once; a restart on the same root keeps both."""
    secrets_dir = root / SECRETS_DIR
    if not secrets_dir.exists():
        secrets_dir.mkdir(mode=0o700, parents=True)
        provision_keys(secrets_dir, fresh=True, uid=os.getuid(), gid=os.getgid(), owner=os.getuid())
    (root / CONFIG_DIR).mkdir(mode=0o700, exist_ok=True)
    if os.environ.get(EXISTING_ENV) == "1":
        (root / CONFIG_DIR / "postfix-accounts.cf").write_text("", encoding="utf-8")
    (root / DATA_DIR).mkdir(mode=0o700, exist_ok=True)
    (root / MANAGED_DIR).mkdir(mode=0o700, exist_ok=True)
    os.environ["DMS_MANAGER_SESSION_KEY_FILE"] = str(secrets_dir / SESSION_KEY_FILE)
    os.environ["DMS_MANAGER_BACKUP_KEY_FILE"] = str(secrets_dir / BACKUP_KEY_FILE)
    os.environ["DMS_MANAGER_DMS_CONFIG_DIR"] = str(root / CONFIG_DIR)
    os.environ["DMS_MANAGER_DMS_MANAGED_DIR"] = str(root / MANAGED_DIR)
    os.environ["DMS_MANAGER_DATA_DIR"] = str(root / DATA_DIR)


def _observation(root: Path, target: ProbeTarget) -> DeploymentObservation | None:
    """What the running mail server looks like, scripted by the spec through probe.json; no file means not observed."""
    path = root / PROBE_FILE
    if not path.is_file():
        return None
    scripted = json.loads(path.read_text(encoding="utf-8"))
    mode = scripted["mode"]
    if mode == "unreachable":
        raise ProbeError
    if mode == "not_running":
        return DeploymentObservation(running=False, smtp=False, imap=False)
    now = datetime.now(UTC)
    certificate = CertificateInfo((target.hostname,), now - timedelta(days=1), now + timedelta(days=60))
    greeting = "mail.other-name.test" if mode == "deviating" else target.hostname
    login = (
        {"postmaster_exists": None, "login_accepted": None, "wrong_login_rejected": None}
        if mode == "ready_waiting_login"
        else _login_observation(scripted.get("password"), target.postmaster_password)
    )
    return DeploymentObservation(
        running=True,
        version=DECLARED_VERSION,
        image_digest=DECLARED_DIGEST,
        smtp=True,
        imap=True,
        **login,
        smtp_certificate=certificate,
        imap_certificate=certificate,
        variables={"OVERRIDE_HOSTNAME": greeting},
    )


def _login_observation(accepted: str | None, typed: str | None) -> dict[str, bool | None]:
    """Without a scripted password every login passes; with one, the login follows the password the probe was given."""
    if accepted is None:
        return {"postmaster_exists": True, "login_accepted": True, "wrong_login_rejected": True}
    if typed is None:
        return {"postmaster_exists": None, "login_accepted": None, "wrong_login_rejected": None}
    if typed == accepted:
        return {"postmaster_exists": True, "login_accepted": True, "wrong_login_rejected": True}
    return {"postmaster_exists": None, "login_accepted": False, "wrong_login_rejected": None}


def _with_scripted_activation(environ: dict[str, str]) -> Services:
    services = build_services_from_environment(environ)
    root = Path(os.environ[ROOT_ENV])
    assert services.onboarding is not None
    services.activation = ActivationService(
        services.database,
        services.auth,
        services.audit_log,
        services.onboarding,
        ActivationOptions(
            artifact_dir=Path(os.environ["DMS_MANAGER_DMS_MANAGED_DIR"]),
            tls_dir=root / "tls",
            deployment_probe=lambda target: _observation(root, target),
            grace_seconds=float(os.environ.get(GRACE_ENV, "4")),
            declared_version=DECLARED_VERSION,
            declared_digest=DECLARED_DIGEST,
        ),
    )
    return services


def _serve_executor() -> None:
    """Start a real executor in a short temp path (socket paths are length limited) and point the link at it."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    world = importlib.import_module("tests.executor_world").ExecutorWorld(Path(tempfile.mkdtemp(prefix="dms-e2e-ex-")))
    world.serve()
    atexit.register(shutil.rmtree, world.root, ignore_errors=True)
    atexit.register(world.stop)
    os.environ[RUN_DIR_ENV] = str(world.paths.run_dir)
    os.environ[DATA_DIR_ENV] = str(world.paths.data_dir)
    # The executor installs into its own managed directory; the manager must read the files from there.
    os.environ["DMS_MANAGER_DMS_MANAGED_DIR"] = str(world.paths.managed_dir)


if __name__ == "__main__":
    prepare(Path(os.environ[ROOT_ENV]))
    _serve_executor()
    app.main.build_services_from_environment = _with_scripted_activation
    # The specs script the mail server via probe.json on the simulated adapter,
    # as before the start check required the managed dir.
    app.container.build_real_adapter = lambda *_: None
    sys.argv = [sys.argv[0]]
    main()
