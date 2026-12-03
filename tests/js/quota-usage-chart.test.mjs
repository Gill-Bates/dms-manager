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
const context = vm.createContext({});
vm.runInContext(SOURCE, context);
const api = context.DmsQuotaChart;
const row = (data) => ({ dataset: data });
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
	assert.equal(api.tooltipText({ used: null, limit: 1024, ratio: 0.5 }).startsWith("Unknown / "), true);
});
