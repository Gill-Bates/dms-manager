#!/usr/bin/env python3
#
# tools/integration-gate/runner/core.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operation allowlist, case registry and bounded execution of the integration gate.

Case modules in runner/cases/ expose ``CASES``, a tuple of ``Case`` objects.
"""

import importlib
import json
import logging
import os
import signal
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import override

from runner.report import Evidence, OperationResult, Status, build_report, sanitize

_logger = logging.getLogger(__name__)


class _FramesOnlyFormatter(logging.Formatter):
    # Exception messages may carry secrets, so only the stack frames are printed.
    @override
    def formatException(self, ei) -> str:
        return "".join(traceback.format_tb(ei[2])).rstrip()


@dataclass(frozen=True)
class Operation:
    id: str
    name: str
    central: bool
    timeout_seconds: int


OPERATIONS = (
    Operation("1", "detect DMS version", True, 30),
    Operation("2", "detect active services and capabilities", True, 60),
    Operation("3", "create mailbox", True, 90),
    Operation("4", "change password", True, 90),
    Operation("5", "manage alias", True, 180),
    Operation("6", "manage quota target", True, 90),
    Operation("7", "read Rspamd status and statistics", False, 60),
    Operation("8", "apply documented configuration change", True, 90),
    Operation("9", "read back actual state", True, 90),
    Operation("10", "detect external configuration change", True, 120),
    Operation("log-access", "access logs", False, 200),
    Operation("channels", "assess socket-bound channels", False, 300),
)

CASE_MODULES = ("detect", "provisioning", "state", "optional", "channels")

# The only processes a case may start; arguments are never built from input.
COMMANDS: dict[str, tuple[str, ...]] = {
    "setup": ("setup", "help"),
    "doveadm": ("doveadm", "help"),
    "postqueue": ("postqueue", "-p"),
    "postsuper": ("postsuper", "-s"),
}


_DOCKER_SOCKET = Path("/var/run/docker.sock")


def docker_socket_present() -> bool:
    return _DOCKER_SOCKET.exists()


class CaseFailedError(Exception):
    """The operation was attempted and did not have the expected effect."""


class CaseTimeoutError(Exception):
    """An operation was started but did not finish within its time limit."""


class CaseUnsupportedError(Exception):
    """The operation has no usable interface; ``infeasible`` marks a proven dead end."""

    def __init__(self, cause: str, *, infeasible: bool = False) -> None:
        super().__init__(cause)
        self.infeasible = infeasible


class ToolMissingError(CaseUnsupportedError):
    def __init__(self, tool: str) -> None:
        super().__init__(f"'{tool}' is not available in the runner")


class UnknownOperationError(ValueError):
    def __init__(self, operations: Iterable[str]) -> None:
        super().__init__(f"cases for operations outside the allowlist: {sorted(operations)}")


class DuplicateCaseError(ValueError):
    def __init__(self) -> None:
        super().__init__("duplicate operation and variant")


class _Deadline(BaseException):
    # BaseException, so a case's "except Exception" cannot swallow its time limit.
    pass


@dataclass
class Context:
    dms_host: str
    dms_version: str
    managed_dir: Path
    log_dir: Path
    # Shared between cases of one run, for example accounts created earlier.
    state: dict = field(default_factory=dict)
    secrets: set[str] = field(default_factory=set)
    deadline: float = 0.0

    def remaining(self) -> float:
        """Seconds left for the running case; use it for socket timeouts."""
        return max(self.deadline - time.monotonic(), 0.1)

    def run_command(self, name: str) -> subprocess.CompletedProcess[str]:
        """Run an entry of ``COMMANDS`` without a shell.

        Raises:
            KeyError: the name is not allowlisted.
            CaseUnsupportedError: the executable does not exist in the runner.
        """
        argv = COMMANDS[name]
        try:
            return subprocess.run(  # noqa: S603 argv selected from the fixed COMMANDS allowlist, no shell
                argv,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=self.remaining(),
                check=False,
            )
        except FileNotFoundError:
            raise ToolMissingError(argv[0]) from None


@dataclass(frozen=True)
class Outcome:
    """What a successful case observed from the runner."""

    observations: tuple[str, ...]
    evidence: Evidence = Evidence.PROVEN
    cause: str | None = None
    limitations: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Case:
    operation: str
    run: Callable[[Context], Outcome]
    interface: str
    permissions: str
    security_boundaries: str
    apply_behavior: str
    variant: str | None = None
    compatible_dms_versions: tuple[str, ...] = ("17.0.0",)
    limitations: tuple[str, ...] = ()


def load_cases(package: str = "runner.cases") -> list[Case]:
    cases: list[Case] = []
    for name in CASE_MODULES:
        module_name = f"{package}.{name}"
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as error:
            if error.name != module_name:
                raise
            continue
        cases.extend(module.CASES)
    unknown = {case.operation for case in cases} - {op.id for op in OPERATIONS}
    if unknown:
        raise UnknownOperationError(unknown)
    keys = [(case.operation, case.variant) for case in cases]
    if len(keys) != len(set(keys)):
        raise DuplicateCaseError
    return cases


@contextmanager
def _time_limit(seconds: float) -> Iterator[None]:
    def expire(_signum: int, _frame: object) -> None:
        raise _Deadline

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def run_case(operation: Operation, case: Case, context: Context) -> OperationResult:
    status, evidence = Status.SUCCEEDED, Evidence.UNVERIFIED
    error = cause = None
    outcome = Outcome(observations=(), evidence=Evidence.UNVERIFIED)
    started = time.monotonic()
    context.deadline = started + operation.timeout_seconds
    try:
        with _time_limit(operation.timeout_seconds):
            outcome = case.run(context)
        evidence, cause = outcome.evidence, outcome.cause
    except _Deadline, TimeoutError, subprocess.TimeoutExpired:
        status = Status.TIMEOUT
        error = cause = f"time limit of {operation.timeout_seconds} s or an inner timeout"
    except CaseTimeoutError as exc:
        status = Status.TIMEOUT
        error = cause = str(exc)
    except CaseUnsupportedError as exc:
        status = Status.UNSUPPORTED
        evidence = Evidence.INFEASIBLE if exc.infeasible else Evidence.UNVERIFIED
        error = cause = str(exc)
    except CaseFailedError as exc:
        status = Status.FAILED
        error = cause = str(exc)
    except Exception as exc:  # one broken case must not lose the other results
        _logger.exception("gate: operation %s raised %s", operation.id, type(exc).__name__)
        status = Status.FAILED
        error = cause = f"{type(exc).__name__}: {exc}"

    def clean(text: str | None) -> str | None:
        return None if text is None else sanitize(text, context.secrets)

    fields = {
        "operation": operation.id,
        "name": operation.name,
        "central": operation.central,
        "variant": case.variant,
        "duration_seconds": round(time.monotonic() - started, 3),
        "interface": case.interface,
        "permissions": case.permissions,
        "security_boundaries": case.security_boundaries,
        "apply_behavior": case.apply_behavior,
        "compatible_dms_versions": case.compatible_dms_versions,
        "observations": tuple(clean(text) for text in outcome.observations),
        "limitations": tuple(clean(t) for t in (*case.limitations, *outcome.limitations)),
    }
    try:
        return OperationResult(status=status, evidence=evidence, error=clean(error), cause=clean(cause), **fields)
    except ValueError as exc:
        message = f"invalid case outcome: {exc}"
        return OperationResult(
            status=Status.FAILED,
            evidence=Evidence.UNVERIFIED,
            error=message,
            cause=message,
            **fields,
        )


def _missing(operation: Operation) -> OperationResult:
    cause = "no case implemented"
    return OperationResult(
        operation=operation.id,
        name=operation.name,
        central=operation.central,
        variant=None,
        status=Status.UNSUPPORTED,
        evidence=Evidence.UNVERIFIED,
        duration_seconds=0.0,
        error=cause,
        cause=cause,
        interface="",
        observations=(),
        permissions="",
        security_boundaries="",
        apply_behavior="",
        compatible_dms_versions=(),
        limitations=(),
    )


def run_all(cases: Iterable[Case], context: Context) -> list[OperationResult]:
    cases = list(cases)
    results: list[OperationResult] = []
    for operation in OPERATIONS:
        matching = [case for case in cases if case.operation == operation.id]
        if not matching:
            results.append(_missing(operation))
        for case in matching:
            print(f"gate: operation {operation.id} {case.variant or ''}", file=sys.stderr)
            results.append(run_case(operation, case, context))
    return results


def main() -> int:
    handler = logging.StreamHandler()
    handler.setFormatter(_FramesOnlyFormatter("%(message)s"))
    _logger.addHandler(handler)
    _logger.propagate = False
    try:
        context = Context(
            dms_host=os.environ["GATE_DMS_HOST"],
            dms_version=os.environ["GATE_DMS_VERSION"],
            managed_dir=Path(os.environ["GATE_MANAGED_DIR"]),
            log_dir=Path(os.environ["GATE_LOG_DIR"]),
        )
        cases = load_cases()
    except (KeyError, ValueError, ImportError) as error:
        print(f"gate: setup error: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    results = run_all(cases, context)
    json.dump(build_report(context.dms_version, results), sys.stdout, ensure_ascii=False, indent=2)
    print()
    return int(any(r.status in (Status.FAILED, Status.TIMEOUT) for r in results))
