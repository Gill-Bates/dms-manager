#!/usr/bin/env python3
#
# app/db/seed.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Demo data of the prototype (Requirements 33.1, 33.7, 33.8, 50.11, 51.9).
Everything here is simulated: the objects live in the simulated adapter, the time series carries the source
``simulated`` and the baseline is recorded as "Demo-Baseline" in the audit log. Nothing touches a real DMS.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.v17.definitions import SERVICE_ENV
from app.container import Services
from app.db.sqlite.repositories import AuditEvent, MetricSample, MetricSampleRepository
from app.services.metrics import Probe, compute_deltas
from app.services.metrics_sampler import SamplerOptions
from app.services.ports import Actor

DEMO_DOMAINS = ("example.org", "example.net", "example.com")
DEMO_MAILBOXES = {"example.org": 20, "example.net": 18, "example.com": 12}
DEMO_ALIASES = 20
SOURCE = "simulated"
BASELINE_LABEL = "Demo-Baseline"
ACTION_SEED = "demo.seed"
PLACEHOLDER_HASH = "$6$demo$placeholder-hash-of-a-simulated-mailbox"
GIB = 1024**3
QUOTAS = (None, GIB, 2 * GIB, 5 * GIB, 10 * GIB)
# No name is a suffix or substring of another, so the demo has no address-collision effects (gate Op 9).
_NAMES = (
    "anna",
    "bert",
    "clara",
    "david",
    "emma",
    "felix",
    "greta",
    "hans",
    "ida",
    "jonas",
    "karla",
    "lukas",
    "mia",
    "noah",
    "olga",
    "paul",
    "quinn",
    "rosa",
    "sven",
    "tina",
    "uwe",
    "vera",
    "willi",
    "xenia",
)
_ROLE_ALIASES = ("info", "contact", "support", "sales", "accounting", "press", "jobs", "abuse")
HOURS = 24
GAP_HOURS_BEFORE_END = 7
GAP_FIRST_INTERVAL = 3
GAP_INTERVALS = 3
_LOG_LINES = {
    "smtp": ("simulated: connect from client.example.test", "simulated: queued message for a demo mailbox"),
    "imap": ("simulated: login of a demo mailbox", "simulated: logout of a demo mailbox"),
    "spam": ("simulated: message scored 2.1 (no action)", "simulated: message scored 14.8 (reject)"),
    "security": ("simulated: failed login from a demo client", "simulated: ban of a demo client after 5 failures"),
}


class SeedError(RuntimeError):
    """The demo data cannot be created here."""


@dataclass(frozen=True)
class SeedResult:
    domains: int
    mailboxes: int
    aliases: int
    samples: int
    baseline_revision: int


def demo_mailboxes() -> list[str]:
    """The 50 demo addresses; each domain takes a different window of the name list."""
    addresses = []
    for index, (domain, count) in enumerate(DEMO_MAILBOXES.items()):
        start = index * 6
        addresses += [f"{_NAMES[(start + offset) % len(_NAMES)]}@{domain}" for offset in range(count)]
    return addresses


def demo_aliases(mailboxes: list[str]) -> dict[str, list[str]]:
    """20 address aliases that forward to existing demo mailboxes, a few of them to two targets."""
    by_domain = {domain: [a for a in mailboxes if a.endswith(f"@{domain}")] for domain in DEMO_DOMAINS}
    aliases: dict[str, list[str]] = {}
    for index in range(DEMO_ALIASES):
        domain = DEMO_DOMAINS[index % len(DEMO_DOMAINS)]
        local = _ROLE_ALIASES[(index // len(DEMO_DOMAINS)) % len(_ROLE_ALIASES)]
        targets = by_domain[domain]
        chosen = [targets[(index * 3) % len(targets)]]
        if index % 5 == 0:
            chosen.append(targets[(index * 3 + 1) % len(targets)])
        aliases[f"{local}@{domain}"] = chosen
    return aliases


def _is_empty(services: Services, adapter: SimulatedDmsAdapter) -> bool:
    state = adapter.state
    return not (state.mailboxes or state.aliases or services.drift.is_initialized() or _has_samples(services))


def _has_samples(services: Services) -> bool:
    return bool(services.database.query_all("SELECT 1 FROM metric_samples LIMIT 1"))


def _is_partial_demo(services: Services, adapter: SimulatedDmsAdapter) -> bool:
    """True only for what an interrupted seed leaves: demo objects and simulated samples without a baseline."""
    if services.drift.is_initialized():
        return False
    mailboxes = demo_mailboxes()
    state = adapter.state
    if not set(state.mailboxes) <= set(mailboxes) or not {s for _, s in state.aliases} <= set(demo_aliases(mailboxes)):
        return False
    foreign = services.database.query_all("SELECT 1 FROM metric_samples WHERE source != ? LIMIT 1", (SOURCE,))
    return not foreign and bool(state.mailboxes or state.aliases or _has_samples(services))


def _discard_partial_demo(services: Services, adapter: SimulatedDmsAdapter) -> None:
    """Remove the objects and samples a seed created; only the simulated adapter and simulated samples are touched."""
    adapter.state.mailboxes.clear()
    adapter.state.aliases.clear()
    adapter.state.logs.clear()
    adapter.reset_counters()
    services.database.execute("DELETE FROM metric_samples WHERE source = ?", (SOURCE,))


def _bucket_start(moment: datetime, interval: timedelta) -> datetime:
    step = int(interval.total_seconds())
    stamp = int(moment.timestamp())
    return datetime.fromtimestamp(stamp - stamp % step, UTC)


def _noise(index: int, salt: int) -> float:
    """Deterministic pseudo-noise in [0, 1); the demo data must be the same on every start."""
    return (math.sin(index * 12.9898 + salt * 78.233) * 43758.5453) % 1


def _increments(index: int, per_day: int) -> dict[str, int]:
    """Counter growth of one interval: a daily curve with noise; spam is a share of the scanned messages."""
    daily = 1 + 0.6 * math.sin(2 * math.pi * index / per_day)
    inbound = max(1, round((14 + 16 * _noise(index, 1)) * daily))
    outbound = max(0, round((4 + 7 * _noise(index, 2)) * daily))
    scanned = inbound + int(4 * _noise(index, 3))
    spam = round(scanned * (0.08 + 0.14 * _noise(index, 4)))
    return {"scanned": scanned, "spam": spam, "inbound": inbound, "outbound": outbound}


_COUNTERS = {
    "mail.inbound": "inbound",
    "mail.outbound": "outbound",
    "spam.scanned": "scanned",
    "spam.rejected_or_junk": "spam",
}


def demo_samples(now: datetime, interval: timedelta) -> tuple[list[MetricSample], dict[str, int]]:
    """The demo time series of the last 24 full hours plus the running hour, and the final counter state.
    Failed queries in one hour produce a measurement gap through the same ``compute_deltas`` the sampler uses.
    """
    per_hour = int(timedelta(hours=1) / interval)
    last = _bucket_start(now, interval) - interval
    first = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=HOURS) - interval
    count = int((last - first) / interval) + 1
    gap_hour = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=GAP_HOURS_BEFORE_END)
    totals = {"scanned": 480_000, "spam": 61_000, "inbound": 530_000, "outbound": 140_000}
    probes: dict[str, list[Probe]] = {metric: [] for metric in _COUNTERS}
    for index in range(count):
        moment = first + index * interval
        for name, value in _increments(index, per_hour * HOURS).items():
            totals[name] += value
        failed = (
            gap_hour <= moment < gap_hour + timedelta(hours=1)
            and GAP_FIRST_INTERVAL <= int((moment - gap_hour) / interval) < GAP_FIRST_INTERVAL + GAP_INTERVALS
        )
        for metric, counter in _COUNTERS.items():
            probes[metric].append(Probe(moment, None if failed else totals[counter]))
    samples = [
        MetricSample(
            metric,
            delta.bucket_ts,
            SOURCE,
            raw_counter=delta.raw_counter,
            value=delta.value,
            gap=delta.gap,
            gap_reason=delta.gap_reason,
        )
        for metric, series in probes.items()
        for delta in compute_deltas(series, interval)
    ]
    return samples, totals


def _create_demo(
    services: Services, actor: Actor, adapter: SimulatedDmsAdapter, moment: datetime, interval: timedelta
) -> SeedResult:
    mailboxes = demo_mailboxes()
    aliases = demo_aliases(mailboxes)
    samples, totals = demo_samples(moment, interval)
    for index, address in enumerate(mailboxes):
        adapter.state.mailboxes[address] = {
            "password_hash": PLACEHOLDER_HASH,
            "quota_bytes": QUOTAS[index % len(QUOTAS)],
        }
    for source, targets in aliases.items():
        adapter.state.aliases[("address", source)] = list(targets)
    for category, lines in _LOG_LINES.items():
        for line in lines:
            adapter.append_log(category, line)
    adapter.state.running_env = dict(adapter.state.env)
    adapter.state.operational = {
        name: ("active" if adapter.state.running_env.get(variable) == "1" else "inactive")
        for name, variable in SERVICE_ENV.items()
        if variable in adapter.state.running_env
    }
    adapter.advance_counters(**totals)
    with services.database.transaction():
        repository = MetricSampleRepository(services.database)
        for sample in samples:
            repository.upsert(sample)
    preview = services.drift.preview_baseline(actor)
    revision = services.drift.confirm_initialization(actor, preview.digest).revision
    return SeedResult(len(DEMO_DOMAINS), len(mailboxes), len(aliases), len(samples), revision)


def seed_demo(
    services: Services, actor: Actor, now: datetime | None = None, interval: timedelta | None = None
) -> SeedResult | None:
    """Create the demo objects, the 24-hour series and the Demo-Baseline; None when the database is not empty."""
    adapter = services.adapter
    if not isinstance(adapter, SimulatedDmsAdapter):
        message = "demo data exist only for the simulated adapter"
        raise SeedError(message)
    if _is_partial_demo(services, adapter):
        _discard_partial_demo(services, adapter)
    if not _is_empty(services, adapter):
        return None
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    interval = interval or SamplerOptions().interval
    try:
        # Baseline marker and audit entry commit together; the simulated adapter state is not transactional.
        with services.database.transaction():
            result = _create_demo(services, actor, adapter, moment, interval)
            services.audit_log.record(
                AuditEvent(
                    actor.name,
                    ACTION_SEED,
                    "success",
                    f"{BASELINE_LABEL}: {result.domains} domains, {result.mailboxes} mailboxes, "
                    f"{result.aliases} aliases (simulated)",
                )
            )
    except BaseException:
        # Without the committed marker the demo is rolled back so the next call starts clean.
        _discard_partial_demo(services, adapter)
        raise
    return result
