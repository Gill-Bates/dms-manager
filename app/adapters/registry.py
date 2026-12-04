#!/usr/bin/env python3
#
# app/adapters/registry.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The registered DmsAdapter implementations (Requirement 39.14) and the choice of the real one by version.
The simulated implementation is the default. A real adapter is built only when the operator names a
managed volume; it is chosen by the exact declared DMS release and starts with writing locked until
the declaration is confirmed (``version_declaration``). A missing or unreleased release selects the
``IncompatibleDmsAdapter``: there is no fallback to another release's adapter.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from app.adapters.base import DmsAdapter
from app.adapters.incompatible import IncompatibleDmsAdapter
from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.stale_cache import CachedRspamd, CachedServiceProbe
from app.adapters.v17 import IN_PLACE_FILES, MANAGED_FILES, SECRET_FILES, DmsAdapterV17, MailServiceProbe, StartProfile
from app.adapters.v17.queue import queue_from_environment
from app.adapters.v17.service_probe import has_failure
from app.adapters.v17.sources import (
    RspamdController,
    V17Sources,
    logs_from_environment,
    rspamd_endpoint,
    rspamd_from_environment,
)
from app.adapters.v17.start_probe import EhloConversation, observe_message_size_limit
from app.adapters.v17.start_set import MANAGED_START_VARIABLES, START_VALUE_DIR, v17_start_settings
from app.adapters.version_declaration import (
    HOST_ENV,
    REFRESH_REUSE_SECONDS,
    REVIEWED_RELEASES,
    NetworkBehaviourProbe,
    VersionAttestation,
    declaration_from_environment,
)
from app.config.inplace import ProtectedFiles
from app.config.volume import ManagedVolume
from app.config.volume_journal import ConfigSnapshotJournal
from app.db.sqlite.repositories import ConfigSnapshotRepository
from app.security.crypto import KeyRing

log = logging.getLogger(__name__)
MANAGED_DIR_ENV = "DMS_MANAGER_DMS_MANAGED_DIR"
# Service liveness is re-probed every 30 s; after a failing round at 10 s, 20 s, then 30 s again.
SERVICE_PROBE_SECONDS = 30.0
SERVICE_RETRY_SECONDS = (10.0, 20.0)
ADAPTER_FACTORIES: dict[str, Callable[[], DmsAdapter]] = {
    "simulated": SimulatedDmsAdapter,
}


@dataclass(frozen=True)
class RealAdapterSpec:
    """One real adapter: the files it manages, which of them hold secrets, its start set and how it is built."""

    managed_files: tuple[str, ...]
    secret_files: frozenset[str]
    create: Callable[..., DmsAdapter]
    start_settings: Callable[..., dict[str, str]]
    in_place: Mapping[str, Callable[[str], None]] = field(default_factory=dict)
    start_variables: frozenset[str] = frozenset()

    @property
    def start_files(self) -> tuple[str, ...]:
        """The value files below the managed directory the manager may change after setup."""
        return tuple(f"{START_VALUE_DIR}/{name}" for name in sorted(self.start_variables))


REAL_ADAPTERS: dict[str, RealAdapterSpec] = {
    "17.0.0": RealAdapterSpec(
        MANAGED_FILES,
        SECRET_FILES,
        lambda volume, version, probe, **sources: DmsAdapterV17(volume, version=version, probe=probe, **sources),
        v17_start_settings,
        IN_PLACE_FILES,
        frozenset(MANAGED_START_VARIABLES),
    ),
}


def start_settings_for(version: str) -> Callable[..., dict[str, str]]:
    """The start-set function of the exact released version; KeyError when no adapter is released for it."""
    spec = real_adapter_spec(version)
    if spec is None:
        raise KeyError(version)
    return spec.start_settings


def registered_adapters() -> dict[str, DmsAdapter]:
    """A fresh instance of every registered simulated implementation, by name."""
    return {name: factory() for name, factory in ADAPTER_FACTORIES.items()}


def real_adapter_spec(version: str | None) -> RealAdapterSpec | None:
    """The adapter of exactly this release, which must also be a reviewed one; None selects no adapter."""
    if not version or version not in REVIEWED_RELEASES:
        return None
    return REAL_ADAPTERS.get(version)


def _no_adapter_reason(version: str | None) -> str:
    released = ", ".join(sorted(set(REAL_ADAPTERS) & set(REVIEWED_RELEASES)))
    declared = f"DMS version {version} has" if version else "without a DMS version declaration there is"
    return f"{declared} no released adapter; writing is blocked (released: {released})"


def build_real_adapter(
    environ: Mapping[str, str], snapshots: ConfigSnapshotRepository, keyring: KeyRing | None
) -> DmsAdapter | None:
    """The real adapter on the managed volume named by the operator; None keeps the simulated default."""
    root = environ.get(MANAGED_DIR_ENV, "").strip()
    if not root:
        return None
    declaration = declaration_from_environment(environ)
    spec = real_adapter_spec(declaration.version)
    if spec is None:
        reason = _no_adapter_reason(declaration.version)
        log.warning("no DMS adapter selected: %s", reason)
        return IncompatibleDmsAdapter(reason)
    host = environ.get(HOST_ENV, "").strip()
    attestation = VersionAttestation(declaration, NetworkBehaviourProbe(host) if host else None, background=True)
    attestation.reuse_seconds = REFRESH_REUSE_SECONDS
    journal = ConfigSnapshotJournal(snapshots, secret_files=spec.secret_files, keyring=keyring)
    volume = ManagedVolume(
        Path(root),
        (*spec.managed_files, *spec.start_files),
        journal=journal,
        in_place=protected_files(environ, spec),
    )
    problem = volume.layout_problem()
    if problem is not None:
        log.error("%s; quota writes are refused: run the dms-prepare job", problem)
    else:
        volume.recover_in_place()
    profile = StartProfile(Path(root))
    ehlo = EhloConversation(host) if host else None
    probe = MailServiceProbe(host, profile, rspamd=rspamd_endpoint(environ, host), conversation=ehlo) if host else None
    return spec.create(
        volume,
        attestation,
        CachedServiceProbe(probe, ttl=SERVICE_PROBE_SECONDS, retry_steps=SERVICE_RETRY_SECONDS, is_failed=has_failure)
        if probe
        else None,
        sources=V17Sources(
            _cached(rspamd_from_environment(environ, host or "mailserver")),
            logs_from_environment(environ),
            queue_from_environment(environ),
            profile,
            partial(observe_message_size_limit, host, conversation=ehlo) if host else None,
        ),
    )


PROTECTION_ENV = "DMS_MANAGER_QUOTA_FILE_PROTECTION"


def protected_files(environ: Mapping[str, str], spec: RealAdapterSpec) -> ProtectedFiles:
    """The in-place files; the volume refuses their writes while the dms-prepare layout is missing.

    ``off`` is for development and tests on a volume the job never prepared; it restores the exploitable
    atomic path for the quota file and is logged as an error on every start.
    """
    if environ.get(PROTECTION_ENV, "").strip().lower() == "off" and spec.in_place:
        log.error(
            "%s=off: the quota file is written atomically and DMS can be made to create files through it",
            PROTECTION_ENV,
        )
        return ProtectedFiles({})
    return ProtectedFiles(spec.in_place)


def _cached(controller: RspamdController | None) -> CachedRspamd | None:
    return None if controller is None else CachedRspamd(controller)
