#!/usr/bin/env python3
#
# tests/tools/test_workflow_contracts.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Contracts for integration-test assignment in the CI workflow."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_dms_restore_is_assigned_only_to_its_dedicated_job() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    general = "\n".join(step.get("run", "") for step in jobs["dms-integration"]["steps"])
    restore = "\n".join(step.get("run", "") for step in jobs["dms-backup-restore"]["steps"])
    test_file = "tests/integration/test_dms_backup_restore.py"
    assert "pytest -m dms_integration tests/integration" in general
    assert f"--ignore={test_file}" in general
    assert f"pytest -m dms_integration {test_file}" in restore
    assert "--ignore" not in restore
    assert "needs" not in jobs["dms-integration"]
    assert "needs" not in jobs["dms-backup-restore"]
