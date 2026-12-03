#!/usr/bin/env python3
#
# tests/tools/test_check_contracts.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""tools/check_contracts.py against throw-away Git repositories."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import check_contracts
import export_contracts
import pytest

from app import contract_export

REAL_CONTRACTS = Path(__file__).resolve().parents[2] / ".agents" / "contracts"
USAGE_ERROR = 2
IDENTITY = ("-c", "user.name=test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false")


def _git(root: Path, *args: str) -> None:
    result = check_contracts.run_git(root, *IDENTITY, *args)
    assert result.returncode == 0, result.stderr


def _commit_all(root: Path) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "contracts")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository whose contract artifacts are complete and committed."""
    _git(tmp_path, "init", "-q")
    assert export_contracts.main(["--root", str(tmp_path), "--with-openapi"]) == 0
    matrix = tmp_path / ".agents" / "contracts" / contract_export.CAPABILITY_MATRIX_PATH
    matrix.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REAL_CONTRACTS / contract_export.CAPABILITY_MATRIX_PATH, matrix)
    _commit_all(tmp_path)
    return tmp_path


def _contract(repo: Path, relative: str) -> Path:
    return repo / ".agents" / "contracts" / relative


def test_complete_and_committed_contracts_pass(repo: Path) -> None:
    assert check_contracts.check(repo) == []
    assert check_contracts.main(["--root", str(repo)]) == 0


def test_missing_file_is_named(repo: Path) -> None:
    _contract(repo, "dms-adapter/create-mailbox.json").unlink()
    assert "dms-adapter/create-mailbox.json: file is missing" in check_contracts.check(repo)


def test_empty_file_and_empty_object_are_rejected(repo: Path) -> None:
    _contract(repo, "settings/settings-schema.json").write_text("")
    _contract(repo, "domain-model/canonical-model.json").write_text("{}")
    problems = check_contracts.check(repo)
    assert "settings/settings-schema.json: file is empty" in problems
    assert "domain-model/canonical-model.json: expected a non-empty JSON object" in problems


def test_changed_setting_is_named_by_key(repo: Path) -> None:
    path = _contract(repo, "settings/settings-schema.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    changed = next(s for s in data["settings"] if s["key"] == "spam.greylisting.enabled")
    changed["apply_class"] = "runtime_change"
    data["settings"].append({**changed, "key": "spam.extra.enabled"})
    path.write_text(json.dumps(data))
    problems = check_contracts.check(repo)
    assert any("setting 'spam.greylisting.enabled': $.apply_class differs" in p for p in problems)
    assert any("setting 'spam.extra.enabled' is not in the Settings_Registry" in p for p in problems)


def test_unknown_adapter_file_and_changed_operation_are_named(repo: Path) -> None:
    _contract(repo, "dms-adapter/run-shell.json").write_text('{"name": "run-shell"}')
    path = _contract(repo, "dms-adapter/detect-version.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["timeout_seconds"] = 999
    path.write_text(json.dumps(data))
    problems = check_contracts.check(repo)
    assert "dms-adapter/run-shell.json: not an expected contract artifact" in problems
    assert "dms-adapter/detect-version.json: $.timeout_seconds differs" in problems


def test_openapi_deviation_is_named(repo: Path) -> None:
    path = _contract(repo, contract_export.OPENAPI_PATH)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["paths"]["/other"] = {}
    path.write_text(json.dumps(data))
    assert "public-api/openapi-v1.json: $.paths./other is not produced by the code" in check_contracts.check(repo)


def test_invalid_capability_matrix_is_reported(repo: Path) -> None:
    path = _contract(repo, contract_export.CAPABILITY_MATRIX_PATH)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["functions"] = data["functions"][1:]
    path.write_text(json.dumps(data))
    assert any(p.startswith("integration/capability-matrix.json:") for p in check_contracts.check(repo))


def test_orphan_file_in_any_contract_directory_is_reported(repo: Path) -> None:
    _contract(repo, "settings/extra.json").write_text('{"a": 1}')
    assert "settings/extra.json: not an expected contract artifact" in check_contracts.check(repo)


def test_undecodable_file_is_reported_not_raised(repo: Path) -> None:
    _contract(repo, "settings/settings-schema.json").write_bytes(b"\xff\xfe{")
    assert "settings/settings-schema.json: cannot be read (UnicodeDecodeError)" in check_contracts.check(repo)


def test_matrix_naming_an_unknown_operation_is_reported(repo: Path) -> None:
    path = _contract(repo, contract_export.CAPABILITY_MATRIX_PATH)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["functions"][0]["operations"].append("run-shell")
    path.write_text(json.dumps(data))
    assert any("names unknown operation 'run-shell'" in p for p in check_contracts.check(repo))


def test_ignored_and_uncommitted_files_are_reported(repo: Path) -> None:
    (repo / ".gitignore").write_text("/.agents/\n")
    assert "settings/settings-schema.json: ignored by .gitignore" in check_contracts.check(repo)
    (repo / ".gitignore").unlink()
    _git(repo, "rm", "-q", "--cached", ".agents/contracts/settings/settings-schema.json")
    assert any("settings-schema.json: not captured by Git" in p for p in check_contracts.check(repo))


def test_directory_without_git_repository_fails(tmp_path: Path) -> None:
    problems = check_contracts.check_git(tmp_path, [contract_export.SETTINGS_PATH])
    assert problems and problems[0].startswith("git:")


def test_duplicate_and_keyless_settings_in_the_artifact_are_findings(repo: Path) -> None:
    path = _contract(repo, contract_export.SETTINGS_PATH)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["settings"] += [document["settings"][0], {"type": "string"}]
    path.write_text(json.dumps(document), encoding="utf-8")
    found = check_contracts.check(repo)
    key = document["settings"][0]["key"]
    assert any(f"setting '{key}' appears more than once in the file" in line for line in found)
    assert any("entry" in line and "has no valid 'key'" in line for line in found)


def test_a_root_with_its_own_project_code_is_refused_and_not_written(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "contract_export.py").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit) as refused:
        export_contracts.main(["--root", str(tmp_path)])
    assert refused.value.code == USAGE_ERROR
    assert not (tmp_path / ".agents").exists()
