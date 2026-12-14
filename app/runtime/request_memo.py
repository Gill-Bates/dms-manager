#!/usr/bin/env python3
#
# app/runtime/request_memo.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Values computed once per read-only web request.

The middleware binds one memo per GET or HEAD request. Without a bound memo nothing is cached, so background
tasks, writes and tests always read fresh state.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any


class RequestMemo:
    def __init__(self) -> None:
        self._values: dict[object, Any] = {}
        self._lock = threading.Lock()

    def get_or_compute[T](self, key: object, compute: Callable[[], T]) -> T:
        with self._lock:
            if key in self._values:
                return self._values[key]
        value = compute()
        with self._lock:
            return self._values.setdefault(key, value)


_CURRENT: ContextVar[RequestMemo | None] = ContextVar("request_memo", default=None)


@contextmanager
def bound(memo: RequestMemo) -> Iterator[RequestMemo]:
    token = _CURRENT.set(memo)
    try:
        yield memo
    finally:
        _CURRENT.reset(token)


def once[T](key: object, compute: Callable[[], T]) -> T:
    """`compute()` once per bound request; outside one, every call computes."""
    memo = _CURRENT.get()
    return compute() if memo is None else memo.get_or_compute(key, compute)
