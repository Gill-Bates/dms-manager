#!/usr/bin/env python3
#
# tests/tools/test_check_version_consistency.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Contract of the version consistency gate: pyproject.toml and uv.lock agree; the Compose image tag is free."""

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
        f"x-m: &m dms-manager:{tag}\nservices:\n  dms-prepare:\n    image: *m\n  manager:\n    image: *m\n",
        encoding="utf-8",
    )


def test_repository_versions_agree() -> None:
    assert gate.problems(ROOT) == []


def test_matching_project_is_clean(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    assert gate.problems(tmp_path) == []


def test_a_stale_lockfile_is_reported_and_the_image_tag_is_not_compared(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.1.0", tag="latest")
    found = gate.problems(tmp_path)
    assert len(found) == 1
    assert found[0].startswith("uv.lock records demo 0.1.0")


def test_quoted_and_commented_image_lines_are_recognised(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    compose = tmp_path / "docker" / "docker-compose.yml"
    compose.write_text(
        'services:\n  dms-prepare:\n    image: "dms-manager:0.1.0"  # old\n'
        "  manager:\n    image: 'dms-manager:latest'\n"
    )
    assert gate.problems(tmp_path) == []


def test_a_release_compose_without_manager_image_is_reported(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    (tmp_path / "docker" / "docker-compose.yml").write_text("services:\n  a:\n    image: other:1\n")
    assert "names no dms-manager image" in gate.problems(tmp_path)[0]


def test_an_anchored_registry_image_must_be_used_by_both_services(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    compose = tmp_path / "docker" / "docker-compose.yml"
    anchor = "x-manager-image: &manager-image registry.example.org:5000/dms-manager:latest\n"
    compose.write_text(
        anchor + "services:\n  dms-prepare:\n    image: *manager-image\n  manager:\n    image: *manager-image\n"
    )
    assert gate.problems(tmp_path) == []
    compose.write_text(
        anchor + "services:\n  dms-prepare:\n    image: *manager-image\n  manager:\n    image: other:1\n"
    )
    assert "in the services" in gate.problems(tmp_path)[0]


def test_an_unused_anchor_does_not_prove_the_manager_services(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    compose = tmp_path / "docker" / "docker-compose.yml"
    compose.write_text(
        "x-manager-image: &manager-image dms-manager:0.2.0\n"
        "services:\n  a:\n    image: other:1\n  b:\n    image: other:2\n"
    )
    assert "in the services" in gate.problems(tmp_path)[0]


def test_the_manager_image_must_run_in_the_named_services_not_in_any_two(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    compose = tmp_path / "docker" / "docker-compose.yml"
    compose.write_text("x-m: &m dms-manager:1\nservices:\n  a:\n    image: *m\n  b:\n    image: *m\n")
    assert "in the services dms-prepare, manager" in gate.problems(tmp_path)[0]
    compose.write_text("x-m: &m dms-manager:1\nservices:\n  dms-prepare:\n    image: *m\n  b:\n    image: *m\n")
    assert "in the services manager" in gate.problems(tmp_path)[0]


def test_an_extra_service_with_the_manager_image_does_not_replace_a_required_one(tmp_path: Path) -> None:
    _project(tmp_path, lock="0.2.0", tag="0.2.0")
    compose = tmp_path / "docker" / "docker-compose.yml"
    extra = (
        "x-m: &m dms-manager:1\nservices:\n  dms-prepare:\n    image: *m\n"
        "  manager:\n    image: *m\n  c:\n    image: *m\n"
    )
    compose.write_text(extra)
    assert gate.problems(tmp_path) == []
    compose.write_text(extra.replace("  manager:\n    image: *m\n", ""))
    assert "in the services manager" in gate.problems(tmp_path)[0]
