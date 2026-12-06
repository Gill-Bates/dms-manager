//
// tests/js/ui.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/ui.js", import.meta.url), "utf8");

function load() {
	const handlers = new Map();
	const toasts = [];
	const body = { addEventListener: (type, handler) => handlers.set(type, handler) };
	const document = { body, addEventListener() {}, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] };
	const window = {
		document,
		location: { href: "https://manager.example/ui", origin: "https://manager.example" },
		dmsCsrfToken: () => "test-token",
		matchMedia: () => ({ matches: false, addEventListener() {} }),
		dmsToast: { error: (title, text) => toasts.push({ title, text }) },
	};
	vm.runInNewContext(SOURCE, { document, window, URL });
	return { handlers, toasts };
}

const event = (marked) => ({ detail: { elt: { matches: (selector) => marked && selector === "[data-request-notice]" } } });

test("a lost request of a marked control is reported as an error toast, not inline", () => {
	const { handlers, toasts } = load();
	handlers.get("htmx:timeout")(event(true));
	handlers.get("htmx:sendError")(event(true));
	handlers.get("htmx:responseError")(event(true));
	assert.equal(toasts.length, 3);
	assert.ok(toasts.every((toast) => toast.title === "Request failed" && toast.text));
	assert.equal(new Set(toasts.map((toast) => toast.text)).size, 3);
});

test("a request failure of an unmarked control stays silent", () => {
	const { handlers, toasts } = load();
	handlers.get("htmx:sendError")(event(false));
	assert.equal(toasts.length, 0);
});

test("HTMX adds the CSRF token only for same-origin request paths", () => {
	const { handlers } = load();
	const sameOrigin = { detail: { path: "/ui/settings", headers: {} } };
	handlers.get("htmx:configRequest")(sameOrigin);
	assert.equal(sameOrigin.detail.headers["X-CSRF-Token"], "test-token");
	const crossOrigin = { detail: { path: "https://external.example/collect", headers: {} } };
	handlers.get("htmx:configRequest")(crossOrigin);
	assert.equal(crossOrigin.detail.headers["X-CSRF-Token"], undefined);
});
function fakeForm() {
	const attrs = (initial) => {
		const map = new Map(Object.entries(initial));
		return {
			getAttribute: (name) => map.get(name) ?? null,
			setAttribute: (name, value) => map.set(name, String(value)),
			removeAttribute: (name) => map.delete(name),
			has: (name) => map.has(name),
		};
	};
	const field = { name: "source", type: "text", listeners: [], ...attrs({ "aria-describedby": "alias-hint" }) };
	field.addEventListener = (type, handler) => field.listeners.push({ type, handler });
	const hidden = { name: "source", type: "hidden", ...attrs({}) };
	const notice = { id: "", ...attrs({ "data-field": "source" }) };
	let cleared = 0;
	const errors = {
		matches: (selector) => selector === "[data-form-error]",
		querySelector: () => notice,
		replaceChildren: () => { cleared += 1; },
		scrollIntoView() {},
	};
	const form = {
		id: "alias-form",
		elements: [hidden, field],
		querySelectorAll: (selector) => (selector === "[data-field-error]" && field.has("data-field-error") ? [field] : []),
	};
	errors.closest = () => form;
	return { form, errors, field, notice, cleared: () => cleared };
}
test("a refused value binds its field to the error text and the correction releases it", () => {
	const { handlers } = load();
	const { errors, field, notice, cleared } = fakeForm();
	handlers.get("htmx:afterSwap")({ target: errors });
	assert.ok(notice.id);
	assert.equal(field.getAttribute("aria-invalid"), "true");
	assert.equal(field.getAttribute("aria-describedby"), `alias-hint ${notice.id}`);
	field.listeners.find((listener) => listener.type === "input").handler();
	assert.equal(field.has("aria-invalid"), false);
	assert.equal(field.getAttribute("aria-describedby"), "alias-hint");
	assert.equal(cleared(), 1);
});
test("a new request removes the binding of the previous refusal", () => {
	const { handlers } = load();
	const { form, errors, field } = fakeForm();
	handlers.get("htmx:afterSwap")({ target: errors });
	handlers.get("htmx:beforeRequest")({ detail: { elt: { closest: () => form } } });
	assert.equal(field.has("aria-invalid"), false);
	assert.equal(field.getAttribute("aria-describedby"), "alias-hint");
});
