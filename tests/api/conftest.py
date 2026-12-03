#!/usr/bin/env python3
#
# tests/api/conftest.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Fixtures shared by the Management_API tests; each module defines its own `world`."""

from __future__ import annotations

import pytest

from tests.api.support import Api, ApiWorld


@pytest.fixture
def admin(world: ApiWorld) -> Api:
    return world.signed_in("root")
