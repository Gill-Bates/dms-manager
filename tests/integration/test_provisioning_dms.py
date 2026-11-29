#!/usr/bin/env python3
#
# tests/integration/test_provisioning_dms.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""First-start provisioning (model M2b) against the official DMS 17.0.0 image.
Run: tools/run-limited.sh uv run --no-sync pytest -m dms_integration tests/integration/test_provisioning_dms.py
The bootstrap provisions empty volumes, DMS starts on them, the postmaster signs in over IMAP and the real
adapter lists it and creates a mailbox that DMS accepts. Own throwaway container, internal network and volumes;
no host ports are published (the tests reach DMS by its address on the internal network).
"""

from __future__ import annotations

import imaplib
import json
import os
import shutil
import socket
import ssl
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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
)

from app.adapters.v17 import MANAGED_FILES
from app.db.sqlite.connection import Database
from app.provisioning import master, service
from app.provisioning.adopt import adopt_managed
from app.provisioning.inputs import ProvisioningInputs
from app.provisioning.service import CREDENTIALS_FILE, Outcome, provision
from app.security.crypto import KeyRing

pytestmark = pytest.mark.dms_integration

HOSTNAME = "mail.example.test"
DOMAIN = "example.test"
POSTMASTER = f"postmaster@{DOMAIN}"
IMAPS_PORT = 993
PORT_WAIT_SECONDS = 180
IMAP_TIMEOUT = 20


def _fresh_layout(inputs: ProvisioningInputs) -> None:
    with pytest.MonkeyPatch.context() as patch:
        # The job chowns to uid 10001 with CAP_CHOWN; the test user owns the files instead.
        original = master.store_secret

        def own(path: Path, material: master.MasterMaterial, ca: bytes = b"") -> None:
            original(path, material, ca, uid=os.getuid(), gid=os.getgid())

        patch.setattr(service, "store_secret", own)
        assert provision(inputs) is Outcome.PROVISIONED


def _adopted_layout(inputs: ProvisioningInputs) -> None:
    """An installation from before model M2b (real files in the config root), then adopt-managed."""
    _fresh_layout(inputs)
    for name in MANAGED_FILES:
        link = inputs.config_dir / name
        content = (inputs.managed_dir / name).read_bytes()
        link.unlink()
        link.write_bytes(content)
        (inputs.managed_dir / name).unlink()
    assert not any(inputs.managed_dir.iterdir())
    assert sorted(adopt_managed(inputs.config_dir, inputs.managed_dir).moved) == sorted(MANAGED_FILES)


@contextmanager
def _running(label: str, layout: Callable[[ProvisioningInputs], None]) -> Iterator[tuple[Stack, Path, bytes]]:
    if not os.environ.get("DMS_MANAGER_RUN_LIMITED") and os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.fail("start through tools/run-limited.sh")
    identifier = f"dms-gate-inv-{label}-{os.getpid()}"
    host_dir = Path(tempfile.mkdtemp(prefix=f"dms-gate-inv-{label}-host."))
    mounted = False
    try:
        volumes = {name: host_dir / name for name in ("config", "tls", "secrets", "manager-secrets", "managed")}
        for directory in volumes.values():
            directory.mkdir()
        _privileged("mount", "--bind", str(volumes["managed"]), str(volumes["managed"]))
        mounted = True
        _privileged("mount", "-o", "remount,bind,nosymfollow,nosuid,nodev", str(volumes["managed"]))
        layout(
            ProvisioningInputs(
                HOSTNAME,
                DOMAIN,
                "self-signed",
                volumes["config"],
                volumes["tls"],
                volumes["secrets"],
                manager_secrets_dir=volumes["manager-secrets"],
                managed_dir=volumes["managed"],
            )
        )
        _docker("network", "create", "--internal", identifier)
        cpus = os.environ.get("DMS_MANAGER_TEST_RUN_CORES", "1")
        _docker(
            *("run", "--detach", "--name", identifier, "--network", identifier, "--hostname", HOSTNAME),
            *("--env", "DMS_CONFIG_POLL=2", "--env", "ENABLE_QUOTAS=1", "--env", "ENABLE_RSPAMD=0"),
            *("--env", "SSL_TYPE=manual", "--env", "SSL_CERT_PATH=/tmp/dms/custom-certs/fullchain.pem"),
            *("--env", "SSL_KEY_PATH=/tmp/dms/custom-certs/privkey.pem", "--env", f"POSTMASTER_ADDRESS={POSTMASTER}"),
            *("--memory", "2g", "--pids-limit", "1024", "--cpus", cpus),
            *("--volume", f"{volumes['config']}:/tmp/docker-mailserver:ro"),
            *("--volume", f"{volumes['managed']}:/tmp/docker-mailserver/managed:ro"),
            *("--volume", f"{volumes['tls']}:/tmp/dms/custom-certs:ro"),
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
        certificate = (volumes["tls"] / "fullchain.pem").read_bytes()
        yield Stack(host_dir, identifier, address.stdout.strip()), volumes["secrets"] / CREDENTIALS_FILE, certificate
    finally:
        _docker("rm", "--force", "--volumes", identifier, check=False)
        _docker("network", "rm", identifier, check=False)
        if mounted:
            _privileged("umount", str(host_dir / "managed"), check=False)
        if not os.path.ismount(host_dir / "managed"):
            shutil.rmtree(host_dir, ignore_errors=True)


@pytest.fixture(scope="module")
def provisioned() -> Iterator[tuple[Stack, Path, bytes]]:
    with _running("prov", _fresh_layout) as running:
        yield running


@pytest.fixture(scope="module")
def adopted() -> Iterator[tuple[Stack, Path, bytes]]:
    with _running("adopt", _adopted_layout) as running:
        yield running


def _imap_login(address: str, certificate: bytes, user: str, secret: str) -> bool:
    """Sign in over implicit TLS, trusting the generated certificate and checking it against the hostname."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=certificate.decode())

    class Client(imaplib.IMAP4_SSL):
        def _create_socket(self, timeout: float | None) -> ssl.SSLSocket:
            return context.wrap_socket(
                socket.create_connection((address, IMAPS_PORT), timeout), server_hostname=HOSTNAME
            )

    deadline = time.monotonic() + PORT_WAIT_SECONDS
    while True:
        try:
            client = Client(address, IMAPS_PORT, ssl_context=context, timeout=IMAP_TIMEOUT)
            break
        except OSError:
            if time.monotonic() > deadline:
                pytest.fail("the IMAP port did not open")
            time.sleep(2)
    try:
        client.login(user, secret)
    except imaplib.IMAP4.error:
        return False
    finally:
        client.shutdown()
    return True


def test_the_bootstrap_layout_is_what_dms_sees(provisioned: tuple[Stack, Path, bytes]) -> None:
    stack, _credentials, _certificate = provisioned
    for name in MANAGED_FILES:
        probe = f"cd / && test -f tmp/docker-mailserver/{name} && test -L tmp/docker-mailserver/{name}"
        assert stack.run_in_dms("sh", "-c", probe).returncode == 0
    listed = stack.run_in_dms("setup", "email", "list").stdout
    assert POSTMASTER in listed


def test_the_postmaster_signs_in_over_imap_with_the_generated_password_only(
    provisioned: tuple[Stack, Path, bytes],
) -> None:
    stack, credentials, certificate = provisioned
    stored = json.loads(credentials.read_text())
    assert stored["username"] == POSTMASTER
    assert _imap_login(stack.address, certificate, POSTMASTER, stored["password"])
    assert not _imap_login(stack.address, certificate, POSTMASTER, stored["password"] + "-wrong")


def test_the_adapter_lists_the_postmaster_and_a_new_mailbox_reaches_dms(
    provisioned: tuple[Stack, Path, bytes], database: Database, keyring: KeyRing
) -> None:
    stack, _credentials, certificate = provisioned
    adapter = _adapter(stack, database, keyring)
    assert POSTMASTER in [mailbox.address for mailbox in _ok(adapter, database, "list-mailboxes")]
    address = f"first@{DOMAIN}"
    _ok(adapter, database, "create-mailbox", address=address, password_hash=_hash(LOGIN_A))
    stack.wait_for(lambda: address in stack.run_in_dms("setup", "email", "list").stdout, "the new mailbox")
    stack.wait_for(
        lambda: stack.run_in_dms("doveadm", "auth", "test", address, LOGIN_A).returncode == 0, "a working login"
    )
    assert _imap_login(stack.address, certificate, address, LOGIN_A)
    assert sorted(m.address for m in _ok(adapter, database, "list-mailboxes")) == sorted([POSTMASTER, address])


def test_an_adopted_installation_is_seen_by_dms_and_the_adapter_and_takes_changes(
    adopted: tuple[Stack, Path, bytes], database: Database, keyring: KeyRing
) -> None:
    stack, credentials, certificate = adopted
    assert POSTMASTER in stack.run_in_dms("setup", "email", "list").stdout
    assert _imap_login(stack.address, certificate, POSTMASTER, json.loads(credentials.read_text())["password"])
    adapter = _adapter(stack, database, keyring)
    assert POSTMASTER in [mailbox.address for mailbox in _ok(adapter, database, "list-mailboxes")]
    address = f"adopted@{DOMAIN}"
    _ok(adapter, database, "create-mailbox", address=address, password_hash=_hash(LOGIN_A))
    stack.wait_for(
        lambda: stack.run_in_dms("doveadm", "auth", "test", address, LOGIN_A).returncode == 0, "a working login"
    )
