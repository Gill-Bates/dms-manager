#!/usr/bin/env python3
#
# app/provisioning/__init__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""One-shot first-start provisioning of a fresh DMS (Requirement 52).

The command runs in its own short-lived Compose service before the DMS container starts and never
inside the DMS container. It is no write path of the Management_App and no adoption.
"""
