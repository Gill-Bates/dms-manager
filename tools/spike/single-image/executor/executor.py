#!/usr/bin/env python3
#
# tools/spike/single-image/executor/executor.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Placeholder of the Privileged_Executor until task 6: stays alive, serves and executes nothing."""

from __future__ import annotations

import logging
import signal
import sys

log = logging.getLogger("dms-executor")


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s dms-executor: %(message)s")
    log.info("placeholder running; no operation is available yet")
    signal.sigwait({signal.SIGTERM, signal.SIGINT})
    return 0


if __name__ == "__main__":
    sys.exit(main())
