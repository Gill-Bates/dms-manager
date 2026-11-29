//
// tests/js/theme.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the browser-only theme selection in app/static/js/theme.js (Requirement 31.3).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
const SOURCE = readFileSync(new URL("../../app/static/js/theme.js", import.meta.url), "utf8");
const KEY = "dms-manager-theme";

function load({ stored = null, prefersDark = false, storageThrows = false, serverTheme = null, fetchOk = true } = {}) {
	const attributes = new Map();
	const store = new Map(stored === null ? [] : [[KEY, stored]]);
	const listeners = { click: [], DOMContentLoaded: [] };
	const requests = [];
	if (serverTheme !== null) {
		attributes.set("data-theme", serverTheme);
		attributes.set("data-theme-user", "true");
	}
	const icon = { textContent: "" };
	const button = {
		attrs: new Map(),
		setAttribute(name, value) {
			this.attrs.set(name, value);
		},
		querySelector: () => icon,
		addEventListener: (type, handler) => listeners[type].push(handler),
	};
	const document = {
		cookie: "dms_csrf=csrf-token",
		documentElement: {
			getAttribute: (name) => attributes.get(name) ?? null,
			setAttribute: (name, value) => attributes.set(name, value),
		},
		querySelectorAll: () => [button],
		addEventListener: (type, handler) => listeners[type].push(handler),
	};
	const window = {
		matchMedia: () => ({ matches: prefersDark, addEventListener() {} }),
		localStorage: {
			getItem(key) {
				if (storageThrows) {
					throw new Error("denied");
				}
				return store.has(key) ? store.get(key) : null;
			},
			setItem(key, value) {
				if (storageThrows) {
					throw new Error("denied");
				}
				store.set(key, value);
			},
		},
		fetch: async (...args) => {
			requests.push(args);
			return { ok: fetchOk };
		},
	};
	vm.runInContext(SOURCE, vm.createContext({ window, document }));
	return { attributes, store, listeners, button, requests };
}

test("without a stored value the theme follows prefers-color-scheme", () => {
	const dark = load({ prefersDark: true });
	assert.equal(dark.attributes.get("data-theme"), "system");
	assert.equal(dark.attributes.get("data-bs-theme"), "dark");
	const light = load({ prefersDark: false });
	assert.equal(light.attributes.get("data-bs-theme"), "light");
});

test("a stored light or dark value is applied on load and beats the system preference", () => {
	assert.equal(load({ stored: "light", prefersDark: true }).attributes.get("data-bs-theme"), "light");
	assert.equal(load({ stored: "dark", prefersDark: false }).attributes.get("data-bs-theme"), "dark");
});

test("unknown stored values fall back to the system default", () => {
	for (const stored of ["", "blue", "DARK", "<script>", "undefined"]) {
		const page = load({ stored, prefersDark: true });
		assert.equal(page.attributes.get("data-theme"), "system", stored);
		assert.equal(page.attributes.get("data-bs-theme"), "dark", stored);
	}
});

test("unavailable storage keeps the default and the toggle still works", () => {
	const page = load({ storageThrows: true });
	assert.equal(page.attributes.get("data-theme"), "system");
	page.listeners.DOMContentLoaded[0]();
	page.listeners.click[0]();
	assert.equal(page.attributes.get("data-theme"), "light");
});

test("the toggle steps through system, light, dark and stores only that value", () => {
	const page = load();
	page.listeners.DOMContentLoaded[0]();
	const seen = [];
	for (let step = 0; step < 3; step += 1) {
		page.listeners.click[0]();
		seen.push([page.attributes.get("data-theme"), page.store.get(KEY)]);
	}
	assert.deepEqual(seen, [["light", "light"], ["dark", "dark"], ["system", "system"]]);
	assert.deepEqual([...page.store.keys()], [KEY]);
});

test("a server-rendered user theme overrides browser storage before paint", () => {
	const page = load({ stored: "light", serverTheme: "dark", prefersDark: false });
	assert.equal(page.attributes.get("data-theme"), "dark");
	assert.equal(page.attributes.get("data-bs-theme"), "dark");
});

test("an authenticated theme change uses the per-user API and rolls back on failure", async () => {
	const page = load({ serverTheme: "system", fetchOk: false });
	page.listeners.DOMContentLoaded[0]();
	await page.listeners.click[0]();
	assert.equal(page.requests.length, 1);
	assert.equal(page.requests[0][0], "/api/v1/me/theme");
	assert.equal(page.requests[0][1].method, "PUT");
	assert.equal(page.requests[0][1].headers["X-CSRF-Token"], "csrf-token");
	assert.equal(page.attributes.get("data-theme"), "system");
	assert.equal(page.store.has(KEY), false);
});
