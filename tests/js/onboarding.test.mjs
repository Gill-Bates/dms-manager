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
	return { hidden: false, dataset: {}, textContent: "", querySelector: () => stub(), querySelectorAll: () => [] };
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

function loadRecoveryFailure(status, body) {
	const handlers = new Map();
	const fields = [{ disabled: false }, { disabled: false }];
	let mode = { value: "self_signed" };
	let replacements = 0;
	const existing = { hidden: false, querySelectorAll: () => fields };
	const root = {
		querySelector: (selector) => {
			if (selector === "input[name='mode']:checked") return mode;
			if (selector === "[data-tls-existing]") return existing;
			return null;
		},
		querySelectorAll: () => [],
		replaceWith: () => { replacements += 1; },
	};
	const state = { textContent: "Not exported yet." };
	const form = {
		action: "/ui/setup/recovery/export",
		closest: (selector) => selector === "[data-recovery-export]" ? form : null,
		querySelector: () => state,
	};
	const document = {
		body: { append() {} },
		addEventListener: (type, handler) => handlers.set(type, handler),
		querySelector: (selector) => selector === "#wizard-step" ? root : null,
	};
	const window = { DmsLive: { client: { state: () => "fallback" } } };
	const context = vm.createContext({
		document,
		window,
		fetch: async () => ({ ok: false, status, text: async () => body }),
		DOMParser: class {
			parseFromString() {
				return { querySelector: () => null };
			}
		},
		AbortController,
		setTimeout,
	});
	vm.runInContext(SOURCE, context);
	return { handlers, state, root, fields, existing, form, setMode: (value) => { mode = { value }; }, replacements: () => replacements };
}

test("malformed recovery-export responses preserve wizard data and report a local error", async () => {
	for (const [status, body] of [[401, ""], [500, "<html>error</html>"], [500, ""]]) {
		const page = loadRecoveryFailure(status, body);
		const event = { target: { closest: (selector) => selector === "[data-recovery-export]" ? page.form : null }, preventDefault() {} };
		await page.handlers.get("submit")(event);
		assert.equal(page.replacements(), 0);
		assert.equal(page.state.textContent, "The export was refused or could not be completed. Your setup data remains on this page.");
	}
});

test("hidden TLS inputs are disabled and become active only for the existing-certificate mode", () => {
	const page = loadRecoveryFailure(500, "");
	assert.equal(page.existing.hidden, true);
	assert.deepEqual(page.fields.map((field) => field.disabled), [true, true]);
	const change = page.handlers.get("change");
	const event = { target: { matches: (selector) => selector === "input[name='mode']" } };
	page.setMode("existing");
	change(event);
	assert.equal(page.existing.hidden, false);
	assert.deepEqual(page.fields.map((field) => field.disabled), [false, false]);
	page.setMode("external");
	change(event);
	assert.equal(page.existing.hidden, true);
	assert.deepEqual(page.fields.map((field) => field.disabled), [true, true]);
});
