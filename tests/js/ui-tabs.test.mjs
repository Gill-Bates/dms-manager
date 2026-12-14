//
// tests/js/ui-tabs.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//
// The keys of a URL tab strip (DMS-TAB-002): the arrows wrap, Home and End jump, Space follows the link.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/ui-tabs.js", import.meta.url), "utf8");

function load(count) {
	const listeners = {};
	let focused = null;
	let clicked = null;
	const tabs = Array.from({ length: count }, (_, index) => ({
		index,
		focus: () => { focused = index; },
		click: () => { clicked = index; },
	}));
	const strip = { querySelectorAll: () => tabs };
	for (const tab of tabs) tab.closest = (selector) => (selector === "[data-ui-url-tabs]" ? strip : null);
	const doc = {
		readyState: "complete",
		querySelectorAll: () => [],
		getElementById: () => null,
		addEventListener: (type, handler) => { listeners[type] = handler; },
	};
	const window = { addEventListener() {}, location: { pathname: "/", search: "", hash: "" }, localStorage: {} };
	vm.runInContext(SOURCE, vm.createContext({ document: doc, window }));
	const press = (index, key, modifiers = {}) => {
		const event = { key, target: { closest: (selector) => (selector.includes("role=\"tab\"") ? tabs[index] : null) }, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...modifiers };
		focused = null;
		clicked = null;
		listeners.keydown(event);
		return { event, focused, clicked };
	};
	return { press };
}

test("the arrow keys move the focus and wrap at both ends", () => {
	const { press } = load(3);
	assert.equal(press(0, "ArrowRight").focused, 1);
	assert.equal(press(2, "ArrowRight").focused, 0);
	assert.equal(press(0, "ArrowLeft").focused, 2);
	assert.equal(press(1, "ArrowLeft").focused, 0);
});

test("Home and End go to the first and the last tab and the key press is consumed", () => {
	const { press } = load(3);
	const home = press(2, "Home");
	assert.equal(home.focused, 0);
	assert.equal(home.event.defaultPrevented, true);
	assert.equal(press(0, "End").focused, 2);
});

test("Space follows the link, other keys and modified keys are left alone", () => {
	const { press } = load(3);
	assert.equal(press(1, " ").clicked, 1);
	const other = press(1, "a");
	assert.equal(other.focused, null);
	assert.equal(other.event.defaultPrevented, false);
	const modified = press(1, "ArrowRight", { altKey: true });
	assert.equal(modified.focused, null);
	assert.equal(modified.event.defaultPrevented, false);
});
