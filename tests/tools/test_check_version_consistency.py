#!/usr/bin/env python3
#
# tests/tools/test_check_version_consistency.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Contract of the version consistency gate: pyproject.toml, uv.lock and the Compose image tags."""

from pathlib import Path

import check_version_consistency as gate

ROOT = Path(__file__).resolve().parents[2]


def _project(root: Path, *, lock: str, tag: str) -> None:
    (root / "docker").mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.2.0"\n', encoding="utf-8")
    (root / "uv.lock").write_text(
        f'[[package]]\nname = "other"\nversion = "9.9.9"\n\n[[package]]\nname = "demo"\nversion = "{lock}"\n',
        encoding="utf-8",
    )
    (root / "docker" / "docker-compose.yml").write_text(
        f"x-m: &m dms-manager:{tag}\nservices:\n  a:\n    image: *m\n  b:\n    image: *m\n", encoding="utf-8"
    )


def test_repository_versions_agree() -> None:
    assert gate.problems(ROOT) == []


def test_matching_project_is_clean(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    assert gate.problems(tmp_path) == []


def test_stale_lockfile_and_stale_image_tag_are_both_reported(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.1.0", tag="0.1.0")
    found = gate.problems(tmp_path)
    assert [line.split(" uses ")[0].split(" records ")[0] for line in found] == ["uv.lock", "docker/docker-compose.yml"]
    assert "records demo 0.1.0" in found[0]


def test_quoted_and_commented_image_tags_are_compared(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    compose = tmp_path / "docker" / "docker-compose.yml"
    compose.write_text(
        "services:\n  a:\n    image: \"dms-manager:0.1.0\"  # old\n  b:\n    image: 'dms-manager:0.2.0'\n"
    )
    assert gate.problems(tmp_path) == ["docker/docker-compose.yml uses image tag 0.1.0, pyproject.toml declares 0.2.0"]


def test_a_release_compose_without_manager_image_is_reported(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    (tmp_path / "docker" / "docker-compose.yml").write_text("services:\n  a:\n    image: other:1\n")
    assert "names no dms-manager image tag" in gate.problems(tmp_path)[0]


def test_an_anchored_registry_image_is_compared_and_both_services_must_use_it(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    compose = tmp_path / "docker" / "docker-compose.yml"
    anchor = "x-manager-image: &manager-image registry.example.org:5000/dms-manager:{tag}\n"
    services = "services:\n  a:\n    image: *manager-image\n  b:\n    image: *manager-image\n"
    compose.write_text(anchor.format(tag="0.2.0") + services)
    assert gate.problems(tmp_path) == []
    compose.write_text(anchor.format(tag="0.1.0") + services)
    assert gate.problems(tmp_path) == ["docker/docker-compose.yml uses image tag 0.1.0, pyproject.toml declares 0.2.0"]
    compose.write_text(
        anchor.format(tag="0.2.0") + "services:\n  a:\n    image: *manager-image\n  b:\n    image: other:1\n"
    )
    assert "both manager services" in gate.problems(tmp_path)[0]


def test_an_unused_anchor_does_not_prove_the_manager_services(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    compose = tmp_path / "docker" / "docker-compose.yml"
    compose.write_text(
        "x-manager-image: &manager-image dms-manager:0.2.0\n"
        "services:\n  a:\n    image: other:1\n  b:\n    image: other:2\n"
    )
    assert "both manager services" in gate.problems(tmp_path)[0]
