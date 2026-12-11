#!/usr/bin/env python3
#
# tests/services/test_dms_start_writer.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The manager-side writer of the DMS start files: account, certificate, master account, value files."""

from __future__ import annotations

import errno
import json
import stat
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from passlib.hash import sha512_crypt

from app.adapters.formats import ACCOUNTS_FORMAT
from app.adapters.v17 import MANAGED_FILES
from app.adapters.v17.start_set import (
    ALLOWED_VARIABLES,
    DMS_MANAGED_MOUNT,
    START_VALUE_DIR,
    render_value_files,
    v17_start_settings,
    value_file_pointers,
)
from app.adapters.version_declaration import REVIEWED_RELEASES, SHIPPED_RELEASE, load_shipped_release
from app.config import volume as volume_module
from app.config.volume import LockTimeoutError, ManagedVolume
from app.executor_link import ExecutorLink
from app.provisioning.master import CREDENTIAL_FILE, MASTER_USER, MASTERS_FILE, build_master, verify_masters_file
from app.provisioning.tls import CERT_FILE, KEY_FILE, validate_pair
from app.security.dms_password_hash import Sha512CryptHasher
from app.services import dms_start_writer as writer_module
from app.services.dms_start_writer import (
    DmsStartWriter,
    StartPlan,
    StartWriteError,
    WriterDirectories,
    install_certificate,
)
from tests.executor_world import ExecutorWorld

if TYPE_CHECKING:
    from collections.abc import Callable

HOSTNAME = "mail.acme-corp.de"
ADDRESS = "postmaster@acme-corp.de"
CREDENTIAL = "Tr1cky-Postmaster-Pass"
PREFIX = "{SHA512-CRYPT}"
PRIVATE_MODE = 0o600
PUBLIC_MODE = 0o644
KEY_MODE = 0o440


def make_plan(password_hash: str | None = None, *, self_signed: bool = True) -> StartPlan:
    return StartPlan(
        variables=v17_start_settings(ssl_type="manual", postmaster=ADDRESS, hostname=HOSTNAME),
        hostname=HOSTNAME,
        postmaster_address=ADDRESS,
        postmaster_hash=password_hash or PREFIX + Sha512CryptHasher().hash(CREDENTIAL),
        self_signed=self_signed,
    )


@pytest.fixture
def dirs(executor_world: ExecutorWorld) -> WriterDirectories:
    root = executor_world.root
    return WriterDirectories(executor_world.paths.managed_dir, root / "tls", root / "secrets", root / "config")


@pytest.fixture
def staging(executor_world: ExecutorWorld) -> Path:
    return executor_world.link.staging_dir


def test_the_wizard_password_works_for_the_written_account(dirs: WriterDirectories) -> None:
    DmsStartWriter(dirs).write(make_plan())
    (entry,) = ACCOUNTS_FORMAT.parse((dirs.managed / "postfix-accounts.cf").read_text()).entries
    assert entry.address == ADDRESS
    assert sha512_crypt.verify(CREDENTIAL, entry.password_hash.removeprefix(PREFIX))


def test_write_waits_for_the_volume_lock_and_fails_cleanly_when_it_stays_taken(
    dirs: WriterDirectories,
) -> None:
    plan = make_plan()
    DmsStartWriter(dirs).write(plan)
    other = ManagedVolume(dirs.managed, ())
    writer = DmsStartWriter(dirs, volume=ManagedVolume(dirs.managed, (), lock_timeout=0.1))
    value_dir = dirs.managed / START_VALUE_DIR
    before = {path.name: path.read_text() for path in value_dir.iterdir()}
    with other.lock(), pytest.raises(StartWriteError, match="could not be locked"):
        writer.write(plan)
    assert {path.name: path.read_text() for path in value_dir.iterdir()} == before


def test_the_writer_holds_the_volume_lock_while_it_writes(dirs: WriterDirectories) -> None:
    probe = ManagedVolume(dirs.managed, (), lock_timeout=0.05)
    seen: list[bool] = []

    def completed() -> bool:
        try:
            with probe.lock():
                seen.append(False)
        except LockTimeoutError:
            seen.append(True)
        return False

    DmsStartWriter(dirs, setup_completed=completed).write(make_plan())
    assert seen == [True]


def test_after_the_setup_is_completed_no_start_value_file_is_written(dirs: WriterDirectories) -> None:
    plan = make_plan()
    DmsStartWriter(dirs).write(plan)
    value_dir = dirs.managed / START_VALUE_DIR
    before = {path.name: path.read_text() for path in value_dir.iterdir()}
    done = DmsStartWriter(dirs, setup_completed=lambda: True)
    with pytest.raises(StartWriteError, match="setup is completed"):
        done.write(make_plan())
    assert {path.name: path.read_text() for path in value_dir.iterdir()} == before


def test_one_value_file_per_variable_matches_the_compose_pointers(dirs: WriterDirectories) -> None:
    plan = make_plan()
    DmsStartWriter(dirs).write(plan)
    written = {path.name: path.read_text() for path in (dirs.managed / START_VALUE_DIR).iterdir()}
    assert written == dict(plan.variables)
    assert written["TZ"] == "Etc/UTC"
    pointers = value_file_pointers()
    assert set(pointers) == {f"{name}__FILE" for name in ALLOWED_VARIABLES}
    for variable, target in pointers.items():
        name = variable.removesuffix("__FILE")
        assert target == f"{DMS_MANAGED_MOUNT}/{START_VALUE_DIR}/{name}"


def test_the_self_signed_certificate_fits_the_host_and_the_key_stays_private(dirs: WriterDirectories) -> None:
    DmsStartWriter(dirs).write(make_plan())
    assert dirs.tls is not None
    validate_pair((dirs.tls / CERT_FILE).read_bytes(), (dirs.tls / KEY_FILE).read_bytes(), HOSTNAME)
    assert stat.S_IMODE((dirs.tls / KEY_FILE).stat().st_mode) == KEY_MODE


def _secrets_snapshot(directory: Path) -> dict[str, tuple[bytes, int]]:
    return {item.name: (item.read_bytes(), item.stat().st_mtime_ns) for item in directory.iterdir()}


def test_the_wizard_installs_the_hash_of_exactly_the_prepared_credential(dirs: WriterDirectories) -> None:
    assert dirs.manager_secrets is not None
    before = _secrets_snapshot(dirs.manager_secrets)
    prepared = json.loads((dirs.manager_secrets / CREDENTIAL_FILE).read_text())
    plan = make_plan()
    DmsStartWriter(dirs).write(plan)
    DmsStartWriter(dirs).write(plan)
    assert prepared["username"] == MASTER_USER
    assert verify_masters_file((dirs.managed / MASTERS_FILE).read_bytes(), prepared["password"])
    # Nothing is generated or written into the secrets directory by the manager.
    assert _secrets_snapshot(dirs.manager_secrets) == before


def test_a_missing_or_unusable_prepared_credential_stops_the_activation_with_a_recovery_hint(
    dirs: WriterDirectories,
) -> None:
    assert dirs.manager_secrets is not None
    path = dirs.manager_secrets / CREDENTIAL_FILE
    plan = make_plan()
    for damage in (path.unlink, lambda: (path.write_text("not json"), path.chmod(0o440))):
        damage()
        with pytest.raises(StartWriteError, match="image bootstrap generates it"):
            DmsStartWriter(dirs).write(plan)
        assert not (dirs.managed / MASTERS_FILE).exists()
        assert _value_files(dirs) == set()
        assert [item.name for item in dirs.manager_secrets.iterdir()] in ([], [CREDENTIAL_FILE])


def test_an_existing_foreign_master_account_is_refused_and_never_changed(dirs: WriterDirectories) -> None:
    foreign = build_master().masters_file
    dirs.managed.mkdir(exist_ok=True)
    (dirs.managed / MASTERS_FILE).write_bytes(foreign)
    (dirs.managed / MASTERS_FILE).chmod(PUBLIC_MODE)
    with pytest.raises(StartWriteError, match="master entry that does not match"):
        DmsStartWriter(dirs).write(make_plan())
    assert (dirs.managed / MASTERS_FILE).read_bytes() == foreign
    assert _value_files(dirs) == set()


def test_the_config_root_links_every_managed_file(dirs: WriterDirectories) -> None:
    DmsStartWriter(dirs).write(make_plan())
    assert dirs.config is not None
    for name in (*MANAGED_FILES, MASTERS_FILE):
        assert (dirs.config / name).readlink().as_posix() == f"managed/{name}"


def test_a_repeated_write_keeps_account_certificate_and_master(dirs: WriterDirectories) -> None:
    writer = DmsStartWriter(dirs)
    plan = make_plan()
    writer.write(plan)
    assert dirs.tls is not None
    before = [(dirs.tls / KEY_FILE).read_bytes(), (dirs.managed / MASTERS_FILE).read_bytes()]
    writer.write(plan)
    assert [(dirs.tls / KEY_FILE).read_bytes(), (dirs.managed / MASTERS_FILE).read_bytes()] == before
    assert len(ACCOUNTS_FORMAT.parse((dirs.managed / "postfix-accounts.cf").read_text()).entries) == 1


def test_another_password_for_the_postmaster_is_refused_with_a_correction(dirs: WriterDirectories) -> None:
    DmsStartWriter(dirs).write(make_plan())
    other = make_plan(PREFIX + Sha512CryptHasher().hash("another-password"))
    with pytest.raises(StartWriteError, match=r"postmaster@acme-corp\.de.*remove that line"):
        DmsStartWriter(dirs).write(other)


def test_other_accounts_stay_when_the_postmaster_is_added(dirs: WriterDirectories) -> None:
    existing = dirs.managed / "postfix-accounts.cf"
    existing.write_text(f"alice@acme-corp.de|{PREFIX}$6$salt$hash")
    existing.chmod(0o644)
    DmsStartWriter(dirs).write(make_plan())
    entries = ACCOUNTS_FORMAT.parse((dirs.managed / "postfix-accounts.cf").read_text()).entries
    assert [entry.address for entry in entries] == ["alice@acme-corp.de", ADDRESS]


def test_the_postmaster_account_file_is_private_when_created_and_when_extended(dirs: WriterDirectories) -> None:
    path = dirs.managed / "postfix-accounts.cf"
    DmsStartWriter(dirs).write(make_plan())
    assert path.stat().st_mode & 0o777 == PRIVATE_MODE
    path.unlink()
    path.write_text(f"alice@acme-corp.de|{PREFIX}$6$salt$hash\n")
    path.chmod(0o644)
    DmsStartWriter(dirs).write(make_plan())
    assert path.stat().st_mode & 0o777 == PRIVATE_MODE


def _accounts_of_size(size: int) -> bytes:
    head = f"alice@acme-corp.de|{PREFIX}$6$salt$hash\n".encode()
    count = size // len(head) - 1
    tail = f"bob@acme-corp.de|{PREFIX}$6$salt$".encode()
    return head * count + tail + b"h" * (size - len(head) * count - len(tail) - 1) + b"\n"


def test_an_account_file_at_the_size_limit_is_read_completely(dirs: WriterDirectories) -> None:
    path = dirs.managed / "postfix-accounts.cf"
    path.write_bytes(_accounts_of_size(1_000_000))
    path.chmod(0o644)
    DmsStartWriter(dirs).write(make_plan())
    assert path.read_bytes().startswith(_accounts_of_size(1_000_000))
    assert ADDRESS in path.read_text()


def test_an_oversized_account_file_is_refused_and_stays_byte_identical(dirs: WriterDirectories) -> None:
    path = dirs.managed / "postfix-accounts.cf"
    original = _accounts_of_size(1_000_001)
    path.write_bytes(original)
    path.chmod(0o644)
    with pytest.raises(StartWriteError, match="larger than"):
        DmsStartWriter(dirs).write(make_plan())
    assert path.read_bytes() == original


@pytest.mark.parametrize("kind", ["regular-file", "foreign-link"])
def test_a_foreign_config_entry_is_refused_before_the_setup_is_marked(
    kind: str, dirs: WriterDirectories, executor_world: ExecutorWorld, tmp_path: Path
) -> None:
    assert dirs.config is not None
    stale = dirs.config / "postfix-accounts.cf"
    if kind == "regular-file":
        stale.write_text("old@acme-corp.de|{SHA512-CRYPT}$6$x$y\n")
    else:
        stale.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(StartWriteError, match=r"postfix-accounts\.cf"):
        DmsStartWriter(dirs).write(make_plan())
    assert stale.is_symlink() == (kind == "foreign-link")
    assert not executor_world.link.setup_marker.exists()
    assert executor_world.supervisor.starts == 0
    assert not (dirs.config / MASTERS_FILE).is_symlink()


def test_a_symlinked_target_is_refused_and_left_alone(dirs: WriterDirectories, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.write_text("keep")
    (dirs.managed / "postfix-accounts.cf").symlink_to(outside)
    with pytest.raises(StartWriteError, match="symbolic link"):
        DmsStartWriter(dirs).write(make_plan())
    assert outside.read_text() == "keep"


def test_a_foreign_writable_target_is_refused(dirs: WriterDirectories) -> None:
    target = dirs.managed / "postfix-accounts.cf"
    target.write_text("")
    target.chmod(0o666)
    with pytest.raises(StartWriteError, match="writable by group or others"):
        DmsStartWriter(dirs).write(make_plan())


def _plant_timezone_target(directory: Path, kind: str, tmp_path: Path) -> Path:
    target = directory / "TZ"
    if kind == "symlink":
        outside = tmp_path / "outside-tz"
        outside.write_text("Europe/Berlin")
        target.symlink_to(outside)
        return outside
    if kind == "directory":
        target.mkdir()
    else:
        target.write_text("Etc/UTC")
        target.chmod(0o666)
    return target


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("symlink", "symbolic link"),
        ("directory", "not a regular file"),
        ("foreign-writable", "writable by group or others"),
    ],
)
def test_an_unsafe_staged_timezone_file_is_refused_and_left_alone(
    dirs: WriterDirectories, staging: Path, tmp_path: Path, kind: str, message: str
) -> None:
    protected = _plant_timezone_target(staging, kind, tmp_path)
    before = protected.read_text() if protected.is_file() else None
    with pytest.raises(StartWriteError, match=message):
        DmsStartWriter(dirs).write(make_plan())
    assert (protected.read_text() if protected.is_file() else None) == before
    assert not (staging / "OVERRIDE_HOSTNAME").exists()
    assert _value_files(dirs) == set()


def test_a_start_plan_with_another_timezone_writes_no_value_file(dirs: WriterDirectories) -> None:
    plan = make_plan()
    bad = StartPlan(
        variables={**plan.variables, "TZ": "Europe/Berlin"},
        hostname=plan.hostname,
        postmaster_address=plan.postmaster_address,
        postmaster_hash=plan.postmaster_hash,
        self_signed=plan.self_signed,
    )
    with pytest.raises(StartWriteError, match="TZ must be Etc/UTC"):
        DmsStartWriter(dirs).write(bad)
    assert "TZ" not in _value_files(dirs)


def test_a_missing_tls_mount_names_the_cause(dirs: WriterDirectories) -> None:
    writer = DmsStartWriter(WriterDirectories(dirs.managed))
    with pytest.raises(StartWriteError, match="no TLS directory"):
        writer.write(make_plan())


def test_the_shipped_release_is_the_only_reviewed_pair() -> None:
    release = load_shipped_release()
    assert release == SHIPPED_RELEASE
    assert {release.version: release.digest} == REVIEWED_RELEASES
    assert release.reference.startswith("ghcr.io/docker-mailserver/docker-mailserver:17.0.0@sha256:")


def _hostname_file(dirs: WriterDirectories) -> Path:
    return dirs.managed / START_VALUE_DIR / "OVERRIDE_HOSTNAME"


def _value_files(dirs: WriterDirectories) -> set[str]:
    directory = dirs.managed / START_VALUE_DIR
    return {path.name for path in directory.iterdir()} if directory.exists() else set()


def test_the_commit_order_puts_the_hostname_last_whatever_the_insertion_order() -> None:
    settings = v17_start_settings(ssl_type="manual", postmaster=ADDRESS, hostname=HOSTNAME)
    reordered = {"OVERRIDE_HOSTNAME": HOSTNAME, **{k: v for k, v in settings.items() if k != "OVERRIDE_HOSTNAME"}}
    for variant in (settings, reordered):
        order = list(render_value_files(variant))
        assert order[-1] == f"{START_VALUE_DIR}/OVERRIDE_HOSTNAME"
        assert sorted(order[:-1]) == order[:-1]
        assert len(order) == len(variant)


def test_an_interruption_never_stages_a_hostname_with_missing_dependencies(
    dirs: WriterDirectories, staging: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = make_plan()
    total = len(plan.variables)
    for position in range(total):
        for leftover in staging.iterdir():
            leftover.unlink()
        calls = 0

        def fail_at_position(*_args: object, _position: int = position) -> None:
            nonlocal calls
            calls += 1
            if calls > _position:
                raise OSError(errno.EIO, "injected interruption")

        active_before = _value_files(dirs)
        with monkeypatch.context() as patch:
            patch.setattr(writer_module.Path, "replace", _fail_value_rename(fail_at_position))
            with pytest.raises(StartWriteError):
                DmsStartWriter(dirs).write(plan)
        present = {path.name for path in staging.iterdir()}
        assert "OVERRIDE_HOSTNAME" not in present
        assert len(present) == position
        assert not [name for name in present if name.endswith(".tmp")]
        # The executor was never asked, so the active values stay as they were.
        assert _value_files(dirs) == active_before
        DmsStartWriter(dirs).write(plan)
        assert _value_files(dirs) == set(plan.variables)
        assert _hostname_file(dirs).read_text() == HOSTNAME


def _fail_value_rename(check: Callable[[], None]) -> Callable[..., Path]:
    original = Path.replace

    def replace(self: Path, target: Path | str) -> Path:
        if self.parent.name == START_VALUE_DIR:
            check()
        return original(self, target)

    return replace


def test_every_write_commits_the_hostname_file_last_also_when_it_is_replaced(
    dirs: WriterDirectories, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = make_plan()
    replaced: list[str] = []
    original = Path.replace

    def record(self: Path, target: Path | str) -> Path:
        if self.parent.name == START_VALUE_DIR:
            replaced.append(Path(target).name)
        return original(self, target)

    monkeypatch.setattr(writer_module.Path, "replace", record)
    for _ in range(2):
        replaced.clear()
        DmsStartWriter(dirs).write(plan)
        assert replaced[-1] == "OVERRIDE_HOSTNAME"
        assert set(replaced) == set(plan.variables)


def test_a_supplied_pair_is_installed_by_the_executor_with_group_readable_key(
    dirs: WriterDirectories, executor_world: ExecutorWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert dirs.tls is not None
    staged_key_modes: list[int] = []
    real_call = ExecutorLink.call

    def recording_call(link: ExecutorLink, operation: str, *args: object, **kwargs: object) -> object:
        if operation == "install-tls":
            staged_key_modes.append((link.tls_staging_dir / KEY_FILE).stat().st_mode & 0o777)
        return real_call(link, operation, *args, **kwargs)

    monkeypatch.setattr(ExecutorLink, "call", recording_call)
    cert_pem, key_pem = writer_module.generate_self_signed(HOSTNAME)
    install_certificate(cert_pem.decode(), key_pem.decode())
    assert (dirs.tls / KEY_FILE).stat().st_mode & 0o777 == KEY_MODE
    assert (dirs.tls / CERT_FILE).stat().st_mode & 0o777 == PUBLIC_MODE
    assert not validate_pair((dirs.tls / CERT_FILE).read_bytes(), (dirs.tls / KEY_FILE).read_bytes(), HOSTNAME).expired
    assert not [path for path in dirs.tls.iterdir() if path.name.endswith(".tmp")]
    assert staged_key_modes == [PRIVATE_MODE]
    assert not list(executor_world.paths.tls_staging.iterdir())


def test_an_unreadable_pair_is_refused_before_anything_is_staged(dirs: WriterDirectories) -> None:
    assert dirs.tls is not None
    with pytest.raises(StartWriteError, match="cannot be read"):
        install_certificate("x", "y")
    assert not list(dirs.tls.iterdir())


def test_a_refused_installation_by_the_executor_is_reported_and_installs_nothing(dirs: WriterDirectories) -> None:
    assert dirs.tls is not None
    cert_pem, _ = writer_module.generate_self_signed(HOSTNAME)
    _, other_key = writer_module.generate_self_signed(HOSTNAME)
    with pytest.raises(StartWriteError, match="does not belong"):
        install_certificate(cert_pem.decode(), other_key.decode())
    assert not list(dirs.tls.iterdir())


def test_a_writer_waits_for_a_volume_user_in_another_thread_and_writes_after_the_release(
    dirs: WriterDirectories, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = make_plan()
    polling = threading.Event()
    real_sleep = time.sleep

    def signalling_sleep(seconds: float) -> None:
        polling.set()
        real_sleep(seconds)

    monkeypatch.setattr(volume_module.time, "sleep", signalling_sleep)
    finished: list[str] = []

    def write() -> None:
        DmsStartWriter(dirs, volume=ManagedVolume(dirs.managed, (), lock_timeout=30)).write(plan)
        finished.append("written")

    holder = ManagedVolume(dirs.managed, ())
    thread = threading.Thread(target=write)
    with holder.lock():
        thread.start()
        # The writer only polls for the lock after it failed to take it: the signal proves it is waiting.
        assert polling.wait(timeout=10)
        assert _value_files(dirs) == set()
        assert finished == []
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert finished == ["written"]
    assert {path.name for path in (dirs.managed / START_VALUE_DIR).iterdir()} == set(plan.variables)


def test_the_wizard_stages_the_values_and_never_writes_into_managed_start(
    dirs: WriterDirectories, executor_world: ExecutorWorld
) -> None:
    before_apply: dict[str, list[str]] = {}

    def snapshot() -> None:
        before_apply["active"] = sorted(_value_files(dirs))
        before_apply["staging"] = sorted(path.name for path in executor_world.link.staging_dir.iterdir())

    executor_world.executor.after_read = snapshot
    DmsStartWriter(dirs).write(make_plan())
    # When the executor has read the staged files, the wizard has put nothing into the active directory yet.
    assert before_apply["active"] == []
    assert "OVERRIDE_HOSTNAME" in before_apply["staging"]
    assert _hostname_file(dirs).read_text() == HOSTNAME
    assert (dirs.managed / "start" / "TZ").read_text() == "Etc/UTC"
    assert (dirs.managed / "postfix-accounts.cf").is_file()


def test_the_staged_names_are_the_value_file_names_of_the_adapter(
    dirs: WriterDirectories, executor_world: ExecutorWorld
) -> None:
    DmsStartWriter(dirs).write(make_plan())
    staged = {path.name for path in executor_world.link.staging_dir.iterdir()}
    assert staged == _value_files(dirs)
    assert START_VALUE_DIR not in staged


def test_the_setup_marker_and_the_dms_start_follow_a_successful_write(
    dirs: WriterDirectories, executor_world: ExecutorWorld
) -> None:
    assert not executor_world.link.setup_marker.exists()
    writer, plan = DmsStartWriter(dirs), make_plan()
    writer.write(plan)
    writer.write(plan)
    assert executor_world.link.setup_marker.is_file()
    assert executor_world.supervisor.starts == 1


def test_no_setup_marker_when_the_executor_cannot_be_reached(
    dirs: WriterDirectories, executor_world: ExecutorWorld
) -> None:
    executor_world.stop()
    with pytest.raises(StartWriteError, match="not reachable"):
        DmsStartWriter(dirs).write(make_plan())
    assert not executor_world.link.setup_marker.exists()
    assert executor_world.supervisor.starts == 0


def test_no_setup_marker_when_the_executor_refuses_a_value(
    dirs: WriterDirectories, executor_world: ExecutorWorld
) -> None:
    plan = make_plan()
    refused = StartPlan(
        variables={**plan.variables, "LOGROTATE_INTERVAL": "hourly"},
        hostname=plan.hostname,
        postmaster_address=plan.postmaster_address,
        postmaster_hash=plan.postmaster_hash,
        self_signed=plan.self_signed,
    )
    with pytest.raises(StartWriteError):
        DmsStartWriter(dirs).write(refused)
    assert not executor_world.link.setup_marker.exists()
    assert _value_files(dirs) == set()
    assert executor_world.supervisor.starts == 0
