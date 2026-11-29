#!/usr/bin/env python3
#
# tests/integration/test_quota_usage_imap.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Quota usage over the Dovecot master account against the official DMS 17.0.0 image (Requirements 12.12, 22.4).
Run: tools/run-limited.sh uv run --no-sync pytest -m dms_integration tests/integration/test_quota_usage_imap.py
Own temporary volumes, container and network; the provisioning code writes the master entry the way the job does.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest
from test_dms_adapter import (
    HEALTH_TIMEOUT,
    IMAGE,
    LOGIN_A,
    Stack,
    _adapter,
    _docker,
    _hash,
    _ok,
    _privileged,
    _seed,
)

from app.adapters.imap_quota import (
    REASON_LOGIN,
    ImapQuotaConfig,
    ImapQuotaUsageReader,
    mailbox_lister,
)
from app.db.sqlite.connection import Database
from app.provisioning.master import CA_FILE, CREDENTIAL_FILE, MASTERS_FILE, build_master, store_secret
from app.provisioning.tls import generate_self_signed
from app.security.crypto import KeyRing
from app.services.quota_usage import MailboxQuotaUsage, QuotaUsageSnapshot

pytestmark = pytest.mark.dms_integration

HOSTNAME = "mail.example.test"
SMALL = 5 * 1024**2
LARGE = 20 * 1024**2
KIB = 1024
MESSAGE_KIB = 96
SETTLE_SECONDS = 90


@pytest.fixture(scope="module")
def quota_stack() -> Iterator[tuple[Stack, Path, bytes]]:
    if not os.environ.get("DMS_MANAGER_RUN_LIMITED") and os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.fail("start through tools/run-limited.sh")
    identifier = f"dms-gate-quota-{os.getpid()}"
    host_dir = Path(tempfile.mkdtemp(prefix="dms-gate-quota-host."))
    mounted = False
    try:
        (host_dir / "managed").mkdir()
        _privileged("mount", "--bind", str(host_dir / "managed"), str(host_dir / "managed"))
        mounted = True
        _privileged("mount", "-o", "remount,bind,nosymfollow,nosuid,nodev", str(host_dir / "managed"))
        _seed(host_dir)
        material = build_master()
        (host_dir / "config" / MASTERS_FILE).write_bytes(material.masters_file)
        certificate, key = generate_self_signed(HOSTNAME)
        tls = host_dir / "tls"
        tls.mkdir()
        (tls / "fullchain.pem").write_bytes(certificate)
        (tls / "privkey.pem").write_bytes(key)
        secrets_dir = host_dir / "manager-secrets"
        secrets_dir.mkdir()
        store_secret(secrets_dir, material, certificate, uid=os.getuid(), gid=os.getgid())
        _docker("network", "create", "--internal", identifier)
        cpus = os.environ.get("DMS_MANAGER_TEST_RUN_CORES", "1")
        _docker(
            *("run", "--detach", "--name", identifier, "--network", identifier, "--hostname", HOSTNAME),
            *("--env", "DMS_CONFIG_POLL=2", "--env", "ENABLE_QUOTAS=1", "--env", "ENABLE_RSPAMD=0"),
            *("--env", "SSL_TYPE=manual", "--env", "SSL_CERT_PATH=/tmp/dms/custom-certs/fullchain.pem"),
            *("--env", "SSL_KEY_PATH=/tmp/dms/custom-certs/privkey.pem"),
            *("--memory", "2g", "--pids-limit", "1024", "--cpus", cpus),
            *("--volume", f"{host_dir}/config:/tmp/docker-mailserver:ro"),
            *("--volume", f"{host_dir}/managed:/tmp/docker-mailserver/managed:ro"),
            *("--volume", f"{tls}:/tmp/dms/custom-certs:ro"),
            *("--health-cmd", "dms-healthcheck", "--health-interval", "5s", "--health-start-period", "120s"),
            IMAGE,
        )
        deadline = time.monotonic() + HEALTH_TIMEOUT
        status = ""
        while time.monotonic() < deadline and status != "healthy":
            time.sleep(5)
            status = _docker("inspect", "--format", "{{.State.Health.Status}}", identifier).stdout.strip()
        if status != "healthy":
            pytest.fail(f"DMS stayed {status}: {_docker('logs', '--tail', '40', identifier, check=False).stdout}")
        address = _docker("inspect", "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", identifier)
        yield Stack(host_dir, identifier, address.stdout.strip()), secrets_dir / CREDENTIAL_FILE, certificate
    finally:
        _docker("rm", "--force", "--volumes", identifier, check=False)
        _docker("network", "rm", identifier, check=False)
        if mounted:
            _privileged("umount", str(host_dir / "managed"), check=False)
        if not os.path.ismount(host_dir / "managed"):
            shutil.rmtree(host_dir, ignore_errors=True)


def _reader(stack: Stack, master_file: Path, lister: Callable[[], Sequence[str] | None]) -> ImapQuotaUsageReader:
    config = ImapQuotaConfig(master_file, stack.address, 993, HOSTNAME, timeout=10, cache_seconds=0.0)
    return ImapQuotaUsageReader(config, lister)


def _usage(snapshot: QuotaUsageSnapshot, address: str) -> MailboxQuotaUsage:
    return next(box for box in snapshot.mailboxes if box.address == address)


def _deliver(stack: Stack, recipient: str) -> None:
    headers = f"From: sender@remote.test\\nTo: {recipient}\\nSubject: quota test\\n\\n"
    script = (
        f"{{ printf '{headers}'; yes {'x' * 70} | head -c {MESSAGE_KIB * KIB}; }}"
        f" | sendmail -i -f sender@remote.test {recipient}"
    )
    _docker("exec", stack.container, "sh", "-c", script)


def test_usage_grows_with_delivered_mail_and_the_limit_matches_the_quota_target(
    quota_stack: tuple[Stack, Path, bytes], database: Database, keyring: KeyRing
) -> None:
    stack, master_file, _certificate = quota_stack
    adapter = _adapter(stack, database, keyring)
    small, large = "small@example.test", "large@example.test"
    _ok(adapter, database, "create-mailbox", address=small, password_hash=_hash(LOGIN_A), quota_bytes=SMALL)
    _ok(adapter, database, "create-mailbox", address=large, password_hash=_hash(LOGIN_A), quota_bytes=LARGE)
    for address, limit in ((small, SMALL), (large, LARGE)):
        stack.wait_for(
            lambda a=address, v=limit: f"{v // KIB}" in stack.run_in_dms("doveadm", "quota", "get", "-u", a).stdout,
            f"the quota of {address}",
        )
    reader = _reader(stack, master_file, mailbox_lister(adapter))
    deadline = time.monotonic() + SETTLE_SECONDS
    before = reader.read()
    while time.monotonic() < deadline and not (before.available and _usage(before, small).limit_bytes == SMALL):
        time.sleep(2)
        before = reader.read()
    assert before.available, before.reason
    assert _usage(before, small) == MailboxQuotaUsage(small, 0, SMALL, "ok")
    assert _usage(before, large).limit_bytes == LARGE
    seed = _usage(before, "gate-seed@example.test")
    assert seed.state in {"ok", "unlimited"}

    _deliver(stack, small)
    stack.run_in_dms("doveadm", "quota", "recalc", "-u", small)
    grown = reader.read()
    while time.monotonic() < deadline and (_usage(grown, small).used_bytes or 0) < MESSAGE_KIB * KIB:
        time.sleep(2)
        stack.run_in_dms("doveadm", "quota", "recalc", "-u", small)
        grown = reader.read()
    after_small, after_large = _usage(grown, small), _usage(grown, large)
    assert (after_small.used_bytes or 0) >= MESSAGE_KIB * KIB
    assert after_small.limit_bytes == SMALL
    assert after_large.used_bytes == 0
    assert after_large.limit_bytes == LARGE
    assert grown.observed_at > before.observed_at


def test_only_the_master_account_is_used_and_a_wrong_master_password_is_rejected(
    quota_stack: tuple[Stack, Path, bytes], database: Database, keyring: KeyRing, tmp_path: Path
) -> None:
    stack, master_file, certificate = quota_stack
    adapter = _adapter(stack, database, keyring)
    wrong = tmp_path / "wrong"
    wrong.mkdir()
    credential = json.loads(master_file.read_text())
    (wrong / CREDENTIAL_FILE).write_text(json.dumps({**credential, "password": "not-the-master-password"}))
    (wrong / CA_FILE).write_bytes(certificate)
    snapshot = _reader(stack, wrong / CREDENTIAL_FILE, mailbox_lister(adapter)).read()
    assert (snapshot.available, snapshot.reason) == (False, REASON_LOGIN)
    assert snapshot.mailboxes == ()
