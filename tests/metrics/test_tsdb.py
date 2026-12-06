#!/usr/bin/env python3
#
# tests/metrics/test_tsdb.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Embedded metric store: registry, gaps, bucketing, rotation, crash recovery, aggregation and safe pruning."""

from __future__ import annotations

import stat
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.metrics.tsdb import (
    SERIES_STEMS,
    TIER_DAY,
    TIER_HOUR,
    TIER_RAW,
    InvalidPointError,
    MetricStore,
    Point,
    UnknownSeriesError,
    encode,
)
from app.services.metrics import METRIC_DEFINITIONS

PRIVATE_DIR, PRIVATE_FILE, TOTAL, DAY_POINTS = 0o700, 0o600, 100, 24
RAW_TOTAL = 60
LEFTOVERS, THREE, HOUR_SUM = 2, 3, 200
CORRECTED = 20
VALID = 12
T0 = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
STEP = timedelta(minutes=5)
METRIC = "mail.inbound"


def fill(store: MetricStore, start: datetime, count: int, *, value: int = 1, skip: set[int] | None = None) -> None:
    for index in range(count):
        gap = index in (skip or set())
        store.append_point(
            METRIC,
            TIER_RAW,
            Point(start + index * STEP, None if gap else value, "log", "missed" if gap else None),
        )


def test_only_registered_metrics_map_to_files_and_names_never_reach_the_filesystem(tmp_path: Path) -> None:
    store = MetricStore(tmp_path / "tsdb")
    for bad in ("../../etc/passwd", "mail.inbound/../x", "user@example.org", "mail.unknown"):
        with pytest.raises(UnknownSeriesError):
            store.append_point(bad, TIER_RAW, Point(T0, 1, "log"))
    store.append_point(METRIC, TIER_RAW, Point(T0, 1, "log"))
    assert sorted(p.name for p in (tmp_path / "tsdb").iterdir() if not p.name.startswith(".")) == [
        "mail-inbound.raw.jsonl"
    ]


def test_points_with_free_text_sources_or_reasons_are_refused(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    for point in (
        Point(T0, 1, "a@example.org"),
        Point(T0, 1, "log", "x@y"),
        Point(T0, -1, "log"),
        Point(T0, 2**60, "log"),
    ):
        with pytest.raises(InvalidPointError):
            store.append_point(METRIC, TIER_RAW, point)


def test_files_are_private_and_values_roundtrip_in_utc(tmp_path: Path) -> None:
    store = MetricStore(tmp_path / "tsdb")
    store.append_point(METRIC, TIER_RAW, Point(T0, 7, "log", raw_counter=70))
    assert stat.S_IMODE((tmp_path / "tsdb").stat().st_mode) == PRIVATE_DIR
    assert stat.S_IMODE((tmp_path / "tsdb" / "mail-inbound.raw.jsonl").stat().st_mode) == PRIVATE_FILE
    (point,) = store.query(METRIC, TIER_RAW, T0 - STEP, T0 + STEP)
    assert (point.ts, point.value, point.raw_counter, point.ts.utcoffset()) == (T0, 7, 70, timedelta(0))


def test_a_gap_is_never_a_zero_and_buckets_report_coverage(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    fill(store, T0, 12, value=2, skip={3})
    fill(store, T0 + timedelta(hours=2), 12, skip=set(range(12)))
    buckets = store.query_bucketed(METRIC, TIER_RAW, (T0, T0 + timedelta(hours=3)), timedelta(hours=1))
    assert [(b["value"], b["partial"], b["gap"]) for b in buckets] == [
        (None, 22, False),
        (None, None, True),
        (None, None, True),
    ]
    assert buckets[0]["coverage"] == pytest.approx(11 / 12, abs=1e-3)
    assert buckets[1]["coverage"] == 0.0


def test_truncated_and_garbage_lines_are_skipped_and_the_rest_is_kept(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    fill(store, T0, 2)
    with (tmp_path / "mail-inbound.raw.jsonl").open("a") as handle:
        handle.write('{"t":"2026-11-01T00:10:00Z","v":\n{"t": 5}\n' + "x" * 2000 + "\n")
    fill(store, T0 + 3 * STEP, 1)
    assert [p.ts for p in store.query(METRIC, TIER_RAW, T0, T0 + timedelta(hours=1))] == [T0, T0 + STEP, T0 + 3 * STEP]


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        (encode(Point(T0 + 2 * STEP, 1, "log")).rstrip("\n"), [T0, T0 + STEP, T0 + 2 * STEP, T0 + 3 * STEP]),
        ('{"t":"2026-11-01T00:10:00Z","v":', [T0, T0 + STEP, T0 + 3 * STEP]),
    ],
)
def test_an_append_after_an_unterminated_last_line_keeps_every_readable_point(
    tmp_path: Path, tail: str, expected: list[datetime]
) -> None:
    store = MetricStore(tmp_path)
    fill(store, T0, 2)
    with (tmp_path / "mail-inbound.raw.jsonl").open("a") as handle:
        handle.write(tail)
    fill(store, T0 + 3 * STEP, 1)
    assert [p.ts for p in store.query(METRIC, TIER_RAW, T0, T0 + timedelta(hours=1))] == expected
    assert (tmp_path / "mail-inbound.raw.jsonl").read_bytes().endswith(b"\n")


def test_rotation_keeps_every_point_and_a_crash_between_archive_and_reset_only_duplicates(tmp_path: Path) -> None:
    store = MetricStore(tmp_path, max_file_bytes=2000)
    fill(store, T0, 100)
    assert list(tmp_path.glob("mail-inbound.raw.*.jsonl.gz"))
    assert len(store.query(METRIC, TIER_RAW, T0, T0 + timedelta(days=1))) == TOTAL
    # Simulate the crash: the active file still holds lines that were already archived.
    archive_points = store.query(METRIC, TIER_RAW, T0, T0 + 5 * STEP)
    with (tmp_path / "mail-inbound.raw.jsonl").open("a") as handle:
        handle.write("".join(encode(p) for p in archive_points))
    assert len(store.query(METRIC, TIER_RAW, T0, T0 + timedelta(days=1))) == TOTAL
    assert not list(tmp_path.glob(".*.part"))


def test_aggregation_is_idempotent_gap_aware_and_marks_the_running_hour_partial(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    fill(store, T0, 12, value=3, skip={0, 1, 2})
    fill(store, T0 + timedelta(hours=1), 12, skip=set(range(12)))
    fill(store, T0 + timedelta(hours=2), 6)
    now = T0 + timedelta(hours=2, minutes=40)
    store.aggregate(METRIC, now, STEP)
    first = store.query(METRIC, TIER_HOUR, T0, T0 + timedelta(days=1))
    store.aggregate(METRIC, now, STEP)
    assert store.query(METRIC, TIER_HOUR, T0, T0 + timedelta(days=1)) == first
    assert [(p.ts, p.value, round(p.coverage, 2)) for p in first] == [
        (T0, 27, 0.75),
        (T0 + timedelta(hours=1), None, 0.0),
        (T0 + timedelta(hours=2), 6, 0.5),
    ]


def test_prune_never_removes_raw_data_without_an_hourly_aggregate(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    old = T0 - timedelta(days=40)
    fill(store, old, 24)
    now = T0
    assert store.prune(METRIC, now) == 0
    assert len(store.query(METRIC, TIER_RAW, old, old + timedelta(days=1))) == DAY_POINTS
    store.aggregate(METRIC, now, STEP)
    assert store.prune(METRIC, now) == DAY_POINTS
    assert store.query(METRIC, TIER_RAW, old, old + timedelta(days=1)) == []
    assert sum(p.value or 0 for p in store.query(METRIC, TIER_HOUR, old, old + timedelta(days=1))) == DAY_POINTS


def test_daily_tier_is_built_from_hourly_and_old_aggregates_expire(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    fill(store, T0, 288, value=1)
    now = T0 + timedelta(days=2)
    store.run_maintenance(now, STEP)
    (day,) = store.query(METRIC, TIER_DAY, T0, T0 + timedelta(days=1))
    assert (day.value, day.coverage) == (288, 1.0)
    later = now + timedelta(days=400)
    store.run_maintenance(later, STEP)
    assert store.query(METRIC, TIER_HOUR, T0, T0 + timedelta(days=1)) == []


def test_flush_and_shutdown_are_safe_and_stats_are_bounded(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    fill(store, T0, 3)
    store.flush_to_disk()
    store.finalize_shutdown()
    assert store.stats()["files"] == 1


def test_recovery_removes_leftovers_of_an_interrupted_rotation_and_rewrite(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    fill(store, T0, 3)
    for name in (".mail-inbound.raw.20261101000000.jsonl.gz.part", ".mail-inbound.raw.jsonl.new"):
        (tmp_path / name).write_bytes(b"half")
    assert store.recover() == LEFTOVERS
    assert store.recover() == 0
    assert len(store.query(METRIC, TIER_RAW, T0, T0 + timedelta(hours=1))) == THREE
    assert len(MetricStore(tmp_path).query(METRIC, TIER_RAW, T0, T0 + timedelta(hours=1))) == THREE


def test_a_snapshot_holds_the_store_lock_and_copies_a_consistent_set(tmp_path: Path) -> None:
    store = MetricStore(tmp_path / "tsdb", max_file_bytes=1500)
    fill(store, T0, 60)
    stop = threading.Event()

    def writer() -> None:
        for index in range(60, 200):
            if stop.is_set():
                return
            store.append_point(METRIC, TIER_RAW, Point(T0 + index * STEP, 1, "log"))

    thread = threading.Thread(target=writer)
    thread.start()
    names = store.snapshot_to(tmp_path / "snap")
    stop.set()
    thread.join()
    copy = MetricStore(tmp_path / "snap")
    points = copy.query(METRIC, TIER_RAW, T0, T0 + timedelta(days=2))
    stamps = [p.ts for p in points]
    assert names
    assert stamps == [T0 + i * STEP for i in range(len(stamps))]  # no hole, no half rotation
    assert stat.S_IMODE((tmp_path / "snap").stat().st_mode) == PRIVATE_DIR


def test_a_crash_during_prune_loses_no_raw_data_and_a_rerun_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MetricStore(tmp_path, max_file_bytes=1500)
    old = T0 - timedelta(days=40)
    fill(store, old, 60)
    store.aggregate(METRIC, T0, STEP)
    window = (old, old + timedelta(days=1))
    with monkeypatch.context() as patched:
        patched.setattr(MetricStore, "_rewrite", lambda *_a, **_k: (_ for _ in ()).throw(OSError("crash")))
        with pytest.raises(OSError, match="crash"):
            store.prune(METRIC, T0)
    assert len(store.query(METRIC, TIER_RAW, *window)) == RAW_TOTAL
    with monkeypatch.context() as patched:
        patched.setattr(type(tmp_path), "unlink", lambda *_a, **_k: (_ for _ in ()).throw(OSError("crash")))
        with pytest.raises(OSError, match="crash"):
            store.prune(METRIC, T0)
    # Recovery finishes the published prune, so archived points behind the cutoff do not reappear.
    assert MetricStore(tmp_path).query(METRIC, TIER_RAW, *window) == []
    store.prune(METRIC, T0)
    assert store.query(METRIC, TIER_RAW, *window) == []
    assert sum(p.value or 0 for p in store.query(METRIC, TIER_HOUR, *window)) == RAW_TOTAL


def test_a_crash_between_reclaim_record_and_publish_keeps_valid_points_and_a_rerun_drops_expired_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MetricStore(tmp_path, max_file_bytes=1500)
    old = T0 - timedelta(days=40)
    fill(store, old, 60)
    fill(store, T0 - timedelta(hours=2), VALID, value=7)
    store.aggregate(METRIC, T0, STEP)
    expired = (old, old + timedelta(days=1))
    valid = (T0 - timedelta(days=1), T0)
    original = Path.replace

    def crash_before_data_publish(source: Path, target: Path) -> Path:
        if source.name.endswith(".new"):
            raise OSError("crash")
        return original(source, target)

    with monkeypatch.context() as patched:
        patched.setattr(type(tmp_path), "replace", crash_before_data_publish)
        with pytest.raises(OSError, match="crash"):
            store.prune(METRIC, T0)
    assert list(tmp_path.glob(".reclaim-*"))
    restarted = MetricStore(tmp_path)
    assert not list(tmp_path.glob(".reclaim-*"))
    assert len(restarted.query(METRIC, TIER_RAW, *valid)) == VALID
    restarted.prune(METRIC, T0)
    restarted = MetricStore(tmp_path)
    assert restarted.query(METRIC, TIER_RAW, *expired) == []
    assert [p.value for p in restarted.query(METRIC, TIER_RAW, *valid)] == [7] * VALID
    assert sum(p.value or 0 for p in restarted.query(METRIC, TIER_HOUR, *expired)) == RAW_TOTAL


def test_a_stale_hourly_aggregate_is_recomputed_when_raw_data_arrives_later(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    fill(store, T0, 4, value=10)
    store.aggregate(METRIC, T0 + timedelta(minutes=20), STEP)
    (first,) = store.query(METRIC, TIER_HOUR, T0, T0 + timedelta(hours=1))
    assert (first.value, round(first.coverage, 2)) == (40, 0.33)
    fill(store, T0 + 4 * STEP, 8, value=20)
    store.aggregate(METRIC, T0 + timedelta(hours=1, minutes=5), STEP)
    (second,) = store.query(METRIC, TIER_HOUR, T0, T0 + timedelta(hours=1))
    assert (second.value, second.coverage) == (200, 1.0)
    (day,) = store.query(METRIC, TIER_DAY, T0, T0 + timedelta(days=1))
    assert day.value == HOUR_SUM


def test_raw_data_of_an_unfinished_or_changed_hour_is_not_pruned(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    old = T0 - timedelta(days=40)
    fill(store, old, 6)
    store.aggregate(METRIC, old + timedelta(minutes=30), STEP)
    fill(store, old + 6 * STEP, 6)
    assert store.prune(METRIC, T0) == 0


def test_two_rotations_in_the_same_second_never_overwrite_an_archive(tmp_path: Path) -> None:
    store = MetricStore(tmp_path, max_file_bytes=1)
    store.append_point(METRIC, TIER_RAW, Point(T0, 1, "log"))
    store.append_point(METRIC, TIER_RAW, Point(T0, 2, "log"))
    store.append_point(METRIC, TIER_RAW, Point(T0, 3, "log"))
    assert len(list(tmp_path.glob("mail-inbound.raw.*.jsonl.gz"))) == THREE
    assert store.query(METRIC, TIER_RAW, T0, T0 + STEP)[0].value == THREE


def test_a_late_correction_in_an_archive_with_an_older_stamp_wins_across_rotation_restart_and_restore(
    tmp_path: Path,
) -> None:
    store = MetricStore(tmp_path / "tsdb", max_file_bytes=80)  # two lines per archive
    store.append_point(METRIC, TIER_RAW, Point(T0, 10, "log"))
    store.append_point(METRIC, TIER_RAW, Point(T0 + 12 * STEP, 13, "log"))
    store.append_points(METRIC, TIER_RAW, [Point(T0, CORRECTED, "log"), Point(T0 + 6 * STEP, 7, "log")])
    assert len(list((tmp_path / "tsdb").glob("mail-inbound.raw.*.jsonl.gz"))) == LEFTOVERS
    store.snapshot_to(tmp_path / "snap")
    for reader in (store, MetricStore(tmp_path / "tsdb")):
        assert reader.query(METRIC, TIER_RAW, T0, T0 + STEP)[0].value == CORRECTED
    restored = MetricStore(tmp_path / "restored")
    restored.replace_from(tmp_path / "snap")
    assert restored.query(METRIC, TIER_RAW, T0, T0 + STEP)[0].value == CORRECTED


def test_snapshot_and_restore_take_only_the_store_layout_and_no_symlink(tmp_path: Path) -> None:
    store = MetricStore(tmp_path / "tsdb", max_file_bytes=1)
    fill(store, T0, 2)
    (tmp_path / "tsdb" / ".imported-metric-samples").write_text("{}")
    (tmp_path / "tsdb" / "stray.txt").write_text("x")
    (tmp_path / "tsdb" / "mail-inbound.raw.2026-bad.jsonl.gz").write_bytes(b"")
    (tmp_path / "outside").write_text("secret")
    (tmp_path / "tsdb" / "mail-outbound.raw.jsonl").symlink_to(tmp_path / "outside")
    names = store.snapshot_to(tmp_path / "snap")
    assert ".imported-metric-samples" in names and "mail-inbound.raw.jsonl" in names
    assert not {"stray.txt", "mail-inbound.raw.2026-bad.jsonl.gz", "mail-outbound.raw.jsonl"} & set(names)
    (tmp_path / "snap" / "stray.txt").write_text("x")
    with pytest.raises(ValueError, match="outside the store layout"):
        MetricStore(tmp_path / "restored").replace_from(tmp_path / "snap")


@pytest.mark.parametrize(
    ("pattern", "content"),
    [
        ("mail-inbound.raw.*.jsonl.gz", b"\x1f\x8b truncated"),
        ("mail-inbound.raw.jsonl", b'{"t": "not a time", "v": 1, "s": "log"}\n'),
        ("mail-inbound.raw.jsonl", b"\xff\xfe\n"),
        ("mail-inbound.raw.jsonl", encode(Point(T0, 1, "log")).rstrip("\n").encode()),
    ],
)
def test_a_restore_with_an_undecodable_file_is_refused_before_the_live_store_changes(
    tmp_path: Path, pattern: str, content: bytes
) -> None:
    donor = MetricStore(tmp_path / "donor", max_file_bytes=80)
    fill(donor, T0, 4)
    donor.snapshot_to(tmp_path / "snap")
    target = min((tmp_path / "snap").glob(pattern))
    target.write_bytes(content)
    live = MetricStore(tmp_path / "live")
    live.append_point(METRIC, TIER_RAW, Point(T0, 5, "log"))
    before = sorted((p.name, p.read_bytes()) for p in (tmp_path / "live").iterdir())
    with pytest.raises(ValueError, match="restore source file"):
        live.replace_from(tmp_path / "snap")
    assert sorted((p.name, p.read_bytes()) for p in (tmp_path / "live").iterdir()) == before


def test_a_bucket_with_one_of_three_samples_has_a_third_coverage_and_a_gap_sample_does_not_count(
    tmp_path: Path,
) -> None:
    store = MetricStore(tmp_path)
    store.append_point(METRIC, TIER_RAW, Point(T0, 5, "log"))
    store.append_point(METRIC, TIER_RAW, Point(T0 + STEP, None, "log", "missed"))
    (bucket,) = store.query_bucketed(METRIC, TIER_RAW, (T0, T0 + timedelta(minutes=15)), timedelta(minutes=15))
    assert (bucket["value"], bucket["partial"], bucket["coverage"], bucket["gap"]) == (None, 5, 0.3333, False)


def test_retention_is_configurable_but_never_below_what_the_ranges_read(tmp_path: Path) -> None:
    store = MetricStore(tmp_path / "tsdb")
    for raw, aggregate in ((29, 400), (30, 365), (60, 59)):
        with pytest.raises(ValueError, match="retention"):
            store.set_retention(raw, aggregate)
    store.set_retention(45, 500)
    store.set_retention(30, 366)
    assert store.retention_days == (30, 366)


# Data integrity (acceptance points 1 to 3)
OLD = T0 - timedelta(days=40)
HOUR = timedelta(hours=1)


def fill_without(store: MetricStore, start: datetime, count: int, missing: int) -> None:
    for index in range(count):
        if index != missing:
            store.append_point(METRIC, TIER_RAW, Point(start + index * STEP, 1, "log"))


def _hour(store: MetricStore, tier: str = TIER_HOUR) -> list[Point]:
    return store.query(METRIC, tier, OLD - HOUR, OLD + 2 * HOUR)


def test_a_late_sample_for_an_already_pruned_hour_is_rejected_and_counted_never_dropped_silently(
    tmp_path: Path,
) -> None:
    store = MetricStore(tmp_path)
    fill_without(store, OLD, 12, 5)
    store.run_maintenance(T0, STEP)
    assert store.query(METRIC, TIER_RAW, OLD, OLD + HOUR) == []
    (before,) = _hour(store)
    assert (before.value, round(before.coverage, 4)) == (11, 0.9167)
    store.append_point(METRIC, TIER_RAW, Point(OLD + 5 * STEP, 7, "log"))
    for _ in range(3):
        store.run_maintenance(T0, STEP)
    (after,) = _hour(store)
    assert (after.value, after.coverage) == (before.value, before.coverage)  # nothing is added to the aggregate
    assert store.query(METRIC, TIER_RAW, OLD, OLD + HOUR) == []
    assert store.rejected_late() == 1
    assert MetricStore(tmp_path).rejected_late() == 1


def test_a_crash_while_rejecting_a_late_sample_keeps_the_aggregate_and_a_rerun_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MetricStore(tmp_path)
    fill_without(store, OLD, 12, 5)
    store.run_maintenance(T0, STEP)
    store.append_point(METRIC, TIER_RAW, Point(OLD + 5 * STEP, 7, "log"))
    store.aggregate(METRIC, T0, STEP)
    with monkeypatch.context() as patched:
        patched.setattr(MetricStore, "_rewrite", lambda *_a, **_k: (_ for _ in ()).throw(OSError("crash")))
        with pytest.raises(OSError, match="crash"):
            store.prune(METRIC, T0, STEP)
    restarted = MetricStore(tmp_path)
    restarted.run_maintenance(T0, STEP)
    (after,) = _hour(restarted)
    assert (after.value, round(after.coverage, 4)) == (11, 0.9167)
    assert restarted.query(METRIC, TIER_RAW, OLD, OLD + HOUR) == []
    assert restarted.rejected_late() >= 1  # a crash may overcount, never undercount


def test_raw_data_is_kept_when_the_stored_aggregate_does_not_match_it(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    fill(store, OLD, 12)
    store.aggregate(METRIC, T0, STEP)
    store.append_point(METRIC, TIER_RAW, Point(OLD, 9, "log"))  # a correction the aggregate has not seen
    assert store.prune(METRIC, T0, STEP) == 0
    store.run_maintenance(T0, STEP)
    (aggregate,) = _hour(store)
    assert aggregate.value == 11 + 9  # a correction inside the intact raw window is applied
    assert store.query(METRIC, TIER_RAW, OLD, OLD + HOUR) == []


def test_raw_data_is_pruned_by_whole_hours_only(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    now = T0 + timedelta(minutes=30)  # the cutoff falls in the middle of an hour
    start = (now - timedelta(days=30)).replace(minute=0) - timedelta(hours=2)
    fill(store, start, 36)
    store.run_maintenance(now, STEP)
    kept = store.query(METRIC, TIER_RAW, start, start + timedelta(hours=4))
    per_hour = {
        hour: sum(1 for p in kept if p.ts.replace(minute=0) == hour) for hour in {p.ts.replace(minute=0) for p in kept}
    }
    assert set(per_hour.values()) <= {12}
    assert start + 2 * HOUR in per_hour  # the hour that holds the cutoff is kept as a whole


def test_a_bucket_with_mixed_sources_is_marked_and_never_silently_summed(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    for index, source in enumerate(["rspamd"] * 6 + ["log"] * 6):
        store.append_point(METRIC, TIER_RAW, Point(T0 + index * STEP, 2, source))
    store.aggregate(METRIC, T0 + timedelta(hours=2), STEP)
    (hour,) = store.query(METRIC, TIER_HOUR, T0, T0 + HOUR)
    assert hour.source == "mixed"
    (bucket,) = store.query_bucketed(METRIC, TIER_RAW, (T0, T0 + HOUR), HOUR, STEP)
    assert (bucket["mixed"], bucket["value"], bucket["partial"]) == (True, None, None)
    assert bucket["sources"] == ["log", "rspamd"]


def test_a_query_waits_for_a_running_rotation_or_restore_and_sees_the_consistent_set(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    fill(store, T0, 3)
    answers: list[int] = []
    started = threading.Event()

    def reader() -> None:
        started.set()
        answers.append(len(store.query(METRIC, TIER_RAW, T0, T0 + HOUR)))

    with store.exclusive():
        thread = threading.Thread(target=reader)
        thread.start()
        assert started.wait(2)
        thread.join(0.3)
        assert thread.is_alive()  # the reader holds back while the maintenance owns the store
    thread.join(2)
    assert answers == [3]


def test_an_archive_named_by_its_last_line_does_not_hide_a_later_point_in_the_same_file(tmp_path: Path) -> None:
    store = MetricStore(tmp_path, max_file_bytes=150)
    for offset in (10, 0, 1, 2):  # the newest point is not the last line of the file
        store.append_point(METRIC, TIER_RAW, Point(T0 + offset * STEP, offset + 1, "log"))
    assert list(tmp_path.glob("mail-inbound.raw.*.jsonl.gz"))
    window = (T0 + 5 * STEP, T0 + 20 * STEP)
    assert [p.value for p in store.query(METRIC, TIER_RAW, *window)] == [11]


def test_points_the_writer_would_refuse_are_refused_when_read_too(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    not_a_number: Any = True
    with pytest.raises(InvalidPointError):
        store.append_point(METRIC, TIER_RAW, Point(T0, not_a_number, "log"))
    good = encode(Point(T0 + STEP, 3, "log"))
    path = tmp_path / "mail-inbound.raw.jsonl"
    stamp = "2026-11-01T00:00:00Z"
    bad = [
        f'{{"t":"{stamp}","v":true,"s":"log","c":1.0}}\n',
        f'{{"t":"{stamp}","v":-7,"s":"log","c":1.0}}\n',
        f'{{"t":"{stamp}","v":1.5,"s":"log","c":1.0}}\n',
        f'{{"t":"{stamp}","v":1,"s":"A B","c":1.0}}\n',
        f'{{"t":"{stamp}","v":1,"s":"log","c":9.0}}\n',
    ]
    path.write_text("".join(bad) + good, encoding="utf-8")
    assert [p.value for p in store.query(METRIC, TIER_RAW, T0, T0 + HOUR)] == [3]


def test_the_series_registry_matches_the_metric_definitions() -> None:
    assert set(SERIES_STEMS) == {definition.name for definition in METRIC_DEFINITIONS}
