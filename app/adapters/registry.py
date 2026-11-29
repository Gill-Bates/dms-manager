#!/usr/bin/env python3
#
# app/adapters/registry.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The registered DmsAdapter implementations (Requirement 39.14) and the choice of the real one by version.
The simulated implementation is the default. A real adapter is built only when the operator names a
managed volume; it is chosen by the declared DMS release and starts with writing locked until the
declaration is confirmed (``version_declaration``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from app.adapters.base import DmsAdapter
from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.stale_cache import CachedRspamd, CachedServiceProbe
from app.adapters.v17 import MANAGED_FILES, SECRET_FILES, DmsAdapterV17, TcpServiceProbe
from app.adapters.v17.sources import RspamdController, V17Sources, logs_from_environment, rspamd_from_environment
from app.adapters.version_declaration import (
    HOST_ENV,
    NetworkBehaviourProbe,
    VersionAttestation,
    declaration_from_environment,
)
from app.config.volume import ManagedVolume
from app.config.volume_journal import ConfigSnapshotJournal
from app.db.sqlite.repositories import ConfigSnapshotRepository
from app.security.crypto import KeyRing

MANAGED_DIR_ENV = "DMS_MANAGER_DMS_MANAGED_DIR"
ADAPTER_FACTORIES: dict[str, Callable[[], DmsAdapter]] = {
    "simulated": SimulatedDmsAdapter,
}


@dataclass(frozen=True)
class RealAdapterSpec:
    """One real adapter: the files it manages, which of them hold secrets and how it is built."""

    managed_files: tuple[str, ...]
    secret_files: frozenset[str]
    create: Callable[..., DmsAdapter]


REAL_ADAPTERS: dict[str, RealAdapterSpec] = {
    "17.0.0": RealAdapterSpec(
        MANAGED_FILES,
        SECRET_FILES,
        lambda volume, version, probe, **sources: DmsAdapterV17(volume, version=version, probe=probe, **sources),
    ),
}


def registered_adapters() -> dict[str, DmsAdapter]:
    """A fresh instance of every registered simulated implementation, by name."""
    return {name: factory() for name, factory in ADAPTER_FACTORIES.items()}


def _release_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) if part.isdigit() else 0 for part in version.split("."))


def real_adapter_spec(version: str | None) -> RealAdapterSpec:
    """The adapter of the declared release; an unlisted or missing release gets the newest one, writing locked."""
    if version in REAL_ADAPTERS:
        return REAL_ADAPTERS[str(version)]
    return REAL_ADAPTERS[max(REAL_ADAPTERS, key=_release_key)]


def build_real_adapter(
    environ: Mapping[str, str], snapshots: ConfigSnapshotRepository, keyring: KeyRing | None
) -> DmsAdapter | None:
    """The real adapter on the managed volume named by the operator; None keeps the simulated default."""
    root = environ.get(MANAGED_DIR_ENV, "").strip()
    if not root:
        return None
    declaration = declaration_from_environment(environ)
    host = environ.get(HOST_ENV, "").strip()
    attestation = VersionAttestation(declaration, NetworkBehaviourProbe(host) if host else None, background=True)
    spec = real_adapter_spec(None if declaration is None else declaration.version)
    journal = ConfigSnapshotJournal(snapshots, secret_files=spec.secret_files, keyring=keyring)
    volume = ManagedVolume(Path(root), spec.managed_files, journal=journal)
    return spec.create(
        volume,
        attestation,
        CachedServiceProbe(TcpServiceProbe(host)) if host else None,
        sources=V17Sources(
            _cached(rspamd_from_environment(environ, host or "mailserver")), logs_from_environment(environ)
        ),
    )


def _cached(controller: RspamdController | None) -> CachedRspamd | None:
    return None if controller is None else CachedRspamd(controller)
