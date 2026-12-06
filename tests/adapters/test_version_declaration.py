#!/usr/bin/env python3
#
# tests/adapters/test_version_declaration.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operator version declaration with behaviour probes: confirmation, write lock and visible reason."""

from __future__ import annotations

import socketserver
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from app.adapters import version_declaration
from app.adapters.version_declaration import (
    DIGEST_ENV,
    PENDING_REASON,
    REVIEWED_RELEASES,
    VERSION_ENV,
    Declaration,
    NetworkBehaviourProbe,
    ProbeError,
    ProbeReadings,
    VersionAttestation,
    declaration_from_environment,
    declaration_lock,
)

SLOW_PROBE_LIMIT = 0.5
TWO_PROBES = 2
REVIEWED = Declaration("17.0.0", REVIEWED_RELEASES["17.0.0"])
GOOD = ProbeReadings("IMAP4rev1 STARTTLS", "8bitmime,size,starttls")


@pytest.fixture(autouse=True)
def _fresh_log_state() -> None:
    version_declaration.flaky_log.clear()


def _probe(readings: ProbeReadings) -> Callable[[], ProbeReadings]:
    return lambda: readings


def _failing() -> ProbeReadings:
    message = "unreachable"
    raise ProbeError(message)


def test_the_declaration_comes_from_the_deployment_input_or_the_shipped_release() -> None:
    assert declaration_from_environment({VERSION_ENV: " 17.0.0 ", DIGEST_ENV: "SHA256:AB"}) == Declaration(
        "17.0.0", "sha256:ab"
    )
    assert declaration_from_environment({}) == REVIEWED
    assert declaration_from_environment({VERSION_ENV: " ", DIGEST_ENV: ""}) == REVIEWED


@pytest.mark.parametrize(
    "environ",
    [{VERSION_ENV: "17.0.0"}, {VERSION_ENV: "18.0.0"}, {DIGEST_ENV: REVIEWED.image_digest}],
)
def test_a_partial_declaration_is_kept_and_locks_writing(environ: dict[str, str]) -> None:
    declaration = declaration_from_environment(environ)
    assert declaration != REVIEWED
    assert declaration_lock(declaration, GOOD) is not None


def test_a_reviewed_pair_with_matching_probes_confirms_the_declared_version() -> None:
    attestation = VersionAttestation(REVIEWED, _probe(GOOD))
    result = attestation()
    assert (result.version, result.confirmed) == ("17.0.0", True)
    assert attestation.lock_reason is None


@pytest.mark.parametrize(
    ("declaration", "probe"),
    [
        (None, _probe(GOOD)),
        (Declaration("16.0.1", REVIEWED.image_digest), _probe(GOOD)),
        (Declaration("17.0.0", "sha256:" + "0" * 64), _probe(GOOD)),
        (Declaration("17.0.0", "latest"), _probe(GOOD)),
        (REVIEWED, _probe(ProbeReadings("POP3", "size,starttls,8bitmime"))),
        (REVIEWED, _probe(ProbeReadings("IMAP4rev1", "size"))),
        (REVIEWED, _probe(ProbeReadings("XIMAP4rev1 STARTTLS", "xstarttls,size,8bitmime"))),
        (REVIEWED, _failing),
        (REVIEWED, None),
    ],
    ids=[
        "undeclared",
        "wrong-version",
        "wrong-digest",
        "malformed-digest",
        "imap-differs",
        "smtp-differs",
        "only-longer-tokens-contain-the-expected-names",
        "unreachable",
        "no-probe",
    ],
)
def test_a_missing_or_contradicted_declaration_leaves_the_version_unconfirmed_with_a_reason(
    declaration: Declaration | None, probe: Callable[[], ProbeReadings] | None
) -> None:
    attestation = VersionAttestation(declaration, probe)
    result = attestation()
    assert (result.version, result.confirmed) == (None, False)
    assert attestation.lock_reason


def test_the_probes_are_not_repeated_within_the_cache_time_and_a_changed_answer_locks_again() -> None:
    now = [0.0]
    answers = [GOOD, ProbeReadings("IMAP4rev1", "size")]
    calls: list[int] = []

    def probe() -> ProbeReadings:
        calls.append(1)
        return answers[len(calls) - 1]

    attestation = VersionAttestation(REVIEWED, probe, cache_seconds=10, monotonic=lambda: now[0])
    assert attestation().confirmed
    now[0] = 5.0
    assert attestation().confirmed
    assert calls == [1]
    now[0] = 11.0
    assert not attestation().confirmed
    assert calls == [1, 1]


class _Smtp(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.wfile.write(b"220 dms.test ESMTP\r\n")
        for line in self.rfile:
            command = line.strip().upper()
            if command.startswith(b"EHLO"):
                self.wfile.write(b"250-dms.test\r\n250-SIZE 1000\r\n250-STARTTLS\r\n250 8BITMIME\r\n")
            elif command == b"QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            else:
                self.wfile.write(b"250 ok\r\n")


class _Imap(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.wfile.write(b"* OK IMAP4rev1 ready\r\n")
        for line in self.rfile:
            tag, _, command = line.decode().strip().partition(" ")
            if command.upper() == "CAPABILITY":
                self.wfile.write(f"* CAPABILITY IMAP4rev1 STARTTLS\r\n{tag} OK done\r\n".encode())
            elif command.upper() == "LOGOUT":
                self.wfile.write(f"* BYE\r\n{tag} OK bye\r\n".encode())
                return


@contextmanager
def _serve(handler: type[socketserver.StreamRequestHandler]) -> Iterator[int]:
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_the_network_probe_reads_imap_capability_and_smtp_features(monkeypatch: pytest.MonkeyPatch) -> None:
    with _serve(_Imap) as imap_port, _serve(_Smtp) as smtp_port:
        monkeypatch.setattr(version_declaration, "IMAP_PORT", imap_port)
        monkeypatch.setattr(version_declaration, "SMTP_PORT", smtp_port)
        readings = NetworkBehaviourProbe("127.0.0.1", timeout=5)()
        attestation = VersionAttestation(REVIEWED, NetworkBehaviourProbe("127.0.0.1", timeout=5))
        assert attestation().confirmed
    assert "IMAP4rev1" in readings.imap_capabilities
    assert {"starttls", "size", "8bitmime"} <= set(readings.smtp_features.split(","))


def test_an_unreachable_dms_is_a_probe_error_and_locks_writing(monkeypatch: pytest.MonkeyPatch) -> None:
    with _serve(_Imap) as closed_port:
        pass
    monkeypatch.setattr(version_declaration, "IMAP_PORT", closed_port)
    with pytest.raises(ProbeError):
        NetworkBehaviourProbe("127.0.0.1", timeout=1)()
    assert not VersionAttestation(REVIEWED, NetworkBehaviourProbe("127.0.0.1", timeout=1))().confirmed


def test_a_probe_slower_than_the_cache_time_still_runs_once_for_all_callers_of_one_detection() -> None:
    calls: list[int] = []

    def slow_failing() -> ProbeReadings:
        calls.append(1)
        time.sleep(0.15)
        return _failing()

    attestation = VersionAttestation(REVIEWED, slow_failing, cache_seconds=0.1)
    assert not attestation().confirmed
    assert attestation.lock_reason is not None
    assert not attestation().confirmed
    assert calls == [1]


def test_the_capability_and_feature_names_match_whole_tokens_in_any_case() -> None:
    assert declaration_lock(REVIEWED, ProbeReadings("imap4REV1 starttls", "STARTTLS,Size,8BITMIME")) is None


# The 0.9 s deadline plus a margin; a full per-phase timeout would end only after the 1.5 s stall.
SLOW_PHASE_LIMIT = 1.3


class _SlowImap(_Imap):
    def handle(self) -> None:
        time.sleep(0.6)
        self.wfile.write(b"* OK IMAP4rev1 ready\r\n")
        tag = self.rfile.readline().split(b" ", 1)[0]
        self.wfile.write(b"* CAPABILITY IMAP4rev1\r\n" + tag + b" OK done\r\n")
        self.rfile.readline()
        time.sleep(1.5)


def test_a_later_protocol_phase_only_gets_the_time_left_of_the_overall_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _serve(_SlowImap) as imap_port:
        monkeypatch.setattr(version_declaration, "IMAP_PORT", imap_port)
        started = time.monotonic()
        with pytest.raises(ProbeError):
            NetworkBehaviourProbe("127.0.0.1", timeout=5, deadline=0.9)()
        elapsed = time.monotonic() - started
    assert elapsed < SLOW_PHASE_LIMIT


class _Silent(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        time.sleep(2)


def test_the_probe_of_a_silent_host_ends_within_its_overall_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    with _serve(_Imap) as imap_port, _serve(_Silent) as smtp_port:
        monkeypatch.setattr(version_declaration, "IMAP_PORT", imap_port)
        monkeypatch.setattr(version_declaration, "SMTP_PORT", smtp_port)
        started = time.monotonic()
        with pytest.raises(ProbeError):
            NetworkBehaviourProbe("127.0.0.1", timeout=1.5, deadline=0.4)()
        elapsed = time.monotonic() - started
    assert elapsed < 1.0


def test_a_background_attestation_never_probes_on_the_caller_thread_and_refresh_probes_once() -> None:
    threads: list[threading.Thread] = []

    def probe() -> ProbeReadings:
        threads.append(threading.current_thread())
        return GOOD

    attestation = VersionAttestation(REVIEWED, probe, cache_seconds=0.05, background=True)
    attestation()
    assert attestation.lock_reason is not None or attestation().confirmed
    deadline = time.monotonic() + 2
    while not attestation().confirmed and time.monotonic() < deadline:
        time.sleep(0.005)
    assert attestation().confirmed
    assert attestation.lock_reason is None
    assert threading.current_thread() not in threads
    before = len(threads)
    attestation.refresh()
    # The expired cache may let a background probe join meanwhile; only the caller-thread probe is counted.
    assert [thread for thread in threads[before:] if thread is threading.current_thread()] == [
        threading.current_thread()
    ]


def test_a_background_attestation_serves_the_cached_answer_while_the_probe_is_slow() -> None:
    release = threading.Event()
    slow = [False]

    def probe() -> ProbeReadings:
        if slow[0]:
            release.wait(2)
        return GOOD

    attestation = VersionAttestation(REVIEWED, probe, cache_seconds=0.01, background=True)
    attestation.refresh()
    slow[0] = True
    time.sleep(0.03)
    started = time.monotonic()
    assert attestation().confirmed
    assert time.monotonic() - started < SLOW_PROBE_LIMIT
    release.set()


def test_an_unexpected_probe_error_on_refresh_invalidates_a_confirmed_attestation() -> None:
    failing = [False]

    def probe() -> ProbeReadings:
        if failing[0]:
            message = "unexpected"
            raise RuntimeError(message)
        return GOOD

    attestation = VersionAttestation(REVIEWED, probe, cache_seconds=60)
    attestation.refresh()
    assert attestation().confirmed
    failing[0] = True
    attestation.refresh()
    assert not attestation().confirmed
    assert attestation.lock_reason
    failing[0] = False
    attestation.refresh()
    assert attestation().confirmed
    assert attestation.lock_reason is None


def test_a_background_probe_that_fails_unexpectedly_locks_with_a_reason_and_allows_a_new_probe() -> None:
    calls: list[int] = []

    def probe() -> ProbeReadings:
        calls.append(1)
        if len(calls) == 1:
            message = "unexpected"
            raise RuntimeError(message)
        return GOOD

    attestation = VersionAttestation(REVIEWED, probe, cache_seconds=0.01, background=True)
    attestation()
    deadline = time.monotonic() + 2
    while attestation.lock_reason == PENDING_REASON and time.monotonic() < deadline:
        time.sleep(0.005)
    assert attestation.lock_reason not in {None, PENDING_REASON}
    deadline = time.monotonic() + 2
    while not attestation().confirmed and time.monotonic() < deadline:
        time.sleep(0.005)
    assert attestation().confirmed


def test_a_probe_that_could_not_reach_dms_is_repeated_before_the_cache_time_and_a_good_one_is_not() -> None:
    now = [0.0]
    calls: list[int] = []

    def probe() -> ProbeReadings:
        calls.append(1)
        if len(calls) == 1:
            return _failing()
        return GOOD

    attestation = VersionAttestation(REVIEWED, probe, cache_seconds=15, monotonic=lambda: now[0])
    assert not attestation().confirmed
    now[0] = 1.0
    assert not attestation().confirmed
    assert calls == [1]
    now[0] = 2.5
    assert attestation().confirmed
    assert calls == [1, 1]
    now[0] = 12.0
    assert attestation().confirmed
    assert calls == [1, 1]


def _messages(caplog: pytest.LogCaptureFixture, level: str | None = None) -> list[str]:
    return [r.getMessage() for r in caplog.records if level is None or r.levelname == level]


def test_lock_transitions_are_logged_at_debug_and_a_flaky_probe_never_warns_on_its_first_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = [0.0]
    readings: list[ProbeReadings | None] = [None, GOOD]

    def probe() -> ProbeReadings:
        value = readings.pop(0)
        if value is None:
            raise ProbeError("secret-token-123")
        return value

    attestation = VersionAttestation(REVIEWED, probe, cache_seconds=10, monotonic=lambda: now[0])
    with caplog.at_level("DEBUG", logger="app.adapters.version_declaration"):
        assert not attestation().confirmed
        now[0] += 3
        assert attestation().confirmed
    messages = _messages(caplog)
    assert any("version lock unchecked -> unreachable" in m for m in messages)
    assert any("version lock unreachable -> confirmed after 1 failed probes" in m for m in messages)
    assert any("version cache expired" in m for m in messages)
    assert not _messages(caplog, "WARNING")
    assert "secret-token-123" not in caplog.text


def test_a_behaviour_mismatch_keeps_its_warning_level(caplog: pytest.LogCaptureFixture) -> None:
    attestation = VersionAttestation(REVIEWED, _probe(ProbeReadings("IMAP4rev1", "size")), cache_seconds=10)
    with caplog.at_level("DEBUG", logger="app.adapters.version_declaration"):
        attestation()
    assert any("-> behavior_mismatch" in m for m in _messages(caplog, "WARNING"))


def _recording(
    base: type[socketserver.StreamRequestHandler], seen: list[bytes]
) -> type[socketserver.StreamRequestHandler]:
    class Recording(base):
        def handle(self) -> None:
            self.rfile = _Tap(self.rfile, seen)
            super().handle()

    return Recording


class _Tap:
    def __init__(self, inner: object, seen: list[bytes]) -> None:
        self._inner, self._seen = inner, seen

    def __iter__(self) -> Iterator[bytes]:
        for line in self._inner:
            self._seen.append(line.strip().upper())
            yield line


def test_the_version_probe_ends_both_conversations_with_logout_and_quit(monkeypatch: pytest.MonkeyPatch) -> None:
    imap_seen: list[bytes] = []
    smtp_seen: list[bytes] = []
    with _serve(_recording(_Imap, imap_seen)) as imap_port, _serve(_recording(_Smtp, smtp_seen)) as smtp_port:
        monkeypatch.setattr(version_declaration, "IMAP_PORT", imap_port)
        monkeypatch.setattr(version_declaration, "SMTP_PORT", smtp_port)
        NetworkBehaviourProbe("127.0.0.1", timeout=SLOW_PROBE_LIMIT * 10)()
    assert imap_seen[-1].endswith(b"LOGOUT")
    assert smtp_seen[-1] == b"QUIT"


def test_a_forced_refresh_reuses_a_result_younger_than_the_reuse_window() -> None:
    now = [0.0]
    calls: list[int] = []

    def probe() -> ProbeReadings:
        calls.append(1)
        return GOOD

    attestation = VersionAttestation(REVIEWED, probe, cache_seconds=60, monotonic=lambda: now[0])
    attestation.reuse_seconds = 2.0
    attestation.refresh()
    now[0] = 1.0
    attestation.refresh()
    assert len(calls) == 1
    now[0] = 2.5
    attestation.refresh()
    assert len(calls) == TWO_PROBES


def test_without_a_reuse_window_every_forced_refresh_probes() -> None:
    calls: list[int] = []
    attestation = VersionAttestation(REVIEWED, lambda: calls.append(1) or GOOD, cache_seconds=60)
    attestation.refresh()
    attestation.refresh()
    assert len(calls) == TWO_PROBES


def test_a_failed_probe_still_expires_after_two_five_and_ten_seconds() -> None:
    now = [0.0]
    calls: list[float] = []

    def probe() -> ProbeReadings:
        calls.append(now[0])
        return _failing()

    attestation = VersionAttestation(REVIEWED, probe, monotonic=lambda: now[0])
    for moment in (0.0, 1.9, 2.0, 6.9, 7.0, 16.9, 17.0, 26.9, 27.0):
        now[0] = moment
        attestation()
    assert calls == [0.0, 2.0, 7.0, 17.0, 27.0]
