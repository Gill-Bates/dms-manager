#!/usr/bin/env python3
#
# app/metrics/retention.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Lowest retention the metric store and the retention settings accept, in days."""

# The 30 d range reads the raw tier and the 1 y range the daily tier, so neither may be kept shorter.
MIN_RAW_DAYS = 30
MIN_AGGREGATE_DAYS = 366
