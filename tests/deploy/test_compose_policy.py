#!/usr/bin/env python3
#
# tests/deploy/test_compose_policy.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Policy checks over docker/docker-compose.yml: one container of the unified image (ADR-005, task 49.3)."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.adapters.v17.start_set import TLS_MOUNT, value_file_pointers
from app.adapters.version_declaration import SHIPPED_RELEASE

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "docker" / "docker-compose.yml"
# Git-ignored maintainer stacks: checked only where the file exists, so a missing one means parity was not checked.
DEV_COMPOSE_FILES = [
    path
    for path in (ROOT / "docker" / "docker-compose-dev.yml", ROOT / "docker" / "docker-compose-dev-local.yml")
    if path.is_file()
]
DOCKERFILE = ROOT / "docker" / "Dockerfile"
SERVICE = "dms-manager"
DMS_CONFIG_MOUNT = "/".join(("", "tmp", "docker-mailserver"))
DMS_MANAGED_MOUNT = f"{DMS_CONFIG_MOUNT}/managed"
MAIL_PORTS = {"25", "465", "587", "993", "995", "4190"}
MEASURED_CAPABILITIES = {"CHOWN", "DAC_OVERRIDE", "SETUID", "SETGID", "SETPCAP", "KILL", "FOWNER"}
CONTROLLER_PORT = "11334"
# Locations the image does not fix: Compose supplies them next to the mounts they name.
REQUIRED_ENVIRONMENT = {
    "DMS_MANAGER_DMS_HOST": "127.0.0.1",
    "DMS_MANAGER_DMS_CONFIG_DIR": DMS_CONFIG_MOUNT,
    "DMS_MANAGER_LOG_ACCESS_DIR": "/var/log/mail",
    "DMS_MANAGER_DMS_LOG_DIR": "/var/log/mail",
    "DMS_MANAGER_DMS_TLS_DIR": TLS_MOUNT,
    "DMS_MANAGER_SHOWQ_SOCKET": "/var/mail-state/spool-postfix/public/showq",
}
REMOVED_SETTINGS = (
    "DMS_HOSTNAME",
    "DMS_SSL_TYPE",
    "DMS_MANAGER_BOOTSTRAP",
    "DMS_MANAGER_DMS_VERSION",
    "DMS_MANAGER_DMS_IMAGE_DIGEST",
    "dms-bootstrap",
    "dms.env",
    "dms-prepare",
    "group_add",
    "depends_on",
)
DIGEST_PIN = re.compile(r"^[^:@]+@sha256:[0-9a-f]{64}$")


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def service(compose: dict[str, Any]) -> dict[str, Any]:
    return compose["services"][SERVICE]


@pytest.fixture(scope="module")
def dockerfile() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def _mounts(service: dict[str, Any]) -> dict[str, tuple[str, list[str]]]:
    """Container path -> (host path, options) of every mount."""
    result: dict[str, tuple[str, list[str]]] = {}
    for entry in service.get("volumes", []):
        host, target, *options = str(entry).split(":")
        result[target] = (host, options)
    return result


def _published(service: dict[str, Any]) -> dict[str, str]:
    """Container port -> the published entry; the entries are the short `[host-ip:]host:container` form."""
    return {str(entry).split(":")[-1]: str(entry) for entry in service.get("ports", [])}


def test_the_stack_is_one_container_without_job_pointers_or_dependencies(
    compose: dict[str, Any], service: dict[str, Any]
) -> None:
    assert list(compose["services"]) == [SERVICE]
    text = COMPOSE.read_text(encoding="utf-8")
    for removed in REMOVED_SETTINGS:
        assert removed not in text, f"{removed} belongs to the removed two-container model or to the wizard"
    assert "__FILE" not in text, "the image sets the start value pointers, not Compose"
    assert "profiles" not in service
    assert not [name for name, spec in compose.get("networks", {}).items() if (spec or {}).get("external")]


def test_the_manager_port_is_published_on_loopback_only_because_the_image_binds_all_interfaces(
    service: dict[str, Any], dockerfile: str
) -> None:
    assert "DMS_MANAGER_HOST=0.0.0.0" in dockerfile
    assert _published(service)["8000"] == "127.0.0.1:8000:8000"


def test_only_the_manager_loopback_port_and_the_mail_ports_are_published(service: dict[str, Any]) -> None:
    published = _published(service)
    assert set(published) == {"8000", *MAIL_PORTS}
    assert CONTROLLER_PORT not in published
    assert all(published[port] == f"{port}:{port}" for port in MAIL_PORTS)


def test_the_locations_the_image_does_not_fix_are_supplied_and_the_image_fixes_the_rest(
    service: dict[str, Any], dockerfile: str
) -> None:
    environment = service["environment"]
    assert {name: environment[name] for name in REQUIRED_ENVIRONMENT} == REQUIRED_ENVIRONMENT
    assert set(environment) - set(REQUIRED_ENVIRONMENT) == {
        "DMS_MANAGER_TRUSTED_PROXIES",
        "DMS_MANAGER_ALLOWED_ORIGINS",
    }
    # Operator-facing proxy settings stay optional and empty by default.
    assert environment["DMS_MANAGER_TRUSTED_PROXIES"] == "${DMS_MANAGER_TRUSTED_PROXIES:-}"
    assert environment["DMS_MANAGER_ALLOWED_ORIGINS"] == "${DMS_MANAGER_ALLOWED_ORIGINS:-}"
    image = dict(re.findall(r"(DMS_MANAGER_(?:SECRETS_DIR|DMS_MANAGED_DIR))=(\S+)", dockerfile))
    assert image == {
        "DMS_MANAGER_SECRETS_DIR": "/srv/manager-secrets",
        "DMS_MANAGER_DMS_MANAGED_DIR": DMS_MANAGED_MOUNT,
    }


def test_the_image_hands_dms_exactly_the_adapter_pointers_and_compose_none(
    service: dict[str, Any], dockerfile: str
) -> None:
    pointers = dict(re.findall(r"\b([A-Z0-9_]+__FILE)=(\S+)", dockerfile))
    assert pointers == value_file_pointers()
    assert not [name for name in service["environment"] if name.endswith("__FILE")]
    # Each pointer leads into the managed mount, which holds the executor's active start directory.
    assert _mounts(service)[DMS_MANAGED_MOUNT] == ("./mailserver/managed", [])
    assert all(value.startswith(f"{DMS_MANAGED_MOUNT}/start/") for value in pointers.values())


def test_every_dms_directory_has_one_mount_that_dms_and_the_manager_share(service: dict[str, Any]) -> None:
    mounts = _mounts(service)
    assert mounts[DMS_CONFIG_MOUNT] == ("./mailserver/config", [])
    assert mounts[TLS_MOUNT] == ("./mailserver/certs", [])
    hosts = [host for host, _ in mounts.values()]
    assert len(hosts) == len(set(hosts)), "a host directory is mounted twice"
    assert mounts["/var/log/mail"] == ("./mailserver/logs", [])
    assert mounts["/var/mail-state"][0] == "./mailserver/state"
    assert mounts["/var/mail"][0] == "./mailserver/mail"
    assert mounts["/srv/manager-secrets"] == ("./manager/secrets", [])
    assert mounts["/var/lib/dms-manager"] == ("./manager/data", [])
    assert mounts["/var/backups/dms-manager"] == ("./manager/backups", [])


def test_every_mount_is_a_bind_next_to_the_compose_file_and_only_the_host_name_file_leaves_it(
    compose: dict[str, Any], service: dict[str, Any]
) -> None:
    assert "volumes" not in compose, "no named volume is declared"
    for target, (host, options) in _mounts(service).items():
        if host == "/etc/hostname":
            assert (target, options) == ("/srv/host-hostname", ["ro"])
        else:
            assert host.startswith(("./mailserver/", "./manager/")), target
    assert not [target for target in _mounts(service) if target.startswith("/etc/") and "dms-certs" not in target]


def test_the_container_gains_no_host_privileges_and_mounts_no_docker_socket(service: dict[str, Any]) -> None:
    assert service.get("cap_drop") == ["ALL"]
    assert set(service.get("cap_add", [])) == MEASURED_CAPABILITIES
    assert len(service["cap_add"]) == len(MEASURED_CAPABILITIES)
    assert "docker.sock" not in str(service.get("volumes", [])) + str(service.get("environment", ""))
    for key in ("privileged", "devices", "pid", "network_mode", "ipc", "userns_mode"):
        assert key not in service, key
    assert not [name for name in service.get("security_opt", []) if "unconfined" in name]
    # Non-root sendmail needs the setgid postdrop; the manager process gets NoNewPrivs from setpriv instead.
    assert not [name for name in service.get("security_opt", []) if "no-new-privileges" in name]


def test_no_service_needs_a_domain_hostname_or_key_variable(service: dict[str, Any]) -> None:
    assert not re.findall(r"\$\{[A-Z_]+:\?[^}]*\}", yaml.safe_dump(service))
    assert "hostname" not in service
    text = COMPOSE.read_text(encoding="utf-8")
    assert not re.search(
        r"^\s*(SSL_TYPE|SSL_CERT_PATH|SSL_KEY_PATH|POSTMASTER_ADDRESS|ENABLE_\w+|RSPAMD_\w+)\s*:", text, re.MULTILINE
    )
    assert "KEY_FILE" not in text


def test_the_image_is_the_unified_image_and_the_health_check_asks_the_manager(service: dict[str, Any]) -> None:
    assert service["image"].startswith("docker.cirrio.de/dms-manager:")
    assert "build" not in service
    command = " ".join(str(part) for part in service["healthcheck"]["test"])
    assert "http://127.0.0.1:8000/health" in command
    assert service["restart"] == "unless-stopped"


def test_the_dockerfile_is_built_on_the_digest_pinned_dms_release(dockerfile: str) -> None:
    assert re.search(r"^ARG PYTHON_IMAGE=python:3\.14\.\d+-slim@sha256:[0-9a-f]{64}$", dockerfile, re.MULTILINE)
    stages = re.findall(r"^FROM (\S+)(?: AS (\S+))?$", dockerfile, re.MULTILINE)
    # The final stage is the digest-pinned DMS image, which the project does not upgrade itself.
    assert stages == [("scratch", "wheels"), ("${PYTHON_IMAGE}", "manager-build"), ("${DMS_IMAGE}", "")]
    assert len(re.findall(r"RUN apt-get update\s*&&\s*apt-get upgrade -y", dockerfile)) == 1
    assert DIGEST_PIN.match(re.search(r"^ARG DMS_IMAGE=(\S+)$", dockerfile, re.MULTILINE).group(1))
    repository, digest = SHIPPED_RELEASE.reference.split("@")
    assert f"ARG DMS_IMAGE={repository.rsplit(':', 1)[0]}@{digest}\n" in dockerfile


def test_build_credentials_are_limited_to_the_private_git_repository(tmp_path: Path) -> None:
    # Only the wheels build holds the token; the image build has no git, compiler or secret.
    image = DOCKERFILE.read_text(encoding="utf-8")
    assert (
        "release_token" not in image
        and "python_libraries_token" not in image
        and "apt-get install --yes --no-install-recommends git" not in image
    )
    dockerfile = (DOCKERFILE.parent / "Dockerfile.wheels").read_text(encoding="utf-8")

    def config_value(name: str) -> str:
        match = re.search(rf"(?<!\S){re.escape(name)}=([^ \t\\]+)", dockerfile)
        assert match is not None, f"missing {name} in the Dockerfile credential configuration"
        return match.group(1)

    helper_key = config_value("GIT_CONFIG_KEY_0")
    path_key = config_value("GIT_CONFIG_KEY_1")
    use_path = config_value("GIT_CONFIG_VALUE_1")
    assert helper_key == "credential.https://github.com/Gill-Bates/python-libraries.git.helper"
    assert path_key == "credential.useHttpPath"
    assert use_path == "true"
    assert config_value("GIT_CONFIG_COUNT") == "2"

    credential = "synthetic-build-token"
    secret = tmp_path / "release-token"
    secret.write_text(credential, encoding="utf-8")
    match = re.search(r"GIT_CONFIG_VALUE_0='([^']+)'", dockerfile)
    assert match is not None
    helper = match.group(1).replace("/run/secrets/python_libraries_token", shlex.quote(str(secret)))
    environment = {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": helper_key,
        "GIT_CONFIG_VALUE_0": helper,
        "GIT_CONFIG_KEY_1": path_key,
        "GIT_CONFIG_VALUE_1": use_path,
    }
    for host, repository, allowed in (
        ("github.com", "Gill-Bates/python-libraries.git", True),
        ("github.com", "another-owner/another-repository.git", False),
        ("example.invalid", "Gill-Bates/python-libraries.git", False),
    ):
        result = subprocess.run(
            ["/usr/bin/git", "credential", "fill"],
            input=f"protocol=https\nhost={host}\npath={repository}\n\n",
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        assert (f"password={credential}" in result.stdout.splitlines()) is allowed
        assert (result.returncode == 0) is allowed


def test_the_host_data_directories_are_never_committed() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {"/docker/mailserver/", "/docker/manager/"} <= set(ignored)


def test_the_nosymfollow_host_mount_is_documented_as_optional_hardening_and_not_required_by_compose() -> None:
    guide = (ROOT / "docs" / "getting-started" / "installation.md").read_text(encoding="utf-8")
    assert "Optional security hardening" in guide
    assert "nosymfollow" in guide.split("Optional security hardening", 1)[1]
    assert "nosymfollow" not in COMPOSE.read_text(encoding="utf-8"), "no mount option Compose cannot express"


def _compose_exit_code(arguments: list[str], log: Path) -> int:
    actions = [
        (os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0),
        (os.POSIX_SPAWN_OPEN, 2, str(log), os.O_WRONLY | os.O_CREAT, 0o600),
    ]
    pid = os.posix_spawn(arguments[0], arguments, {"PATH": "/usr/bin:/bin"}, file_actions=actions)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def test_compose_validates_without_any_variable_set(tmp_path: Path) -> None:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker is not installed")
    log = tmp_path / "compose.log"
    if _compose_exit_code([docker, "compose", "version"], log) != 0:
        pytest.skip("the docker compose plugin is not available")
    assert _compose_exit_code([docker, "compose", "-f", str(COMPOSE), "config", "-q"], log) == 0, log.read_text()


@pytest.fixture(params=DEV_COMPOSE_FILES, ids=lambda path: path.name)
def dev_compose(request: pytest.FixtureRequest) -> tuple[Path, dict[str, Any]]:
    return request.param, yaml.safe_load(request.param.read_text(encoding="utf-8"))


def test_a_dev_stack_is_one_container_with_the_security_rules_of_the_shipped_file(
    dev_compose: tuple[Path, dict[str, Any]], service: dict[str, Any]
) -> None:
    path, stack = dev_compose
    assert list(stack["services"]) == [SERVICE]
    dev = stack["services"][SERVICE]
    text = path.read_text(encoding="utf-8")
    for removed in REMOVED_SETTINGS:
        assert removed not in text, removed
    assert "__FILE" not in text
    for key in ("privileged", "devices", "pid", "network_mode", "ipc", "userns_mode", "profiles"):
        assert key not in dev, key
    assert "docker.sock" not in str(dev.get("volumes", []))
    # The same capability set as the shipped file: both declare the same capability sets.
    assert dev.get("cap_drop") == service.get("cap_drop")
    assert set(dev.get("cap_add", [])) == set(service.get("cap_add", []))
    assert dev.get("security_opt") == service.get("security_opt")
    assert dev.get("read_only") == service.get("read_only")


def test_a_dev_stack_mounts_what_the_shipped_file_mounts_and_publishes_no_controller_or_open_manager_port(
    dev_compose: tuple[Path, dict[str, Any]], service: dict[str, Any]
) -> None:
    dev = dev_compose[1]["services"][SERVICE]
    assert set(_mounts(dev)) == set(_mounts(service))
    assert {target: options for target, (_, options) in _mounts(dev).items()} == {
        target: options for target, (_, options) in _mounts(service).items()
    }
    published = _published(dev)
    assert CONTROLLER_PORT not in published
    assert set(published) <= {"8000", *MAIL_PORTS}
    if "8000" in published:
        assert published["8000"].startswith("127.0.0.1:")
    environment = dev["environment"]
    assert {name: environment[name] for name in REQUIRED_ENVIRONMENT} == REQUIRED_ENVIRONMENT
    assert not [name for name in environment if name.endswith("__FILE") or name.startswith(("ENABLE_", "SSL_"))]
    command = " ".join(str(part) for part in dev["healthcheck"]["test"])
    assert "http://127.0.0.1:8000/health" in command


def test_a_dev_stack_validates_without_any_variable_set(
    dev_compose: tuple[Path, dict[str, Any]], tmp_path: Path
) -> None:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker is not installed")
    log = tmp_path / "compose.log"
    if _compose_exit_code([docker, "compose", "version"], log) != 0:
        pytest.skip("the docker compose plugin is not available")
    assert _compose_exit_code([docker, "compose", "-f", str(dev_compose[0]), "config", "-q"], log) == 0, log.read_text()
