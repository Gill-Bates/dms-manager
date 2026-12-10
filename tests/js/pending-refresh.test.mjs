//
// tests/js/pending-refresh.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the page-level pending refresh in app/static/js/pending-refresh.js: bounded, paused while hidden,
// the real result replaces Analyzing, and Analyzing never stays on screen after the limit.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
const SOURCE = readFileSync(new URL("../../app/static/js/pending-refresh.js", import.meta.url), "utf8");

function container() {
	const only = { hidden: false, matches: () => false };
	const settled = { hidden: true, matches: () => false };
	return {
		dataset: { pendingInterval: "10", pendingLimit: "3" },
		attributes: {},
		only,
		settled,
		hidden: false,
		matches: () => false,
		setAttribute(name, value) {
			this.attributes[name] = value;
		},
		querySelectorAll(selector) {
			return selector === "[data-pending-only]" ? [only] : [settled];
		},
	};
}

function setup({ pages, hidden = false }) {
	const queue = [];
	let nextTimerId = 0;
	const requests = [];
	const swaps = [];
	const aborted = [];
	const inFlight = { id: "in-flight" };
	const rootListeners = {};
	const target = {
		contains: () => false,
		querySelector: () => null,
		replaceWith: (node) => swaps.push(node),
	};
	const pending = container();
	const doc = {
		readyState: "complete",
		hidden,
		activeElement: null,
		listeners: {},
		addEventListener(name, handler) {
			this.listeners[name] = handler;
		},
		querySelectorAll: (selector) =>
			selector === "[data-pending-page]" ? [pending] : selector === ".htmx-request" ? [inFlight] : [],
		querySelector: (selector) => (selector === "#view-body" ? target : selector === "[data-pending-page]" ? pending : null),
		importNode: (node) => node,
	};
	const context = vm.createContext({
		document: doc,
		location: { href: "http://x/ui/domains", reload() {} },
		setTimeout: (fn) => {
			const timer = { id: ++nextTimerId, fn };
			queue.push(timer);
			return timer.id;
		},
		clearTimeout: (id) => {
			const index = queue.findIndex((timer) => timer.id === id);
			if (index >= 0) queue.splice(index, 1);
		},
		AbortController,
		fetch: async () => {
			requests.push(1);
			const html = pages[Math.min(requests.length - 1, pages.length - 1)];
			return { ok: true, text: async () => html };
		},
		DOMParser: class {
			parseFromString(text) {
				return {
					querySelector: (selector) => (selector === "#view-body" ? {} : text.includes("pending") ? {} : null),
				};
			}
		},
		htmx: { process() {}, trigger: (element, name) => aborted.push([element, name]) },
		addEventListener: (name, handler) => {
			rootListeners[name] = handler;
		},
	});
	vm.runInContext(SOURCE, context);
	const drain = async () => {
		while (queue.length) await queue.shift().fn();
	};
	return { pending, requests, swaps, drain, doc, aborted, inFlight, rootListeners };
}

test("a result that never arrives settles to the final markup after the limit and stops asking", async () => {
	const { pending, requests, swaps, drain } = setup({ pages: ["pending"] });
	await drain();
	assert.equal(requests.length, 3);
	assert.equal(swaps.length, 0);
	assert.equal(pending.only.hidden, true);
	assert.equal(pending.settled.hidden, false);
	assert.equal(pending.attributes["aria-busy"], "false");
});

test("the real result replaces the pending page and Analyzing is not settled to unknown", async () => {
	const { pending, requests, swaps, drain } = setup({ pages: ["pending", "ready"] });
	await drain();
	assert.equal(requests.length, 2);
	assert.equal(swaps.length, 1);
	assert.equal(pending.only.hidden, false);
	assert.equal(pending.settled.hidden, true);
});

test("a hidden page is not asked and the wait resumes when it becomes visible", async () => {
	const { requests, drain, doc } = setup({ pages: ["pending"], hidden: true });
	await drain();
	assert.equal(requests.length, 0);
	doc.hidden = false;
	doc.listeners.visibilitychange();
	await drain();
	assert.equal(requests.length, 3);
});

test("htmx requests still in flight are aborted when the page is left", () => {
	const { aborted, inFlight, rootListeners } = setup({ pages: ["pending"] });
	rootListeners.pagehide();
	assert.deepEqual(aborted, [[inFlight, "htmx:abort"]]);
});
