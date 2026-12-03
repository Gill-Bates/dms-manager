#!/usr/bin/env python3
#
# tests/web/test_change_results.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates/dms-manager
#
"""Which finished change sets keep a result panel on the Changes page."""

from __future__ import annotations

from app.services.staging import STATUS_FAILED, STATUS_PARTIAL, STATUS_SUCCEEDED, ChangeItemView, ChangeSetView
from app.web.change_results import shown_results


def _set(set_id: int, status: str, *keys: str) -> ChangeSetView:
    items = [ChangeItemView(id=set_id * 10 + index, logical_key=key, apply_class="a") for index, key in enumerate(keys)]
    return ChangeSetView(
        id=set_id,
        creator="admin",
        created_at="t",
        updated_at="t",
        base_revision=None,
        status=status,
        status_label=status,
        validation_status="ok",
        result=None,
        journal_id="j",
        content_digest="d",
        items=items,
    )


def _ids(finished: list[ChangeSetView]) -> list[int]:
    return [item.id for item in shown_results(finished)]


def test_an_unrelated_later_success_does_not_hide_an_earlier_failure() -> None:
    failed = _set(10, STATUS_FAILED, "mailbox:a@example.org")
    unrelated = _set(11, STATUS_SUCCEEDED, "setting:spam_threshold")
    newer_unrelated = _set(12, STATUS_SUCCEEDED, "setting:other")
    assert _ids([failed, unrelated, newer_unrelated]) == [12, 10]


def test_a_later_success_on_the_same_change_resolves_the_failure() -> None:
    failed = _set(10, STATUS_PARTIAL, "mailbox:a@example.org", "alias:x@example.org")
    retry = _set(11, STATUS_SUCCEEDED, "alias:x@example.org")
    assert _ids([failed, retry]) == [11]


def test_the_newest_result_stays_in_view_whatever_its_status() -> None:
    assert _ids([_set(5, STATUS_SUCCEEDED, "setting:x")]) == [5]
