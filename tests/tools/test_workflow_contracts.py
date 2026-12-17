#!/usr/bin/env python3
#
# tests/tools/test_workflow_contracts.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Contracts of the CI, security, docs and image-build workflows and their composite actions."""

import contextlib
import copy
import io
import json
import os
import re
import runpy
import shlex
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
YAML_SUFFIXES = {".yml", ".yaml"}


def _yaml_files(directory: Path, *, recursive: bool = False) -> list[Path]:
    """Files GitHub reads as YAML: it accepts both suffixes for workflows and actions."""
    paths = directory.rglob("*") if recursive else directory.glob("*")
    return sorted(path for path in paths if path.is_file() and path.suffix in YAML_SUFFIXES)


def _workflow(name: str) -> dict[str, object]:
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))


def _workflow_action(name: str) -> dict[str, object]:
    return yaml.safe_load((ROOT / ".github/actions" / name / "action.yml").read_text(encoding="utf-8"))


def test_dms_restore_is_assigned_only_to_its_dedicated_job() -> None:
    jobs = _workflow("01-ci.yml")["jobs"]
    general = "\n".join(step.get("run", "") for step in jobs["dms-integration"]["steps"])
    restore = "\n".join(step.get("run", "") for step in jobs["dms-backup-restore"]["steps"])
    test_file = "tests/integration/test_dms_backup_restore.py"
    assert "pytest -m dms_integration tests/integration" in general
    assert f"--ignore={test_file}" in general
    assert f"pytest -m dms_integration {test_file}" in restore
    assert "--ignore" not in restore
    assert jobs["dms-integration"]["needs"] == ["manifest", "wheels"]
    assert jobs["dms-backup-restore"]["needs"] == ["manifest", "wheels"]


def _steps_text(workflow: str, job: str) -> str:
    data = _workflow(workflow)
    return "\n".join(
        str(value)
        for step in data["jobs"][job].get("steps", [])
        for value in [step.get("uses", ""), step.get("run", ""), step.get("with", "")]
    )


def test_trivy_scans_write_json_and_are_judged_by_the_report_validator() -> None:
    scans = [
        ("05-security.yml", "python-dependencies"),
        ("05-security.yml", "image"),
        ("04-docs-build.yml", "security-scan"),
    ]
    for workflow, job in scans:
        text = _steps_text(workflow, job)
        assert "trivy_report.py" in text, (workflow, job)
        assert "--list-all-pkgs" in text or "'list-all-pkgs': True" in text, (workflow, job)
        assert "upload-artifact" in text, (workflow, job)


def test_image_scan_binds_report_to_the_built_image() -> None:
    jobs = _workflow("05-security.yml")["jobs"]
    build = next(step for step in jobs["image"]["steps"] if "build-push-action" in step.get("uses", ""))["with"]
    assert build["cache-from"] == "type=gha,scope=docker-build-amd64"
    assert "cache-to" not in build
    assert build["platforms"] == "linux/amd64"
    assert build["tags"] == "dms-manager:scan"
    assert "GIT_SHA=${{ github.sha }}" in build["build-args"]
    text = _steps_text("05-security.yml", "image")
    assert "--image-id" in text
    assert "--artifact-type container_image" in text
    assert "--severity CRITICAL --exit-code 1" in text
    assert "--severity HIGH --ignore-unfixed --exit-code 1" in text
    assert text.count("--ignore-unfixed") == 1
    assert "trivy_report.py" in text and '--scan-status "$2"' in text
    assert 'judge "$CRITICAL_REPORT" "$critical_status"' in text
    assert 'judge "$HIGH_REPORT" "$high_status"' in text
    assert "image-trivy-critical.json" in text and "image-trivy-high.json" in text


def _step(job: str, name: str) -> dict[str, object]:
    return next(step for step in _workflow("01-ci.yml")["jobs"][job]["steps"] if step.get("name") == name)


DIAGNOSTICS = [
    ("lint", "Ruff format check", "${{ !cancelled() && steps.ruff.outcome == 'success' }}"),
    ("tests", "Contract artifacts match the code", "${{ !cancelled() && steps.setup.outcome == 'success' }}"),
]


def _e2e_jobs() -> tuple[dict[str, object], dict[str, object]]:
    jobs = _workflow("01-ci.yml")["jobs"]
    return jobs["e2e"], jobs["e2e-gate"]


def test_browser_matrix_covers_every_engine_and_shard_with_unique_artifacts() -> None:
    e2e, _gate = _e2e_jobs()
    matrix = e2e["strategy"]["matrix"]
    total = int(e2e["env"]["SHARD_TOTAL"])
    assert matrix["browser"] == ["chromium", "firefox", "webkit"]
    assert matrix["suite"] == ["functional", "responsive"]
    assert matrix["shard"] == list(range(1, total + 1))
    assert e2e["env"]["DMS_MANAGER_SUITE"] == "${{ matrix.suite }}"
    assert "--shard=" in _steps_text("01-ci.yml", "e2e")
    upload = _step("e2e", "Upload Playwright report and traces")["with"]
    assert upload["name"] == (
        f"playwright-${{{{ matrix.browser }}}}-${{{{ matrix.suite }}}}-shard-${{{{ matrix.shard }}}}-of-{total}"
    )
    assert upload["if-no-files-found"] == "error"
    gate_text = _steps_text("01-ci.yml", "e2e-gate")
    assert f"--shards {total}" in gate_text
    assert "--suite functional --suite responsive" in gate_text
    assert "browser_coverage.py" in gate_text
    assert f"-of-{total}" in gate_text
    for browser in matrix["browser"]:
        assert f"--browser {browser}" in gate_text


def test_browser_gate_cannot_pass_on_failed_or_skipped_shards() -> None:
    e2e, gate = _e2e_jobs()
    assert gate["needs"] == "e2e"
    assert "always()" in gate["if"]
    assert gate["if"].removesuffix(" }}").split("&&", 1)[1].strip() == e2e["if"].removeprefix("${{ ").removesuffix(
        " }}"
    )
    check = _step("e2e-gate", "Require every Playwright shard to succeed")
    assert check["env"]["E2E_RESULT"] == "${{ needs.e2e.result }}"
    assert '"$E2E_RESULT" == "success"' in check["run"]
    assert "browser_shards.py" in _steps_text("01-ci.yml", "e2e-gate")


SETUP_STEP = "Print the agent banner"
TEMP_STEP = "Point temp variables at the job temp directory"
CHECKOUT_STEP_NAMES = {"full": "Check out repository", "sparse": "Check out the banner files"}


def test_every_job_prints_the_agent_banner_right_after_the_checkout() -> None:
    for name in WORKFLOWS:
        for job, data in _workflow(name)["jobs"].items():
            if "uses" in data:
                continue
            steps = data["steps"]
            if steps[0]["name"] == TEMP_STEP:
                steps = steps[1:]
            first, second = steps[:2]
            assert first["name"] in CHECKOUT_STEP_NAMES.values(), (name, job)
            assert "if" not in first, (name, job)
            assert second["name"] == SETUP_STEP, (name, job)
            assert re.fullmatch(r"\./(?:repo/)?\.github/actions/agent-banner", second["uses"].split(" ")[0]), (
                name,
                job,
            )


def test_jobs_with_registry_or_release_credentials_run_in_the_release_environment() -> None:
    jobs = _workflow("03-docker-build.yml")["jobs"]
    for job in ("image", "publish", "release"):
        assert jobs[job]["environment"] == "release", job


def _docker_jobs() -> dict[str, dict[str, object]]:
    return _workflow("03-docker-build.yml")["jobs"]


def test_image_build_runs_natively_per_architecture_without_emulation_or_push() -> None:
    image = _docker_jobs()["image"]
    runners = {entry["arch"]: entry["runner"] for entry in image["strategy"]["matrix"]["include"]}
    assert runners == {"amd64": "ubuntu-latest", "arm64": "ubuntu-26.04-arm"}
    assert image["strategy"]["fail-fast"] is False
    assert image["runs-on"] == "${{ matrix.runner }}"
    text = _steps_text("03-docker-build.yml", "image")
    assert "qemu" not in text.lower()
    build = next(step for step in image["steps"] if step.get("id") == "build")["with"]
    assert build["platforms"] == "linux/${{ matrix.arch }}"
    assert build["push"] is False
    assert build["load"] is True
    assert image["env"]["IMAGE_TAG"] == "dms-manager:${{ needs.preflight.outputs.version }}-${{ matrix.arch }}"


def test_image_build_caches_and_artifacts_are_separated_by_architecture() -> None:
    image = _docker_jobs()["image"]
    build = next(step for step in image["steps"] if step.get("id") == "build")["with"]
    for key in ("cache-from", "cache-to"):
        assert "scope=docker-build-${{ matrix.arch }}" in build[key]
    upload = next(step for step in image["steps"] if step.get("name") == "Upload build metrics")
    assert "${{ matrix.arch }}" in upload["with"]["name"]
    assert "${{ github.run_attempt }}" in upload["with"]["name"]
    assert upload["with"]["if-no-files-found"] == "error"
    assert "job_seconds" in _steps_text("03-docker-build.yml", "image")


def _docker_step(job: str, name: str) -> dict[str, object]:
    return next(step for step in _docker_jobs()[job]["steps"] if step.get("name") == name)


def test_release_fails_closed_until_a_registry_push_succeeded() -> None:
    jobs = _docker_jobs()
    assert jobs["publish"]["needs"] == ["preflight", "build", "product-gate"]
    assert "needs.product-gate.result == 'success'" in jobs["publish"]["if"]
    assert jobs["release"]["needs"] == ["preflight", "publish"]
    assert "vars.REGISTRY != ''" in jobs["publish"]["if"]
    assert "always()" in jobs["release"]["if"]
    gate = _docker_step("release", "Require the pushed multi-arch image")
    assert gate["env"]["PUBLISH_RESULT"] == "${{ needs.publish.result }}"
    assert '"$PUBLISH_RESULT" != "success"' in gate["run"] and "exit 1" in gate["run"]
    steps = jobs["release"]["steps"]
    before_gate = [step["name"] for step in steps[: steps.index(gate)]]
    assert before_gate == [CHECKOUT_STEP_NAMES["sparse"], SETUP_STEP]
    assert _workflow("03-docker-build.yml")["concurrency"] == {"group": "docker-release", "cancel-in-progress": False}


def test_registry_push_is_gated_by_the_variable_and_uses_generic_secrets_and_tags() -> None:
    text = (ROOT / ".github/workflows/03-docker-build.yml").read_text(encoding="utf-8")
    assert "ghcr" not in text.lower() and "packages" not in text
    push = _docker_step("image", "Push the verified image to the registry")
    assert push["if"] == "${{ vars.REGISTRY != '' }}"
    assert 'docker push "$target"' in push["run"] and "${VERSION}-${ARCH}" in push["run"]
    for step in (push, _docker_step("publish", "Create the multi-arch manifest from the pushed images")):
        for secret in ("REGISTRY_USERNAME", "REGISTRY_TOKEN"):
            assert step["env"][secret] == "${{ secrets." + secret + " }}"
    manifest = _docker_step("publish", "Create the multi-arch manifest from the pushed images")["run"]
    assert '--tag "${repo}:${VERSION}"' in manifest
    assert 'imagetools create "${tags[@]}" "$amd64" "$arm64"' in manifest
    assert "${VERSION}-amd64" not in manifest and "${VERSION}-arm64" not in manifest
    assert '[[ "$VERSION" != *-* ]]' in manifest and '"$IS_NEWEST" == "true"' in manifest and ":latest" in manifest
    for run in (push["run"], manifest):
        assert "docker logout" in run


def test_image_build_gate_keeps_the_check_name_and_needs_every_architecture() -> None:
    build = _docker_jobs()["build"]
    assert build["name"] == "Build image (amd64 and arm64)"
    assert build["needs"] == "image"
    assert "always()" in build["if"]
    assert '"$IMAGE_RESULT" == "success"' in _steps_text("03-docker-build.yml", "build")


def test_playwright_config_keeps_one_worker_and_bounds_the_run() -> None:
    config = (ROOT / "playwright.config.mjs").read_text(encoding="utf-8")
    e2e, _ = _e2e_jobs()
    support = (ROOT / "tests/layout/browser/support.mjs").read_text(encoding="utf-8")
    fixtures = (ROOT / "tests/layout/browser/fixtures.mjs").read_text(encoding="utf-8")
    # workerLimit() is the single source: 1 unless an isolated suite runs on CI or under the limiter wrapper.
    assert config.count("workers:") == 1
    assert "workers: workerLimit()," in config
    assert "fullyParallel: false," in config
    assert "retries: 0," in config
    assert 'ISOLATED_SUITES = new Set(["responsive"])' in support
    assert "if (SUITE === null || !ISOLATED_SUITES.has(SUITE)) return 1;" in support
    assert 'process.env.DMS_MANAGER_RUN_LIMITED === "1"' in support
    # A spec outside the isolated fixture fails above one worker.
    assert "testInfo.config.workers !== 1" in fixtures
    minutes = int(re.search(r"globalTimeout: process\.env\.CI \? (\d+) \* 60", config).group(1))
    assert minutes < e2e["timeout-minutes"]
    assert 'reporter: [["list"]' not in config
    assert "results-${PORT}.json" in config
    assert "junit-${PORT}.xml" in config
    assert 'trace: "retain-on-failure"' in config
    assert 'screenshot: "only-on-failure"' in config


def test_private_package_access_is_defined_only_in_the_wheels_build() -> None:
    setup = _workflow_action("setup-python-env")
    assert set(setup["inputs"]) == {"python-version", "dependency-group", "wheels-dir"}
    assert "RELEASE_TOKEN" not in str(setup) and "x-access-token" not in str(setup)
    build = _workflow_action("build-wheels")
    assert set(build["inputs"]) == {"release-token", "platform", "output-dir"}
    holders = [step for step in build["runs"]["steps"] if "release-token" in str(step)]
    assert [step["name"] for step in holders] == [
        "Require the private-repository token",
        "Build and check the gillbates wheels",
    ]
    assert "Missing RELEASE_TOKEN" in holders[0]["run"]
    assert "credential.helper" not in (ROOT / ".github/workflows/01-ci.yml").read_text(encoding="utf-8")
    for job in _workflow("01-ci.yml")["jobs"].values():
        for step in job["steps"]:
            assert "RELEASE_TOKEN" not in str(step.get("env", {})), step["name"]
            assert "RELEASE_TOKEN" not in step.get("run", ""), step["name"]
    for name in WORKFLOWS:
        for job, data in _workflow(name)["jobs"].items():
            for step in data.get("steps", []):
                if "secrets.RELEASE_TOKEN" in str(step.get("with", {})):
                    assert step["uses"] == "./.github/actions/build-wheels", (name, job, step.get("name"))


def test_tested_wheels_are_the_wheels_that_ship() -> None:
    ci = _workflow("01-ci.yml")["jobs"]
    assert {entry["arch"] for entry in ci["wheels"]["strategy"]["matrix"]["include"]} == {"amd64", "arm64"}
    upload = next(step for step in ci["wheels"]["steps"] if step.get("name") == "Upload the wheels")
    assert upload["with"]["name"] == "wheels-${{ matrix.arch }}"
    assert "wheels" in ci["coverage"]["needs"]
    release = _workflow("03-docker-build.yml")["jobs"]
    assert release["product-gate"]["with"] == {"wheels-built": True}
    assert {"preflight", "ci", "product-gate"} <= set(release["image"]["needs"])
    steps = [step.get("name", "") for step in release["image"]["steps"]]
    ordered = [
        "Download the wheels of this run",
        "Build image for linux/${{ matrix.arch }}",
        "Smoke test the image with its regular command",
        "Check the shipped gillbates libraries in the image",
        "Trivy image scan",
        "Push the verified image to the registry",
    ]
    assert [steps.index(name) for name in ordered] == sorted(steps.index(name) for name in ordered)
    download = release["image"]["steps"][steps.index(ordered[0])]
    assert download["with"]["name"] == "wheels-${{ matrix.arch }}"
    build = release["image"]["steps"][steps.index(ordered[1])]
    assert build["with"]["build-contexts"].strip() == "wheels=${{ runner.temp }}/wheels"
    assert "secrets" not in build["with"]
    gate = _workflow("02-product-gate.yml")
    assert gate[True]["workflow_call"]["inputs"]["wheels-built"]["type"] == "boolean"
    assert "!inputs.wheels-built" in gate["jobs"]["wheels"]["if"]
    for job in ("gate", "compose-smoke"):
        assert gate["jobs"][job]["needs"] == "wheels", job


def test_every_job_with_private_dependencies_uses_the_setup_action() -> None:
    jobs = _workflow("01-ci.yml")["jobs"]
    expected = {
        "tests": "dev",
        "provisioning-root": "dev",
        "e2e": "runtime",
        "dms-integration": "dev",
        "dms-backup-restore": "dev",
    }
    for job, group in expected.items():
        uses = [step for step in jobs[job]["steps"] if step.get("uses") == "./.github/actions/setup-python-env"]
        assert len(uses) == 1, job
        assert uses[0]["with"] == {"dependency-group": group, "wheels-dir": "${{ runner.temp }}/wheels"}, job
        assert "uv sync" not in _steps_text("01-ci.yml", job), job
        assert any(step.get("name") == "Download the wheels of this run" for step in jobs[job]["steps"]), job


def test_docs_dependencies_are_resolved_once_and_shared_by_build_and_scan() -> None:
    jobs = _workflow("04-docs-build.yml")["jobs"]
    assert "pip install --group" in _steps_text("04-docs-build.yml", "resolve")
    for job in ("build", "security-scan"):
        text = _steps_text("04-docs-build.yml", job)
        assert "pip install --group" not in text, job
        assert jobs[job]["needs"] == "resolve", job
        assert "download-artifact" in text and "docs-dependencies" in text, job
    build = _steps_text("04-docs-build.yml", "build")
    assert "--no-deps" in build and "diff -u" in build
    scan = jobs["security-scan"]["steps"]
    assert any(step.get("with", {}).get("scan-ref") == "${{ runner.temp }}/docs-dependencies" for step in scan)
    upload = next(step for step in jobs["resolve"]["steps"] if "upload-artifact" in step.get("uses", ""))
    assert upload["with"]["name"] == "docs-dependencies"
    assert upload["with"]["if-no-files-found"] == "error"


def test_docs_deploy_waits_for_build_and_scan_and_scheduled_runs_never_queue_with_publications() -> None:
    workflow = _workflow("04-docs-build.yml")
    deploy = workflow["jobs"]["deploy"]
    assert set(deploy["needs"]) == {"build", "security-scan"}
    assert "schedule" not in deploy["if"]
    assert deploy["concurrency"] == {"group": "pages", "cancel-in-progress": False}
    group = workflow["concurrency"]["group"]
    assert "github.event_name == 'schedule'" in group
    assert workflow["concurrency"]["cancel-in-progress"] == CANCEL_OUTSIDE_MAIN


def test_documentation_pushes_do_not_start_image_builds_or_image_scans() -> None:
    trigger = _workflow("05-security.yml")[True]
    assert trigger["push"]["paths"] == trigger["pull_request"]["paths"]
    assert not any(path.startswith("docs") for path in trigger["push"]["paths"])
    assert "branches" not in _workflow("03-docker-build.yml")[True]["push"]


def test_security_scans_trigger_when_the_scanner_or_report_validator_changes() -> None:
    trigger = _workflow("05-security.yml")[True]
    required = {".dockerignore", "tools/trivy_report.py"}
    assert required <= set(trigger["push"]["paths"])
    assert trigger["push"]["paths"] == trigger["pull_request"]["paths"]


def test_ci_filters_pushes_and_pull_requests_to_code_and_pipeline_inputs() -> None:
    triggers = _workflow("01-ci.yml")[True]
    paths = triggers["push"]["paths"]
    assert paths == triggers["pull_request"]["paths"]
    assert "pull_request" in triggers
    assert "workflow_dispatch" in triggers
    assert "workflow_call" in triggers

    def matches(pattern: str, path: str) -> bool:
        parts: list[str] = []
        index = 0
        while index < len(pattern):
            if pattern[index : index + 2] == "**":
                if index + 2 < len(pattern) and pattern[index + 2] == "/":
                    parts.append("(?:.*/)?")
                    index += 3
                else:
                    parts.append(".*")
                    index += 2
            elif pattern[index] == "*":
                parts.append("[^/]*")
                index += 1
            else:
                parts.append(re.escape(pattern[index]))
                index += 1
        return re.fullmatch("".join(parts), path) is not None

    def should_run(event: str, changed_paths: list[str]) -> bool:
        patterns = triggers[event]["paths"]
        included = False
        for path in changed_paths:
            path_included = False
            for pattern in patterns:
                negative = pattern.startswith("!")
                if matches(pattern.removeprefix("!"), path):
                    path_included = not negative
            included = included or path_included
        return included

    examples = {
        "app/static/css/components.css": True,
        "app/templates/base.html": True,
        "tests/layout/browser/dashboard.spec.mjs": True,
        "tools/browser_matrix.py": True,
        ".github/workflows/01-ci.yml": True,
        ".github/actions/setup-uv/action.yml": True,
        "pyproject.toml": True,
        "package-lock.json": True,
        "DESIGN.md": True,
        "docs/getting-started/installation.md": True,
        "docker/docker-compose.yml": True,
        ".agents/contracts/settings/settings-schema.json": True,
        "app/docs/README.md": False,
        "app/notes.txt": False,
        "tests/README.md": False,
        "tools/guide.md": False,
        ".agents/reference/adr-004.md": False,
        ".agents/reference/report.json": False,
        "docs/features/mail-queue.md": False,
        "docs/assets/metadata.yml": False,
        ".gitignore": False,
        ".dockerignore": False,
        "docker/Dockerfile": False,
        "README.md": False,
        "CHANGELOG.md": False,
    }
    for event in ("push", "pull_request"):
        for path, expected in examples.items():
            assert should_run(event, [path]) is expected, (event, path)
        assert should_run(event, ["docs/features/changes.md", "app/static/js/live.js"])


CANCEL_OUTSIDE_MAIN = "${{ github.event_name == 'pull_request' || github.ref != 'refs/heads/main' }}"
WORKFLOWS = [path.name for path in _yaml_files(ROOT / ".github/workflows")]
FORK_GUARD = "github.event.pull_request.head.repo.fork != true"
BOT_GUARD = "github.actor != 'dependabot[bot]'"
MAX_JOB_MINUTES = 30
# The CLAMAV group of the product gate alone takes about 35 minutes.
LONG_JOBS = {("02-product-gate.yml", "gate"): 75}


def test_required_ci_jobs_cannot_be_dropped_unnoticed() -> None:
    jobs = _workflow("01-ci.yml")["jobs"]
    required = {
        "manifest",
        "workflows",
        "dockerfile",
        "source-scan",
        "lint",
        "tests",
        "provisioning-root",
        "frontend",
        "e2e",
        "e2e-gate",
        "dms-integration",
        "dms-backup-restore",
        "coverage",
    }
    assert required <= set(jobs)
    assert set(jobs["coverage"]["needs"]) >= set(jobs) - {"coverage", "e2e"}
    assert jobs["coverage"]["if"] == "${{ always() }}"
    root = jobs["provisioning-root"]
    assert root["if"] == jobs["tests"]["if"]
    assert "permissions" not in root
    run = _step("provisioning-root", "pytest as root")["run"]
    assert "sudo env" in run and "sudo -E" not in run and "--preserve-env" not in run
    assert "tests/provisioning tests/deploy" in run and "-rs" in run


def test_product_gate_runs_every_group_with_the_capability_list_of_the_shipped_compose_file() -> None:
    gate = _workflow("02-product-gate.yml")
    triggers = gate[True]
    assert {"pull_request", "workflow_dispatch", "workflow_call"} <= set(triggers)
    assert triggers["workflow_call"]["secrets"]["RELEASE_TOKEN"]["required"] is True
    jobs = gate["jobs"]
    groups = {entry["groups"] for entry in jobs["gate"]["strategy"]["matrix"]["include"]}
    assert groups == {"START,LIFECYCLE,HANDLERS", "SECURITY", "CLAMAV"}
    run = next(step for step in jobs["gate"]["steps"] if step.get("name") == "Run the gate groups")["run"]
    assert "docker/docker-compose.yml" in run and "--cap-add" in run
    assert "run-limited" not in run
    assert "compose-smoke.sh" in _steps_text("02-product-gate.yml", "compose-smoke")
    # A green gate counts as the full gate only with its evidence file, so a missing file fails the job.
    steps = {step.get("name"): step for step in jobs["gate"]["steps"]}
    upload = steps["Upload the evidence"]["with"]
    assert upload["if-no-files-found"] == "error"
    assert upload["path"].endswith("evidence-*.json")
    summary = steps["Summarize the evidence"]["run"]
    assert "exit 1" in summary and "exit 0" not in summary
    assert steps["Upload the gate logs"]["if"] == "${{ always() }}"


def test_workflows_never_run_fork_code_with_the_base_repository_trust() -> None:
    for name in WORKFLOWS:
        workflow = _workflow(name)
        assert not {"pull_request_target", "workflow_run"} & set(workflow[True]), name
        assert workflow["permissions"] == {"contents": "read"}, name
        for job, data in workflow["jobs"].items():
            if (name, job) == ("03-docker-build.yml", "release"):
                assert data["permissions"] == {"contents": "write"}, (name, job)
                continue
            if (name, job) == ("06-dms-digest-watch.yml", "check"):
                assert data["permissions"] == {"contents": "read", "issues": "write"}, (name, job)
                continue
            assert set(data.get("permissions", {})) <= {"contents", "pages", "id-token"}, (name, job)
            assert data.get("permissions", {}).get("contents", "read") == "read", (name, job)
            if "permissions" in data:
                assert name == "04-docs-build.yml" and job == "deploy", (name, job)


def test_jobs_receiving_the_release_token_are_skipped_for_forks_and_dependabot() -> None:
    for name in WORKFLOWS:
        for job, data in _workflow(name)["jobs"].items():
            if "secrets.RELEASE_TOKEN" in _steps_text(name, job):
                assert FORK_GUARD in data["if"] and BOT_GUARD in data["if"], (name, job)


def _needs_closure(jobs: dict[str, dict[str, object]], job: str) -> set[str]:
    """The job and every job it waits for, directly or through other jobs."""
    seen: set[str] = set()
    pending = [job]
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        needs = jobs[current].get("needs", [])
        pending.extend([needs] if isinstance(needs, str) else needs)
    return seen


def _fork_unsafe_chain(jobs: dict[str, dict[str, object]], texts: dict[str, str], job: str) -> list[str]:
    """Jobs in the needs chain of `job` that are conditional or reference secrets."""
    return sorted(
        member for member in _needs_closure(jobs, job) if "if" in jobs[member] or "secrets." in texts.get(member, "")
    )


def test_token_free_checks_stay_available_to_fork_pull_requests() -> None:
    jobs = _workflow("01-ci.yml")["jobs"]
    texts = {job: _steps_text("01-ci.yml", job) for job in jobs}
    for job in ("manifest", "workflows", "dockerfile", "source-scan", "lint", "frontend"):
        assert _fork_unsafe_chain(jobs, texts, job) == [], job


def test_a_token_free_job_waiting_for_a_fork_skipped_job_is_detected() -> None:
    jobs = copy.deepcopy(_workflow("01-ci.yml")["jobs"])
    texts = {job: _steps_text("01-ci.yml", job) for job in jobs}
    jobs["frontend"]["needs"] = ["lint", "e2e"]
    assert _fork_unsafe_chain(jobs, texts, "frontend") == ["e2e", "wheels"]
    jobs["lint"]["needs"] = "tests"
    assert _fork_unsafe_chain(jobs, texts, "frontend") == ["e2e", "tests", "wheels"]


def test_workflow_and_action_files_are_found_with_both_yaml_suffixes(tmp_path: Path) -> None:
    for name in ("a.yml", "b.yaml", "c.txt"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "action.yaml").write_text("{}", encoding="utf-8")
    assert [path.name for path in _yaml_files(tmp_path)] == ["a.yml", "b.yaml"]
    assert [path.name for path in _yaml_files(tmp_path, recursive=True)] == ["a.yml", "b.yaml", "action.yaml"]


def test_check_coverage_report_fails_a_full_run_but_marks_a_token_free_run_partial() -> None:
    step = _step("coverage", "Report executed and skipped checks")
    assert step["env"]["TOKEN_SCOPE"].endswith("'full' || 'token-free' }}")
    assert "not a full acceptance" in step["run"]


def _run_coverage_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scope: str, results: dict[str, str]
) -> tuple[int, str]:
    step = _step("coverage", "Report executed and skipped checks")
    script = textwrap.dedent(step["run"].split("python3 - <<'PY'\n", 1)[1].rsplit("PY", 1)[0])
    monkeypatch.setenv("NEEDS_JSON", json.dumps({job: {"result": result} for job, result in results.items()}))
    monkeypatch.setenv("TOKEN_SCOPE", scope)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    gate = tmp_path / "gate.py"
    gate.write_text(script, encoding="utf-8")
    output = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(output):
        try:
            runpy.run_path(str(gate))
        except SystemExit as exit_:
            code = int(exit_.code or 0)
    return code, output.getvalue()


def _gate_results(**overrides: str) -> dict[str, str]:
    jobs = _workflow("01-ci.yml")["jobs"]["coverage"]["needs"]
    return {**dict.fromkeys(jobs, "success"), **overrides}


def test_check_coverage_gate_token_dependent_jobs_are_exactly_the_fork_guarded_ones() -> None:
    jobs = _workflow("01-ci.yml")["jobs"]
    guarded = {job for job in jobs["coverage"]["needs"] if FORK_GUARD in str(jobs[job].get("if", ""))}
    script = _step("coverage", "Report executed and skipped checks")["run"]
    declared = re.search(r"token_dependent = \{([^}]*)\}", script).group(1)
    assert set(re.findall(r'"([^"]+)"', declared)) == guarded


@pytest.mark.parametrize("job", ["manifest", "workflows", "dockerfile", "source-scan", "lint", "frontend"])
def test_check_coverage_gate_fails_a_skipped_token_free_job_on_a_fork_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, job: str
) -> None:
    results = _gate_results(**{job: "skipped"}, tests="skipped")
    assert _run_coverage_gate(monkeypatch, tmp_path, "token-free", results)[0] == 1


def test_check_coverage_gate_only_warns_for_skipped_token_dependent_jobs_on_a_fork_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    names = ["wheels", "tests", "provisioning-root", "e2e-gate", "dms-integration", "dms-backup-restore"]
    code, stdout = _run_coverage_gate(
        monkeypatch, tmp_path, "token-free", _gate_results(**dict.fromkeys(names, "skipped"))
    )
    assert code == 0
    assert "::warning::Partial check" in stdout


def test_check_coverage_gate_fails_every_skipped_job_and_every_failure_on_a_full_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _run_coverage_gate(monkeypatch, tmp_path, "full", _gate_results(tests="skipped"))[0] == 1
    assert _run_coverage_gate(monkeypatch, tmp_path, "token-free", _gate_results(tests="failure"))[0] == 1
    assert _run_coverage_gate(monkeypatch, tmp_path, "full", _gate_results())[0] == 0


def test_concurrency_cancels_superseded_runs_outside_main() -> None:
    for name in WORKFLOWS:
        group = _workflow(name)["concurrency"]
        if name == "03-docker-build.yml":
            assert group == {"group": "docker-release", "cancel-in-progress": False}
            continue
        assert group["cancel-in-progress"] == CANCEL_OUTSIDE_MAIN, name
        assert "github.ref" in group["group"] or "github.event_name" in group["group"], name


def _diagnostics_problems(jobs: dict[str, dict[str, object]]) -> list[str]:
    """Ways in which a Ruff failure or a contract failure could hide the other diagnosis."""
    allowed = {"tests": ["manifest", "wheels"]}
    problems = [
        f"{job} waits for another job" for job in ("lint", "tests") if jobs[job].get("needs") != allowed.get(job)
    ]
    steps = {job: {step.get("name"): step for step in jobs[job]["steps"]} for job in ("lint", "tests")}
    for job, name, condition in DIAGNOSTICS:
        step = steps[job][name]
        if step.get("if") != condition:
            problems.append(f"{name} is skipped after an earlier failure")
        if "continue-on-error" in step:
            problems.append(f"{name} may fail silently")
    if "Ruff check" not in steps["lint"] or "ruff check" not in steps["lint"]["Ruff check"]["run"]:
        problems.append("Ruff lint is not a step of its own")
    if "ruff format --check" not in steps["lint"]["Ruff format check"]["run"]:
        problems.append("Ruff format is not a step of its own")
    if "check_contracts.py" not in steps["tests"]["Contract artifacts match the code"]["run"]:
        problems.append("contract check is not a step of its own")
    return problems


def test_ruff_and_contract_diagnostics_stay_independent() -> None:
    assert _diagnostics_problems(copy.deepcopy(_workflow("01-ci.yml")["jobs"])) == []


def test_a_ruff_or_contract_failure_hiding_the_other_diagnosis_is_detected() -> None:
    jobs = copy.deepcopy(_workflow("01-ci.yml")["jobs"])
    jobs["lint"]["needs"] = ["tests"]
    del jobs["tests"]["steps"][-2]["if"]
    jobs["lint"]["steps"][-1]["continue-on-error"] = True
    jobs["lint"]["steps"][-1]["run"] = "ruff check . && ruff format --check ."
    assert _diagnostics_problems(jobs) == [
        "lint waits for another job",
        "Ruff format check may fail silently",
        "Contract artifacts match the code is skipped after an earlier failure",
    ]


def test_zizmor_is_installed_checksum_verified_and_runs_next_to_actionlint() -> None:
    job = _workflow("01-ci.yml")["jobs"]["workflows"]
    names = [step.get("name") for step in job["steps"]]
    assert names.index("actionlint") < names.index("Install zizmor") < names.index("zizmor")
    install = _step("workflows", "Install zizmor")
    assert re.fullmatch(r"[0-9a-f]{64}", install["env"]["ZIZMOR_SHA256"])
    assert "sha256sum --check --strict" in install["run"]
    assert "zizmor" in _step("workflows", "zizmor")["run"]
    assert "continue-on-error" not in _step("workflows", "zizmor")


def test_zizmor_has_no_severity_filter_and_only_narrow_exceptions() -> None:
    run = _step("workflows", "zizmor")["run"]
    assert "--min-confidence" not in run
    assert "--persona" not in run
    assert "--no-ignores" not in run
    exceptions = []
    for path in _yaml_files(ROOT / ".github", recursive=True):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "zizmor:" in line:
                exceptions.append((path.name, number, line.strip()))
    assert exceptions
    for name, number, line in exceptions:
        assert re.fullmatch(
            r"(uses: \./\S+ # zizmor: ignore\[self-repository\]"
            r"|version: 'latest' # zizmor: ignore\[unpinned-tools\]) \S.*",
            line,
        ), f"{name}:{number} is not a narrow exception: {line}"
    for suffix in sorted(YAML_SUFFIXES):
        assert not (ROOT / ".github" / f"zizmor{suffix}").exists()
        assert not (ROOT / f"zizmor{suffix}").exists()


def _zizmor_options() -> list[str]:
    """Scan options of the productive zizmor call, without binary and scan target."""
    line = next(ln for ln in _step("workflows", "zizmor")["run"].splitlines() if '/zizmor" ' in ln)
    tokens = shlex.split(line)
    return tokens[1:-1]


def _zizmor_binary() -> str:
    found = shutil.which("zizmor")
    if found:
        return found
    if os.environ.get("CI"):
        pytest.fail("zizmor is not installed; the CI job must install the pinned binary")
    pytest.skip("zizmor is not installed locally (skipped only outside CI, where the job installs it)")


LOW_FINDING_WORKFLOW = """\
name: low
on: push
permissions: {}
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout/.@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          persist-credentials: false
"""


LOW_EXIT_CODE = 12


def _run_zizmor(binary: str, args: list[str], target: Path) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key != "GH_TOKEN"}
    return subprocess.run(  # noqa: S603 pinned zizmor binary, arguments from 01-ci.yml, no shell
        [binary, *args], cwd=target, env=env, capture_output=True, text=True, timeout=120, check=False
    )


def test_pinned_zizmor_reports_a_low_severity_finding_with_the_productive_options(tmp_path: Path) -> None:
    binary = _zizmor_binary()
    install = _step("workflows", "Install zizmor")["env"]["ZIZMOR_VERSION"]
    version = _run_zizmor(binary, ["--version"], tmp_path).stdout
    assert install in version, f"zizmor {install} is pinned in 01-ci.yml, found {version.strip()}"
    workflow_dir = tmp_path / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    (workflow_dir / "low.yml").write_text(LOW_FINDING_WORKFLOW, encoding="utf-8")
    options = _zizmor_options()
    assert options, "the productive zizmor call has no scan options to reuse"
    result = _run_zizmor(binary, [*options, "."], tmp_path)
    # LOW_EXIT_CODE is zizmor's "lowest finding is low"; a severity filter would hide it and exit 0.
    assert result.returncode == LOW_EXIT_CODE, (result.returncode, result.stdout, result.stderr)
    assert "title=obfuscation" in result.stdout
    assert "low.yml:8" in result.stdout


def test_zizmor_tests_use_the_same_pin_as_the_workflow_job() -> None:
    assert _step("tests", "Install zizmor")["env"] == _step("workflows", "Install zizmor")["env"]


def test_dockerfile_is_checked_before_every_image_build() -> None:
    assert "docker build --check -f docker/Dockerfile ." in _step("dockerfile", "docker build --check")["run"]
    for workflow, job in [("03-docker-build.yml", "image"), ("05-security.yml", "image")]:
        steps = _workflow(workflow)["jobs"][job]["steps"]
        names = [step.get("name", "") for step in steps]
        build = next(i for i, step in enumerate(steps) if "build-push-action" in step.get("uses", ""))
        check = names.index("Dockerfile check before the build")
        assert check < build, (workflow, job)


def test_ci_sizing_relies_on_runner_isolation_and_bounded_jobs() -> None:
    for name in WORKFLOWS:
        for job, data in _workflow(name)["jobs"].items():
            if "uses" in data:
                continue
            assert 0 < data["timeout-minutes"] <= LONG_JOBS.get((name, job), MAX_JOB_MINUTES), (name, job)
            for step in data["steps"]:
                run = step.get("run", "")
                invokes = re.search(r"(?<![\w/-])(?:tools/)?(?:run-limited\.sh|test-budget\.mjs)\s+(?!-)", run)
                assert not invokes or "shellcheck" in run, (name, job, step.get("name"))


def test_secrets_reach_only_the_steps_that_need_them_and_never_a_script_text() -> None:
    allowed_inputs = {"release-token", "secrets"}
    for name in WORKFLOWS:
        workflow = _workflow(name)
        assert "secrets." not in str(workflow.get("env", "")), name
        for job, data in workflow["jobs"].items():
            assert "secrets." not in str(data.get("env", "")), (name, job)
            for step in data.get("steps", []):
                where = (name, job, step.get("name"))
                assert "secrets." not in step.get("run", ""), where
                assert "secrets." not in str(step.get("with", {}).get("build-args", "")), where
                for key, value in step.get("with", {}).items():
                    if "secrets." in str(value):
                        assert key in allowed_inputs, where
                        assert "secrets.RELEASE_TOKEN" in str(value) and "secrets.GITHUB" not in str(value), where


PYTHON_JOBS = ["tests", "provisioning-root", "e2e", "dms-integration", "dms-backup-restore"]


def test_version_and_lock_consistency_is_checked_before_every_python_job() -> None:
    jobs = _workflow("01-ci.yml")["jobs"]
    manifest = _step("manifest", "Version matches uv.lock")
    assert manifest["run"] == "python3 tools/check_version_consistency.py"
    assert "secrets." not in _steps_text("01-ci.yml", "manifest")
    assert "if" not in jobs["manifest"]
    for job in PYTHON_JOBS:
        assert "manifest" in jobs[job]["needs"], job
    assert "manifest" in jobs["coverage"]["needs"]
    install = _workflow_action("setup-python-env")["runs"]["steps"][-1]["run"]
    assert "uv export --frozen" in install and "private_wheels.py requirements" in install


def test_ruff_job_installs_the_pinned_ruff_without_the_project_resolver_or_secrets() -> None:
    text = _steps_text("01-ci.yml", "lint")
    for forbidden in ("uv sync", "uv run", "uv lock", "setup-python-env", "secrets.", "--no-verify"):
        assert forbidden not in text, forbidden
    install = _step("lint", "Install the pinned Ruff")
    assert "pyproject.toml" in install["run"]
    assert 'uv tool install "ruff==${version}"' in install["run"]
    assert install["id"] == "ruff"
    assert "continue-on-error" not in install
    pinned = re.search(r'"ruff==(\S+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pinned is not None


def test_uv_is_unpinned_in_one_place_and_every_job_uses_it() -> None:
    setup = _workflow_action("setup-uv")["runs"]["steps"]
    assert len(setup) == 1
    assert not re.search(r"\d", str(setup[0]["with"]["version"]))
    for path in _yaml_files(ROOT / ".github", recursive=True):
        text = path.read_text(encoding="utf-8")
        direct = "astral-sh/setup-uv" in text
        assert direct == (path.stem == "action" and path.parent.name == "setup-uv"), path
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    installs = re.findall(r"pip install\b[^\n]*?\buv\b(\S*)", dockerfile)
    assert len(installs) == 1
    assert not re.search(r"[=<>~!@]", installs[0])
    assert "./.github/actions/setup-uv" in _steps_text("01-ci.yml", "lint")
    setup_env = _workflow_action("setup-python-env")["runs"]["steps"]
    assert any(step.get("uses", "").startswith("./.github/actions/setup-uv") for step in setup_env)


def test_dockerfile_pins_the_dms_base_to_the_release_metadata() -> None:
    release = json.loads((ROOT / "app/adapters/dms_release.json").read_text(encoding="utf-8"))
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert f"ARG DMS_IMAGE={release['image']}@{release['digest']}\n" in dockerfile
    assert "FROM ${DMS_IMAGE}" in dockerfile


def test_playwright_artifacts_are_required_only_when_the_specs_started() -> None:
    specs = _step("e2e", "Playwright specs")
    assert specs["id"] == "specs"
    upload = _step("e2e", "Upload Playwright report and traces")
    assert upload["if"] == "${{ !cancelled() && steps.specs.outcome != 'skipped' }}"
    assert upload["with"]["if-no-files-found"] == "error"
    assert "continue-on-error" not in upload
