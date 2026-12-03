//
// tests/js/setup-prompt.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of app/static/js/setup-prompt.js: "No" is kept only for the sign-in that dismissed the prompt.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/setup-prompt.js", import.meta.url), "utf8");
const KEY = "dms-manager-setup-prompt";

function load({ session, local = new Map(), tab = new Map() }) {
	const storage = (map) => ({ getItem: (key) => map.get(key) ?? null, setItem: (key, value) => map.set(key, value), removeItem: (key) => map.delete(key) });
	const listeners = {};
	let shown = 0;
	const dialog = {
		returnValue: "",
		showModal() {
			shown += 1;
		},
		addEventListener: (type, handler) => {
			listeners[type] = handler;
		},
		querySelector: () => ({ focus() {} }),
	};
	const document = {
		currentScript: { dataset: { session } },
		getElementById: () => dialog,
		querySelector: (selector) => (selector === "dialog:modal" ? null : null),
	};
	const window = { localStorage: storage(local), sessionStorage: storage(tab) };
	vm.runInNewContext(SOURCE, { document, window });
	return { dialog, listeners, tab, shown: () => shown };
}

test("No suppresses the prompt for the same sign-in only", () => {
	const tab = new Map();
	const first = load({ session: "aaaa", tab });
	assert.equal(first.shown(), 1);
	first.dialog.returnValue = "later";
	first.listeners.close();
	assert.equal(load({ session: "aaaa", tab }).shown(), 0);
	assert.equal(load({ session: "bbbb", tab }).shown(), 1);
});

test("Don't ask me again is kept per browser across sign-ins", () => {
	const local = new Map();
	const first = load({ session: "aaaa", local });
	first.dialog.returnValue = "never";
	first.listeners.close();
	assert.equal(local.get(KEY), "never");
	assert.equal(load({ session: "bbbb", local }).shown(), 0);
});

test("a legacy dismissal without a session marker does not suppress the prompt", () => {
	assert.equal(load({ session: "aaaa", tab: new Map([[KEY, "later"]]) }).shown(), 1);
});
