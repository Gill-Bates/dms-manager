//
// tests/js/focus-restore.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Focus restore of app/static/js/focus-restore.js across overlapping HTMX requests.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/focus-restore.js", import.meta.url), "utf8");

class Element {
	constructor(id = "", focusKey = null) {
		this.id = id;
		this.dataset = focusKey ? { focusKey } : {};
		this.children = [];
		this.parent = null;
		this.isConnected = true;
	}
	append(child) {
		child.parent = this;
		this.children.push(child);
		return child;
	}
	contains(other) {
		for (let node = other; node; node = node.parent) if (node === this) return true;
		return false;
	}
	closest(selector) {
		for (let node = this; node; node = node.parent) if (node.matches(selector)) return node;
		return null;
	}
	matches(selector) {
		return selector === "[data-focus-key]" && Boolean(this.dataset.focusKey);
	}
	querySelectorAll(selector) {
		const all = this.children.flatMap((child) => [child, ...child.querySelectorAll(selector)]);
		return all.filter((node) => node.matches(selector));
	}
	querySelector(selector) {
		return this.querySelectorAll(selector)[0] ?? null;
	}
	focus() {
		this.document.activeElement = this;
	}
}

function load() {
	const handlers = {};
	const document = {
		activeElement: null,
		body: { addEventListener: (type, handler) => (handlers[type] = handler) },
		getElementById: () => null,
	};
	Element.prototype.document = document;
	const form = new Element("form-view");
	const save = form.append(new Element("", "save"));
	const live = new Element("live-view");
	const context = { document, Element, window: { requestAnimationFrame: () => {} } };
	vm.runInNewContext(SOURCE, context);
	const fire = (type, detail) => handlers[type]({ detail });
	const request = (elt) => {
		const xhr = {};
		fire("htmx:beforeRequest", { elt, xhr });
		return xhr;
	};
	// The swapped view brings a new control with the same key; the old one is gone.
	const settle = (xhr, elt, target) => {
		if (target === form) {
			form.children = [];
			form.append(new Element("", "save"));
		}
		fire("htmx:afterSettle", { xhr, target, requestConfig: { elt } });
	};
	return { document, form, save, live, fire, request, settle };
}

test("a live refresh that starts and settles during a form action keeps the form's focus", () => {
	const env = load();
	env.document.activeElement = env.save;
	const formXhr = env.request(env.save);
	env.document.activeElement = null;
	const liveXhr = env.request(env.live);
	env.settle(liveXhr, env.live, env.live);
	env.settle(formXhr, env.save, env.form);
	assert.equal(env.document.activeElement?.dataset.focusKey, "save");
	assert.notEqual(env.document.activeElement, env.save);
});

test("overlapping requests restore focus only for their own request in either order", () => {
	for (const formFirst of [true, false]) {
		const env = load();
		env.document.activeElement = env.save;
		const formXhr = env.request(env.save);
		const liveXhr = env.request(env.live);
		env.document.activeElement = null;
		if (formFirst) {
			env.settle(formXhr, env.save, env.form);
			const restored = env.document.activeElement;
			env.settle(liveXhr, env.live, env.live);
			assert.equal(env.document.activeElement, restored);
		} else {
			env.settle(liveXhr, env.live, env.live);
			assert.equal(env.document.activeElement, null);
			env.settle(formXhr, env.save, env.form);
		}
		assert.equal(env.document.activeElement?.dataset.focusKey, "save");
	}
});

test("a failed request drops only its own remembered focus", () => {
	const env = load();
	env.document.activeElement = env.save;
	const formXhr = env.request(env.save);
	const liveXhr = env.request(env.live);
	env.fire("htmx:responseError", { xhr: liveXhr });
	env.document.activeElement = null;
	env.settle(formXhr, env.save, env.form);
	assert.equal(env.document.activeElement?.dataset.focusKey, "save");
});
