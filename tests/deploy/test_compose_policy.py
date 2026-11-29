#!/usr/bin/env python3
#
# tests/deploy/test_compose_policy.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Policy checks over docker/docker-compose.yml (Requirements 3.1, 3.5, 3.6, 30.4, 34.6, 34.8)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "docker" / "docker-compose.yml"
DOCKERFILE = ROOT / "docker" / "Dockerfile"
MAX_CONTAINERS = 2
HTTP_PORTS = {"80", "443", "8000", "8443"}
MAIL_PORTS = {"25", "465", "587", "993"}
CONTROLLER_PORT = "11334"
OFFICIAL_DMS_IMAGE = "ghcr.io/docker-mailserver/docker-mailserver"
DIGEST_PIN = re.compile(r"^[^:@]+:\d+(\.\d+)*@sha256:[0-9a-f]{64}$")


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


def _container_port(entry: Any) -> str:
    """Container-side port of a short or long port syntax entry."""
    if isinstance(entry, dict):
        return str(entry["target"])
    return str(entry).split("/")[0].split(":")[-1]


def _published(service: dict[str, Any]) -> set[str]:
    return {_container_port(entry) for entry in service.get("ports", [])}


def _host_bindings(service: dict[str, Any]) -> list[str]:
    return [str(entry) for entry in service.get("ports", [])]


def test_stack_has_at_most_two_long_running_containers_and_one_one_shot_job(
    services: dict[str, dict[str, Any]],
) -> None:
    assert set(services) == {"manager", "mailserver", "dms-bootstrap"}
    long_running = {name for name, service in services.items() if service.get("restart") != "no"}
    assert long_running == {"manager", "mailserver"}
    assert len(long_running) <= MAX_CONTAINERS


def test_bootstrap_job_is_one_shot_without_network_ports_or_privileges(services: dict[str, dict[str, Any]]) -> None:
    job = services["dms-bootstrap"]
    assert job["restart"] == "no"
    assert job["network_mode"] == "none"
    assert "ports" not in job
    assert [str(cap).upper() for cap in job["cap_drop"]] == ["ALL"]
    # Requirement 34.6: only this short-lived job may hold CAP_CHOWN, to prepare the manager directories.
    assert [str(cap).upper() for cap in job["cap_add"]] == ["CHOWN"]
    assert "no-new-privileges:true" in job["security_opt"]
    assert job["read_only"] is True
    assert job["command"][:3] == ["python", "-m", "app.provisioning"]


def test_bootstrap_gates_dms_and_manager_without_gating_manager_on_dms_health(
    services: dict[str, dict[str, Any]],
) -> None:
    bootstrap = {"condition": "service_completed_successfully"}
    assert services["mailserver"]["depends_on"]["dms-bootstrap"] == bootstrap
    # No profile: a plain `docker compose up -d --build` runs the job, so a fresh install needs no second command.
    assert "profiles" not in services["dms-bootstrap"]
    assert services["manager"]["depends_on"] == {"dms-bootstrap": bootstrap}
    assert "depends_on" not in services["dms-bootstrap"]


def test_only_the_bootstrap_job_writes_tls_and_secret_volumes(services: dict[str, dict[str, Any]]) -> None:
    mounts = {
        name: {volume.split(":")[0]: volume.split(":")[2:] for volume in service.get("volumes", [])}
        for name, service in services.items()
    }
    assert mounts["dms-bootstrap"].keys() == {
        "dms-config",
        "dms-tls",
        "dms-bootstrap-secrets",
        "manager-secrets",
        "manager-data",
        "manager-backups",
        "dms-managed",
    }
    assert all(not options for options in mounts["dms-bootstrap"].values())
    assert mounts["manager"]["dms-config"] == ["ro"]
    # Model M2b: the managed directory is writable for the manager and read-only for DMS.
    assert mounts["manager"]["dms-managed"] == []
    assert mounts["mailserver"]["dms-managed"] == ["ro"]
    assert not {"dms-tls", "dms-bootstrap-secrets"} & mounts["manager"].keys()
    assert mounts["mailserver"]["dms-tls"] == ["ro"]
    assert "dms-bootstrap-secrets" not in mounts["mailserver"]
    # The quota master credential: written by the job, read-only for the manager, unknown to DMS.
    assert mounts["manager"]["manager-secrets"] == ["ro"]
    assert "manager-secrets" not in mounts["mailserver"]


def test_manager_gets_the_managed_directory_and_the_version_declaration_pass_through(
    manager: dict[str, Any], dms: dict[str, Any]
) -> None:
    environment = manager["environment"]
    assert environment["DMS_MANAGER_DMS_MANAGED_DIR"] == "/srv/dms-managed"
    assert {"DMS_MANAGER_DMS_VERSION", "DMS_MANAGER_DMS_IMAGE_DIGEST", "DMS_MANAGER_DMS_HOST"} <= set(environment)
    target = next(v.split(":")[1] for v in dms["volumes"] if v.startswith("dms-managed:"))
    assert target.endswith("/docker-mailserver/managed")


def test_dms_tls_and_postmaster_come_from_the_bootstrap_input(dms: dict[str, Any]) -> None:
    environment = dms["environment"]
    assert environment["SSL_TYPE"].startswith("${DMS_SSL_TYPE:-manual}")
    tls_mount = next(volume.split(":")[1] for volume in dms["volumes"] if volume.startswith("dms-tls:"))
    assert environment["SSL_CERT_PATH"] == f"{tls_mount}/fullchain.pem"
    assert environment["SSL_KEY_PATH"] == f"{tls_mount}/privkey.pem"
    assert environment["POSTMASTER_ADDRESS"].startswith("postmaster@${DMS_MANAGER_BOOTSTRAP_DOMAIN:?")
    assert dms["hostname"].startswith("${DMS_HOSTNAME:?"), "no placeholder hostname as a real target"


def test_no_service_mounts_the_docker_socket(services: dict[str, dict[str, Any]]) -> None:
    for name, service in services.items():
        mounts = [str(volume) for volume in service.get("volumes", [])]
        assert not any("docker.sock" in mount for mount in mounts), name
        assert "docker.sock" not in str(service.get("environment", "")), name


def test_no_service_is_privileged(services: dict[str, dict[str, Any]]) -> None:
    for name, service in services.items():
        assert not service.get("privileged", False), name
        assert service.get("pid") != "host", name
        assert service.get("network_mode") != "host", name


def test_manager_drops_all_capabilities(manager: dict[str, Any]) -> None:
    assert [str(cap).upper() for cap in manager["cap_drop"]] == ["ALL"]
    assert not manager.get("cap_add")


def test_manager_forbids_privilege_gain(manager: dict[str, Any]) -> None:
    assert "no-new-privileges:true" in manager["security_opt"]


def test_manager_runs_unprivileged_with_init_and_grace_period(manager: dict[str, Any]) -> None:
    user = str(manager["user"]).split(":")[0]
    assert user not in {"0", "root"}
    assert manager["init"] is True
    assert manager["stop_grace_period"]


def test_dms_image_is_official_pinned_and_not_built(dms: dict[str, Any]) -> None:
    image = dms["image"]
    assert image.startswith(f"{OFFICIAL_DMS_IMAGE}:")
    assert DIGEST_PIN.match(image), "version and digest pin required"
    assert ":latest" not in image
    assert "build" not in dms


def test_dms_reads_its_settings_from_the_env_file_and_the_managed_mount_names_its_host_prerequisite(
    dms: dict[str, Any],
) -> None:
    assert dms["env_file"]
    lines = COMPOSE.read_text(encoding="utf-8").splitlines()
    mount = next(i for i, line in enumerate(lines) if "dms-managed:" in line and ":ro" in line)
    assert "nosymfollow" in lines[mount - 2] + lines[mount - 1]


def test_compose_sets_no_gui_managed_dms_setting(dms: dict[str, Any]) -> None:
    # The GUI leads these settings via Deployment_Export; an inline value would override the env file.
    inline = set(dms.get("environment") or {})
    assert not {name for name in inline if name.startswith(("ENABLE_", "RSPAMD_", "SPOOF_", "POSTFIX_", "DOVECOT_"))}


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


def test_persistent_volumes_cover_database_backups_and_dms_config(compose: dict[str, Any]) -> None:
    assert {"manager-data", "manager-backups", "dms-config"} <= set(compose["volumes"])


def test_manager_uses_the_persistent_database_and_backup_mounts(manager: dict[str, Any]) -> None:
    # The image fixes both paths; an override in compose could move writes outside the mounts.
    assert not {"DMS_MANAGER_DATABASE", "DMS_MANAGER_BACKUP_DIR"} & set(manager["environment"])
    assert "env_file" not in manager
    image = dict(re.findall(r"(DMS_MANAGER_(?:DATABASE|BACKUP_DIR))=(\S+)", DOCKERFILE.read_text(encoding="utf-8")))
    assert image == {
        "DMS_MANAGER_DATABASE": "/var/lib/dms-manager/manager.sqlite",
        "DMS_MANAGER_BACKUP_DIR": "/var/backups/dms-manager",
    }
    mounts = {volume.split(":")[0]: Path(volume.split(":")[1]) for volume in manager["volumes"]}
    assert Path(image["DMS_MANAGER_DATABASE"]).is_relative_to(mounts["manager-data"])
    assert Path(image["DMS_MANAGER_BACKUP_DIR"]).is_relative_to(mounts["manager-backups"])


def test_dms_image_digest_matches_the_one_the_gate_verified(dms: dict[str, Any]) -> None:
    match = re.search(r":(\d+(?:\.\d+)*)@(sha256:[0-9a-f]{64})$", dms["image"])
    assert match is not None
    version, digest = match.groups()
    gate = (ROOT / "tools" / "integration-gate" / "run.sh").read_text(encoding="utf-8")
    assert f"{version}) printf '{digest}" in gate


def test_only_the_bootstrap_job_may_add_a_capability(services: dict[str, dict[str, Any]]) -> None:
    for name, service in services.items():
        if name != "dms-bootstrap":
            assert "cap_add" not in service, name
    manager = services["manager"]
    assert [str(cap).upper() for cap in manager["cap_drop"]] == ["ALL"]
    assert manager["user"] == "10001:10001"
    assert not {"privileged", "entrypoint"} & manager.keys()


def test_manager_volumes_prepared_by_the_job_are_the_ones_the_manager_writes(
    services: dict[str, dict[str, Any]],
) -> None:
    job_targets = {volume.split(":")[0]: volume.split(":")[1] for volume in services["dms-bootstrap"]["volumes"]}
    manager_targets = {volume.split(":")[0]: volume.split(":")[1] for volume in services["manager"]["volumes"]}
    for name in ("manager-data", "manager-backups", "dms-managed"):
        assert job_targets[name] == manager_targets[name]
