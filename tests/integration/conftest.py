#!/usr/bin/env python3
#
# tests/integration/conftest.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shares the throwaway DMS stack fixture of test_dms_adapter.py with the other real-image test modules."""

from test_dms_adapter import stack

__all__ = ["stack"]
