#!/usr/bin/env python3
#
# tools/integration-gate/runner/external.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Requests to the external administrator that run.sh plays during a gate run."""

import time

from runner.core import CaseUnsupportedError, Context


class ExternalTimeoutError(CaseUnsupportedError):
    def __init__(self, action: str) -> None:
        super().__init__(f"the external administrator of run.sh did not finish '{action}'")


class ExternalFailedError(CaseUnsupportedError):
    def __init__(self, action: str) -> None:
        super().__init__(f"external action '{action}' failed")


_MARGIN = 8.0


def external_action(ctx: Context, action: str) -> bool:
    """Ask run.sh for one of its fixed actions and return whether it succeeded.

    Raises:
        CaseUnsupportedError: run.sh did not answer within the case's time limit.
    """
    request = ctx.managed_dir / f".gate-req-{action}"
    failure = ctx.managed_dir / f".gate-fail-{action}"
    request.touch()
    while ctx.remaining() > _MARGIN:
        if failure.exists():
            failure.unlink()
            return False
        if not request.exists():
            return True
        time.sleep(0.5)
    request.unlink(missing_ok=True)
    raise ExternalTimeoutError(action)


def require_external(ctx: Context, action: str) -> None:
    if not external_action(ctx, action):
        raise ExternalFailedError(action)
