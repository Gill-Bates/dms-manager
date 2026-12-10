#!/usr/bin/env python3
#
# tests/deploy/test_compose_policy.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Policy checks over docker/docker-compose.yml (Requirements 3.1, 3.5, 3.6, 30.4, 34.6, 34.8)."""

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

from app.adapters.v17.start_set import START_SET_FILE, TLS_MOUNT, value_file_pointers
from app.adapters.version_declaration import SHIPPED_RELEASE
from app.config.runtime_defaults import HOST_HOSTNAME_FILE_ENV, MANAGED_DIR_ENV, PRODUCTIVE_DEFAULTS

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "docker" / "docker-compose.yml"
DEV_COMPOSE = ROOT / "docker" / "docker-compose-dev.yml"
DEV_LOCAL_COMPOSE = ROOT / "docker" / "docker-compose-dev-local.yml"
DATA = "."
DMS_CONFIG_MOUNT = "/".join(("", "tmp", "docker-mailserver"))
DMS_MANAGED_MOUNT = f"{DMS_CONFIG_MOUNT}/managed"
DOCKERFILE = ROOT / "docker" / "Dockerfile"
HTTP_PORTS = {"80", "443", "8000", "8443"}
MAIL_PORTS = {"25", "465", "587", "993"}
CONTROLLER_PORT = "11334"
OFFICIAL_DMS_IMAGE = "ghcr.io/docker-mailserver/docker-mailserver"
DIGEST_PIN = re.compile(r"^[^:@]+:\d+(\.\d+)*@sha256:[0-9a-f]{64}$")
MANAGER_WRITABLE = {
    "/var/lib/dms-manager",
    "/var/backups/dms-manager",
    "/srv/dms-managed",
    "/srv/dms-tls",
}
SECRETS_MOUNT = "/srv/manager-secrets"
JOB_LOG_MOUNT = "/srv/dms-logs"
HOST_HOSTNAME_MOUNT = PRODUCTIVE_DEFAULTS[HOST_HOSTNAME_FILE_ENV]
REMOVED_SETTINGS = (
    "DMS_HOSTNAME",
    "DMS_SSL_TYPE",
    "DMS_MANAGER_BOOTSTRAP",
    "DMS_MANAGER_DMS_VERSION",
    "DMS_MANAGER_DMS_IMAGE_DIGEST",
    "dms-bootstrap",
    "dms.env",
)


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def services(compose: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return compose["services"]


@pytest.fixture(scope="module")
def manager(services: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return services["manager"]


@pytest.fixture(scope="module")
def dms(services: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return services["mailserver"]


def _mounts(service: dict[str, Any]) -> dict[str, tuple[str, list[str]]]:
    """Container path -> (host path, options) of every mount of a service."""
    result: dict[str, tuple[str, list[str]]] = {}
    for entry in service.get("volumes", []):
        host, target, *options = str(entry).split(":")
        result[target] = (host, options)
    return result


def _host(service: dict[str, Any], target: str) -> str:
    return _mounts(service)[target][0]


def _container_port(entry: Any) -> str:
    """Container-side port of a short or long port syntax entry."""
    if isinstance(entry, dict):
        return str(entry["target"])
    return str(entry).split("/")[0].split(":")[-1]


def _published(service: dict[str, Any]) -> set[str]:
    return {_container_port(entry) for entry in service.get("ports", [])}


def _host_bindings(service: dict[str, Any]) -> list[str]:
    return [str(entry) for entry in service.get("ports", [])]


def _required_interpolations(service: dict[str, Any]) -> list[str]:
    """Every `${VAR:?...}` of a service: Compose would stop the stack on an unset variable."""
    return re.findall(r"\$\{[A-Z_]+:\?[^}]*\}", yaml.safe_dump(service))


def test_stack_has_two_long_running_containers_and_one_one_shot_job(services: dict[str, dict[str, Any]]) -> None:
    assert set(services) == {"manager", "mailserver", "dms-prepare"}
    long_running = {name for name, service in services.items() if service.get("restart") != "no"}
    assert long_running == {"manager", "mailserver"}


def test_the_prepare_job_is_one_shot_without_network_ports_or_extra_privileges(
    services: dict[str, dict[str, Any]],
) -> None:
    job = services["dms-prepare"]
    assert job["restart"] == "no"
    assert job["network_mode"] == "none"
    assert "ports" not in job
    assert [str(cap).upper() for cap in job["cap_drop"]] == ["ALL"]
    # Requirement 34.6: only this short-lived job holds CAP_CHOWN, to hand the manager directories over.
    assert [str(cap).upper() for cap in job["cap_add"]] == ["CHOWN"]
    assert "no-new-privileges:true" in job["security_opt"]
    assert job["read_only"] is True
    assert job["command"] == ["python", "-m", "app.provisioning", "prepare"]
    assert "environment" not in job


def test_a_bare_compose_up_starts_everything_without_profile_or_dependency_on_dms(
    services: dict[str, dict[str, Any]],
) -> None:
    done = {"condition": "service_completed_successfully"}
    assert not [name for name, service in services.items() if "profiles" in service]
    assert "depends_on" not in services["dms-prepare"]
    assert services["manager"]["depends_on"] == {"dms-prepare": done}
    assert "depends_on" not in services["mailserver"]
    assert services["mailserver"]["restart"] == "always"


def test_no_service_needs_a_domain_hostname_or_key_variable(services: dict[str, dict[str, Any]]) -> None:
    for name, service in services.items():
        assert not _required_interpolations(service), f"{name} would stop the stack on an unset variable"


def test_the_image_fixes_the_secrets_and_managed_directories() -> None:
    # Compose lists neither: the image is only run through Compose, where both locations are mounted.
    text = DOCKERFILE.read_text(encoding="utf-8")
    image = dict(re.findall(r"(DMS_MANAGER_(?:SECRETS_DIR|DMS_MANAGED_DIR))=(\S+)", text))
    assert image == {
        "DMS_MANAGER_SECRETS_DIR": "/srv/manager-secrets",
        "DMS_MANAGER_DMS_MANAGED_DIR": "/srv/dms-managed",
    }


def test_the_dockerfile_pins_python_314_and_upgrades_apt_in_the_build_stage() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    stages = re.findall(r"^FROM (\S+)(?: AS (\S+))?$", dockerfile, re.MULTILINE)
    assert re.search(r"^ARG PYTHON_IMAGE=python:3\.14\.\d+-slim@sha256:[0-9a-f]{64}$", dockerfile, re.MULTILINE)
    # The final stage is the digest-pinned DMS image, which the project does not upgrade itself.
    assert stages == [("${PYTHON_IMAGE}", "manager-build"), ("${DMS_IMAGE}", "")]
    assert len(re.findall(r"RUN apt-get update\s*&&\s*apt-get upgrade -y", dockerfile)) == 1


def test_build_credentials_are_limited_to_the_private_git_repository(tmp_path: Path) -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")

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
    helper = match.group(1).replace("/run/secrets/release_token", shlex.quote(str(secret)))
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


def test_hostname_domain_tls_and_dms_release_are_not_compose_settings() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    for removed in REMOVED_SETTINGS:
        assert removed not in text, f"{removed} must come from the wizard or the release metadata"
    assert "hostname" not in yaml.safe_load(text)["services"]["mailserver"]
    manager = yaml.safe_load(text)["services"]["manager"]["environment"]
    # Operator-facing proxy settings stay optional and empty by default.
    assert manager["DMS_MANAGER_TRUSTED_PROXIES"] == "${DMS_MANAGER_TRUSTED_PROXIES:-}"
    assert manager["DMS_MANAGER_ALLOWED_ORIGINS"] == "${DMS_MANAGER_ALLOWED_ORIGINS:-}"


def test_the_manager_writes_exactly_the_mounts_the_start_writer_needs(
    services: dict[str, dict[str, Any]],
) -> None:
    mounts = {name: _mounts(service) for name, service in services.items()}
    manager = mounts["manager"]
    assert {target for target, (_, options) in manager.items() if "ro" not in options} == MANAGER_WRITABLE
    # No manager flow writes the secrets directory any more (dms-prepare generates keys and the quota master
    # credential), so the manager mount is read-only while the job keeps its own write access.
    assert manager[SECRETS_MOUNT][1] == ["ro"]
    assert _mounts(services["dms-prepare"])[SECRETS_MOUNT][1] == []
    # The config root stays read-only for the manager: the job links the managed files, the manager never edits it.
    assert manager["/srv/dms-config"][1] == ["ro"]
    assert manager["/var/log/mail"][1] == ["ro"]
    # Model M2b: the managed directory is writable for the manager and read-only for DMS.
    assert mounts["mailserver"][DMS_MANAGED_MOUNT][1] == ["ro"]
    assert mounts["mailserver"]["/etc/dms-certs"][1] == ["ro"]
    assert "/srv/manager-secrets" not in mounts["mailserver"]


def test_the_tls_and_config_directories_are_application_defaults_shared_with_dms(
    manager: dict[str, Any], dms: dict[str, Any]
) -> None:
    environment = manager["environment"]
    # The internal paths are application defaults (app/config/runtime_defaults.py); the image fixes the directory.
    assert not (set(PRODUCTIVE_DEFAULTS) | {MANAGED_DIR_ENV}) & set(environment)
    assert PRODUCTIVE_DEFAULTS["DMS_MANAGER_DMS_TLS_DIR"] == "/srv/dms-tls"
    assert PRODUCTIVE_DEFAULTS["DMS_MANAGER_DMS_CONFIG_DIR"] == "/srv/dms-config"
    assert _host(dms, DMS_MANAGED_MOUNT) == _host(manager, "/srv/dms-managed")
    assert _host(dms, "/etc/dms-certs") == _host(manager, "/srv/dms-tls")


def test_every_mount_is_a_bind_next_to_the_compose_file_and_no_volume_is_declared(
    compose: dict[str, Any], services: dict[str, dict[str, Any]]
) -> None:
    assert "volumes" not in compose
    for name, service in services.items():
        for target, (host, _) in _mounts(service).items():
            if (name, target) == ("manager", HOST_HOSTNAME_MOUNT):
                continue
            assert host.startswith(f"{DATA}/"), f"{name}: {target} is not a bind mount next to the compose file"
        assert not [t for t in service.get("tmpfs", []) if str(t).startswith("/srv")], name


def test_only_the_manager_mounts_the_host_name_file_read_only_and_nothing_else_of_etc(
    services: dict[str, dict[str, Any]],
) -> None:
    assert _mounts(services["manager"])[HOST_HOSTNAME_MOUNT] == ("/etc/hostname", ["ro"])
    for name, service in services.items():
        hosts = [host for host, _ in _mounts(service).values() if host.startswith("/")]
        assert hosts == (["/etc/hostname"] if name == "manager" else []), name
    assert HOST_HOSTNAME_FILE_ENV not in services["manager"]["environment"]


def test_the_host_data_directories_are_never_committed() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {"/docker/mailserver/", "/docker/manager/"} <= set(ignored)


def test_the_mailserver_and_manager_share_the_host_directories_of_the_job(
    services: dict[str, dict[str, Any]],
) -> None:
    job = services["dms-prepare"]
    pairs = [
        (services["manager"], "/srv/dms-config"),
        (services["manager"], "/srv/dms-managed"),
        (services["manager"], "/srv/dms-tls"),
        (services["manager"], "/srv/manager-secrets"),
        (services["manager"], "/var/lib/dms-manager"),
        (services["manager"], "/var/backups/dms-manager"),
        (services["mailserver"], DMS_CONFIG_MOUNT),
        (services["mailserver"], DMS_MANAGED_MOUNT),
        (services["mailserver"], "/etc/dms-certs"),
    ]
    job_hosts = {_host(job, t) for t in _mounts(job)}
    for service, target in pairs:
        assert _host(service, target) in job_hosts, target
    assert _host(job, "/srv/dms-managed") == _host(services["mailserver"], DMS_MANAGED_MOUNT)
    assert _host(services["manager"], "/var/log/mail") == _host(services["mailserver"], "/var/log/mail")


def test_the_prepare_job_hands_over_the_manager_directories_and_links_the_config_root(
    services: dict[str, dict[str, Any]],
) -> None:
    mounts = _mounts(services["dms-prepare"])
    assert mounts.keys() == {"/srv/dms-config", SECRETS_MOUNT, JOB_LOG_MOUNT, *MANAGER_WRITABLE}
    assert all(not options for _, options in mounts.values())
    # The job grants the manager read access on the host directory DMS writes its logs to.
    assert _host(services["dms-prepare"], JOB_LOG_MOUNT) == _host(services["mailserver"], "/var/log/mail")
    manager = _mounts(services["manager"])
    for target in MANAGER_WRITABLE:
        assert mounts[target] == manager[target], target


GATE_DIR = ROOT / "tools" / "integration-gate"
JOB_HARDENING = (
    "user",
    "restart",
    "read_only",
    "network_mode",
    "cap_drop",
    "cap_add",
    "security_opt",
    "pids_limit",
    "tmpfs",
    "command",
)


def test_the_gate_log_job_runs_the_production_job_hardening_and_the_real_command(
    services: dict[str, dict[str, Any]],
) -> None:
    overlay = yaml.safe_load((GATE_DIR / "compose.log-prepared.yaml").read_text(encoding="utf-8"))["services"]
    job, production = overlay["log-prepare"], services["dms-prepare"]
    assert {key: job[key] for key in JOB_HARDENING} == {key: production[key] for key in JOB_HARDENING}
    assert set(_mounts(job)) == set(_mounts(production))
    # The same host directory serves the job, DMS and the reader, as in production.
    log_host = _host(job, JOB_LOG_MOUNT)
    assert _host(overlay["dms"], "/var/log/mail") == log_host == _host(overlay["runner"], "/logs")
    assert overlay["dms"]["depends_on"]["log-prepare"]["condition"] == "service_completed_successfully"
    assert overlay["runner"]["user"] == "10001:10001"
    assert "entrypoint" not in overlay["dms"]
    assert "command" not in overlay["dms"]


# The dev Compose files are Git-ignored and never exist in CI; their checks are only collected where a file exists.
if DEV_COMPOSE.is_file():

    def test_dev_compose_file_has_the_same_mount_layout() -> None:
        dev = yaml.safe_load(DEV_COMPOSE.read_text(encoding="utf-8"))
        prod = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
        assert "volumes" not in dev
        assert dev["services"].keys() == prod["services"].keys()
        for name in prod["services"]:
            assert _mounts(dev["services"][name]) == _mounts(prod["services"][name]), name
        assert dev["services"]["mailserver"]["environment"] == prod["services"]["mailserver"]["environment"]


def test_the_reference_stack_declares_no_external_network() -> None:
    reference = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert [name for name, spec in reference["networks"].items() if (spec or {}).get("external")] == []


# Dev-file checks run only where the Git-ignored file exists; a missing file is an evidence gap, not a pass.
if DEV_COMPOSE.is_file():

    def test_dev_stack_declares_its_external_network_and_keeps_management_private() -> None:
        dev = yaml.safe_load(DEV_COMPOSE.read_text(encoding="utf-8"))
        external = {name for name, spec in dev["networks"].items() if (spec or {}).get("external") is True}
        for name, service in dev["services"].items():
            joined = service.get("networks", [])
            assert set(joined) <= set(dev["networks"]), name
            assert not (set(joined) & external) or name in {"manager", "mailserver"}, name
        assert dev["networks"].get("management", {}).get("internal", True) is True
        assert CONTROLLER_PORT not in _published(dev["services"]["mailserver"])

    def test_dev_stack_pins_the_dms_version_tag_of_the_release_metadata() -> None:
        image = yaml.safe_load(DEV_COMPOSE.read_text(encoding="utf-8"))["services"]["mailserver"]["image"]
        assert image.split("@")[0] == SHIPPED_RELEASE.reference.split("@")[0]
        assert not image.endswith(":latest")


def test_no_service_gains_host_privileges_or_mounts_the_docker_socket(services: dict[str, dict[str, Any]]) -> None:
    for name, service in services.items():
        mounts = [str(volume) for volume in service.get("volumes", [])]
        assert not any("docker.sock" in mount for mount in mounts), name
        assert "docker.sock" not in str(service.get("environment", "")), name
        assert not service.get("privileged", False), name
        assert service.get("pid") != "host", name
        assert service.get("network_mode") != "host", name
        if name != "dms-prepare":
            assert "cap_add" not in service, name


def test_dms_image_is_official_not_built_and_pinned_to_the_release_metadata(dms: dict[str, Any]) -> None:
    image = dms["image"]
    assert image.startswith(f"{OFFICIAL_DMS_IMAGE}:")
    assert DIGEST_PIN.match(image), "version and digest pin required"
    assert ":latest" not in image
    assert "build" not in dms
    assert image == SHIPPED_RELEASE.reference


def test_the_nosymfollow_host_mount_is_documented_as_optional_hardening_and_not_required_by_compose() -> None:
    guide = (ROOT / "docs" / "first-start.md").read_text(encoding="utf-8")
    assert "Optional security hardening" in guide
    assert "nosymfollow" in guide.split("Optional security hardening", 1)[1]
    assert "nosymfollow" not in COMPOSE.read_text(encoding="utf-8"), "no mount option Compose cannot express"


def test_dms_takes_its_settings_only_through_the_fixed_value_file_pointers(dms: dict[str, Any]) -> None:
    # Decision D1/D2: the manager writes one value file per setting; Compose carries only the pointers.
    assert dms["environment"] == value_file_pointers()
    assert "env_file" not in dms
    assert all(name.endswith("__FILE") for name in dms["environment"])
    assert not (ROOT / "docker" / "mailserver.env").exists()


def test_the_pointers_lead_into_the_managed_mount_and_the_adapter_names_the_certificate_files() -> None:
    for pointer in value_file_pointers().values():
        assert pointer.startswith(f"{DMS_MANAGED_MOUNT}/start/")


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


def test_no_service_names_a_dms_setting_other_than_through_a_pointer() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    assert not re.search(
        r"^\s*(SSL_TYPE|SSL_CERT_PATH|SSL_KEY_PATH|POSTMASTER_ADDRESS|ENABLE_\w+(?<!__FILE)|RSPAMD_\w+(?<!__FILE)|DEFAULT_RELAY_HOST|RELAY_\w+|PFLOGSUMM_\w+(?<!__FILE)|LOGWATCH_\w+(?<!__FILE)|REPORT_\w+(?<!__FILE)|LOGROTATE_\w+(?<!__FILE))\s*:",
        text,
        re.MULTILINE,
    )
    # Relay credentials are out of scope (E2): neither a variable nor a credential file appears in Compose.
    assert "postfix-sasl-password" not in text


def test_dms_keeps_the_official_start_chain_and_runs_no_manager_written_file(dms: dict[str, Any]) -> None:
    # Requirements 3.1, 3.5, 52.3: no entrypoint or command override and no start script.
    assert not {"entrypoint", "command", "privileged", "cap_add", "group_add"} & dms.keys()
    mount = _mounts(dms)[DMS_MANAGED_MOUNT]
    assert mount[1] == ["ro"], "the managed directory stays read-only for DMS (model M2b)"
    assert START_SET_FILE not in COMPOSE.read_text(encoding="utf-8")
    assert "./mailserver/state:/var/mail-state" in dms["volumes"]


def test_the_tls_mount_matches_the_path_the_adapter_names_in_the_start_set(dms: dict[str, Any]) -> None:
    assert TLS_MOUNT in _mounts(dms)


def test_manager_only_publishes_http(manager: dict[str, Any]) -> None:
    published = _published(manager)
    assert published
    assert published <= HTTP_PORTS
    assert not published & MAIL_PORTS


def test_only_the_dms_publishes_the_required_mail_ports(dms: dict[str, Any]) -> None:
    assert _published(dms) == MAIL_PORTS


def test_rspamd_controller_is_not_published(services: dict[str, dict[str, Any]]) -> None:
    for name, service in services.items():
        assert CONTROLLER_PORT not in _published(service), name
        assert not any(CONTROLLER_PORT in str(entry) for entry in service.get("expose", [])), name


def test_manager_http_port_is_published_on_loopback(manager: dict[str, Any]) -> None:
    assert all(binding.startswith("127.0.0.1:") for binding in _host_bindings(manager))


def test_dms_has_an_outbound_network_path(compose: dict[str, Any], dms: dict[str, Any]) -> None:
    networks = compose["networks"]
    outbound = [name for name in dms["networks"] if not (networks.get(name) or {}).get("internal", False)]
    assert outbound, "the DMS needs a non-internal network for outbound delivery and DNS"


def test_management_network_is_internal_and_joins_both_containers(
    compose: dict[str, Any], manager: dict[str, Any], dms: dict[str, Any]
) -> None:
    assert compose["networks"]["management"]["internal"] is True
    assert "management" in manager["networks"]
    assert "management" in dms["networks"]


def test_both_containers_have_healthchecks(manager: dict[str, Any], dms: dict[str, Any]) -> None:
    assert manager["healthcheck"]["test"]
    assert dms["healthcheck"]["test"]


def test_manager_uses_the_persistent_database_and_backup_mounts(manager: dict[str, Any]) -> None:
    # The image fixes both paths; an override in compose could move writes outside the mounts.
    assert not {"DMS_MANAGER_DATABASE", "DMS_MANAGER_BACKUP_DIR"} & set(manager["environment"])
    assert "env_file" not in manager
    image = dict(re.findall(r"(DMS_MANAGER_(?:DATABASE|BACKUP_DIR))=(\S+)", DOCKERFILE.read_text(encoding="utf-8")))
    assert image == {
        "DMS_MANAGER_DATABASE": "/var/lib/dms-manager/manager.sqlite",
        "DMS_MANAGER_BACKUP_DIR": "/var/backups/dms-manager",
    }
    mounts = [Path(target) for target in _mounts(manager)]
    assert any(Path(image["DMS_MANAGER_DATABASE"]).is_relative_to(mount) for mount in mounts)
    assert any(Path(image["DMS_MANAGER_BACKUP_DIR"]).is_relative_to(mount) for mount in mounts)


def test_the_manager_never_waits_for_the_dms(services: dict[str, dict[str, Any]]) -> None:
    assert "mailserver" not in services["manager"]["depends_on"]


POSTDROP_GID = "106"
# The whole DMS state directory is mounted, never a path below it: Docker would pre-create such a path as root
# and DMS would then skip building its spool skeleton there (maildrop chgrp/chmod errors at the first start).
DMS_STATE_HOST = "./mailserver/state"
QUEUE_PUBLIC_HOST = DMS_STATE_HOST
QUEUE_PUBLIC_TARGET = "/srv/dms-state"
QUEUE_SOCKET = f"{QUEUE_PUBLIC_TARGET}/spool-postfix/public/showq"
QUEUE_SOCKET_ENV = "DMS_MANAGER_SHOWQ_SOCKET"
QUEUE_PATH_HINTS = ("spool-postfix", "/var/spool", "mail-state", "mailserver/state")


@pytest.fixture(scope="module", params=["prod", *(["dev"] if DEV_COMPOSE.is_file() else [])])
def queue_stack(request: pytest.FixtureRequest) -> dict[str, dict[str, Any]]:
    path = COMPOSE if request.param == "prod" else DEV_COMPOSE
    return yaml.safe_load(path.read_text(encoding="utf-8"))["services"]


def test_manager_has_exactly_the_postdrop_group_and_a_read_only_public_directory_mount(
    queue_stack: dict[str, dict[str, Any]],
) -> None:
    manager = queue_stack["manager"]
    assert manager["group_add"] == [POSTDROP_GID]
    assert all(isinstance(group, str) for group in manager["group_add"])
    host, options = _mounts(manager)[QUEUE_PUBLIC_TARGET]
    assert host == QUEUE_PUBLIC_HOST
    assert options == ["ro"]
    queue_mounts = [m for m in manager["volumes"] if any(hint in str(m) for hint in QUEUE_PATH_HINTS)]
    assert len(queue_mounts) == 1
    assert not host.endswith("showq")
    assert manager["environment"].get(QUEUE_SOCKET_ENV, PRODUCTIVE_DEFAULTS[QUEUE_SOCKET_ENV]) == QUEUE_SOCKET


def test_manager_mounts_no_path_inside_the_dms_state_directory(queue_stack: dict[str, dict[str, Any]]) -> None:
    hosts = [host.rstrip("/") for host, _ in _mounts(queue_stack["manager"]).values()]
    assert [host for host in hosts if "mailserver/state/" in host] == []


def test_no_other_service_has_the_postdrop_group_or_the_public_directory(
    queue_stack: dict[str, dict[str, Any]],
) -> None:
    for name, service in queue_stack.items():
        if name == "manager":
            continue
        assert "group_add" not in service, name
        assert QUEUE_PUBLIC_TARGET not in _mounts(service), name
        assert QUEUE_SOCKET_ENV not in service.get("environment", {}), name
        if name != "mailserver":
            assert not any("spool-postfix" in str(m) for m in service.get("volumes", [])), name


def test_manager_drops_privileges_and_keeps_the_queue_mount_read_only(
    queue_stack: dict[str, dict[str, Any]],
) -> None:
    manager = queue_stack["manager"]
    assert [str(cap).upper() for cap in manager["cap_drop"]] == ["ALL"]
    assert not manager.get("cap_add")
    assert "no-new-privileges:true" in manager["security_opt"]
    assert manager["user"] == "10001:10001"
    assert manager["init"] is True
    assert manager["stop_grace_period"]
    assert not manager.get("privileged", False)
    assert "entrypoint" not in manager
    assert manager["read_only"] is True
    assert not any(str(m).startswith(("/var/spool", "/var/mail")) for m in manager["volumes"])
    assert not any("docker.sock" in str(m) for m in manager["volumes"])


if DEV_COMPOSE.is_file():

    def test_the_queue_access_is_identical_in_both_stacks() -> None:
        prod, dev = (
            yaml.safe_load(path.read_text(encoding="utf-8"))["services"]["manager"] for path in (COMPOSE, DEV_COMPOSE)
        )
        assert prod["group_add"] == dev["group_add"]
        assert _mounts(prod)[QUEUE_PUBLIC_TARGET] == _mounts(dev)[QUEUE_PUBLIC_TARGET]
        default = PRODUCTIVE_DEFAULTS[QUEUE_SOCKET_ENV]
        assert prod["environment"].get(QUEUE_SOCKET_ENV, default) == dev["environment"].get(QUEUE_SOCKET_ENV, default)
        assert prod["cap_drop"] == dev["cap_drop"]
        assert prod.get("cap_add") == dev.get("cap_add")


STACKS = {
    name: path
    for name, path in {"prod": COMPOSE, "dev": DEV_COMPOSE, "dev-local": DEV_LOCAL_COMPOSE}.items()
    if path.is_file()
}
DEPLOYMENT_SPECIFIC_ENV = {
    "DMS_MANAGER_SESSION_KEY",
    "DMS_MANAGER_BACKUP_KEY",
    "DMS_MANAGER_TRUSTED_PROXIES",
    "DMS_MANAGER_ALLOWED_ORIGINS",
    "DMS_MANAGER_LOG_LEVEL",
}
BOOTSTRAP_RELICS = ("dms-bootstrap", "dms.env", "env_file", "profiles:")


@pytest.fixture(params=sorted(STACKS))
def stack(request: pytest.FixtureRequest) -> dict[str, Any]:
    return yaml.safe_load(STACKS[request.param].read_text(encoding="utf-8"))


def test_every_stack_has_the_same_core_services_and_no_bootstrap_relic(stack: dict[str, Any]) -> None:
    services = stack["services"]
    assert set(services) == {"manager", "mailserver", "dms-prepare"}
    assert {name for name, service in services.items() if service.get("restart") != "no"} == {"manager", "mailserver"}
    assert services["dms-prepare"]["restart"] == "no"
    assert services["mailserver"]["restart"] == "always"
    assert services["manager"]["depends_on"] == {"dms-prepare": {"condition": "service_completed_successfully"}}
    assert "depends_on" not in services["mailserver"]
    assert not [name for name, service in services.items() if "profiles" in service or "env_file" in service]
    assert "hostname" not in services["mailserver"]
    assert "volumes" not in stack


def test_no_stack_file_mentions_the_removed_bootstrap_path(stack: dict[str, Any]) -> None:
    text = yaml.safe_dump(stack)
    assert [relic for relic in BOOTSTRAP_RELICS if relic in text] == []


def test_every_stack_hands_dms_exactly_the_adapter_pointers(stack: dict[str, Any]) -> None:
    dms = stack["services"]["mailserver"]
    assert dms["environment"] == value_file_pointers()
    assert not {"entrypoint", "command", "privileged", "cap_add", "group_add"} & dms.keys()


def test_every_stack_keeps_the_security_and_mount_contracts(stack: dict[str, Any]) -> None:
    services = stack["services"]
    for name, service in services.items():
        assert not any("docker.sock" in str(volume) for volume in service.get("volumes", [])), name
        assert not service.get("privileged", False), name
        assert service.get("network_mode") != "host", name
    manager, job, dms = services["manager"], services["dms-prepare"], services["mailserver"]
    for service in (manager, job):
        assert [str(cap).upper() for cap in service["cap_drop"]] == ["ALL"]
        assert "no-new-privileges:true" in service["security_opt"]
        assert service["read_only"] is True
    assert "cap_add" not in manager
    assert [str(cap).upper() for cap in job["cap_add"]] == ["CHOWN"]
    assert job["network_mode"] == "none"
    manager_mounts, job_mounts, dms_mounts = _mounts(manager), _mounts(job), _mounts(dms)
    assert manager_mounts["/srv/dms-config"][1] == ["ro"]
    assert manager_mounts[SECRETS_MOUNT][1] == ["ro"]
    assert {target for target, (_, options) in manager_mounts.items() if "ro" not in options} == MANAGER_WRITABLE
    assert job_mounts["/srv/dms-config"][1] == []
    assert dms_mounts[DMS_MANAGED_MOUNT][1] == ["ro"]
    assert SECRETS_MOUNT not in dms_mounts
    assert dms_mounts[DMS_MANAGED_MOUNT][0] == manager_mounts["/srv/dms-managed"][0]
    assert dms_mounts["/etc/dms-certs"][0] == manager_mounts["/srv/dms-tls"][0]
    assert CONTROLLER_PORT not in _published(dms)
    assert _published(dms) == MAIL_PORTS


def test_every_stack_uses_the_same_functional_defaults_as_the_reference(stack: dict[str, Any]) -> None:
    reference = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    services = stack["services"]
    # Only the production file must pin the digest; a dev stack may run the same version tag without it.
    assert services["mailserver"]["image"].split("@")[0] == reference["mailserver"]["image"].split("@")[0]
    environment = services["manager"]["environment"]
    functional = {name: value for name, value in environment.items() if name not in DEPLOYMENT_SPECIFIC_ENV}
    assert not functional, "no functional manager setting lives in a Compose file"
    assert not set(PRODUCTIVE_DEFAULTS) & set(environment), "internal paths are application defaults"
    assert not {MANAGED_DIR_ENV, "DMS_MANAGER_SECRETS_DIR"} & set(environment), "the image fixes both"
