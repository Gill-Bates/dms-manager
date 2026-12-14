#!/usr/bin/env python3
#
# app/executor_link.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Client of the Privileged_Executor: requests, staged start values, Setup_Marker, start hook and failure text."""

from __future__ import annotations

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

log = logging.getLogger("dms-executor-link")

RUN_DIR_ENV = "DMS_MANAGER_EXECUTOR_RUN_DIR"
DATA_DIR_ENV = "DMS_MANAGER_EXECUTOR_DATA_DIR"
_MAX_ANSWER_BYTES = 1_000_000
_DISPLAY_TIMEOUT = 3.0
_PROBE_TIMEOUT = 1.0
_PROBE_TTL = 2.0
_PROBE_REUSE = 30.0
_SERVICES_TIMEOUT = 5.0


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
    def setup_marker(self) -> Path:
        return self.data_dir / "setup-complete"  # must equal the executor's marker path

    def call(self, operation: str, params: Mapping[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        """One request on a fresh connection; a refusal or an unreachable executor raises ExecutorError."""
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


_probe_lock = threading.Lock()
_probe_cache: dict[Path, tuple[float, tuple[bool, str | None]]] = {}
_probe_answers: dict[Path, tuple[float, str | None]] = {}
_probe_log = EscalatingLog(log)
_clock: Callable[[], float] = time.monotonic


def probe_failure() -> tuple[bool, str | None]:
    """(known, abort text) for page rendering: 1 s bound, answer reused for 2 s, never raises.

    The executor serves one request at a time and a wrapper run can take minutes. A fresh read that times out
    falls back to the last answer the executor returned while it is younger than 30 s; without one the result is
    known=False. A newer answer always replaces the older one, so an abort the executor reports is never hidden.
    Without an executor on this host nothing is asked: (True, None).
    """
    link = ExecutorLink.from_environment()
    if not link.available:
        return True, None
    key = str(link.run_dir)
    with _probe_lock:  # one caller waits for the executor, the others reuse its answer
        cached = _probe_cache.get(link.run_dir)
        if cached is not None and _clock() - cached[0] < _PROBE_TTL:
            return cached[1]
        failure: ExecutorError | None = None
        state: Any = None
        try:
            state = link.call("read-state", {"area": "dms"}, timeout=_PROBE_TIMEOUT)
        except ExecutorError as error:
            failure = error
        now = _clock()
        if isinstance(state, dict):
            answer = failure_summary(lambda: state)
            _probe_answers[link.run_dir] = (now, answer)
            _probe_log.success(key, "DMS state readable again")
            result = (True, answer)
        else:
            last = _probe_answers.get(link.run_dir)
            if last is not None and now - last[0] < _PROBE_REUSE:
                log.debug("DMS state not readable, reusing the answer from %.0f s ago: %s", now - last[0], failure)
                result = (True, last[1])
            else:
                _probe_log.failure(key, "DMS state not readable: %s", failure or "unexpected answer")
                result = (False, None)
        _probe_cache[link.run_dir] = (now, result)
        return result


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
