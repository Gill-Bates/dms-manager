#!/usr/bin/env python3
#
# tests/integration/test_dms_adapter.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DmsAdapterV17 against the official DMS 17.0.0 image on a managed directory with a nosymfollow mount (model M2b).
Run: tools/run-limited.sh uv run --no-sync pytest -m dms_integration tests/integration
The tests share one DMS container and run in file order; each case uses its own addresses.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import os
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from passlib.hash import sha512_crypt

from app.adapters.base import ApplyGrant, OperationCall
from app.adapters.contract import OperationStatus, Role
from app.adapters.registry import MANAGED_DIR_ENV, build_real_adapter
from app.adapters.v17 import MANAGED_FILES, QUOTAS_FILE, DmsAdapterV17
from app.adapters.version_declaration import HOST_ENV, PENDING_REASON, REVIEWED_RELEASES
from app.apply.model import ApplyConfirmation
from app.config import inplace
from app.config.volume import PRIVATE_FILE_MODE, ManagedInstaller
from app.container import ServiceOptions, ServiceParts, Services, build_services
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import ChangeSetRepository, ConfigSnapshotRepository
from app.provisioning.prepare import MANAGED_DIR_MODE, QUOTA_FILE_MODE
from app.schemas.capabilities import Capability
from app.security.crypto import KeyRing
from app.services.backup import BackupService
from app.services.drift import UNOBSERVABLE_RECREATION, VOLUME_KEY_PREFIX
from tests.fake_installer import fake_installer
from tests.services.doubles import ADMIN, FAST_ROUNDS, RealSecurity

pytestmark = pytest.mark.dms_integration
VERSION = "17.0.0"
DIGEST = REVIEWED_RELEASES[VERSION]
IMAGE = f"mailserver/docker-mailserver:{VERSION}@{DIGEST}"
SEED_ACCOUNT = "gate-seed@example.test|{SHA512-CRYPT}!\n"
HEALTH_TIMEOUT = 300
SETTLE_TIMEOUT = 90
QUOTA_BYTES = 5 * 1024**2
LOGIN_A = "first-Secret-1"
LOGIN_B = "second-Secret-2"


class Stack:
    """The throwaway DMS stack: host directory, internal network and one DMS container."""

    def __init__(self, host_dir: Path, container: str, address: str) -> None:
        self.host_dir = host_dir
        self.container = container
        self.address = address

    @property
    def managed(self) -> Path:
        return self.host_dir / "managed"

    def run_in_dms(self, *command: str) -> Outcome:
        return _docker("exec", self.container, *command, check=False)

    def wait_for(self, check: Callable[[], bool], what: str) -> None:
        deadline = time.monotonic() + SETTLE_TIMEOUT
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(2)
        pytest.fail(f"DMS did not show {what} within {SETTLE_TIMEOUT} s")


class Outcome(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


async def _execute(command: Sequence[str], limit: float) -> Outcome:
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(process.communicate(), limit)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise
    return Outcome(process.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace"))


def _run(*command: str, check: bool = True, timeout: float = 360) -> Outcome:
    outcome = asyncio.run(_execute(command, timeout))
    if check and outcome.returncode != 0:
        pytest.fail(f"{' '.join(command[:3])} failed: {outcome.stderr.strip()}")
    return outcome


def _docker(*arguments: str, check: bool = True) -> Outcome:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker is not installed")
    return _run(docker, *arguments, check=check)


def _privileged(*command: str, check: bool = True) -> Outcome:
    prefix = () if os.geteuid() == 0 else ("sudo", "-n")
    return _run(*prefix, *command, check=check, timeout=60)


def root_like_installer(managed: Path) -> ManagedInstaller:
    """Under a non-root runner the root-owned quota file is rewritten in place through sudo, as the executor does."""
    installer = fake_installer(managed)
    if os.geteuid() == 0:
        return installer

    def install(name: str) -> Mapping[str, Any]:
        if name != QUOTAS_FILE:
            return installer.install(name)
        staged = installer.staging / name
        data = staged.read_bytes()
        inplace.validate_content(name, data)
        _privileged("cp", str(staged), str(managed / name))
        staged.unlink()
        return {"sha256": hashlib.sha256(data).hexdigest()}

    return dataclasses.replace(installer, install=install)


def _seed(host_dir: Path) -> None:
    config, managed = host_dir / "config", host_dir / "managed"
    # The mountpoint must exist: DMS mounts the config root read-only and cannot create it.
    (config / "managed").mkdir(parents=True)
    managed.mkdir(exist_ok=True)
    for name in MANAGED_FILES:
        (managed / name).write_text(SEED_ACCOUNT if name == "postfix-accounts.cf" else "")
        if name == "postfix-accounts.cf":
            (managed / name).chmod(PRIVATE_FILE_MODE)
        (config / name).symlink_to(Path("managed") / name)
    # The layout the image bootstrap creates; the manager's group (here the test's) keeps write access.
    group = os.getegid()
    _privileged("chown", f"0:{group}", str(managed / QUOTAS_FILE), str(managed))
    _privileged("chmod", f"{QUOTA_FILE_MODE:o}", str(managed / QUOTAS_FILE))
    _privileged("chmod", f"{MANAGED_DIR_MODE:o}", str(managed))


def _wait_healthy(identifier: str) -> str:
    """Wait until the container is healthy and return its address on the internal network."""
    deadline = time.monotonic() + HEALTH_TIMEOUT
    status = ""
    while time.monotonic() < deadline and status != "healthy":
        time.sleep(5)
        status = _docker("inspect", "--format", "{{.State.Health.Status}}", identifier).stdout.strip()
    if status != "healthy":
        pytest.fail(f"DMS stayed {status}: {_docker('logs', '--tail', '40', identifier, check=False).stdout}")
    address = _docker("inspect", "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", identifier)
    return address.stdout.strip()


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    if not os.environ.get("DMS_MANAGER_RUN_LIMITED") and os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.fail("start through tools/run-limited.sh")
    identifier = f"dms-gate-inv-{os.getpid()}"
    host_dir = Path(tempfile.mkdtemp(prefix="dms-gate-inv-host."))
    mounted = False
    try:
        (host_dir / "managed").mkdir()
        _privileged("mount", "--bind", str(host_dir / "managed"), str(host_dir / "managed"))
        mounted = True
        _privileged("mount", "-o", "remount,bind,nosymfollow,nosuid,nodev", str(host_dir / "managed"))
        _seed(host_dir)
        _docker("network", "create", "--internal", identifier)
        cpus = os.environ.get("DMS_MANAGER_TEST_RUN_CORES", "1")
        _docker(
            *("run", "--detach", "--name", identifier, "--network", identifier, "--hostname", "mail.example.test"),
            *("--env", "DMS_CONFIG_POLL=2", "--env", "ENABLE_QUOTAS=1", "--env", "ENABLE_RSPAMD=0"),
            *("--env", "SSL_TYPE=snakeoil", "--memory", "2g", "--pids-limit", "1024", "--cpus", cpus),
            *("--volume", f"{host_dir}/config:/tmp/docker-mailserver:ro"),
            *("--volume", f"{host_dir}/managed:/tmp/docker-mailserver/managed:ro"),
            *("--health-cmd", "dms-healthcheck", "--health-interval", "5s", "--health-start-period", "120s"),
            IMAGE,
        )
        yield Stack(host_dir, identifier, _wait_healthy(identifier))
    finally:
        _docker("rm", "--force", "--volumes", identifier, check=False)
        _docker("network", "rm", identifier, check=False)
        _privileged("chown", "-R", f"{os.geteuid()}:{os.getegid()}", str(host_dir / "managed"), check=False)
        if mounted:
            _privileged("umount", str(host_dir / "managed"), check=False)
        if not os.path.ismount(host_dir / "managed"):
            shutil.rmtree(host_dir, ignore_errors=True)


def _environment(stack: Stack, **overrides: str) -> dict[str, str]:
    values = {
        "DMS_MANAGER_DMS_VERSION": VERSION,
        "DMS_MANAGER_DMS_IMAGE_DIGEST": DIGEST,
        HOST_ENV: stack.address,
        MANAGED_DIR_ENV: str(stack.managed),
    }
    return {**values, **overrides}


def _adapter(
    stack: Stack, database: Database, keyring: KeyRing, *, confirm: bool = True, **overrides: str
) -> DmsAdapterV17:
    """The real adapter after its real version check finished; ``confirm`` asserts that DMS confirmed it."""
    adapter = build_real_adapter(_environment(stack, **overrides), ConfigSnapshotRepository(database), keyring)
    assert isinstance(adapter, DmsAdapterV17)
    # The registry attests in the background; wait for the real probes before the first operation.
    adapter.refresh_version()
    reason = adapter.version_lock_reason()
    assert reason != PENDING_REASON
    if confirm:
        assert (adapter.detect_version().version, adapter.detect_version().confirmed) == (VERSION, True), reason
        assert reason is None
    return adapter


def _call(adapter: DmsAdapterV17, database: Database, name: str, **parameters: Any) -> Any:
    change_set = ChangeSetRepository(database).create("integration", None)
    grant = ApplyGrant(change_set_id=change_set, plan_id=f"plan-{change_set}")
    return adapter.run_operation(
        OperationCall(operation=name, parameters=parameters, role=Role.ADMINISTRATOR, grant=grant)
    )


def _ok(adapter: DmsAdapterV17, database: Database, name: str, **parameters: Any) -> Any:
    result = _call(adapter, database, name, **parameters)
    assert result.status is OperationStatus.SUCCEEDED, result
    return result.data


def _hash(password: str) -> str:
    return "{SHA512-CRYPT}" + sha512_crypt.hash(password)


def test_the_declared_version_selects_the_adapter_and_the_probes_of_the_real_dms_confirm_it(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    adapter = _adapter(stack, database, keyring)
    version = adapter.detect_version()
    assert (version.version, version.confirmed) == (VERSION, True), adapter.version_lock_reason()
    assert adapter.version_lock_reason() is None


def test_the_declared_capabilities_are_available_and_the_unproven_ones_are_not(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    states = {o.capability: o.state.value for o in _adapter(stack, database, keyring).detect_capabilities()}
    for capability in (
        Capability.VERSION_DETECTION,
        Capability.MAILBOX_MANAGEMENT,
        Capability.ALIAS_MANAGEMENT,
        Capability.QUOTA_TARGET,
        Capability.SERVICE_STATUS,
    ):
        assert states[capability] == "available", capability
    assert states[Capability.QUOTA_USAGE] != "available"


def test_a_created_mailbox_with_password_and_quota_is_known_to_dms_and_can_log_in(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    adapter = _adapter(stack, database, keyring)
    address = "create@example.test"
    _ok(adapter, database, "create-mailbox", address=address, password_hash=_hash(LOGIN_A), quota_bytes=QUOTA_BYTES)
    stack.wait_for(lambda: address in stack.run_in_dms("setup", "email", "list").stdout, "the new mailbox")
    stack.wait_for(
        lambda: stack.run_in_dms("doveadm", "auth", "test", address, LOGIN_A).returncode == 0, "a working login"
    )
    quota = f"{QUOTA_BYTES // 1024}"
    stack.wait_for(
        lambda: quota in stack.run_in_dms("doveadm", "quota", "get", "-u", address).stdout, "the quota limit"
    )
    assert [m.address for m in _ok(adapter, database, "list-mailboxes")].count(address) == 1


def test_a_changed_password_replaces_the_login_of_the_mailbox(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    adapter = _adapter(stack, database, keyring)
    address = "create@example.test"
    _ok(adapter, database, "set-mailbox-password", address=address, password_hash=_hash(LOGIN_B))
    stack.wait_for(
        lambda: stack.run_in_dms("doveadm", "auth", "test", address, LOGIN_B).returncode == 0, "the new password"
    )
    assert stack.run_in_dms("doveadm", "auth", "test", address, LOGIN_A).returncode != 0


def test_an_alias_is_known_to_dms_and_read_back_with_its_targets(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    adapter = _adapter(stack, database, keyring)
    _ok(adapter, database, "set-alias", source="info@example.test", targets=["create@example.test"])
    stack.wait_for(lambda: "info@example.test" in stack.run_in_dms("setup", "alias", "list").stdout, "the alias")
    aliases = {a.source: a.targets for a in _ok(adapter, database, "list-aliases")}
    assert aliases["info@example.test"] == ["create@example.test"]


def test_a_quota_target_is_applied_by_dms_and_read_back(stack: Stack, database: Database, keyring: KeyRing) -> None:
    adapter = _adapter(stack, database, keyring)
    address = "create@example.test"
    limit = 8 * 1024**2
    _ok(adapter, database, "set-quota-target", address=address, limit_bytes=limit)
    stack.wait_for(
        lambda: f"{limit // 1024}" in stack.run_in_dms("doveadm", "quota", "get", "-u", address).stdout, "the new limit"
    )
    state = adapter.read_state([f"mailbox.{address}.quota"])
    assert state[f"mailbox.{address}.quota"].value == limit


def test_a_deleted_mailbox_is_gone_for_dms_and_for_the_read_back(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    adapter = _adapter(stack, database, keyring)
    address = "create@example.test"
    _ok(adapter, database, "delete-mailbox", address=address)
    stack.wait_for(lambda: address not in stack.run_in_dms("setup", "email", "list").stdout, "the removal")
    assert address not in [m.address for m in _ok(adapter, database, "list-mailboxes")]
    assert adapter.read_state([f"mailbox.{address}.exists"])[f"mailbox.{address}.exists"].value is False


def test_an_external_change_is_detected_and_not_overwritten_by_the_next_manager_process(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    first = _adapter(stack, database, keyring)
    _ok(first, database, "create-mailbox", address="known@example.test", password_hash=_hash(LOGIN_A))
    baseline = first.fingerprint()
    accounts = stack.managed / "postfix-accounts.cf"
    assert stat.S_IMODE(accounts.stat().st_mode) == PRIVATE_FILE_MODE
    with accounts.open("a", encoding="utf-8") as handle:
        handle.write("external@example.test|{SHA512-CRYPT}!\n")
    foreign = accounts.read_text(encoding="utf-8")
    assert _ok(first, database, "detect-config-change", baseline_fingerprint=baseline).changed is True
    second = _adapter(stack, database, keyring)
    result = _call(second, database, "create-mailbox", address="later@example.test", password_hash=_hash(LOGIN_A))
    assert result.status is OperationStatus.FAILED
    assert accounts.read_text(encoding="utf-8") == foreign


def test_a_wrong_version_declaration_locks_writing_and_leaves_the_files_untouched(
    stack: Stack, database: Database, keyring: KeyRing
) -> None:
    before = {name: (stack.managed / name).read_bytes() for name in MANAGED_FILES}
    adapter = _adapter(stack, database, keyring, confirm=False, DMS_MANAGER_DMS_IMAGE_DIGEST="sha256:" + "0" * 64)
    assert adapter.version_lock_reason()
    result = _call(adapter, database, "create-mailbox", address="locked@example.test", password_hash=_hash(LOGIN_A))
    assert result.status is OperationStatus.UNSUPPORTED
    assert {name: (stack.managed / name).read_bytes() for name in MANAGED_FILES} == before


def _services(stack: Stack, database: Database, keyring: KeyRing, backup: BackupService) -> Services:
    RealSecurity(database)
    adapter = _adapter(stack, database, keyring)
    return build_services(
        database, ServiceParts(adapter=adapter, backup=backup), ServiceOptions(dms_hash_rounds=FAST_ROUNDS)
    )


def _initialized(services: Services) -> None:
    preview = services.drift.preview_baseline(ADMIN)
    assert preview.complete, preview.unknown
    services.drift.confirm_initialization(ADMIN, preview.digest)


def _confirmation(services: Services, change_set_id: int) -> ApplyConfirmation:
    package = services.engine.prepare(ADMIN, change_set_id)
    assert package.plan is not None, package.preflight
    return ApplyConfirmation(
        content_digest=package.change_set.content_digest,
        base_revision=package.change_set.base_revision,
        plan_id=package.plan.plan_id,
        risk_acknowledged=True,
    )


def test_a_change_is_applied_successfully_only_after_the_read_back_and_an_unproven_export_is_refused(
    stack: Stack, database: Database, keyring: KeyRing, backup_service: BackupService
) -> None:
    services = _services(stack, database, keyring, backup_service)
    _initialized(services)
    deployment = services.staging.create_change_set(ADMIN)
    services.staging.stage_change(ADMIN, deployment.id, "domain.unproven.example.test.exists", True)
    refused = services.engine.prepare(ADMIN, deployment.id)
    # A domain without a first mailbox has no proven write path, so the planner refuses it.
    assert refused.plan is None
    assert [finding.code for finding in refused.preflight.findings] == ["not_translatable"]
    change_set = services.staging.create_change_set(ADMIN)
    services.staging.stage_change(ADMIN, change_set.id, "alias.news@example.test.targets", ["known@example.test"])
    outcome = services.engine.apply(ADMIN, change_set.id, _confirmation(services, change_set.id))
    assert outcome.status == "succeeded", outcome.message
    assert outcome.snapshot_revision is not None
    assert {step.verification.value for step in outcome.steps} == {"verified"}
    stack.wait_for(lambda: "news@example.test" in stack.run_in_dms("setup", "alias", "list").stdout, "the alias")


def test_a_manual_change_of_a_managed_file_is_drift_until_the_operator_decides(
    stack: Stack, database: Database, keyring: KeyRing, backup_service: BackupService
) -> None:
    services = _services(stack, database, keyring, backup_service)
    _initialized(services)
    adapter = services.adapter
    assert isinstance(adapter, DmsAdapterV17)
    _ok(adapter, database, "create-mailbox", address="drift@example.test", password_hash=_hash(LOGIN_A))
    assert adapter.external_changes() == []
    with (stack.managed / "postfix-accounts.cf").open("a", encoding="utf-8") as handle:
        handle.write("manual@example.test|{SHA512-CRYPT}!\n")
    report = services.drift.check("view")
    assert report is not None
    keys = {item.key for item in report.configuration_drift}
    assert VOLUME_KEY_PREFIX + "postfix-accounts.cf" in keys
    assert "mailbox.manual@example.test.exists" in keys
    assert UNOBSERVABLE_RECREATION in report.unknown
    blocked = _call(adapter, database, "create-mailbox", address="blocked@example.test", password_hash=_hash(LOGIN_A))
    assert blocked.status is OperationStatus.FAILED
    preview = services.drift.preview_baseline(ADMIN)
    services.drift.adopt_actual_state(ADMIN, preview.digest)
    assert adapter.external_changes() == []
    _ok(adapter, database, "create-mailbox", address="after@example.test", password_hash=_hash(LOGIN_A))
    stack.wait_for(lambda: "after@example.test" in stack.run_in_dms("setup", "email", "list").stdout, "the new mailbox")
    assert services.drift.check("view") is not None


def test_a_mailbox_is_created_and_deleted_through_plan_preflight_apply_and_verification(
    stack: Stack, database: Database, keyring: KeyRing, backup_service: BackupService
) -> None:
    services = _services(stack, database, keyring, backup_service)
    _initialized(services)
    address = "engine@example.test"
    created = services.staging.create_change_set(ADMIN)
    services.staging.stage_change(ADMIN, created.id, f"mailbox.{address}.exists", True)
    services.staging.stage_password(ADMIN, created.id, address, LOGIN_A)
    services.staging.stage_change(ADMIN, created.id, f"mailbox.{address}.quota", QUOTA_BYTES)
    outcome = services.engine.apply(ADMIN, created.id, _confirmation(services, created.id))
    assert outcome.status == "succeeded", outcome.message
    stack.wait_for(lambda: address in stack.run_in_dms("setup", "email", "list").stdout, "the new mailbox")
    stack.wait_for(
        lambda: stack.run_in_dms("doveadm", "auth", "test", address, LOGIN_A).returncode == 0, "a working login"
    )
    removed = services.staging.create_change_set(ADMIN)
    services.staging.stage_change(ADMIN, removed.id, f"mailbox.{address}.exists", False)
    outcome = services.engine.apply(ADMIN, removed.id, _confirmation(services, removed.id))
    assert outcome.status == "succeeded", outcome.message
    stack.wait_for(lambda: address not in stack.run_in_dms("setup", "email", "list").stdout, "the removal")
