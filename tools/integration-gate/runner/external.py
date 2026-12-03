#!/usr/bin/env python3
#
# tools/integration-gate/runner/external.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Requests to the external administrator that run.sh plays during a gate run.

Protocol: the runner creates ``.gate-req-<id>-<action>``; run.sh claims it by renaming it and
answers with ``.gate-ok-<id>``, ``.gate-fail-<id>`` or ``.gate-unknown-<id>``. Only ``ok`` is success.
"""

import time
import uuid

from runner.core import CaseFailedError, CaseTimeoutError, Context

_MARGIN = 8.0
_POLL_SECONDS = 0.5
_RESULTS = ("ok", "fail", "unknown")
_UNRESOLVED = "external-unresolved"


class ExternalTimeoutError(CaseTimeoutError):
    def __init__(self, action: str, *, started: bool) -> None:
        state = "may still be running" if started else "was withdrawn before run.sh started it"
        super().__init__(f"the external administrator of run.sh did not finish '{action}'; it {state}")


class ExternalFailedError(CaseFailedError):
    def __init__(self, action: str) -> None:
        super().__init__(f"external action '{action}' failed")


class ExternalUnknownActionError(CaseFailedError):
    def __init__(self, action: str) -> None:
        super().__init__(f"run.sh does not know the external action '{action}'")


class ExternalUnresolvedError(CaseFailedError):
    def __init__(self, actions: list[str]) -> None:
        super().__init__(f"earlier external actions are unresolved, so no new one starts: {sorted(actions)}")


def _take_result(ctx: Context, request_id: str) -> str | None:
    for result in _RESULTS:
        marker = ctx.managed_dir / f".gate-{result}-{request_id}"
        try:
            marker.unlink()
        except FileNotFoundError:
            continue
        return result
    return None


def _settle_unresolved(ctx: Context) -> None:
    """Wait for the answer to every request a timeout left running; fail while one is open."""
    pending: dict[str, str] = ctx.state.setdefault(_UNRESOLVED, {})
    while pending:
        for request_id in list(pending):
            if _take_result(ctx, request_id) is not None:
                pending.pop(request_id, None)
        if not pending:
            return
        if ctx.remaining() <= _MARGIN:
            raise ExternalUnresolvedError(list(pending.values()))
        time.sleep(_POLL_SECONDS)


def external_action(ctx: Context, action: str) -> bool:
    """Ask run.sh for one of its fixed actions and return whether it succeeded.

    Returns:
        True for an explicit ok, False for an explicit failure of the action itself.

    Raises:
        ExternalUnknownActionError: run.sh does not know the action.
        ExternalUnresolvedError: an earlier action is still unanswered after a timeout.
        ExternalTimeoutError: run.sh did not answer within the case's time limit; the request is
            withdrawn if run.sh had not claimed it, otherwise it stays registered as unresolved.
    """
    _settle_unresolved(ctx)
    request_id = uuid.uuid4().hex
    request = ctx.managed_dir / f".gate-req-{request_id}-{action}"
    request.touch()
    while ctx.remaining() > _MARGIN:
        result = _take_result(ctx, request_id)
        if result == "ok":
            return True
        if result == "fail":
            return False
        if result == "unknown":
            raise ExternalUnknownActionError(action)
        time.sleep(_POLL_SECONDS)
    # run.sh claims a request by renaming it, so a failed unlink proves that it started the action.
    try:
        request.unlink()
    except FileNotFoundError:
        if _take_result(ctx, request_id) is None:
            ctx.state.setdefault(_UNRESOLVED, {})[request_id] = action
        raise ExternalTimeoutError(action, started=True) from None
    raise ExternalTimeoutError(action, started=False)


def require_external(ctx: Context, action: str) -> None:
    if not external_action(ctx, action):
        raise ExternalFailedError(action)
