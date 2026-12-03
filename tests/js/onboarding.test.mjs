//
// tests/js/onboarding.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of app/static/js/onboarding.js: the activation panel reloads on hints and once per reconnect, never on a timer.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
const SOURCE = readFileSync(new URL("../../app/static/js/onboarding.js", import.meta.url), "utf8");
const PROGRESS = "/ui/setup/activation/progress";
const flush = () => new Promise((resolve) => setImmediate(resolve));
function stub() {
	return { hidden: false, dataset: {}, textContent: "", querySelector: () => stub() };
}
function load(initialState) {
	const timers = { intervals: 0, timeouts: [], cleared: 0 };
	const requests = [];
	const subscription = {};
	const listeners = [];
	let state = initialState;
	const client = {
		state: () => state,
		onState(listener) {
			listeners.push(listener);
			return () => listeners.splice(listeners.indexOf(listener), 1);
		},
		subscribe(types, hint, options) {
			Object.assign(subscription, { types, hint, resync: options.resync });
			return () => {};
		},
	};
	const panel = { ...stub(), dataset: { activationStarted: "" } };
	const root = { querySelector: (selector) => (selector === "[data-activation-panel][data-activation-started]" ? panel : null) };
	const document = {
		addEventListener() {},
		querySelector: (selector) => (selector === "#wizard-step" ? root : null),
		contains: () => true,
	};
	const window = {
		DmsLive: { client },
		setTimeout: (handler, delay) => timers.timeouts.push(delay),
		clearTimeout: () => (timers.cleared += 1),
		setInterval: () => (timers.intervals += 1),
	};
	const fetch = async (url) => {
		requests.push(url);
		return { ok: false, json: async () => ({ error: { cause: "refused" } }) };
	};
	vm.runInNewContext(SOURCE, { document, window, fetch, AbortController, setTimeout: window.setTimeout, setInterval: window.setInterval });
	return { requests, subscription, timers, connect: () => { state = "connected"; for (const listener of [...listeners]) listener("connected"); } };
}
test("the panel loads once on mount, follows hints and resyncs, and starts no timer of its own", async () => {
	const page = load("connected");
	await flush();
	assert.deepEqual(page.requests, [PROGRESS]);
	assert.deepEqual(Array.from(page.subscription.types), ["onboarding.activation"]);
	page.subscription.hint();
	await flush();
	page.subscription.resync();
	await flush();
	assert.equal(page.requests.length, 3);
	assert.equal(page.timers.intervals, 0);
	assert.ok(page.timers.timeouts.every((delay) => delay === 10_000), "only the request timeout uses a timer");
	assert.equal(page.timers.cleared, page.timers.timeouts.length);
});
test("a first connection after loading triggers exactly one synchronisation", async () => {
	const page = load("connecting");
	await flush();
	assert.equal(page.requests.length, 1);
	page.connect();
	page.connect();
	await flush();
	assert.equal(page.requests.length, 2);
});
