#!/usr/bin/env python3
#
# app/web/locale_format.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Template filters that emit machine-readable timestamps and numbers for browser-side formatting."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

EMPTY = "–"
NOT_AVAILABLE = "n/a"


class Html(str):
    """Text a template must not escape again; every dynamic part is escaped where the string is built."""

    __slots__ = ()

    def __html__(self) -> str:
        return str(self)


def _utc(value: object) -> datetime | None:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.strip().replace(" ", "T", 1))
        except ValueError:
            return None
    else:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def local_time(value: object, *, precise: bool = False) -> Html | str:
    """A `<time>` whose text is the UTC ISO fallback; locale-format.js replaces it with the browser's format.

    With `precise`, `datetime` keeps the recorded sub-second digits instead of rounding down to seconds.
    """
    if value is None or value == "":
        return EMPTY
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day, tzinfo=UTC)
    moment = _utc(value)
    if moment is None:
        return str(value)
    stamp = moment.isoformat(timespec="auto" if precise else "seconds").replace("+00:00", "Z")
    text = f"{stamp[:10]} {stamp[11:19]} UTC"
    return Html(f'<time class="local-time" datetime="{stamp}" data-ts>{text}</time>')


def local_number(value: object, *, fraction: int | None = None, percent: bool = False) -> Html | str:
    """A `<span>` with the raw number in `data-number`; the text is the unformatted fallback; None is `n/a`."""
    if value is None or isinstance(value, bool):
        return NOT_AVAILABLE
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    if not number.is_finite():
        return str(value)
    digits = f' data-fraction="{int(fraction)}"' if fraction is not None else ""
    kind = ' data-number-style="percent"' if percent else ""
    shown = number * 100 if percent else number
    text = f"{shown:.{fraction}f}" if fraction is not None else f"{shown:f}"
    suffix = " %" if percent else ""
    return Html(f'<span class="local-number" data-number="{number:f}"{digits}{kind}>{text}{suffix}</span>')
