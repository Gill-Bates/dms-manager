//
// tests/js/logs.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the live tail of the Logs page in app/static/js/logs.js. The vm context has no timers, so any
// setTimeout/setInterval use in the controller fails the test with a ReferenceError.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
const SOURCE = readFileSync(new URL("../../app/static/js/logs.js", import.meta.url), "utf8");
const context = vm.createContext({});
vm.runInContext(SOURCE, context);
const { createLogTail, ROW_CAP, ANNOUNCE_GAP_MS } = context.DmsLogs;
const settle = () => new Promise((resolve) => setImmediate(resolve));
const batch = (keys, extra = {}) => ({
	cursor: extra.cursor ?? "e-1",
	reset: false,
	more: false,
	state: "readable",
	count: keys.length,
	rows: keys.map((key) => ({ key })),
	...extra,
});

// The controller's dependencies as recorders; `answer` resolves the oldest open request.
function rig({ connection = "connected", interacting = false } = {}) {
	const env = {
		now: 0,
		connection,
		interacting,
		calls: [],
		shown: [],
		keys: new Set(),
		states: [],
		unseen: [],
		announcements: [],
		reloads: [],
		trimmed: [],
		scrolled: 0,
		hint: null,
		resync: null,
		stateListener: null,
		unsubscribed: false,
	};
	const view = {
		has: (key) => env.keys.has(key),
		prepend(rows) {
			env.shown.push(rows.map((row) => row.key));
			rows.forEach((row) => env.keys.add(row.key));
		},
		trim: (max) => env.trimmed.push(max),
		setState: (text, paused) => env.states.push([text, paused]),
		setUnseen: (count) => env.unseen.push(count),
		announce: (text) => env.announcements.push(text),
		reload: (notice) => env.reloads.push(notice),
		scrollToTop: () => {
			env.scrolled += 1;
		},
		interacting: () => env.interacting,
	};
	const tail = createLogTail({
		cursor: "e-0",
		tailState: "readable",
		connection: () => env.connection,
		onState: (listener) => {
			env.stateListener = listener;
			return () => {};
		},
		subscribe: (onHint, onResync) => {
			env.hint = onHint;
			env.resync = onResync;
			return () => {
				env.unsubscribed = true;
			};
		},
		load: (after, peek) => new Promise((resolve, reject) => env.calls.push({ after, peek, resolve, reject })),
		now: () => env.now,
		view,
	});
	env.tail = tail;
	env.answer = async (value) => {
		env.calls.shift().resolve(value);
		await settle();
	};
	env.lastState = () => env.states.at(-1)[0];
	return env;
}

test("the controller itself needs no timer: the first request starts at once and a hint starts the next", async () => {
	const env = rig();
	assert.deepEqual(env.calls.map((call) => [call.after, call.peek]), [["e-0", false]]);
	await env.answer(batch(["a", "b"], { cursor: "e-2" }));
	assert.deepEqual(env.shown, [["a", "b"]]);
	env.hint();
	assert.deepEqual(env.calls.map((call) => [call.after, call.peek]), [["e-2", false]]);
});

test("rows already in the list are not added again and the cap is applied after every insertion", async () => {
	const env = rig();
	env.keys.add("a");
	await env.answer(batch(["a", "b"], { cursor: "e-2" }));
	assert.deepEqual(env.shown, [["b"]]);
	assert.deepEqual(env.trimmed, [ROW_CAP]);
	assert.equal(ROW_CAP, 500);
});

test("hints during a request leave exactly one follow-up request", async () => {
	const env = rig();
	env.hint();
	env.hint();
	env.resync();
	assert.equal(env.calls.length, 1);
	await env.answer(batch([]));
	assert.equal(env.calls.length, 1);
	await env.answer(batch([]));
	assert.equal(env.calls.length, 0);
});

test("a batch with more rows chains the next request without a hint", async () => {
	const env = rig();
	await env.answer(batch(["a"], { cursor: "e-1", more: true }));
	assert.deepEqual(env.calls.map((call) => call.after), ["e-1"]);
	await env.answer(batch(["b"], { cursor: "e-2" }));
	assert.equal(env.calls.length, 0);
	assert.deepEqual(env.shown, [["a"], ["b"]]);
});

test("pausing keeps the rows out of the list, counts them and resume catches up from the stored cursor once", async () => {
	const env = rig();
	await env.answer(batch(["a"], { cursor: "e-1" }));
	env.tail.toggle();
	assert.equal(env.lastState(), "Paused");
	assert.deepEqual(env.calls.map((call) => [call.after, call.peek]), [["e-1", true]]);
	await env.answer(batch([], { count: 3, cursor: "e-1" }));
	assert.equal(env.unseen.at(-1), 3);
	assert.deepEqual(env.shown, [["a"]]);
	env.hint();
	await env.answer(batch([], { count: 5 }));
	assert.equal(env.unseen.at(-1), 5);
	assert.deepEqual(env.shown, [["a"]]);
	env.tail.toggle();
	assert.deepEqual(env.calls.map((call) => [call.after, call.peek]), [["e-1", false]]);
	await env.answer(batch(["b", "c", "d", "e", "f"], { cursor: "e-6" }));
	assert.deepEqual(env.shown, [["a"], ["b", "c", "d", "e", "f"]]);
	assert.equal(env.unseen.at(-1), 0);
	assert.equal(env.scrolled, 1);
	assert.equal(env.announcements.at(-1), "5 events shown.");
	assert.equal(env.lastState(), "Live");
	assert.equal(env.calls.length, 0);
});

test("opening a row while a request runs pauses instead of moving the list under the reader", async () => {
	const env = rig();
	env.interacting = true;
	await env.answer(batch(["a"], { cursor: "e-1" }));
	assert.deepEqual(env.shown, []);
	assert.equal(env.lastState(), "Paused");
	env.interacting = false;
	await env.answer(batch([], { count: 1 }));
	env.tail.resume();
	await env.answer(batch(["a"], { cursor: "e-1" }));
	assert.deepEqual(env.shown, [["a"]]);
});

test("every connection state of live.js maps to a text, and a paused tail never claims to be live while the stream is down", () => {
	const expected = { connecting: "Connecting", connected: "Live", reconnecting: "Reconnecting", fallback: "Disconnected", "authentication-lost": "Disconnected" };
	for (const [connection, text] of Object.entries(expected)) {
		assert.equal(rig({ connection }).lastState(), text, connection);
	}
	const env = rig();
	env.tail.pause();
	assert.equal(env.lastState(), "Paused");
	env.stateListener("reconnecting");
	assert.equal(env.lastState(), "Reconnecting");
	env.stateListener("connected");
	assert.equal(env.lastState(), "Paused");
});

test("a state change is announced once and the first state is not announced", () => {
	const env = rig();
	assert.deepEqual(env.announcements, []);
	env.stateListener("reconnecting");
	env.stateListener("reconnecting");
	env.stateListener("connected");
	assert.deepEqual(env.announcements, ["Live updates interrupted. Reconnecting.", "Live updates on."]);
});

test("a recovered stream catches up once from the stored cursor without duplicating rows", async () => {
	const env = rig();
	await env.answer(batch(["a"], { cursor: "e-1" }));
	env.stateListener("reconnecting");
	assert.equal(env.calls.length, 0);
	env.stateListener("connected");
	env.resync();
	assert.deepEqual(env.calls.map((call) => call.after), ["e-1"]);
	await env.answer(batch(["a", "b", "c"], { cursor: "e-3" }));
	assert.deepEqual(env.shown, [["a"], ["b", "c"]]);
	env.resync();
	assert.deepEqual(env.calls.map((call) => call.after), ["e-3"]);
});

test("a failed request does not block the next one", async () => {
	const env = rig();
	env.calls.shift().reject(new Error("offline"));
	await settle();
	env.hint();
	assert.equal(env.calls.length, 1);
	await env.answer(batch(["a"]));
	assert.deepEqual(env.shown, [["a"]]);
});

test("a failed request shows Update failed as text and the next success returns to Live", async () => {
	const env = rig();
	await env.answer(batch([]));
	assert.equal(env.lastState(), "Live");
	env.hint();
	await env.answer(null);
	assert.equal(env.lastState(), "Update failed");
	assert.equal(env.announcements.at(-1), "Live updates could not be loaded. Retrying with the next update.");
	env.hint();
	env.calls.shift().reject(new Error("offline"));
	await settle();
	assert.equal(env.lastState(), "Update failed");
	env.hint();
	await env.answer(batch(["a"]));
	assert.equal(env.lastState(), "Live");
	env.connection = "reconnecting";
	env.stateListener("reconnecting");
	assert.equal(env.lastState(), "Reconnecting");
});
test("a reset or a changed source state reloads the view once and stops further requests", async () => {
	const reset = rig();
	await reset.answer(batch([], { reset: true }));
	reset.hint();
	assert.deepEqual(reset.reloads, ["Some events could not be caught up; the list was reloaded."]);
	assert.equal(reset.calls.length, 0);
	const changed = rig();
	await changed.answer(batch([], { state: "unreadable" }));
	assert.deepEqual(changed.reloads, [""]);
});

test("announcements are throttled and the counts inside the window join the next announcement", async () => {
	const env = rig();
	await env.answer(batch(["a"], { cursor: "e-1" }));
	assert.deepEqual(env.announcements, ["1 event added."]);
	env.now = 5000;
	env.hint();
	await env.answer(batch(["b", "c"], { cursor: "e-3" }));
	env.now = 9000;
	env.hint();
	await env.answer(batch(["d"], { cursor: "e-4" }));
	assert.deepEqual(env.announcements, ["1 event added."]);
	env.now = ANNOUNCE_GAP_MS + 1;
	env.hint();
	await env.answer(batch(["e"], { cursor: "e-5" }));
	assert.deepEqual(env.announcements, ["1 event added.", "4 events added."]);
});

test("a disposed tail releases its subscription and starts no request", async () => {
	const env = rig();
	env.tail.dispose();
	assert.equal(env.unsubscribed, true);
	await env.answer(batch(["a"]));
	env.hint();
	assert.equal(env.calls.length, 0);
	assert.deepEqual(env.shown, []);
});

test("a held tail starts no request until it is released and then runs once", async () => {
	const env = rig();
	await env.answer(batch(["a"], { cursor: "e-1" }));
	env.tail.hold();
	env.hint();
	env.hint();
	assert.equal(env.calls.length, 0);
	env.tail.release();
	assert.deepEqual(env.calls.map((call) => call.after), ["e-1"]);
});
test("the script uses a bounded fetch timeout and has no periodic refresh trigger", () => {
	assert.match(SOURCE, /REQUEST_TIMEOUT_MS = 10000/);
	assert.match(SOURCE, /setTimeout\(\(\) => controller\.abort\(\), REQUEST_TIMEOUT_MS\)/);
	assert.doesNotMatch(SOURCE, /\bsetInterval\b|hx-trigger/);
});
