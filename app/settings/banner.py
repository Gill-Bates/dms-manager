#!/usr/bin/env python3
#
# app/settings/banner.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Startup banner of DMS Manager, drawn by gillbates_logging as in WireBuddy."""

from __future__ import annotations

from gillbates_logging import print_banner as print_banner_drawing

from .. import __build__, __version__

GITHUB_REPO = "Gill-Bates/dms-manager"

_LOGO = r"""
     _
  __| |_ __ ___  ___       _ __ ___   __ _ _ __   __ _  __ _  ___ _ __
 / _` | '_ ` _ \/ __|_____| '_ ` _ \ / _` | '_ \ / _` |/ _` |/ _ \ '__|
| (_| | | | | | \__ \_____| | | | | | (_| | | | | (_| | (_| |  __/ |
 \__,_|_| |_| |_|___/     |_| |_| |_|\__,_|_| |_|\__,_|\__, |\___|_|
                                                       |___/
"""


def print_banner() -> None:
    """Write the banner to stdout; the app runs as one Uvicorn process, so no cross-worker lock is needed."""
    print_banner_drawing(
        _LOGO,
        f"Manage docker-mailserver with ease! v{__version__} ({__build__})",
        [f"(C) 2026 by Gill-Bates (https://github.com/{GITHUB_REPO})"],
    )
