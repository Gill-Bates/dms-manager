#!/usr/bin/env python3
#
# app/metrics/tsdb.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Embedded file-based metric store (JSONL per series, gzip archives, fcntl locking).
The design follows the TSDB of the author's WireBuddy and justUp projects (MIT) in a lean form for the DMS
Manager: a fixed metric registry instead of free names, so no file name is ever derived from input and no
address can enter a series (Requirement 51.7). A point holds a UTC timestamp, a count or a gap marker, the
source and a coverage fraction; a missing measurement is a gap (``v`` null), never a zero.
Tiers: ``raw`` (one point per sampling interval), ``1h`` and ``1d`` aggregates. An aggregate point is
recomputable and idempotent: the last line for a timestamp wins. An hourly aggregate records which minute slots
of its hour it consumed (mask) and a fingerprint of their values; raw data is pruned by whole hours and only
where that record matches what the raw file holds. A raw point that arrives for an hour already pruned is not
added to the aggregate: it is removed and counted (``rejected_late``), never dropped silently.
Only the active series files, archives with a valid name (newest stamp, write order) and the import marker belong
to the store; snapshot and restore take nothing else and no symlink.
"""

from __future__ import annotations

import contextlib
import fcntl
import gzip
import json
import logging
import os
import re
import shutil
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.metrics.retention import MIN_AGGREGATE_DAYS, MIN_RAW_DAYS

logger = logging.getLogger(__name__)
TIER_RAW = "raw"
TIER_HOUR = "1h"
TIER_DAY = "1d"
IMPORTED_MARKER = ".imported-metric-samples"
_REJECTED = ".rejected-late"
_STAGE = ".replace-stage"
_PREV = ".replace-prev"
_MOVED = ".moved"
_RECLAIM = ".reclaim-"
TIERS = (TIER_RAW, TIER_HOUR, TIER_DAY)
# Metric name to file stem; the stem is fixed here and never built from the name.
SERIES_STEMS: Mapping[str, str] = {
    "mail.inbound": "mail-inbound",
    "mail.outbound": "mail-outbound",
    "spam.scanned": "spam-scanned",
    "spam.rejected_or_junk": "spam-rejected-or-junk",
    "spam.action.reject": "spam-action-reject",
    "spam.action.soft_reject": "spam-action-soft-reject",
    "spam.action.rewrite_subject": "spam-action-rewrite-subject",
    "spam.action.add_header": "spam-action-add-header",
    "spam.action.greylist": "spam-action-greylist",
    "spam.action.no_action": "spam-action-no-action",
}
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_LINE_BYTES = 512
MAX_VALUE = 2**53
MAX_REASON = 32
RAW_RETENTION = timedelta(days=30)
AGGREGATE_RETENTION = timedelta(days=366)
_SOURCE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
SOURCE_MIXED = "mixed"
_FINGERPRINT_MOD = 2**53 - 1
_REASON = re.compile(r"^[a-z_]{0,32}$")
_ARCHIVE = re.compile(r"^(?P<stem>[a-z-]+)\.(?P<tier>raw|1h|1d)\.(?P<stamp>\d{14})-(?P<order>\d{6})\.jsonl\.gz$")
_HOUR = 3600
_DAY = 86400
_ACTIVE_NAMES = frozenset(f"{stem}.{tier}.jsonl" for stem in SERIES_STEMS.values() for tier in TIERS)
_TIER_UNIT = {TIER_RAW: timedelta(minutes=5), TIER_HOUR: timedelta(hours=1), TIER_DAY: timedelta(days=1)}


class UnknownSeriesError(ValueError):
    """The metric is not in the fixed registry."""


class InvalidPointError(ValueError):
    """A point violates the data-minimization or size rules."""


@dataclass(frozen=True)
class Point:
    ts: datetime
    value: int | None
    source: str
    gap_reason: str | None = None
    raw_counter: int | None = None
    coverage: float = 1.0
    mask: int = 0
    fingerprint: int = 0

    @property
    def gap(self) -> bool:
        return self.value is None


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def is_store_file_name(name: str) -> bool:
    """Whether ``name`` belongs to the store layout: an active series file, a valid archive or the import marker."""
    if name == IMPORTED_MARKER or name in _ACTIVE_NAMES:
        return True
    match = _ARCHIVE.match(name)
    return match is not None and match["stem"] in SERIES_STEMS.values()


def _verify_series_file(path: Path) -> None:
    """Raise ValueError unless ``path`` decodes completely and every line is a valid point (strict, unlike reads)."""
    archive = path.suffix == ".gz"
    opener = gzip.open if archive else open
    try:
        with opener(path, "rt", encoding="utf-8", errors="strict") as handle:
            for number, line in enumerate(handle, start=1):
                if decode(line) is None:
                    message = f"the restore source file {path.name} holds an invalid point in line {number}"
                    raise ValueError(message)
                # An active file is appended to, so an unterminated last line would merge with the next point.
                if not archive and not line.endswith("\n"):
                    message = f"the restore source file {path.name} ends without a line terminator in line {number}"
                    raise ValueError(message)
    except (OSError, EOFError, UnicodeDecodeError) as exc:
        message = f"the restore source file {path.name} cannot be decoded"
        raise ValueError(message) from exc


def _regular(path: Path) -> bool:
    return not path.is_symlink() and path.is_file()


def _validate(point: Point) -> None:
    """The one rule set for writing and reading: strict types and ranges, fixed source and reason alphabets."""
    if not isinstance(point.ts, datetime) or point.ts.utcoffset() != timedelta(0):
        message = "timestamp must be UTC"
        raise InvalidPointError(message)
    for number in (point.value, point.raw_counter):
        if number is not None and (type(number) is not int or not 0 <= number <= MAX_VALUE):
            message = "value or counter out of range"
            raise InvalidPointError(message)
    if not isinstance(point.source, str) or not _SOURCE.match(point.source):
        message = "source or reason not allowed"
        raise InvalidPointError(message)
    if point.gap_reason is not None and (not isinstance(point.gap_reason, str) or not _REASON.match(point.gap_reason)):
        message = "source or reason not allowed"
        raise InvalidPointError(message)
    if (
        isinstance(point.coverage, bool)
        or not isinstance(point.coverage, int | float)
        or not 0.0 <= point.coverage <= 1.0
    ):
        message = "coverage out of range"
        raise InvalidPointError(message)
    if type(point.mask) is not int or type(point.fingerprint) is not int or not 0 <= point.mask < 2**60:
        message = "aggregate record out of range"
        raise InvalidPointError(message)


def encode(point: Point) -> str:
    _validate(point)
    record = {"t": _stamp(point.ts), "v": point.value, "s": point.source, "c": round(point.coverage, 4)}
    if point.mask:
        record["m"] = format(point.mask, "x")
        record["f"] = point.fingerprint % _FINGERPRINT_MOD
    if point.gap_reason:
        record["g"] = point.gap_reason[:MAX_REASON]
    if point.raw_counter is not None:
        record["r"] = point.raw_counter
    return json.dumps(record, separators=(",", ":")) + "\n"


def decode(line: str) -> Point | None:
    """Point of one line; a truncated, oversized, malformed or rule-violating line yields None."""
    if len(line) > MAX_LINE_BYTES:
        return None
    try:
        data = json.loads(line)
        point = Point(
            _parse(data["t"]),
            data["v"],
            data["s"],
            data.get("g"),
            data.get("r"),
            data.get("c", 1.0),
            int(data.get("m", "0"), 16),
            data.get("f", 0),
        )
        _validate(point)
    except ValueError, KeyError, TypeError, AttributeError:
        return None
    return point


def _fingerprint(points: Sequence[Point]) -> int:
    """Order-independent digest of the consumed (minute, value) pairs; a gap and a zero differ."""
    return sum((p.ts.minute + 1) * (1 if p.value is None else p.value + 2) for p in points) % _FINGERPRINT_MOD


def _mask(points: Sequence[Point]) -> int:
    mask = 0
    for point in points:
        mask |= 1 << point.ts.minute
    return mask


def _source_of(sources: set[str]) -> str:
    return next(iter(sources)) if len(sources) == 1 else SOURCE_MIXED


def _durable_copy(source: Path, target: Path) -> None:
    with source.open("rb") as src, target.open("wb") as dst:
        shutil.copyfileobj(src, dst)
        dst.flush()
        os.fsync(dst.fileno())
    target.chmod(0o600)


class MetricStore:
    def __init__(self, directory: Path, max_file_bytes: int = MAX_FILE_BYTES) -> None:
        self._dir = directory
        self._max = max_file_bytes
        self._raw_retention = RAW_RETENTION
        self._aggregate_retention = AGGREGATE_RETENTION
        self._thread_lock = threading.Lock()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            directory.chmod(0o700)
        self.recover()

    @property
    def retention_days(self) -> tuple[int, int]:
        """Raw and aggregate retention in days as currently applied."""
        return self._raw_retention.days, self._aggregate_retention.days

    def set_retention(self, raw_days: int, aggregate_days: int) -> None:
        """Apply new retention periods at the next maintenance; values below the range minimums are refused."""
        if raw_days < MIN_RAW_DAYS or aggregate_days < max(MIN_AGGREGATE_DAYS, raw_days):
            message = "retention must cover the longest raw range and the aggregates must outlive the raw data"
            raise ValueError(message)
        self._raw_retention = timedelta(days=raw_days)
        self._aggregate_retention = timedelta(days=aggregate_days)

    def recover(self) -> int:
        """Settle an interrupted restore and prune, then remove temporary files; repeatable at any time.
        Rotation and rewrite replace data files atomically, so their leftover temporary files never hold the only
        copy; an interrupted restore keeps the previous files in ``.replace-prev`` until it is finished or undone.
        """
        with self.exclusive():
            self._settle_replace()
            self._settle_reclaim()
            leftovers = [p for p in self._dir.glob(".*") if p.name.endswith((".part", ".new"))]
            for path in leftovers:
                path.unlink(missing_ok=True)
        return len(leftovers)

    def _series_files(self) -> list[Path]:
        return [p for p in self._dir.iterdir() if is_store_file_name(p.name) and _regular(p)]

    def replace_from(self, source: Path) -> int:
        """Swap the store contents for the files in ``source`` (restore); the previous files survive an interruption.
        Lock order as for snapshot_to: thread lock, then flock. The previous files move to ``.replace-prev``, the
        staged ones to the store, and the removal of ``.replace-stage`` is the commit; recover() finishes or undoes it.
        """
        stage, prev = self._dir / _STAGE, self._dir / _PREV
        with self.exclusive():
            self._settle_replace()
            self._settle_reclaim()
            names = sorted(p.name for p in source.iterdir())
            if not all(is_store_file_name(name) and _regular(source / name) for name in names):
                message = "the restore source holds a file outside the store layout"
                raise ValueError(message)
            for name in names:
                if name != IMPORTED_MARKER:
                    _verify_series_file(source / name)
            shutil.rmtree(stage, ignore_errors=True)
            stage.mkdir(mode=0o700)
            for name in names:
                _durable_copy(source / name, stage / name)
            prev.mkdir(mode=0o700)
            try:
                for path in self._series_files():
                    path.replace(prev / path.name)
                self._fsync_path(prev)
                self._sync_file(prev / _MOVED)
                for name in names:
                    (stage / name).replace(self._dir / name)
                stage.rmdir()
                self._fsync_path(self._dir)
            except BaseException:
                self._settle_replace()
                raise
            shutil.rmtree(prev, ignore_errors=True)
        return len(names)

    def clear(self) -> int:
        """Delete every series file and keep the takeover marker, so a reset is not re-imported; returns the count."""
        removed = 0
        with self.exclusive():
            self._settle_replace()
            self._settle_reclaim()
            for path in self._series_files():
                if path.name != IMPORTED_MARKER:
                    path.unlink(missing_ok=True)
                    removed += 1
            self._fsync_path(self._dir)
        return removed

    def _sync_file(self, marker: Path) -> None:
        """Create ``marker`` and make it and its directory entry durable."""
        with marker.open("a") as handle:
            os.fsync(handle.fileno())
        self._fsync_path(marker.parent)

    @staticmethod
    def _fsync_path(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _settle_replace(self) -> None:
        """Finish a committed replacement or undo an interrupted one; the caller holds the store lock."""
        stage, prev = self._dir / _STAGE, self._dir / _PREV
        if stage.exists() and prev.exists():
            if (prev / _MOVED).exists():
                for path in self._series_files():
                    path.unlink(missing_ok=True)
            for path in prev.iterdir():
                if path.name != _MOVED:
                    path.replace(self._dir / path.name)
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(prev, ignore_errors=True)

    def snapshot_to(self, target: Path) -> list[str]:
        """Copy every series file to ``target`` while holding the store lock.
        Lock order: the process-wide thread lock first, then the flock on ``.lock``; append, rotation, prune and
        this snapshot take the same pair, so a snapshot never sees a half-done rotation or prune.
        """
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        names = []
        with self.exclusive():
            for path in sorted(self._series_files()):
                copy = target / path.name
                shutil.copyfile(path, copy)
                copy.chmod(0o600)
                names.append(path.name)
        return names

    @property
    def directory(self) -> Path:
        return self._dir

    def _stem(self, metric: str, tier: str) -> str:
        if metric not in SERIES_STEMS or tier not in TIERS:
            message = f"unknown series: {metric}/{tier}"
            raise UnknownSeriesError(message)
        return f"{SERIES_STEMS[metric]}.{tier}"

    def _active(self, metric: str, tier: str) -> Path:
        return self._dir / f"{self._stem(metric, tier)}.jsonl"

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        with self._thread_lock, (self._dir / ".lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def _archives(self, metric: str, tier: str) -> list[Path]:
        """Archives in write order, so a later correction of an older timestamp wins over the earlier line."""
        stem = self._stem(metric, tier)
        found = [(_ARCHIVE.match(p.name), p) for p in self._dir.glob(f"{stem}.[0-9]*.jsonl.gz")]
        return [p for _, p in sorted((int(m["order"]), p) for m, p in found if m and _regular(p))]

    def append_point(self, metric: str, tier: str, point: Point) -> None:
        self.append_points(metric, tier, [point])

    def append_points(self, metric: str, tier: str, points: Sequence[Point]) -> None:
        """Append ``points`` in order with one fsync per chunk of at most the rotation size.
        A crash loses at most the unsynced tail of the batch; rotation runs between chunks as for single points.
        """
        lines = [encode(point) for point in points]
        chunks: list[list[str]] = [[]]
        size = 0
        for line in lines:
            if chunks[-1] and size + len(line) > self._max:
                chunks.append([])
                size = 0
            chunks[-1].append(line)
            size += len(line)
        with self.exclusive():
            path = self._active(metric, tier)
            self._repair_tail(path)
            for chunk in chunks:
                flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
                with os.fdopen(os.open(path, flags, 0o600), "a", encoding="utf-8") as fh:
                    fh.writelines(chunk)
                    fh.flush()
                    os.fsync(fh.fileno())
                if path.stat().st_size > self._max:
                    self._rotate(metric, tier)

    @staticmethod
    def _repair_tail(path: Path) -> None:
        """Terminate a valid unterminated last line, or cut an undecodable rest that a crashed append left.
        The cut rest was already unreadable; without either step the next append would merge with it.
        """
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return
        if size == 0:
            return
        with path.open("r+b") as handle:
            handle.seek(size - 1)
            if handle.read(1) == b"\n":
                return
            handle.seek(0)
            data = handle.read()
            keep = data.rfind(b"\n") + 1
            if decode(data[keep:].decode("utf-8", errors="replace")) is not None:
                handle.seek(size)
                handle.write(b"\n")
            else:
                handle.truncate(keep)
                logger.warning("cut %d undecodable byte(s) at the end of %s", size - keep, path.name)
            handle.flush()
            os.fsync(handle.fileno())

    def _rotate(self, metric: str, tier: str) -> None:
        """Compress the active file to a new archive and start an empty one; a crash in between only duplicates.
        Readers keep the last line per timestamp, so a duplicate left by an interrupted rotation is harmless.
        The name carries the newest timestamp inside, so a stamp before the query window proves the file lies
        outside, and an order number above every existing archive of the series, which readers sort by.
        """
        path = self._active(metric, tier)
        points = [p for p in self._read_file(path) if p is not None]
        if not points:
            return
        newest = max(p.ts for p in points)
        base = f"{self._stem(metric, tier)}.{newest.strftime('%Y%m%d%H%M%S')}"
        partial = self._dir / f".{base}.part"
        with gzip.open(partial, "wt", encoding="utf-8") as out:
            out.writelines(encode(p) for p in points)
        archives = self._archives(metric, tier)
        match = _ARCHIVE.match(archives[-1].name) if archives else None
        self._publish_new(partial, base, int(match["order"]) + 1 if match else 0)
        empty = self._dir / f".{path.name}.new"
        empty.write_bytes(b"")
        self._publish(empty, path)

    def _publish_new(self, partial: Path, base: str, order: int) -> Path:
        partial.chmod(0o600)
        self._fsync_path(partial)
        for sequence in range(order, min(order + 1000, 10**6)):
            archive = self._dir / f"{base}-{sequence:06d}.jsonl.gz"
            try:
                os.link(partial, archive)
            except FileExistsError:
                continue
            partial.unlink()
            return archive
        message = "no free archive name"
        raise OSError(message)

    def _publish(self, partial: Path, target: Path) -> None:
        """fsync the finished temporary file, replace the target atomically, then fsync the directory."""
        partial.chmod(0o600)
        self._fsync_path(partial)
        partial.replace(target)
        self._fsync_path(self._dir)

    def _rewrite(self, metric: str, tier: str, keep: Sequence[Point], reclaim: Sequence[Path] = ()) -> None:
        """Publish ``keep`` as the active file; ``reclaim`` names archives it supersedes.
        A durable reclaim record is written between the finished temporary file and its publish, so recover() can
        tell a published rewrite (temporary file gone: remove the archives) from an unpublished one (drop the record).
        """
        path = self._active(metric, tier)
        partial = self._dir / f".{path.name}.new"
        partial.write_text("".join(encode(p) for p in keep), encoding="utf-8")
        if reclaim:
            record = self._dir / f"{_RECLAIM}{path.name}"
            record_part = self._dir / f"{record.name}.part"
            record_part.write_text(json.dumps([archive.name for archive in reclaim]), encoding="utf-8")
            self._publish(record_part, record)
        self._publish(partial, path)

    @staticmethod
    def _read_file(path: Path) -> Iterator[Point | None]:
        opener = gzip.open if path.suffix == ".gz" else open
        try:
            with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    yield decode(line)
        except OSError, EOFError:
            return

    def query(self, metric: str, tier: str, start: datetime, end: datetime) -> list[Point]:
        """Points with start <= ts < end in time order; the last line per timestamp wins.
        The read holds the store lock, so rotation, prune and restore never show a half-done file set.
        """
        with self.exclusive():
            return self._scan(metric, tier, start, end)

    def _scan(self, metric: str, tier: str, start: datetime, end: datetime) -> list[Point]:
        files = [*self._archives(metric, tier), self._active(metric, tier)]
        found: dict[datetime, Point] = {}
        for path in files:
            match = _ARCHIVE.match(path.name)
            if match and datetime.strptime(match["stamp"], "%Y%m%d%H%M%S").replace(tzinfo=UTC) < start:
                continue
            for point in self._read_file(path):
                if point is not None and start <= point.ts < end:
                    found[point.ts] = point
        return [found[ts] for ts in sorted(found)]

    def latest(self, metric: str, tier: str, before: datetime, since: datetime) -> Point | None:
        points = self.query(metric, tier, since, before)
        return points[-1] if points else None

    def query_bucketed(
        self,
        metric: str,
        tier: str,
        window: tuple[datetime, datetime],
        bucket: timedelta,
        unit: timedelta | None = None,
    ) -> list[dict[str, Any]]:
        """Sum per bucket; a bucket without valid point is a gap.
        Only a fully covered, single-source bucket has a ``value``; a partly covered one reports its sum as
        ``partial`` and a mixed-source one reports neither, with ``mixed`` set.
        Coverage is the share of the expected points of one ``unit`` (default: the tier length) that carry a value.
        """
        start, end = window
        seconds = int(bucket.total_seconds())
        unit = unit or _TIER_UNIT[tier]
        expected = max(1, seconds // int(unit.total_seconds()))
        first = int(start.timestamp()) // seconds * seconds
        slots: dict[int, list[Point]] = {}
        for point in self.query(metric, tier, start, end):
            slots.setdefault(int(point.ts.timestamp()) // seconds * seconds, []).append(point)
        result = []
        for stamp in range(first, int(end.timestamp()), seconds):
            points = slots.get(stamp, [])
            valid = [p for p in points if p.value is not None]
            names = {p.source for p in points}
            mixed = len(names) > 1 or SOURCE_MIXED in names
            coverage = round(min(1.0, sum(p.coverage for p in valid) / expected), 4)
            total = sum(p.value for p in valid if p.value is not None) if valid else None
            complete = total is not None and coverage >= 1.0 and not mixed
            result.append(
                {
                    "ts": datetime.fromtimestamp(stamp, UTC),
                    "value": total if complete else None,
                    "partial": total if not complete and not mixed else None,
                    "gap": not valid,
                    "coverage": coverage,
                    "sources": sorted(names),
                    "mixed": mixed,
                }
            )
        return result

    @staticmethod
    def _fold(points: Sequence[Point], moment: datetime, expected: int, *, track: bool = False) -> Point:
        """One aggregate of ``points``; sources that differ are marked ``mixed``, never taken from the first one."""
        valid = [p for p in points if p.value is not None]
        names = {p.source for p in points}
        return Point(
            moment,
            sum(p.value for p in valid if p.value is not None) if valid else None,
            _source_of(names),
            None if valid else "gap",
            None,
            min(1.0, sum(p.coverage for p in valid) / expected),
            _mask(points) if track else 0,
            _fingerprint(points) if track else 0,
        )

    @staticmethod
    def _groups(source: Sequence[Point], size: int) -> dict[datetime, list[Point]]:
        groups: dict[datetime, list[Point]] = {}
        for point in source:
            moment = datetime.fromtimestamp(int(point.ts.timestamp()) // size * size, UTC)
            groups.setdefault(moment, []).append(point)
        return groups

    def _folded(
        self, source: Sequence[Point], size: int, expected: int, *, track: bool = False
    ) -> dict[datetime, Point]:
        return {
            moment: self._fold(points, moment, expected, track=track)
            for moment, points in self._groups(source, size).items()
        }

    def _merged(self, stored: Point | None, points: Sequence[Point], moment: datetime, expected: int) -> Point:
        """The hourly aggregate from the raw points of the hour and what an earlier run already consumed.
        While every consumed slot is still in the raw file the hour is recomputed (a correction is applied). Once
        raw slots are gone (pruned) the stored aggregate is authoritative and stays as it is; raw points of
        slots it never consumed are late and are rejected by prune.
        """
        fresh = self._fold(points, moment, expected, track=True)
        if stored is None or not stored.mask & ~fresh.mask:
            return fresh
        return stored

    @staticmethod
    def _same(old: Point, new: Point) -> bool:
        return (old.value, round(old.coverage, 4), old.source, old.mask, old.fingerprint) == (
            new.value,
            round(new.coverage, 4),
            new.source,
            new.mask,
            new.fingerprint % _FINGERPRINT_MOD,
        )

    def _refresh(self, metric: str, tier: str, wanted: Mapping[datetime, Point], frozen: datetime | None) -> int:
        """Write every aggregate that is missing or differs from the wanted one; the last line wins.
        With ``frozen`` set, a changed aggregate older than it is only replaced by a more complete one.
        """
        epoch = datetime.fromtimestamp(0, UTC)
        stored = {p.ts: p for p in self.query(metric, tier, epoch, datetime.max.replace(tzinfo=UTC))}
        written = 0
        for moment in sorted(wanted):
            new, old = wanted[moment], stored.get(moment)
            if old is not None and self._same(old, new):
                continue
            better = old is None or round(new.coverage, 4) > round(old.coverage, 4)
            if better or frozen is None or moment >= frozen:
                self.append_point(metric, tier, new)
                written += 1
        return written

    def aggregate(self, metric: str, now: datetime, interval: timedelta) -> int:
        """Recompute hourly and daily aggregates, including the running interval; re-runs change nothing.
        An aggregate is recomputed while raw data can still change it, so it is never stale; it is final once
        its interval has elapsed and the raw points are processed.
        """
        epoch = datetime.fromtimestamp(0, UTC)
        horizon = now + timedelta(days=1)
        raw = self.query(metric, TIER_RAW, epoch, horizon)
        expected = max(1, _HOUR // int(interval.total_seconds()))
        known = {p.ts: p for p in self.query(metric, TIER_HOUR, epoch, horizon)}
        hours = {
            moment: self._merged(known.get(moment), points, moment, expected)
            for moment, points in self._groups(raw, _HOUR).items()
        }
        written = self._refresh(metric, TIER_HOUR, hours, None)
        hourly = self.query(metric, TIER_HOUR, epoch, horizon)
        frozen = now - self._aggregate_retention + timedelta(days=1)
        return written + self._refresh(metric, TIER_DAY, self._folded(hourly, _DAY, 24), frozen)

    def prune(self, metric: str, now: datetime, interval: timedelta = timedelta(minutes=5)) -> int:
        """Drop raw points of whole hours behind the retention cutoff once the hourly aggregate provably holds them.
        A point goes only if its minute slot is in the aggregate's mask and, while the hour is still complete in the
        raw file, the aggregate's mask, value and fingerprint equal what the raw points give. The kept data is
        written to a new file and published atomically before any archive is removed, so an abort at any step
        leaves the old data readable; a repeated run finishes the work.
        """
        epoch = datetime.fromtimestamp(0, UTC)
        expected = max(1, _HOUR // int(interval.total_seconds()))
        removed = 0
        with self.exclusive():
            horizon = now + timedelta(days=1)
            raw = self._scan(metric, TIER_RAW, epoch, horizon)
            stored = {p.ts: p for p in self._scan(metric, TIER_HOUR, epoch, horizon)}
            folded = self._folded(raw, _HOUR, expected, track=True)
            cutoff = now - self._raw_retention

            def final(point: Point) -> bool:
                hour = point.ts.replace(minute=0, second=0, microsecond=0)
                have, want = stored.get(hour), folded.get(hour)
                if want is None or have is None or hour + timedelta(hours=1) > min(cutoff, now):
                    return False
                if not have.mask >> point.ts.minute & 1:
                    return False
                return bool(have.mask & ~want.mask) or self._same(have, want)

            def late(point: Point) -> bool:
                hour = point.ts.replace(minute=0, second=0, microsecond=0)
                have, want = stored.get(hour), folded.get(hour)
                return (
                    have is not None
                    and want is not None
                    and hour + timedelta(hours=1) <= min(cutoff, now)
                    and bool(have.mask & ~want.mask)
                    and not have.mask >> point.ts.minute & 1
                )

            rejected = sum(1 for p in raw if late(p))
            if rejected:
                self._count_rejected(metric, rejected)
            keep = [p for p in raw if not final(p) and not late(p)]
            if len(keep) != len(raw):
                self._replace_series(metric, TIER_RAW, keep)
                removed += len(raw) - len(keep)
            for tier in (TIER_HOUR, TIER_DAY):
                points = self._scan(metric, tier, epoch, horizon)
                fresh = [p for p in points if p.ts >= now - self._aggregate_retention]
                if len(fresh) != len(points):
                    self._replace_series(metric, tier, fresh)
                    removed += len(points) - len(fresh)
        return removed

    def rejected_late(self) -> int:
        """Raw points refused so far because their hour was already pruned and aggregated (at least this many)."""
        try:
            return int(json.loads((self._dir / _REJECTED).read_text(encoding="utf-8"))["count"])
        except OSError, ValueError, KeyError, TypeError:
            return 0

    def _count_rejected(self, metric: str, count: int) -> None:
        """Persist the counter before the points go, so a crash can only overcount; the caller holds the lock."""
        partial = self._dir / f"{_REJECTED}.new"
        partial.write_text(json.dumps({"count": self.rejected_late() + count}), encoding="utf-8")
        self._publish(partial, self._dir / _REJECTED)
        logger.warning("rejected %d late point(s) of %s: their hour is already pruned and aggregated", count, metric)

    def _replace_series(self, metric: str, tier: str, keep: Sequence[Point]) -> None:
        old_archives = self._archives(metric, tier)
        self._rewrite(metric, tier, keep, old_archives)
        self._finish_reclaim(self._dir / f"{_RECLAIM}{self._active(metric, tier).name}")

    def _finish_reclaim(self, record: Path) -> None:
        """Remove the archives ``record`` lists, then the record; the caller holds the store lock."""
        try:
            names = json.loads(record.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except ValueError:
            names = []
        stem = record.name.removeprefix(_RECLAIM).removesuffix(".jsonl")
        for name in names if isinstance(names, list) else []:
            # Only an archive of the record's own series is removed, whatever the record holds.
            match = _ARCHIVE.match(name) if isinstance(name, str) else None
            if match and f"{match['stem']}.{match['tier']}" == stem:
                (self._dir / name).unlink(missing_ok=True)
        self._fsync_path(self._dir)
        record.unlink()
        self._fsync_path(self._dir)

    def _settle_reclaim(self) -> None:
        """Finish a prune whose rewrite was published, or drop the record of one that was not."""
        for record in self._dir.glob(f"{_RECLAIM}*.jsonl"):
            if (self._dir / f".{record.name.removeprefix(_RECLAIM)}.new").exists():
                record.unlink()
            else:
                self._finish_reclaim(record)

    def run_maintenance(self, now: datetime, interval: timedelta) -> int:
        """Aggregate first, then prune; returns the number of removed points."""
        removed = 0
        for metric in SERIES_STEMS:
            self.aggregate(metric, now, interval)
            removed += self.prune(metric, now, interval)
        return removed

    def flush_to_disk(self) -> None:
        """Appends are fsynced one by one; this makes the directory entries durable too."""
        with self.exclusive():
            self._fsync_path(self._dir)

    def finalize_shutdown(self) -> None:
        self.flush_to_disk()

    def stats(self) -> dict[str, int]:
        files = [p for p in self._dir.iterdir() if p.is_file() and not p.name.startswith(".")]
        return {"files": len(files), "bytes": sum(p.stat().st_size for p in files)}
