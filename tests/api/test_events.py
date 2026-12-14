#!/usr/bin/env python3
#
# tests/api/test_events.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The authenticated event stream of the Web_GUI: access, fan-out, heartbeat, session loss, shutdown."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from http import HTTPStatus
from types import SimpleNamespace

import pytest

from app.api import events
from app.api.events import EventBus, LiveEvent, StreamTiming, format_frame, stream_frames
from app.auth.roles import Role
from app.db.sqlite.repositories import UserRepository
from tests.api.support import build_world

VERSION = "9.9.9"


def _payload(frame: str) -> dict:
    return json.loads(frame.split("data: ", 1)[1].strip())


async def _next_frame(frames) -> str:
    return await asyncio.wait_for(anext(frames), 2)


def test_stream_requires_a_session() -> None:
    world = build_world()
    client = world.client().client
    assert client.get("/ui/events").status_code == HTTPStatus.UNAUTHORIZED
    assert client.get("/ui/events/session").status_code == HTTPStatus.UNAUTHORIZED


def test_session_probe_accepts_a_signed_in_session() -> None:
    api = build_world().signed_in()
    answer = api.client.get("/ui/events/session")
    assert answer.status_code == HTTPStatus.OK
    assert answer.headers["cache-control"] == "no-store"


def test_initial_password_sessions_cannot_open_the_event_channel() -> None:
    world = build_world()
    users = UserRepository(world.services.database)
    user = users.get_by_name("root")
    assert user is not None
    users.update(user["id"], must_change_password=True)
    api = world.signed_in()
    try:
        assert api.client.get("/ui/events").status_code == HTTPStatus.UNAUTHORIZED
        assert api.client.get("/ui/events/session").status_code == HTTPStatus.UNAUTHORIZED
    finally:
        api.client.close()
        world.services.shutdown()


def test_signed_in_client_receives_the_stream_through_the_middleware(monkeypatch: pytest.MonkeyPatch) -> None:
    world = build_world()
    api = world.signed_in()
    bus = world.app.state.event_bus
    subscribe = bus.subscribe

    def subscribe_then_close() -> events.Subscription | None:
        subscription = subscribe()
        if subscription is not None:
            asyncio.get_running_loop().call_soon(bus.close)
        return subscription

    monkeypatch.setattr(bus, "subscribe", subscribe_then_close)
    try:
        with api.client.stream("GET", "/ui/events") as answer:
            assert answer.status_code == HTTPStatus.OK
            assert answer.headers["content-type"].startswith("text/event-stream")
            assert answer.headers["x-accel-buffering"] == "no"
            assert "event: system.heartbeat" in "".join(answer.iter_lines())
    finally:
        api.client.close()
        world.services.shutdown()


def test_stream_is_unavailable_after_the_bus_closed() -> None:
    world = build_world()
    api = world.signed_in()
    world.app.state.event_bus.close()
    answer = api.client.get("/ui/events")
    assert answer.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert answer.headers["retry-after"] == "10"


def test_published_event_reaches_every_subscriber_as_a_frame() -> None:
    async def scenario() -> list[dict]:
        bus = EventBus()
        subscriptions = [bus.subscribe() for _ in range(2)]
        streams = [stream_frames(sub, _always_valid, version=VERSION) for sub in subscriptions if sub]
        first = [await _next_frame(stream) for stream in streams]
        assert all(frame.startswith("retry: 3000\n\nevent: system.heartbeat") for frame in first)
        bus.publish(LiveEvent("drift.changed", {"id": 4}))
        got = [await _next_frame(stream) for stream in streams]
        for stream in streams:
            await stream.aclose()
        return [_payload(frame) for frame in got]

    assert asyncio.run(scenario()) == [{"id": 4}, {"id": 4}]


def test_publish_from_another_thread_is_delivered() -> None:
    async def scenario() -> str:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        threading.Thread(target=bus.publish, args=(LiveEvent("dashboard.changed"),)).start()
        item = await subscription.next(2)
        assert item is not None
        return item.type

    assert asyncio.run(scenario()) == "dashboard.changed"


def test_a_full_queue_collapses_into_one_resync_hint() -> None:
    async def scenario() -> list[str]:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        for _ in range(events.QUEUE_LIMIT + 1):
            bus.publish(LiveEvent("dashboard.changed"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        seen = []
        while (item := await subscription.next(0.01)) is not None:
            seen.append(item.type)
        return seen

    assert asyncio.run(scenario()) == ["system.resync"]


def test_service_changes_notify_browsers_including_api_writes_and_background_checks() -> None:
    world = build_world()
    api = world.signed_in()

    async def expect_events(subscription: events.Subscription, *names: str) -> None:
        for name in names:
            item = await subscription.next(2)
            assert item is not None
            assert item.type == name
            assert item.data == {}

    async def scenario() -> None:
        subscription = world.app.state.event_bus.subscribe()
        assert subscription is not None
        try:
            created = await asyncio.to_thread(api.post, "/change-sets")
            assert created.status_code == HTTPStatus.CREATED
            await expect_events(subscription, "changes.pending", "dashboard.changed")
            change_set_id = created.json()["id"]
            rejected = await asyncio.to_thread(
                api.post, f"/change-sets/{change_set_id}/changes", {"key": "unknown.setting", "value": True}
            )
            assert rejected.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
            assert await subscription.next(0) is None
            await asyncio.to_thread(world.services.drift.check, "view")
            await expect_events(subscription, "drift.changed", "dashboard.changed")
            count = await asyncio.to_thread(world.services.sampler.sample_once)
            assert count > 0
            await expect_events(subscription, "dashboard.changed")
        finally:
            subscription.close()

    try:
        asyncio.run(scenario())
    finally:
        api.client.close()
        world.services.shutdown()


def _audience(answers: list[bool]):
    async def audience() -> bool:
        return answers.pop(0) if len(answers) > 1 else answers[0]

    return audience


def test_activation_hints_require_their_own_audience_permission() -> None:
    async def scenario(allowed: bool) -> list[str]:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        stream = stream_frames(
            subscription,
            _always_valid,
            version=VERSION,
            audiences={"onboarding.activation": _audience([allowed])},
        )
        await _next_frame(stream)
        if allowed:
            bus.publish(LiveEvent("onboarding.activation"))
            frames = [await _next_frame(stream)]
            await stream.aclose()
            return frames
        bus.publish(LiveEvent("onboarding.activation"))
        bus.publish(LiveEvent("queue.changed"))
        frames = []
        while not frames or frames[-1] != format_frame("queue.changed", {}):
            frames.append(await _next_frame(stream))
        await stream.aclose()
        return frames

    assert asyncio.run(scenario(True)) == [format_frame("onboarding.activation", {})]
    assert asyncio.run(scenario(False)) == [format_frame("queue.changed", {})]


def test_the_endpoint_derives_the_activation_audience_from_the_session_actor() -> None:
    world = build_world(users={"ops": Role.OPERATOR})
    seen: list[str] = []

    class Activation:
        def may_follow(self, actor) -> bool:
            seen.append(actor.name)
            return actor.name == "root"

    world.services.activation = Activation()
    bus = world.app.state.event_bus

    def request_of(api) -> SimpleNamespace:
        cookies = {name: api.client.cookies[name] for name in api.client.cookies}
        return SimpleNamespace(app=world.app, cookies=cookies, client=None)

    async def received(api) -> str:
        response = await events.events(request_of(api))
        frames = response.body_iterator
        try:
            await _next_frame(frames)
            bus.publish(LiveEvent("onboarding.activation"))
            bus.publish(LiveEvent("queue.changed"))
            return await _next_frame(frames)
        finally:
            await frames.aclose()

    try:
        assert asyncio.run(received(world.signed_in())) == format_frame("onboarding.activation", {})
        assert asyncio.run(received(world.signed_in("ops"))) == format_frame("queue.changed", {})
        assert seen == ["root", "ops"]
        world.services.activation = None
        assert asyncio.run(received(world.signed_in())) == format_frame("queue.changed", {})
    finally:
        world.services.shutdown()


def test_log_and_activation_hints_use_independent_audience_checks() -> None:
    async def scenario(logs: bool, activation: bool) -> list[str]:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        stream = stream_frames(
            subscription,
            _always_valid,
            version=VERSION,
            audiences={
                "logs.changed": _audience([logs]),
                "onboarding.activation": _audience([activation]),
            },
        )
        await _next_frame(stream)
        bus.publish(LiveEvent("logs.changed"))
        bus.publish(LiveEvent("onboarding.activation"))
        bus.publish(LiveEvent("queue.changed"))
        frames = [await _next_frame(stream), await _next_frame(stream)]
        await stream.aclose()
        return frames

    assert asyncio.run(scenario(True, False)) == [
        format_frame("logs.changed", {}),
        format_frame("queue.changed", {}),
    ]
    assert asyncio.run(scenario(False, True)) == [
        format_frame("onboarding.activation", {}),
        format_frame("queue.changed", {}),
    ]


def test_logs_hint_reaches_only_sessions_that_may_read_logs() -> None:
    async def scenario(audience) -> list[str]:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        audiences = {} if audience is None else {"logs.changed": audience}
        stream = stream_frames(subscription, _always_valid, version=VERSION, audiences=audiences)
        await _next_frame(stream)
        bus.publish(LiveEvent("logs.changed"))
        bus.publish(LiveEvent("queue.changed"))
        frames = [await _next_frame(stream)]
        await stream.aclose()
        return frames

    allowed = asyncio.run(scenario(_audience([True])))
    assert allowed[0] == format_frame("logs.changed", {})
    for audience in (_audience([False]), None):
        assert asyncio.run(scenario(audience))[0] == format_frame("queue.changed", {})


def test_the_logs_audience_is_checked_again_with_the_session() -> None:
    async def scenario() -> list[str]:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        stream = stream_frames(
            subscription,
            _always_valid,
            version=VERSION,
            timing=StreamTiming(recheck_seconds=0),
            audiences={"logs.changed": _audience([True, False])},
        )
        await _next_frame(stream)
        bus.publish(LiveEvent("logs.changed"))
        bus.publish(LiveEvent("queue.changed"))
        frames = [await _next_frame(stream)]
        await stream.aclose()
        return frames

    # The recheck after the permission was lost withholds the hint; the unrestricted hint still arrives.
    assert asyncio.run(scenario()) == [format_frame("queue.changed", {})]


def test_a_failing_audience_check_withholds_the_logs_hint() -> None:
    async def broken() -> bool:
        message = "database unavailable"
        raise RuntimeError(message)

    async def scenario() -> str:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        stream = stream_frames(subscription, _always_valid, version=VERSION, audiences={"logs.changed": broken})
        await _next_frame(stream)
        bus.publish(LiveEvent("logs.changed"))
        bus.publish(LiveEvent("queue.changed"))
        frame = await _next_frame(stream)
        await stream.aclose()
        return frame

    assert asyncio.run(scenario()) == format_frame("queue.changed", {})


def test_a_new_log_line_announces_one_hint_without_content() -> None:
    blob = "dGVzdAB0ZXN0AHRvcHNlY3JldA=="
    world = build_world()
    api = world.signed_in()

    async def scenario() -> list[str]:
        subscription = world.app.state.event_bus.subscribe()
        assert subscription is not None
        stop = asyncio.Event()
        world.services.log_tail.observe()  # the baseline, so only the appended line counts
        watch = asyncio.create_task(world.services.run_live_watch(stop))
        try:
            world.adapter.append_log("imap", f"2026-12-02T18:29:00.000000+00:00 host dovecot: AUTH PLAIN {blob}")
            frames = []
            while (item := await subscription.next(5)) is not None:
                frames.append(format_frame(item.type, item.data))
                if item.type == "logs.changed":
                    break
            return frames
        finally:
            stop.set()
            await watch
            subscription.close()

    try:
        frames = asyncio.run(scenario())
    finally:
        api.client.close()
        world.services.shutdown()
    assert format_frame("logs.changed", {}) in frames
    assert blob not in "".join(frames)


def test_idle_stream_sends_heartbeats() -> None:
    async def scenario() -> list[str]:
        subscription = EventBus().subscribe()
        assert subscription is not None
        stream = stream_frames(
            subscription, _always_valid, version=VERSION, timing=StreamTiming(heartbeat_seconds=0.01)
        )
        await _next_frame(stream)
        frames = [await _next_frame(stream)]
        await stream.aclose()
        return frames

    (frame,) = asyncio.run(scenario())
    assert frame.startswith("event: system.heartbeat")
    assert _payload(frame)["version"] == VERSION


def test_lost_session_ends_the_stream_with_auth_lost() -> None:
    async def never_valid() -> bool:
        return False

    async def scenario() -> list[str]:
        subscription = EventBus().subscribe()
        assert subscription is not None
        stream = stream_frames(subscription, never_valid, version=VERSION, timing=StreamTiming(recheck_seconds=0.01))
        return [frame async for frame in stream]

    frames = asyncio.run(scenario())
    assert frames[-1] == format_frame("system.auth-lost", {})


def test_failing_session_check_closes_the_stream() -> None:
    async def broken() -> bool:
        message = "database unavailable"
        raise RuntimeError(message)

    async def scenario() -> list[str]:
        subscription = EventBus().subscribe()
        assert subscription is not None
        stream = stream_frames(subscription, broken, version=VERSION, timing=StreamTiming(recheck_seconds=0.01))
        return [frame async for frame in stream]

    assert asyncio.run(scenario())[-1] == format_frame("system.auth-lost", {})


def test_closing_the_bus_ends_open_streams() -> None:
    async def scenario() -> int:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        stream = stream_frames(subscription, _always_valid, version=VERSION)
        await _next_frame(stream)
        pending = asyncio.ensure_future(_next_frame(stream))
        await asyncio.sleep(0)
        bus.close()
        try:
            await pending
        except StopAsyncIteration:
            return 0
        return 1

    assert asyncio.run(scenario()) == 0


async def _always_valid() -> bool:
    return True


def test_leaving_right_after_the_first_frame_releases_the_subscription() -> None:
    async def scenario() -> int:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        stream = stream_frames(subscription, _always_valid, version=VERSION)
        await _next_frame(stream)
        await stream.aclose()
        return len(bus)

    assert asyncio.run(scenario()) == 0


def test_a_client_that_leaves_before_the_first_frame_releases_the_subscription() -> None:
    world = build_world()
    api = world.signed_in()
    bus = world.app.state.event_bus
    cookies = "; ".join(f"{name}={value}" for name, value in api.client.cookies.items())
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/ui/events",
        "raw_path": b"/ui/events",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver"), (b"cookie", cookies.encode())],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }

    sent: list[str] = []

    async def receive() -> dict:
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message["type"])
        raise ConnectionResetError

    async def scenario() -> int:
        baseline = len(bus)
        with pytest.raises(ConnectionResetError):
            await world.app(scope, receive, send)
        return len(bus) - baseline

    try:
        assert asyncio.run(scenario()) == 0
        assert sent[0] == "http.response.start"
    finally:
        api.client.close()
        world.services.shutdown()


def test_stream_lifecycle_and_published_events_are_logged_without_payload(caplog: pytest.LogCaptureFixture) -> None:
    fake_session_id = "SESSION-ID-0123456789"

    async def scenario() -> None:
        bus = EventBus()
        subscription = bus.subscribe()
        assert subscription is not None
        stream = stream_frames(subscription, _always_valid, version=VERSION)
        await _next_frame(stream)
        bus.publish(LiveEvent("dashboard.changed", {"session": fake_session_id}))
        await _next_frame(stream)
        await stream.aclose()
        bus.close()

    with caplog.at_level(logging.DEBUG, logger="app.api.events"):
        asyncio.run(scenario())
    lines = [record.getMessage() for record in caplog.records]
    assert "event stream subscribed subscribers=1" in lines
    assert "event stream started" in lines
    assert "event published type=dashboard.changed subscribers=1" in lines
    assert "event stream ended reason=client left" in lines
    assert "event stream unsubscribed subscribers=0" in lines
    assert "event channel closed; ending 0 open streams" in lines
    assert fake_session_id not in "\n".join(lines)


def test_a_refused_stream_is_logged_with_its_reason(caplog: pytest.LogCaptureFixture) -> None:
    client = build_world().client().client
    with caplog.at_level(logging.DEBUG, logger="app.api.events"):
        answer = client.get("/ui/events")
    assert answer.status_code == HTTPStatus.UNAUTHORIZED
    assert "event stream refused reason=not authenticated" in [r.getMessage() for r in caplog.records]


def test_stream_201_is_refused_and_a_closed_stream_frees_its_slot(caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> tuple[bool, bool, bool]:
        bus = EventBus()
        streams = [bus.subscribe() for _ in range(events.MAX_OPEN_STREAMS)]
        assert all(streams)
        refused = bus.subscribe() is None
        streams[0].close()
        reopened = bus.subscribe()
        return refused, reopened is not None, len(bus) == events.MAX_OPEN_STREAMS

    with caplog.at_level(logging.WARNING, logger="app.api.events"):
        assert asyncio.run(scenario()) == (True, True, True)
    assert [r.getMessage() for r in caplog.records] == ["event stream refused; open stream cap reached cap=200"]


def test_a_stream_start_at_the_cap_answers_503_with_retry_after() -> None:
    world = build_world()
    api = world.signed_in()
    world.app.state.event_bus = EventBus(max_streams=0)
    try:
        answer = api.client.get("/ui/events")
    finally:
        api.client.close()
        world.services.shutdown()
    assert answer.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert answer.headers["retry-after"] == "10"
