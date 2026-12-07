//
// tests/js/quota-usage-chart.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the pure quota model in app/static/js/quota-usage-chart.js: unknown values are not measured.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
const SOURCE = readFileSync(new URL("../../app/static/js/quota-usage-chart.js", import.meta.url), "utf8");
const LOCALE_SOURCE = readFileSync(new URL("../../app/static/js/locale-format.js", import.meta.url), "utf8");
const context = vm.createContext({});
vm.runInContext(LOCALE_SOURCE, context);
vm.runInContext(SOURCE, context);
const api = context.DmsQuotaChart;
const row = (data) => ({ dataset: data });

function loadRefresh() {
	const listeners = new Map();
	const requests = [];
	let refresh;
	const container = { querySelectorAll: () => [] };
	const canvas = { closest: () => container };
	const article = {
		dataset: {},
		closest: () => null,
		hasAttribute: () => false,
		querySelector: (selector) => selector === "[data-quota-chart]" ? container : null,
		querySelectorAll: (selector) => selector === "canvas" ? [canvas] : [],
		matches: () => false,
		nodeType: 1,
	};
	const body = { addEventListener() {} };
	const document = {
		body,
		hidden: false,
		getElementById: () => article,
		querySelectorAll: () => [],
		addEventListener: (type, handler) => listeners.set(type, handler),
	};
	const context = vm.createContext({
		document,
		Chart: { getChart: () => null },
		DmsLive: { client: { subscribe: (_types, handler) => { refresh = handler; } } },
		AbortController,
		setTimeout,
		clearTimeout,
		fetch: (_url, options) => {
			requests.push(options.signal);
			return new Promise((_resolve, reject) => options.signal.addEventListener("abort", () => reject(new Error("aborted"))));
		},
	});
	vm.runInContext(SOURCE, context);
	return { article, listeners, refresh, requests };
}

test("a non-numeric ratio is not measured and never reaches the chart", () => {
	const rows = api.readRows({
		querySelectorAll: () => [
			row({ address: "a@example.org", ratio: "0.5", used: "5", limit: "10" }),
			row({ address: "b@example.org", ratio: "n/a" }),
			row({ address: "c@example.org", ratio: "Infinity" }),
			row({ address: "d@example.org" }),
		],
	});
	assert.deepEqual([...rows.map((entry) => entry.ratio)], [0.5, null, null, null]);
	const model = api.chartModel(rows, 10);
	assert.deepEqual([...model.rows.map((entry) => entry.address)], ["a@example.org"]);
	assert.ok(model.values.every(Number.isFinite));
});

test("a missing byte value is unknown, never a measured zero", () => {
	for (const missing of [null, undefined, "", "n/a"]) assert.equal(api.formatBytes(missing), null);
	assert.match(api.formatBytes(0), /^0\sB$/);
	assert.match(api.formatBytes(1536), /^1[.,]5\sKiB$/);
	assert.equal(api.tooltipText({ used: null, limit: 1024, ratio: 0.5 }).startsWith("n/a / "), true);
});

test("a newer quota refresh and HTMX cleanup abort obsolete requests", async () => {
	const page = loadRefresh();
	const first = page.refresh();
	const second = page.refresh();
	assert.equal(page.requests[0].aborted, true);
	assert.equal(page.requests[1].aborted, false);
	page.listeners.get("htmx:beforeCleanupElement")({ target: page.article });
	assert.equal(page.requests[1].aborted, true);
	await Promise.all([first, second]);
});
