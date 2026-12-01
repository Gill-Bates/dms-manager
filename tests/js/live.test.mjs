//
// tests/js/live.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the live-update logic in app/static/js/live.js: backoff, tab visibility, polling interval.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/live.js", import.meta.url), "utf8");
const context = vm.createContext({});
vm.runInContext(SOURCE, context);
const { createLiveClient, backoffDelay, clampInterval } = context.DmsLive;

// A manual clock: timers fire only when the test advances time.
function createEnvironment({ withEventSource = true, sessionStatus = 200 } = {}) {
	const env = {
		now: 0,
		hidden: false,
		nextId: 1,
		timers: new Map(),
		sources: [],
		dom: [],
		sessionCalls: 0,
		sessionStatus,
	};
	class FakeEventSource {
		constructor(url) {
			this.url = url;
			this.closed = false;
			this.listeners = {};
			env.sources.push(this);
		}
		addEventListener(type, handler) {
			this.listeners[type] = handler;
		}
		close() {
			this.closed = true;
		}
		emit(type, data = {}) {
			this.listeners[type]({ data: JSON.stringify(data) });
		}
		fail() {
			this.onerror();
		}
	}
	env.deps = {
		EventSource: withEventSource ? FakeEventSource : undefined,
		setTimer(fn, ms) {
			const id = env.nextId++;
			env.timers.set(id, { fn, at: env.now + ms });
			return id;
		},
		clearTimer(id) {
			env.timers.delete(id);
		},
		isHidden: () => env.hidden,
		dispatchDom: (name) => env.dom.push(name),
		fetchSession: async () => {
			env.sessionCalls += 1;
			return env.sessionStatus;
		},
	};
	env.advance = async (ms) => {
		const end = env.now + ms;
		for (;;) {
			const due = [...env.timers.entries()]
				.filter(([, timer]) => timer.at <= end)
				.sort((a, b) => a[1].at - b[1].at)[0];
			if (!due) {
				break;
			}
			env.now = Math.max(env.now, due[1].at);
			env.timers.delete(due[0]);
			due[1].fn();
			await new Promise((resolve) => setImmediate(resolve));
		}
		env.now = end;
	};
	return env;
}

test("backoff doubles from one second and never exceeds 60 seconds", () => {
	assert.deepEqual([1, 2, 3, 4, 5, 6, 7].map(backoffDelay), [1000, 2000, 4000, 8000, 16000, 32000, 60000]);
	assert.equal(backoffDelay(50), 60000);
	assert.equal(backoffDelay(0), 1000);
});

test("a polling interval is never shorter than five seconds", () => {
	assert.equal(clampInterval(100), 5000);
	assert.equal(clampInterval(undefined), 5000);
	assert.equal(clampInterval(15000), 15000);
});

test("every() runs no more often than every five seconds", async () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	let runs = 0;
	client.every(1, () => {
		runs += 1;
	});
	await env.advance(4999);
	assert.equal(runs, 0);
	await env.advance(1);
	assert.equal(runs, 1);
	await env.advance(5000);
	assert.equal(runs, 2);
});

test("a hidden tab pauses updates and one catch-up run follows when it is visible again", async () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	let runs = 0;
	client.every(5000, () => {
		runs += 1;
	});
	env.hidden = true;
	await env.advance(60000);
	assert.equal(runs, 0);
	assert.equal(env.timers.size, 0);
	env.hidden = false;
	client.notifyVisible();
	assert.equal(runs, 1);
	await env.advance(5000);
	assert.equal(runs, 2);
});

test("events received while the tab is hidden become one resync on return", async () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	let resyncs = 0;
	client.subscribe(["dashboard.changed"], () => {}, { resync: () => { resyncs += 1; } });
	client.start();
	const source = env.sources[0];
	source.emit("dashboard.changed");
	env.hidden = true;
	await env.advance(300);
	assert.deepEqual(env.dom, []);
	source.emit("system.resync");
	source.emit("dashboard.changed");
	assert.deepEqual(env.dom, []);
	assert.equal(resyncs, 0);
	env.hidden = false;
	client.notifyVisible();
	assert.deepEqual(env.dom, ["dms-live-sync"]);
	assert.equal(resyncs, 1);
});

test("a visible event is bridged to a DOM event after coalescing", async () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	client.start();
	env.sources[0].emit("drift.changed");
	env.sources[0].emit("drift.changed");
	await env.advance(300);
	assert.deepEqual(env.dom, ["dms-drift-changed"]);
	assert.equal(client.state(), "connected");
});

test("a lost stream reconnects with growing delay and falls back to polling", async () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	const states = [];
	client.onState((next) => states.push(next));
	client.start();
	env.sources[0].emit("system.heartbeat");
	env.sources[0].fail();
	assert.equal(client.state(), "reconnecting");
	await env.advance(999);
	assert.equal(env.sources.length, 1);
	await env.advance(1);
	assert.equal(env.sources.length, 2);
	env.sources[1].fail();
	await env.advance(2000);
	assert.equal(env.sources.length, 3);
	env.sources[2].fail();
	assert.equal(client.state(), "fallback");
	assert.deepEqual(states, ["connected", "reconnecting", "fallback"]);
	env.dom.length = 0;
	await env.advance(5000);
	assert.ok(env.dom.includes("dms-live-sync"));
});

test("the reconnect delay stops growing at 60 seconds", async () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	client.start();
	for (let attempt = 1; attempt <= 7; attempt += 1) {
		env.sources.at(-1).fail();
		await env.advance(backoffDelay(attempt));
	}
	const before = env.sources.length;
	env.sources.at(-1).fail();
	await env.advance(59999);
	assert.equal(env.sources.length, before);
	await env.advance(1);
	assert.equal(env.sources.length, before + 1);
});

test("a recovered stream resets the backoff and reloads what may have been missed", async () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	client.start();
	env.sources[0].fail();
	await env.advance(1000);
	env.dom.length = 0;
	env.sources[1].emit("system.heartbeat");
	assert.equal(client.state(), "connected");
	assert.deepEqual(env.dom, ["dms-live-sync"]);
	env.sources[1].fail();
	await env.advance(1000);
	assert.equal(env.sources.length, 3);
});

test("an expired session ends the reconnect attempts", async () => {
	const env = createEnvironment({ sessionStatus: 401 });
	const client = createLiveClient(env.deps);
	client.start();
	env.sources[0].fail();
	await env.advance(1000);
	assert.equal(client.state(), "authentication-lost");
	await env.advance(120000);
	assert.equal(env.sources.length, 1);
});

test("a missing heartbeat counts as a lost stream", async () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	client.start();
	await env.advance(44999);
	assert.equal(client.state(), "connecting");
	await env.advance(1);
	assert.equal(client.state(), "reconnecting");
	assert.equal(env.sources[0].closed, true);
});

test("without EventSource the client polls from the start", async () => {
	const env = createEnvironment({ withEventSource: false });
	const client = createLiveClient(env.deps);
	client.start();
	assert.equal(client.state(), "fallback");
	await env.advance(5000);
	assert.deepEqual(env.dom, ["dms-live-sync"]);
});
test("a suspended client keeps its subscribers and resumes with a new stream and a resync", async () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	const seen = [];
	client.subscribe(["dashboard.changed"], (events) => seen.push(events[0].type));
	client.start();
	env.sources[0].emit("system.heartbeat");
	client.suspend();
	assert.equal(env.sources[0].closed, true);
	assert.equal(env.timers.size, 0);
	client.resume();
	assert.equal(env.sources.length, 2);
	env.dom.length = 0;
	env.sources[1].emit("dashboard.changed");
	assert.deepEqual(seen, ["dashboard.changed"]);
	assert.ok(env.dom.includes("dms-live-sync"));
});
test("resume restarts a ticker and the polling fallback that suspend stopped", async () => {
	const env = createEnvironment({ withEventSource: false });
	const client = createLiveClient(env.deps);
	let runs = 0;
	client.every(5000, () => {
		runs += 1;
	});
	client.start();
	client.suspend();
	await env.advance(20000);
	assert.equal(runs, 0);
	client.resume();
	env.dom.length = 0;
	await env.advance(5000);
	assert.equal(runs, 1);
	assert.deepEqual(env.dom, ["dms-live-sync"]);
});
test("a closed client cannot be resumed", () => {
	const env = createEnvironment();
	const client = createLiveClient(env.deps);
	client.start();
	client.close();
	client.suspend();
	client.resume();
	assert.equal(env.sources.length, 1);
});
