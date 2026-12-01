#!/usr/bin/env python3
#
# app/adapters/binding.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Typed handler binding shared by every adapter implementation."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.adapters.base import Handler
from app.adapters.contract import Params


def bind[P: Params](model: type[P], function: Callable[[P], Any]) -> Handler:
    """Adapt a typed handler to the executor's Handler signature."""

    def run(params: Params) -> Any:
        if not isinstance(params, model):
            message = f"expected {model.__name__}"
            raise TypeError(message)
        return function(params)

    return run
