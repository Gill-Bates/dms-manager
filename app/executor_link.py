#!/usr/bin/env python3
#
# app/executor_link.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Client of the Privileged_Executor: requests, staged start values, Setup_Marker, start hook and failure text."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.runtime.logging_throttle import EscalatingLog
from app.runtime.request_timing import record_executor_call, record_probe

log = logging.getLogger("dms-executor-link")

RUN_DIR_ENV = "DMS_MANAGER_EXECUTOR_RUN_DIR"
DATA_DIR_ENV = "DMS_MANAGER_EXECUTOR_DATA_DIR"
_MAX_ANSWER_BYTES = 1_000_000
_DISPLAY_TIMEOUT = 3.0
_PROBE_TIMEOUT = 5.0  # nobody waits for the background read
PROBE_INTERVAL_SECONDS = 3.0
_PROBE_REUSE = 30.0
_SERVICES_TIMEOUT = 5.0
_SPAM_TIMEOUT = 90.0


class ExecutorError(RuntimeError):
    """The Privileged_Executor did not do what was asked; the text says why."""


class ExecutorUnavailableError(ExecutorError):
    """The executor socket could not be reached."""


@dataclass(frozen=True)
class ExecutorLink:
    """Where the manager meets the executor: its socket, the staging directory and the Setup_Marker."""

    run_dir: Path = Path("/run/dms-executor")  # fixed by the executor's own paths
    data_dir: Path = Path("/var/lib/dms-manager")
    timeout: float = 30.0

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> ExecutorLink:
        values = os.environ if environ is None else environ
        return cls(
            run_dir=Path(values.get(RUN_DIR_ENV, str(cls.run_dir))),
            data_dir=Path(values.get(DATA_DIR_ENV, str(cls.data_dir))),
        )

    @property
    def available(self) -> bool:
        return (self.run_dir / "executor.sock").exists()

    @property
    def staging_dir(self) -> Path:
        return self.data_dir / "executor-staging" / "start"  # must equal the executor's staging path

    @property
    def tls_staging_dir(self) -> Path:
        return self.data_dir / "executor-staging" / "tls"  # must equal the executor's TLS staging path

    @property
    def managed_staging_dir(self) -> Path:
        return self.data_dir / "executor-staging" / "managed"  # must equal the executor's managed staging path

    @property
    def spam_staging_dir(self) -> Path:
        return self.data_dir / "executor-staging" / "spam"  # must equal the executor's anti-spam staging path

    @property
    def setup_marker(self) -> Path:
        return self.data_dir / "setup-complete"  # must equal the executor's marker path

    def call(self, operation: str, params: Mapping[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        """One request on a fresh connection; a refusal or an unreachable executor raises ExecutorError."""
        started = time.perf_counter()
        try:
            return self._call(operation, params, timeout)
        finally:
            record_executor_call(time.perf_counter() - started)

    def _call(self, operation: str, params: Mapping[str, Any] | None, timeout: float | None) -> Any:
        request = json.dumps({"operation": operation, "params": dict(params or {})}).encode() + b"\n"
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(self.timeout if timeout is None else timeout)
                connection.connect(str(self.run_dir / "executor.sock"))
                connection.sendall(request)
                connection.shutdown(socket.SHUT_WR)
                data = b""
                while chunk := connection.recv(65536):
                    data += chunk
                    if len(data) > _MAX_ANSWER_BYTES:
                        message = "the executor answer is too large"
                        raise ExecutorError(message)
        except OSError as error:
            message = f"the privileged executor is not reachable: {error.strerror or error}"
            raise ExecutorUnavailableError(message) from error
        try:
            answer = json.loads(data)
        except ValueError as error:
            message = "the privileged executor sent an answer that is not JSON"
            raise ExecutorError(message) from error
        if not isinstance(answer, dict) or answer.get("ok") is not True:
            reason = answer.get("error") if isinstance(answer, dict) else None
            message = f"the privileged executor refused {operation}: {reason or 'no reason given'}"
            raise ExecutorError(message)
        return answer.get("result")


def stage_value(link: ExecutorLink, name: str, text: str) -> None:
    """Put one start value into the staging directory (atomic replace); the executor validates and activates it."""
    target = link.staging_dir / name
    temporary = target.with_name(f".{name}.{secrets.token_hex(8)}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(text.encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    except OSError, UnicodeEncodeError:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def mark_setup_complete(link: ExecutorLink) -> None:
    """Create the Setup_Marker atomically; call it only after the start values were applied."""
    target = link.setup_marker
    temporary = target.with_name(f".{target.name}.{secrets.token_hex(8)}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(descriptor, "wb") as stream:
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def read_dms_state(link: ExecutorLink | None = None, *, timeout: float = _DISPLAY_TIMEOUT) -> dict[str, Any] | None:
    """`read-state dms` of the executor, or None when it cannot be asked."""
    try:
        state = (link or ExecutorLink.from_environment()).call("read-state", {"area": "dms"}, timeout=timeout)
    except ExecutorError as error:
        log.warning("DMS state not readable: %s", error)
        return None
    return state if isinstance(state, dict) else None


def read_services(link: ExecutorLink | None = None, *, timeout: float = _SERVICES_TIMEOUT) -> dict[str, str]:
    """`read-services` of the executor: Supervisord program name to state; raises ExecutorError when unreadable."""
    result = (link or ExecutorLink.from_environment()).call("read-services", timeout=timeout)
    programs = result.get("programs") if isinstance(result, dict) else None
    if not isinstance(programs, dict) or not all(
        isinstance(name, str) and isinstance(state, str) for name, state in programs.items()
    ):
        message = "the executor answered read-services with an unexpected shape"
        raise ExecutorError(message)
    return programs


def read_tls_state(link: ExecutorLink, hostname: str) -> dict[str, Any]:
    """`read-state tls` of the executor; raises ExecutorError when it cannot be asked or answers oddly."""
    state = link.call("read-state", {"area": "tls", "hostname": hostname})
    if not isinstance(state, dict):
        message = "the executor answered the TLS state with an unexpected shape"
        raise ExecutorError(message)
    return state


def install_managed(link: ExecutorLink, name: str) -> dict[str, Any]:
    """`install-managed` of the executor for a file staged in `managed_staging_dir`; answers its observation."""
    result = link.call("install-managed", {"name": name})
    if not isinstance(result, dict):
        message = "the executor answered install-managed with an unexpected shape"
        raise ExecutorError(message)
    return result


def install_dkim_key(link: ExecutorLink, domain: str, selector: str) -> dict[str, Any]:
    """`install-dkim-key` of the executor for a key staged in the manager's DKIM staging directory."""
    return _dict_answer(link.call("install-dkim-key", {"domain": domain, "selector": selector}), "install-dkim-key")


def set_dkim_selector(link: ExecutorLink, domain: str, selector: str) -> dict[str, Any]:
    """`set-dkim-selector` of the executor: the selector map entry of the domain names the selector afterwards."""
    return _dict_answer(link.call("set-dkim-selector", {"domain": domain, "selector": selector}), "set-dkim-selector")


def stage_spam_file(link: ExecutorLink, name: str, data: bytes) -> None:
    """Put the anti-spam rules or one training message into its staging directory (atomic, 0600)."""
    target = link.spam_staging_dir / name
    if not link.spam_staging_dir.is_dir() or link.spam_staging_dir.is_symlink():
        message = "the anti-spam staging directory is missing; the image bootstrap has not created it"
        raise ExecutorError(message)
    temporary = target.with_name(f".{name}.{secrets.token_hex(8)}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def set_spam_rules(link: ExecutorLink) -> dict[str, Any]:
    """`set-spam-rules` of the executor for the lists staged by `stage_spam_file`."""
    return _dict_answer(link.call("set-spam-rules", timeout=_SPAM_TIMEOUT), "set-spam-rules")


def train_spam(link: ExecutorLink, verdict: str) -> dict[str, Any]:
    """`train-spam` of the executor for the message staged by `stage_spam_file`."""
    return _dict_answer(link.call("train-spam", {"verdict": verdict}, timeout=_SPAM_TIMEOUT), "train-spam")


def read_spam_lists(link: ExecutorLink) -> dict[str, Any]:
    """`read-state spam_lists` of the executor: the lists, their expected symbols and those Rspamd shows."""
    return _dict_answer(link.call("read-state", {"area": "spam_lists"}), "read-state spam_lists")


def _dict_answer(result: Any, operation: str) -> dict[str, Any]:
    if not isinstance(result, dict):
        message = f"the executor answered {operation} with an unexpected shape"
        raise ExecutorError(message)
    return result


def failure_summary(read: Callable[[], dict[str, Any] | None] = read_dms_state) -> str | None:
    """Time and message of the last DMS abort, shown only while DMS is not running."""
    state = read()
    failure = None if state is None or state.get("dms_running") else state.get("failure_state")
    if not isinstance(failure, dict) or not failure.get("message"):
        return None
    when = failure.get("time")
    return f"DMS aborted at {when}: {failure['message']}" if when else f"DMS aborted: {failure['message']}"


_probe_flight = threading.Lock()
_probe_answers: dict[Path, tuple[float, str | None]] = {}
_probe_log = EscalatingLog(log)
_clock: Callable[[], float] = time.monotonic


def probe_failure() -> tuple[bool, str | None]:
    """(known, abort text) for page rendering: the last stored probe answer, never an executor request.

    The background probe (`run_probe_loop`) stores each answer with its time. An answer older than 30 s, or none
    yet, gives known=False. Without an executor on this host nothing is stored or asked: (True, None).
    """
    started = time.perf_counter()
    try:
        return _stored_probe()
    finally:
        record_probe(time.perf_counter() - started)


def _stored_probe() -> tuple[bool, str | None]:
    link = ExecutorLink.from_environment()
    if not link.available:
        return True, None
    last = _probe_answers.get(link.run_dir)
    if last is None or _clock() - last[0] >= _PROBE_REUSE:
        return False, None
    return True, last[1]


def refresh_probe() -> None:
    """Ask the executor for the DMS state once and store the answer; never raises, one read in flight at a time.

    The executor serves one request at a time and a wrapper run can take minutes, so a read that times out
    keeps the older answer and the next read starts only after this one returned.
    """
    link = ExecutorLink.from_environment()
    if not link.available or not _probe_flight.acquire(blocking=False):
        return
    key = str(link.run_dir)
    try:
        try:
            state = link.call("read-state", {"area": "dms"}, timeout=_PROBE_TIMEOUT)
        except ExecutorError as error:
            _probe_log.failure(key, "DMS state not readable: %s", error)
            return
        if not isinstance(state, dict):
            _probe_log.failure(key, "DMS state not readable: %s", "unexpected answer")
            return
        _probe_answers[link.run_dir] = (_clock(), failure_summary(lambda: state))
        _probe_log.success(key, "DMS state readable again")
    finally:
        _probe_flight.release()


async def run_probe_loop(stop: asyncio.Event) -> None:
    """The background probe behind `probe_failure`; it keeps running until ``stop`` is set."""
    while not stop.is_set():
        await asyncio.to_thread(refresh_probe)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), PROBE_INTERVAL_SECONDS)


def ensure_started(link: ExecutorLink, *, after_failure: bool) -> str:
    """Start DMS when the Setup_Marker exists and DMS is not running; returns what was decided.

    The start hook passes ``after_failure=False`` so an aborted DMS is not restarted on every manager start.
    """
    if not link.setup_marker.is_file() or link.setup_marker.is_symlink():
        return "no-setup-marker"
    state = read_dms_state(link)
    if state is None:
        return "executor-unavailable"
    if state.get("dms_running"):
        return "already-running"
    if state.get("failure_state") and not after_failure:
        return "failed-before"
    link.call("start-dms")
    return "started"


def run_start_hook(link: ExecutorLink | None = None) -> str:
    """The manager's start hook: it never raises, so a missing executor cannot keep the web application down."""
    try:
        decision = ensure_started(link or ExecutorLink.from_environment(), after_failure=False)
    except ExecutorError:
        log.exception("DMS start hook failed")
        return "failed"
    log.info("DMS start hook: %s", decision)
    return decision
