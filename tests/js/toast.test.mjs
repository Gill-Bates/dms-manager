//
// tests/js/toast.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/toast.js", import.meta.url), "utf8");

class Element {
	constructor(tagName) {
		this.tagName = tagName.toUpperCase();
		this.children = [];
		this.dataset = {};
		this.attributes = new Map();
		this.handlers = new Map();
		this.parentElement = null;
		this.textContent = "";
		this.position = "static";
	}

	append(...children) {
		for (const child of children) {
			child.parentElement = this;
			this.children.push(child);
		}
	}

	addEventListener(type, handler) {
		const handlers = this.handlers.get(type) ?? [];
		handlers.push(handler);
		this.handlers.set(type, handlers);
	}

	setAttribute(name, value) {
		this.attributes.set(name, value);
	}

	dispatch(type, event = {}) {
		for (const handler of this.handlers.get(type) ?? []) handler({ target: this, ...event });
	}

	remove() {
		if (this.parentElement) this.parentElement.children = this.parentElement.children.filter((child) => child !== this);
		this.parentElement = null;
	}

	scrollIntoView(options) {
		this.scrollOptions = options;
	}
}

function load({ regionPosition = "fixed", focused = null, animationName = "none" } = {}) {
	let now = 0;
	let nextTimer = 1;
	const timers = new Map();
	const status = new Element("div");
	const alert = new Element("div");
	const region = new Element("section");
	const body = new Element("body");
	region.position = regionPosition;
	region.append(status, alert);
	if (focused) body.append(focused);
	const document = {
		body,
		activeElement: focused ?? body,
		createElement: (tagName) => new Element(tagName),
		querySelector: (selector) => {
			if (selector === ".ui-toast-region") return region;
			return selector === "[data-toast-alert]" ? alert : status;
		},
	};
	const window = {
		document,
		Date: { now: () => now },
		getComputedStyle: (element) => ({ position: element.position, animationName }),
		setTimeout: (callback, delay) => {
			const id = nextTimer++;
			timers.set(id, { callback, at: now + delay });
			return id;
		},
		clearTimeout: (id) => timers.delete(id),
	};
	vm.runInContext(SOURCE, vm.createContext({ window, document }));
	const advance = (duration) => {
		const target = now + duration;
		while (true) {
			const due = [...timers.entries()].filter(([, timer]) => timer.at <= target).sort((a, b) => a[1].at - b[1].at)[0];
			if (!due) break;
			const [id, timer] = due;
			timers.delete(id);
			now = timer.at;
			timer.callback();
		}
		now = target;
	};
	return { window, document, status, alert, timers, advance };
}

test("transient notifications close after six seconds of active time", () => {
	const page = load();
	const toast = page.window.dmsToast.success("Saved", "The change was saved.");
	page.advance(5999);
	assert.equal(page.status.children.includes(toast), true);
	page.advance(1);
	assert.equal(page.status.children.includes(toast), false);
});

test("the countdown stays paused while either hover or focus remains", () => {
	const page = load();
	const toast = page.window.dmsToast.info("Updated", "The view is current.");
	page.advance(2000);
	toast.dispatch("pointerenter");
	toast.dispatch("focusin");
	page.advance(7000);
	assert.equal(page.status.children.includes(toast), true);
	toast.dispatch("pointerleave");
	page.advance(3999);
	assert.equal(page.status.children.includes(toast), true);
	toast.dispatch("focusout");
	page.advance(3999);
	assert.equal(page.status.children.includes(toast), true);
	page.advance(1);
	assert.equal(page.status.children.includes(toast), false);
});

test("persistent warnings and errors remain independently dismissible", () => {
	const page = load();
	const error = page.window.dmsToast.error("Failed", "The action failed.");
	const warning = page.window.dmsToast.warning("Review", "A decision is needed.");
	page.advance(60_000);
	assert.deepEqual(page.alert.children, [error]);
	assert.deepEqual(page.status.children, [warning]);
	assert.equal(page.timers.size, 0);
	error.children[1].dispatch("click");
	assert.deepEqual(page.alert.children, []);
	assert.deepEqual(page.status.children, [warning]);
});

test("multiple notifications remain present in their polite and assertive regions", () => {
	const page = load();
	const success = page.window.dmsToast.success("Saved", "The change was saved.");
	const firstError = page.window.dmsToast.error("Failed", "The first action failed.");
	const secondError = page.window.dmsToast.error("Unavailable", "The second action failed.");
	assert.deepEqual(page.status.children, [success]);
	assert.deepEqual(page.alert.children, [firstError, secondError]);
});

test("an in-flow toast keeps existing keyboard focus in view without taking focus", () => {
	const focused = new Element("button");
	const page = load({ regionPosition: "relative", focused });
	page.window.dmsToast.error("Failed", "The action failed.");
	assert.equal(page.document.activeElement, focused);
	assert.equal(focused.scrollOptions?.block, "nearest");

	const fixedFocus = new Element("button");
	const fixedPage = load({ focused: fixedFocus });
	fixedPage.window.dmsToast.error("Failed", "The action failed.");
	assert.equal(fixedFocus.scrollOptions?.block, "nearest");
});

test("each kind lands in its region with the tone class and a close button", () => {
	const page = load();
	for (const kind of ["success", "info", "warning", "error"]) {
		const toast = page.window.dmsToast[kind]("Title", "Text");
		assert.equal(toast.dataset.toast, kind);
		assert.match(toast.className, new RegExp(`ui-notification-${kind}`));
		assert.equal(toast.children[1].attributes.get("aria-label"), "Dismiss notification");
	}
	assert.equal(page.status.children.length, 3);
	assert.equal(page.alert.children.length, 1);
});

test("unknown kinds and empty content create no toast", () => {
	const page = load();
	assert.equal(page.window.dmsToast.show({ kind: "debug", text: "x" }), null);
	assert.equal(page.window.dmsToast.show({ kind: "info" }), null);
	assert.equal(page.status.children.length + page.alert.children.length, 0);
});

test("text is inserted as text and a toast never takes focus", () => {
	const focused = new Element("button");
	const page = load({ focused });
	const markup = "<img src=x onerror=alert(1)>";
	const toast = page.window.dmsToast.warning(markup, markup);
	const [heading, message] = toast.children[0].children;
	assert.equal(heading.textContent, markup);
	assert.equal(message.textContent, markup);
	assert.equal(heading.innerHTML, undefined);
	assert.equal(page.document.activeElement, focused);
});

test("an animated exit keeps the toast until its animation ends", () => {
	const page = load({ animationName: "ui-toast-out" });
	const toast = page.window.dmsToast.success("Saved", "The change was saved.");
	page.advance(6000);
	assert.equal(page.status.children.includes(toast), true);
	assert.equal("leaving" in toast.dataset, true);
	toast.dispatch("animationend");
	assert.equal(page.status.children.includes(toast), false);
});

test("an animationend of a child does not end the exit", () => {
	const page = load({ animationName: "ui-toast-out" });
	const toast = page.window.dmsToast.error("Failed", "The action failed.");
	toast.children[1].dispatch("click");
	toast.dispatch("animationend", { target: toast.children[0] });
	assert.equal(page.alert.children.includes(toast), true);
	toast.dispatch("animationend");
	assert.equal(page.alert.children.includes(toast), false);
});

test("the exit falls back to removal when no animationend arrives", () => {
	const page = load({ animationName: "ui-toast-out" });
	const toast = page.window.dmsToast.error("Failed", "The action failed.");
	toast.children[1].dispatch("click");
	page.advance(599);
	assert.equal(page.alert.children.includes(toast), true);
	page.advance(1);
	assert.equal(page.alert.children.includes(toast), false);
	assert.equal(page.timers.size, 0);
});

test("without a running exit animation such as reduced motion the toast leaves at once", () => {
	const page = load({ animationName: "none" });
	const toast = page.window.dmsToast.error("Failed", "The action failed.");
	toast.children[1].dispatch("click");
	assert.equal(page.alert.children.includes(toast), false);
	assert.equal(page.timers.size, 0);
});

test("a leaving toast is neither paused, re-armed nor removed twice", () => {
	const page = load({ animationName: "ui-toast-out" });
	const toast = page.window.dmsToast.info("Updated", "The view is current.");
	page.advance(6000);
	assert.equal(toast.inert, true);
	const timersWhileLeaving = page.timers.size;
	toast.dispatch("pointerenter");
	toast.dispatch("pointerleave");
	toast.children[1].dispatch("click");
	assert.equal(page.timers.size, timersWhileLeaving);
	let removals = 0;
	const originalRemove = toast.remove.bind(toast);
	toast.remove = () => {
		removals += 1;
		originalRemove();
	};
	toast.dispatch("animationend");
	toast.dispatch("animationend");
	page.advance(600);
	assert.equal(removals, 1);
	assert.equal(page.status.children.includes(toast), false);
});
