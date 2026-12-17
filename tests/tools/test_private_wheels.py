"""tools/private_wheels.py and the Dockerfile contract that the shipped wheels are the tested ones."""

from __future__ import annotations

import re
from pathlib import Path

import private_wheels
import pytest

ROOT = Path(__file__).resolve().parents[2]
GIT = "https://github.com/Gill-Bates/python-libraries.git"
LOCK = f"""
[[package]]
name = "gillbates-demo"
version = "1.2.3"
source = {{ git = "{GIT}?subdirectory=packages%2Fdemo&rev=gillbates-demo-v1.2.3#abc123" }}

[[package]]
name = "other"
version = "9"
source = {{ registry = "https://pypi.org/simple" }}
"""
PYPROJECT = '[tool.uv.sources]\ngillbates-demo = { git = "x", rev = "gillbates-demo-v1.2.3" }\n'


def _files(tmp_path: Path, pyproject: str = PYPROJECT) -> tuple[Path, Path]:
    lock = tmp_path / "uv.lock"
    lock.write_text(LOCK, encoding="utf-8")
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text(pyproject, encoding="utf-8")
    return lock, manifest


def test_requirements_pin_the_locked_commit(tmp_path: Path) -> None:
    lock, manifest = _files(tmp_path)
    assert private_wheels.requirements(lock, manifest) == [
        "gillbates-demo @ git+https://github.com/Gill-Bates/python-libraries.git@abc123#subdirectory=packages/demo"
    ]


def test_requirements_fail_when_pyproject_and_lock_name_different_tags(tmp_path: Path) -> None:
    lock, manifest = _files(tmp_path, PYPROJECT.replace("v1.2.3", "v1.2.4"))
    with pytest.raises(ValueError, match="disagree"):
        private_wheels.requirements(lock, manifest)


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (["gillbates_demo-1.2.3-cp314-cp314-linux_x86_64.whl"], None),
        ([], "missing wheel"),
        (["gillbates_demo-1.2.2-cp314-cp314-linux_x86_64.whl"], "locks 1.2.3"),
        (
            ["gillbates_demo-1.2.3-cp314-cp314-linux_x86_64.whl", "gillbates_extra-1.0-cp314-cp314-linux_x86_64.whl"],
            "not in uv.lock",
        ),
    ],
)
def test_verify_accepts_exactly_the_locked_wheels(tmp_path: Path, names: list[str], message: str | None) -> None:
    lock, _ = _files(tmp_path)
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for name in names:
        (wheels / name).touch()
    if message is None:
        assert len(private_wheels.verify(wheels, lock)) == 1
    else:
        with pytest.raises(ValueError, match=message):
            private_wheels.verify(wheels, lock)


def test_the_repository_lock_and_manifest_agree() -> None:
    assert private_wheels.requirements(ROOT / "uv.lock", ROOT / "pyproject.toml")


def test_both_dockerfiles_use_the_same_python_image() -> None:
    pattern = re.compile(r"^ARG PYTHON_IMAGE=(\S+)$", re.MULTILINE)
    image = pattern.search((ROOT / "docker/Dockerfile").read_text(encoding="utf-8"))
    wheels = pattern.search((ROOT / "docker/Dockerfile.wheels").read_text(encoding="utf-8"))
    assert image and wheels and image[1] == wheels[1]


def test_the_image_installs_the_wheels_context_and_never_rebuilds_them() -> None:
    dockerfile = (ROOT / "docker/Dockerfile").read_text(encoding="utf-8")
    assert "FROM scratch AS wheels" in dockerfile
    assert "from=wheels,target=/tmp/libs-wheels" in dockerfile
    assert "uv sync" not in dockerfile and "git+" not in dockerfile
