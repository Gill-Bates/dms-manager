#!/usr/bin/env python3
#
# tests/adapters/test_v17_queue.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""list-queue of DmsAdapterV17 against a fake showq server: counts, Unknown instead of 0, no write action."""

from __future__ import annotations

import shutil
import socket
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

import app.adapters.v17.queue as queue_module
from app.adapters.base import Availability, OperationCall
from app.adapters.contract import (
    OperationStatus,
    QueueReading,
    QueueReadingState,
    QueueUnknownReason,
    Role,
    VersionResult,
)
from app.adapters.v17 import MANAGED_FILES, DmsAdapterV17
from app.adapters.v17.queue import QueueSource, QueueUnknownError, parse_stream, queue_from_environment
from app.adapters.v17.sources import V17Sources
from app.config.volume import ManagedVolume
from app.schemas.capabilities import Capability
from tests.fake_installer import attached

CONFIRMED = VersionResult(version="17.0.0", confirmed=True)
HEADER = b"protocol\0mail_queue_list_protocol\0\0"
END = b"\0"


def _entry(queue: str, extra: bytes = b"sender\0someone@example.test\0recipient\0other@example.test\0") -> bytes:
    return b"queue_name\0" + queue.encode() + b"\0queue_id\0ABC123\0" + extra + b"\0"


def _stream(*queues: str) -> bytes:
    return HEADER + b"".join(_entry(queue) for queue in queues) + END


@contextmanager
def _showq(payload: bytes | Callable[[socket.socket], None]) -> Iterator[Path]:
    # AF_UNIX paths are short; pytest's tmp_path can exceed the limit.
    directory = Path(tempfile.mkdtemp(prefix="showq-"))
    path = directory / "showq"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(4)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = server.accept()
            except OSError:
                return
            with connection:
                if callable(payload):
                    payload(connection)
                else:
                    connection.sendall(payload)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield path
    finally:
        stop.set()
        server.close()
        thread.join(timeout=2)
        shutil.rmtree(directory, ignore_errors=True)


def _adapter(root: Path, source: QueueSource | None) -> DmsAdapterV17:
    return DmsAdapterV17(
        attached(ManagedVolume(root, MANAGED_FILES), root), version=lambda: CONFIRMED, sources=V17Sources(queue=source)
    )


def _read(adapter: DmsAdapterV17) -> QueueReading:
    result = adapter.run_operation(OperationCall(operation="list-queue", parameters={}, role=Role.READ_ONLY))
    assert result.status is OperationStatus.SUCCEEDED, result
    assert isinstance(result.data, QueueReading)
    return result.data


def _unknown(reading: QueueReading, reason: QueueUnknownReason) -> None:
    assert reading.state is QueueReadingState.UNKNOWN
    assert reading.reason is reason
    assert (reading.total, reading.deferred, reading.active, reading.hold) == (None, None, None, None)


def test_a_complete_empty_stream_is_zero_not_unknown(tmp_path: Path) -> None:
    with _showq(HEADER + END) as path:
        reading = _read(_adapter(tmp_path, QueueSource(path)))
    assert reading.state is QueueReadingState.ZERO
    assert (reading.total, reading.deferred, reading.active, reading.hold) == (0, 0, 0, 0)
    assert reading.measured_at is not None


def test_counts_are_per_message_and_per_queue(tmp_path: Path) -> None:
    stream = _stream("deferred", "deferred", "active", "hold", "incoming", "maildrop")
    with _showq(stream) as path:
        reading = _read(_adapter(tmp_path, QueueSource(path)))
    assert reading.state is QueueReadingState.KNOWN
    assert (reading.total, reading.deferred, reading.active, reading.hold) == (6, 2, 1, 1)


def test_no_entry_data_reaches_the_result(tmp_path: Path) -> None:
    with _showq(_stream("deferred")) as path:
        reading = _read(_adapter(tmp_path, QueueSource(path)))
    text = reading.model_dump_json()
    assert "example.test" not in text
    assert "ABC123" not in text


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (_stream("deferred")[:-1], QueueUnknownReason.TRUNCATED),
        (HEADER, QueueUnknownReason.TRUNCATED),
        (_stream("deferred")[:40], QueueUnknownReason.TRUNCATED),
        (b"protocol\0other\0\0\0", QueueUnknownReason.PROTOCOL),
        (HEADER + _entry("bogus") + END, QueueUnknownReason.PROTOCOL),
        (_stream("deferred") + b"junk\0", QueueUnknownReason.PROTOCOL),
        (b"", QueueUnknownReason.TRUNCATED),
    ],
)
def test_an_incomplete_or_malformed_stream_is_unknown_with_a_reason(
    tmp_path: Path, payload: bytes, reason: QueueUnknownReason
) -> None:
    with _showq(payload) as path:
        _unknown(_read(_adapter(tmp_path, QueueSource(path))), reason)


def test_a_missing_socket_is_unknown_missing(tmp_path: Path) -> None:
    _unknown(_read(_adapter(tmp_path, QueueSource(tmp_path / "absent"))), QueueUnknownReason.MISSING)


def test_a_socket_without_access_is_unknown_permission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def deny(_path: str, _timeout: float) -> Any:
        raise QueueUnknownError("permission")

    monkeypatch.setattr(queue_module, "read_counts", deny)
    _unknown(_read(_adapter(tmp_path, QueueSource(tmp_path / "x"))), QueueUnknownReason.PERMISSION)


def test_a_stalled_source_is_unknown_timeout(tmp_path: Path) -> None:
    release = threading.Event()

    def stall(_connection: socket.socket) -> None:
        release.wait(5)

    with _showq(stall) as path:
        try:
            _unknown(_read(_adapter(tmp_path, QueueSource(path, timeout=0.3))), QueueUnknownReason.TIMEOUT)
        finally:
            release.set()


def test_the_parser_rejects_a_stream_without_terminator() -> None:
    with pytest.raises(QueueUnknownError):
        parse_stream(HEADER + _entry("deferred"))


def test_without_a_configured_source_the_read_is_unsupported_and_nothing_is_written(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path, None)
    result = adapter.run_operation(OperationCall(operation="list-queue", parameters={}, role=Role.READ_ONLY))
    assert result.status is OperationStatus.UNSUPPORTED
    states = {o.capability: o.state for o in adapter.detect_capabilities()}
    assert states[Capability.MAIL_QUEUE_READ] is Availability.UNAVAILABLE
    assert list(tmp_path.iterdir()) == []


def test_reading_is_available_and_writing_stays_unsupported(tmp_path: Path) -> None:
    with _showq(HEADER + END) as path:
        adapter = _adapter(tmp_path, QueueSource(path))
        states = {o.capability: o.state for o in adapter.detect_capabilities()}
        assert states[Capability.MAIL_QUEUE_READ] is Availability.AVAILABLE
        assert states[Capability.MAIL_QUEUE_WRITE] is Availability.UNAVAILABLE
        for operation in ("delete-queue-entries", "retry-queue-entries", "hold-queue-entries", "release-queue-entries"):
            call = OperationCall(operation=operation, parameters={"entry_ids": ["ABC123"]}, role=Role.ADMINISTRATOR)
            assert adapter.run_operation(call).status is OperationStatus.UNSUPPORTED, operation


def test_the_queue_source_is_configured_only_by_the_socket_variable() -> None:
    assert queue_from_environment({}) is None
    assert queue_from_environment({"DMS_MANAGER_SHOWQ_SOCKET": "  "}) is None
    assert queue_from_environment({"DMS_MANAGER_SHOWQ_SOCKET": "/q/showq"}) is not None


def test_the_reader_has_no_send_write_or_process_code() -> None:
    source = Path(__file__).parents[2].joinpath("app/adapters/v17/queue.py").read_text()
    for forbidden in (".send(", ".sendall(", "subprocess", "os.system", "open(", "exec(", "os.popen"):
        assert forbidden not in source, forbidden
