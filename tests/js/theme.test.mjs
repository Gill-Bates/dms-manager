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

function load({
	stored = null,
	prefersDark = false,
	storageThrows = false,
	serverTheme = null,
	fetchOk = true,
	bsTheme = null,
} = {}) {
	const attributes = new Map();
	const store = new Map(stored === null ? [] : [[KEY, stored]]);
	const listeners = { click: [], DOMContentLoaded: [] };
	const requests = [];
	const themeEvents = [];
	if (serverTheme !== null) {
		attributes.set("data-theme", serverTheme);
		attributes.set("data-theme-user", "true");
	}
	if (bsTheme !== null) {
		attributes.set("data-bs-theme", bsTheme);
	}
	const mediaListeners = [];
	const media = {
		matches: prefersDark,
		addEventListener: (type, handler) => {
			assert.equal(type, "change");
			mediaListeners.push(handler);
		},
	};
	// Changes the operating-system preference the way a browser does: update the query, then notify listeners.
	const setOsDark = (dark) => {
		media.matches = dark;
		for (const handler of mediaListeners) {
			handler({ matches: dark });
		}
	};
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
		dispatchEvent: (event) => themeEvents.push(event.detail),
	};
	const window = {
		CustomEvent: class {
			constructor(type, init) {
				this.type = type;
				this.detail = init.detail;
			}
		},
		matchMedia: () => media,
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
	return { attributes, store, listeners, button, requests, icon, setOsDark, themeEvents };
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

const THEME_CHOICES = ["system", "light", "dark"];
const TOKENS = readFileSync(new URL("../../app/static/css/tokens.css", import.meta.url), "utf8");

// The scheme tokens.css declares for the root: a default for system and one per explicit choice.
function declaredColorSchemes() {
	const fallback = /:root\s*\{[^}]*?color-scheme:\s*([^;]+);/.exec(TOKENS);
	assert.ok(fallback, "tokens.css declares color-scheme on :root");
	const explicit = {};
	for (const match of TOKENS.matchAll(/:root\[data-theme="(light|dark)"\]\s*\{[^}]*?color-scheme:\s*([^;]+);/g)) {
		explicit[match[1]] = match[2].trim();
	}
	return { fallback: fallback[1].trim(), explicit };
}

function effectiveColorScheme(choice, osDark) {
	const { fallback, explicit } = declaredColorSchemes();
	const declared = (choice === "system" ? fallback : (explicit[choice] ?? fallback)).split(/\s+/).sort();
	if (declared.length === 1) {
		return declared[0];
	}
	assert.deepEqual(declared, ["dark", "light"]);
	return osDark ? "dark" : "light";
}

test("data-theme is the only source: data-bs-theme is derived for every choice and OS preference", () => {
	for (const choice of THEME_CHOICES) {
		for (const prefersDark of [false, true]) {
			const page = load({ stored: choice, prefersDark });
			const resolved = choice === "system" ? (prefersDark ? "dark" : "light") : choice;
			const label = `${choice}, OS ${prefersDark ? "dark" : "light"}`;
			assert.equal(page.attributes.get("data-theme"), choice, label);
			assert.equal(page.attributes.get("data-bs-theme"), resolved, label);
		}
	}
});

test("a stale data-bs-theme in the document never overrides data-theme", () => {
	const page = load({ serverTheme: "light", prefersDark: true, bsTheme: "dark" });
	assert.equal(page.attributes.get("data-theme"), "light");
	assert.equal(page.attributes.get("data-bs-theme"), "light");
});

test("the derived scheme equals the effective color-scheme of tokens.css in every theme state", () => {
	for (const choice of THEME_CHOICES) {
		for (const prefersDark of [false, true]) {
			const page = load({ stored: choice, prefersDark });
			assert.equal(
				page.attributes.get("data-bs-theme"),
				effectiveColorScheme(choice, prefersDark),
				`${choice}, OS ${prefersDark ? "dark" : "light"}`,
			);
		}
	}
});

test("a live change of the OS preference re-resolves system and is ignored by an explicit choice", () => {
	const page = load({ prefersDark: false });
	page.listeners.DOMContentLoaded[0]();
	assert.equal(page.attributes.get("data-bs-theme"), "light");
	page.setOsDark(true);
	assert.equal(page.attributes.get("data-theme"), "system");
	assert.equal(page.attributes.get("data-bs-theme"), "dark");
	page.setOsDark(false);
	assert.equal(page.attributes.get("data-bs-theme"), "light");

	page.listeners.click[0]();
	assert.equal(page.attributes.get("data-theme"), "light");
	page.setOsDark(true);
	assert.equal(page.attributes.get("data-bs-theme"), "light");
	page.listeners.click[0]();
	assert.equal(page.attributes.get("data-theme"), "dark");
	page.setOsDark(false);
	assert.equal(page.attributes.get("data-bs-theme"), "dark");

	// Returning to system picks up the preference that changed while an explicit choice was active.
	page.setOsDark(true);
	page.listeners.click[0]();
	assert.equal(page.attributes.get("data-theme"), "system");
	assert.equal(page.attributes.get("data-bs-theme"), "dark");
});

test("a server-managed system choice also follows a live OS preference change", () => {
	const page = load({ serverTheme: "system", prefersDark: true });
	assert.equal(page.attributes.get("data-bs-theme"), "dark");
	page.setOsDark(false);
	assert.equal(page.attributes.get("data-bs-theme"), "light");
	assert.equal(page.requests.length, 0);
	assert.equal(page.store.size, 0);
});

test("the toggle announces the current choice and the next one in every theme state", () => {
	const page = load();
	page.listeners.DOMContentLoaded[0]();
	const seen = [];
	for (let step = 0; step < THEME_CHOICES.length; step += 1) {
		seen.push([
			page.attributes.get("data-theme"),
			page.button.attrs.get("aria-label"),
			page.button.attrs.get("title"),
			page.icon.textContent,
		]);
		page.listeners.click[0]();
	}
	assert.deepEqual(seen, [
		["system", "Theme: System. Switch to Light", "Theme: System", "brightness_auto"],
		["light", "Theme: Light. Switch to Dark", "Theme: Light", "light_mode"],
		["dark", "Theme: Dark. Switch to System", "Theme: Dark", "dark_mode"],
	]);
	assert.equal(page.attributes.get("data-theme"), "system");
});
test("an operating-system switch in system mode announces the resolved theme for canvas consumers", () => {
	const page = load({ prefersDark: false });
	page.themeEvents.length = 0;
	page.setOsDark(true);
	assert.equal(page.attributes.get("data-theme"), "system");
	assert.deepEqual(JSON.parse(JSON.stringify(page.themeEvents)), [{ choice: "system", resolved: "dark" }]);
});
