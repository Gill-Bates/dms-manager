#!/usr/bin/env python3
#
# tests/services/test_update_check.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The update check: fixed requests, honest states, a 24 h cache and no live GitHub call."""

from __future__ import annotations

import asyncio
import http.client
import json
import threading

import pytest
from gillbates_github_release_checker import (
    MAX_RESPONSE_BYTES,
    ReleaseHttpStatusError,
    ReleaseNotFoundError,
    release_api_url,
)

from app.services import update_check as uc
from app.services.update_check import (
    CACHE_SECONDS,
    FAILURE_RETRY_SECONDS,
    REPOSITORIES,
    Subject,
    UpdateCheckService,
    UpdateState,
)

WALL = 42.0
ROUND = len(Subject)


class FakeGitHub:
    """A scripted transport: one answer (bytes or exception) per repository path."""

    def __init__(self, answers: dict[Subject, bytes | Exception]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str]] = []
        self.round_done = threading.Event()

    def __call__(self, url: str, user_agent: str, /) -> bytes:
        self.calls.append((url, user_agent))
        if len(self.calls) == ROUND:
            self.round_done.set()
        subject = next(s for s in Subject if url == release_api_url(REPOSITORIES[s]))
        answer = self.answers[subject]
        if isinstance(answer, Exception):
            raise answer
        return answer


def release(tag: str, url: str | None = None) -> bytes:
    page = url or f"https://github.com/Gill-Bates/dms-manager/releases/tag/{tag}"
    return json.dumps({"tag_name": tag, "html_url": page, "published_at": "2026-12-01T10:00:00Z"}).encode()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def service(github: FakeGitHub, clock: Clock | None = None, current: str = "0.4.0") -> UpdateCheckService:
    return UpdateCheckService(
        lambda: current, lambda: "17.0.0", transport=github, clock=clock or Clock(), wall_clock=lambda: WALL
    )


def test_before_the_first_attempt_both_subjects_are_analyzing_and_never_up_to_date() -> None:
    checks = service(FakeGitHub({}))
    for subject in Subject:
        result = checks.result(subject)
        assert result.state is UpdateState.ANALYZING
        assert result.badge_key == "analyzing"


def test_requests_use_only_the_fixed_repository_urls_and_send_no_project_data() -> None:
    github = FakeGitHub({Subject.MANAGER: release("v0.4.0"), Subject.DMS: release("v17.0.0")})
    service(github).refresh()
    assert [url for url, _ in github.calls] == [
        "https://api.github.com/repos/Gill-Bates/dms-manager/releases/latest",
        "https://api.github.com/repos/docker-mailserver/docker-mailserver/releases/latest",
    ]
    assert {agent for _, agent in github.calls} == {"dms-manager/0.4.0"}


@pytest.mark.parametrize(
    ("latest", "state", "badge"),
    [
        ("v0.4.0", UpdateState.UP_TO_DATE, "ok"),
        ("v0.3.9", UpdateState.UP_TO_DATE, "ok"),
        ("v0.10.0", UpdateState.UPDATE_AVAILABLE, "action_required"),
    ],
)
def test_the_manager_compares_numerically(latest: str, state: UpdateState, badge: str) -> None:
    checks = service(FakeGitHub({Subject.MANAGER: release(latest), Subject.DMS: release("v17.0.0")}))
    checks.refresh()
    result = checks.result(Subject.MANAGER)
    assert (result.state, result.badge_key) == (state, badge)
    assert result.latest == latest.lstrip("v")
    assert result.checked_at == WALL


def test_a_newer_dms_release_is_information_and_says_nothing_about_a_safe_upgrade() -> None:
    checks = service(FakeGitHub({Subject.MANAGER: release("v0.4.0"), Subject.DMS: release("v18.0.0")}))
    checks.refresh()
    result = checks.result(Subject.DMS)
    assert result.state is UpdateState.UPDATE_AVAILABLE
    assert result.badge_key == "info"
    assert result.information_only
    assert "does not mean an upgrade is safe" in result.note
    assert checks.result(Subject.MANAGER).note == ""


def test_without_a_manager_release_the_result_is_unknown_with_an_honest_reason() -> None:
    not_found = ReleaseNotFoundError(404)
    checks = service(FakeGitHub({Subject.MANAGER: not_found, Subject.DMS: release("v17.0.0")}))
    checks.refresh()
    result = checks.result(Subject.MANAGER)
    assert result.state is UpdateState.UNKNOWN
    assert result.badge_key == "unknown"
    assert result.reason == uc.REASON_NO_MANAGER_RELEASE
    assert checks.result(Subject.DMS).state is UpdateState.UP_TO_DATE


@pytest.mark.parametrize(
    "answer",
    [
        ReleaseHttpStatusError(403),
        ReleaseHttpStatusError(301),
        TimeoutError(),
        OSError("down"),
        http.client.IncompleteRead(b"", 10),
        http.client.RemoteDisconnected("closed"),
        http.client.BadStatusLine("x"),
        b"not json",
        b"[]",
        b'{"tag_name": "nightly"}',
    ],
)
def test_a_failed_check_is_unknown_never_up_to_date(answer: bytes | Exception) -> None:
    checks = service(FakeGitHub({Subject.MANAGER: answer, Subject.DMS: answer}))
    checks.refresh()
    for subject in Subject:
        result = checks.result(subject)
        assert result.state is UpdateState.UNKNOWN
        assert result.badge_key == "unknown"
        assert result.reason


def test_an_oversized_answer_is_unknown() -> None:
    big = b" " * (MAX_RESPONSE_BYTES + 1)
    checks = service(FakeGitHub({Subject.MANAGER: big, Subject.DMS: big}))
    checks.refresh()
    assert checks.result(Subject.MANAGER).state is UpdateState.UNKNOWN


def test_a_release_page_outside_the_repository_is_dropped() -> None:
    hostile = release("v0.5.0", "javascript:alert(1)")
    checks = service(FakeGitHub({Subject.MANAGER: hostile, Subject.DMS: release("v17.0.0")}))
    checks.refresh()
    assert checks.result(Subject.MANAGER).release_url is None


@pytest.mark.parametrize(
    ("published", "shown"),
    [
        ("2026-12-01T10:00:00Z", "2026-12-01"),
        ("2026-12-01", "2026-12-01"),
        ("<script>alert(1)</script>", None),
        ("2026-13-45T00:00:00Z", None),
        ("2026-12-01T10:00:00Z" + "0" * 100, None),
        (20261201, None),
    ],
)
def test_the_release_date_is_a_parsed_bounded_day_or_absent(published: object, shown: str | None) -> None:
    body = json.dumps({"tag_name": "v0.5.0", "published_at": published}).encode()
    checks = service(FakeGitHub({Subject.MANAGER: body, Subject.DMS: release("v17.0.0")}))
    checks.refresh()
    assert checks.result(Subject.MANAGER).published_at == shown


def test_an_unknown_running_version_is_unknown_even_with_a_known_release() -> None:
    checks = UpdateCheckService(
        lambda: "dev",
        lambda: None,
        transport=FakeGitHub({Subject.MANAGER: release("v0.5.0"), Subject.DMS: release("v17.0.0")}),
    )
    checks.refresh()
    assert checks.result(Subject.MANAGER).state is UpdateState.UNKNOWN
    assert checks.result(Subject.DMS).state is UpdateState.UNKNOWN


def test_the_cache_holds_for_24_hours_and_a_failure_retries_after_one_hour() -> None:
    clock = Clock()
    github = FakeGitHub({Subject.MANAGER: release("v0.4.0"), Subject.DMS: release("v17.0.0")})
    checks = service(github, clock)
    assert checks.refresh()
    clock.now += CACHE_SECONDS - 1
    assert not checks.refresh()
    assert len(github.calls) == ROUND
    clock.now += 2
    assert checks.refresh()
    assert len(github.calls) == 2 * ROUND

    github.answers[Subject.MANAGER] = OSError("down")
    clock.now += CACHE_SECONDS + 1
    assert checks.refresh()
    clock.now += FAILURE_RETRY_SECONDS - 1
    assert not checks.refresh()
    clock.now += 2
    assert checks.refresh()


@pytest.mark.parametrize("status", [403, 429])
@pytest.mark.parametrize(("retry_after", "wait"), [(7200.0, 7200.0), (60.0, 60.0), (None, FAILURE_RETRY_SECONDS)])
def test_a_rate_limit_stops_all_requests_until_the_wait_is_over(
    status: int, retry_after: float | None, wait: float
) -> None:
    clock = Clock()
    limited = ReleaseHttpStatusError(status, retry_after=retry_after)
    github = FakeGitHub({Subject.MANAGER: limited, Subject.DMS: release("v17.0.0")})
    checks = service(github, clock)
    assert checks.refresh()
    assert len(github.calls) == 1
    assert checks.result(Subject.DMS).state is UpdateState.UNKNOWN

    clock.now += wait - 1
    assert not checks.refresh()
    assert not checks.refresh(force=True)
    assert len(github.calls) == 1

    github.answers[Subject.MANAGER] = release("v0.4.0")
    clock.now += 1
    # A short wait lifts the block for a forced check, but not the scheduled retry interval.
    if wait < FAILURE_RETRY_SECONDS:
        assert not checks.refresh()
        assert checks.refresh(force=True)
    else:
        assert checks.refresh()
    assert len(github.calls) == 1 + ROUND


def test_the_background_loop_refreshes_once_and_stops_on_request() -> None:
    github = FakeGitHub({Subject.MANAGER: release("v0.4.0"), Subject.DMS: release("v17.0.0")})
    checks = service(github)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(checks.run(stop))
        await asyncio.wait_for(asyncio.to_thread(github.round_done.wait, 2), 3)
        stop.set()
        await asyncio.wait_for(task, 2)

    asyncio.run(scenario())
    assert len(github.calls) == ROUND
    assert checks.result(Subject.MANAGER).state is UpdateState.UP_TO_DATE
