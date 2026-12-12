//
// tests/js/dashboard-charts.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the chart data logic in app/static/js/dashboard-charts.js: gaps stay gaps, never zeros.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/dashboard-charts.js", import.meta.url), "utf8");
const context = vm.createContext({});
vm.runInContext(SOURCE, context);
const { chartModel, summarize, readConfig, seriesCue, totalsText, resolveColors, PARTIAL_POINT_STYLE, SERIES_COLORS, LINE_WIDTH } = context.DmsDashboardCharts;

// Values built inside the vm context have another Array prototype; compare plain copies.
const plain = (value) => JSON.parse(JSON.stringify(value));

function point(ts, value, gap = false) {
	return { ts, value, gap, partial: null, coverage: { valid: 12, expected: 12 } };
}

function loadDashboard({ visible = true } = {}) {
	const listeners = new Map();
	const requests = [];
	let chartVisible = visible;
	const attributes = new Set();
	const summary = { textContent: "" };
	const canvas = {};
	const container = {
		dataset: { chartTile: "traffic", chartUrl: "/series", chartMetrics: "mail.inbound", chartLabels: "Inbound", chartRange: "24h" },
		querySelector: (selector) => selector === "canvas" ? canvas : selector === "[data-chart-summary]" ? summary : null,
		querySelectorAll: (selector) => selector === "[data-chart-range]" ? buttons : [],
		closest: () => null,
		getClientRects: () => chartVisible ? [{}] : [],
		hasAttribute: (name) => attributes.has(name),
		setAttribute: (name) => attributes.add(name),
		toggleAttribute: (name, value) => value ? attributes.add(name) : attributes.delete(name),
	};
	const buttons = ["24h", "7d", "30d"].map((chartRange) => ({
		dataset: { chartRange },
		closest: () => container,
		setAttribute() {},
	}));
	const charts = [];
	class FakeChart {
		static defaults = { font: { family: "" } };
		static getChart = () => charts[0] ?? null;
		constructor(_canvas, config) {
			this.data = config.data;
			this.options = config.options;
			this.updates = 0;
			charts.push(this);
		}
		update() { this.updates += 1; }
		resize() {}
		destroy() {}
	}
	const body = { appendChild() {}, addEventListener() {} };
	const document = {
		body,
		documentElement: {},
		hidden: false,
		querySelectorAll: (selector) => selector === "[data-chart]" ? [container] : [],
		getElementById: (id) => id === "chart-panel" ? { querySelectorAll: () => [container] } : null,
		createElement: () => ({ style: { color: "" }, remove() {} }),
		addEventListener: (type, handler) => listeners.set(type, handler),
	};
	const context = vm.createContext({
		document,
		Chart: FakeChart,
		DmsLive: { client: { subscribe(_types, handler) { listeners.set("dashboard.changed", handler); } } },
		AbortController,
		setTimeout,
		clearTimeout,
		getComputedStyle: () => ({ color: "rgb(1, 2, 3)", getPropertyValue: () => "test-font" }),
		fetch: (url, options) => {
			const request = { url, signal: options.signal, resolve: null };
			const response = new Promise((resolve, reject) => {
				request.resolve = resolve;
				options.signal.addEventListener("abort", () => reject(new Error("aborted")));
			});
			requests.push(request);
			return response;
		},
	});
	vm.runInContext(SOURCE, context);
	return {
		attributes,
		chart: charts[0],
		requests,
		summary,
		choose(range) {
			const button = buttons.find((item) => item.dataset.chartRange === range);
			listeners.get("click")({ target: { closest: (selector) => selector === "[data-chart-range]" ? button : null } });
		},
		refreshAll() { listeners.get("dashboard.changed")(); },
		showChart() {
			chartVisible = true;
			listeners.get("shown.bs.tab")({ target: { getAttribute: () => "chart-panel" } });
		},
	};
}

const flush = async () => {
	await new Promise((resolve) => setImmediate(resolve));
	await new Promise((resolve) => setImmediate(resolve));
};

test("a gap point becomes null, not zero", () => {
	const model = chartModel([
		{ state: "simulated", simulated: true, points: [point("2026-01-01T00:00:00Z", 5), point("2026-01-01T01:00:00Z", null, true)] },
	]);
	assert.deepEqual(plain(model.series[0]), [5, null]);
	assert.equal(model.gaps, 1);
	assert.equal(model.points, 2);
});

test("a real zero stays a zero", () => {
	const model = chartModel([{ points: [point("2026-01-01T00:00:00Z", 0)] }]);
	assert.deepEqual(plain(model.series[0]), [0]);
	assert.equal(model.gaps, 0);
});

test("series are aligned on the union of their timestamps", () => {
	const model = chartModel([
		{ points: [point("2026-01-01T00:00:00Z", 1), point("2026-01-01T01:00:00Z", 2)] },
		{ points: [point("2026-01-01T01:00:00Z", 7), point("2026-01-01T02:00:00Z", 8)] },
	]);
	assert.deepEqual(plain(model.stamps), ["2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", "2026-01-01T02:00:00Z"]);
	assert.deepEqual(plain(model.series[0]), [1, 2, null]);
	assert.deepEqual(plain(model.series[1]), [null, 7, 8]);
});

test("an unavailable answer without points is summarised with its reason", () => {
	const model = chartModel([{ state: "unavailable", reason: "no path", points: [] }]);
	assert.equal(model.points, 0);
	assert.match(summarize(model), /no path/);
});

test("the summary names points and gaps without a simulation mark", () => {
	const model = chartModel([{ simulated: true, points: [point("2026-01-01T00:00:00Z", null, true)] }]);
	const text = summarize(model);
	assert.doesNotMatch(text, /simulat|demo/i);
	assert.equal(text, "1 data point over the last 24 hours, 1 gap (break in the line).");
});
test("the summary uses the singular for one and the plural for zero and several points and gaps", () => {
	const gap = (ts) => point(ts, null, true);
	const two = summarize(chartModel([{ points: [gap("2026-01-01T00:00:00Z"), gap("2026-01-01T01:00:00Z")] }]));
	assert.equal(two, "2 data points over the last 24 hours, 2 gaps (breaks in the line).");
	const noGaps = summarize(chartModel([{ points: [point("2026-01-01T00:00:00Z", 5)] }]));
	assert.equal(noGaps, "1 data point over the last 24 hours, 0 gaps (breaks in the line).");
	assert.equal(summarize(chartModel([{ points: [] }])), "No data for the last 24 hours.");
});
test("configuration comes from data attributes", () => {
	const container = { dataset: { chartUrl: "/api/v1/metrics/timeseries", chartMetrics: "a, b", chartLabels: "A,B" } };
	assert.deepEqual(plain(readConfig(container)), { url: "/api/v1/metrics/timeseries", metrics: ["a", "b"], labels: ["A", "B"] });
});

test("the summary names the selected range and the incomplete points, and a range is validated", () => {
	const api = context.DmsDashboardCharts;
	const partial = { ts: "2026-01-01T01:00:00Z", value: 4, gap: false, partial: 4, coverage: { valid: 1, expected: 3 } };
	const model = chartModel([{ state: "available", points: [point("2026-01-01T00:00:00Z", 5), partial] }]);
	assert.deepEqual(plain(model.partial[0]), [null, { valid: 1, expected: 3 }]);
	assert.match(summarize(model, "30d"), /last 30 days.*1 point rests on incomplete/);
	assert.match(summarize(chartModel([{ state: "unavailable", reason: "no path", points: [] }]), "1y"), /no path/);
	assert.equal(api.validRange("90d"), "90d");
	assert.equal(api.validRange("2d"), "24h");
	assert.deepEqual(plain(api.RANGES), ["24h", "7d", "30d", "90d", "1y"]);
});
test("mixed-source points are counted and named in the summary", () => {
	const mixed = { ts: "2026-01-01T01:00:00Z", value: null, gap: false, partial: null, mixed: true };
	const model = chartModel([{ state: "available", points: [point("2026-01-01T00:00:00Z", 5), mixed] }]);
	assert.equal(model.mixed, 1);
	assert.match(summarize(model, "7d"), /1 point combines several sources and is not shown as a value\./);
	const two = chartModel([{ state: "available", points: [point("2026-01-01T00:00:00Z", 5), mixed, { ...mixed, ts: "2026-01-01T02:00:00Z" }] }]);
	assert.equal(two.mixed, 2);
	assert.match(summarize(two, "7d"), /2 points combine several sources and are not shown as a value\./);
});

test("DMS-CHART-004: every series of the traffic chart has its own line pattern and marker shape", () => {
	const config = readConfig({ dataset: { chartUrl: "/x", chartMetrics: "mail.inbound,mail.outbound", chartLabels: "Inbound,Outbound" } });
	const cues = config.metrics.map((_, index) => JSON.stringify(plain(seriesCue(index))));
	assert.equal(cues.length, 2);
	assert.equal(new Set(cues).size, cues.length);
	assert.equal(new Set(config.metrics.map((_, index) => seriesCue(index).pointStyle)).size, 2);
});

test("DMS-CHART-003/004: the incomplete-point marker differs from every series marker", () => {
	const styles = Array.from({ length: 7 }, (_, index) => seriesCue(index).pointStyle);
	assert.ok(!styles.includes(PARTIAL_POINT_STYLE));
});

test("DMS-CHART-005: colour tokens are resolved through a probe's computed color, which is removed afterwards", () => {
	const resolved = { "var(--a)": "rgb(1, 2, 3)", "var(--b)": "rgb(4, 5, 6)" };
	const body = { children: [], appendChild(node) { this.children.push(node); node.remove = () => this.children.splice(this.children.indexOf(node), 1); } };
	const doc = { body, createElement: () => ({ style: { color: "" } }) };
	const view = { getComputedStyle: (node) => ({ color: resolved[node.style.color] }) };
	assert.deepEqual(plain(resolveColors(doc, view, ["--a", "--b"])), ["rgb(1, 2, 3)", "rgb(4, 5, 6)"]);
	assert.equal(body.children.length, 0);
});

test("DMS-CHART-004: seven series of the Rspamd chart are told apart by marker shape", () => {
	assert.equal(new Set([0, 1, 2, 3, 4, 5, 6].map((index) => seriesCue(index).pointStyle)).size, 7);
});

test("DMS-CHART-004: lines are 1.5 px and the first seven series differ in colour and line pattern together", () => {
	assert.equal(LINE_WIDTH, 1.5);
	const pairs = Array.from({ length: 7 }, (_, index) => JSON.stringify([SERIES_COLORS[index % SERIES_COLORS.length], plain(seriesCue(index).borderDash)]));
	assert.equal(new Set(pairs).size, 7);
	assert.equal(new Set(SERIES_COLORS).size, SERIES_COLORS.length);
});

test("DMS-CHART-001/003: the totals text sums valid values, marks gaps as a lower bound and names a series without data unknown", () => {
	const model = chartModel([
		{ state: "available", points: [point("2026-01-01T00:00:00Z", 2), point("2026-01-01T01:00:00Z", 3)] },
		{ state: "available", points: [point("2026-01-01T00:00:00Z", 4), point("2026-01-01T01:00:00Z", null, true)] },
		{ state: "unavailable", points: [] },
	]);
	assert.equal(totalsText(model, ["A", "B", "C"]), "Totals of the values shown: A: 5; B: at least 4; C: unknown.");
});

test("a failed range request clears values from the previously selected range", async () => {
	const page = loadDashboard();
	page.requests[0].resolve({ ok: true, json: async () => ({ points: [point("2026-01-01T00:00:00Z", 24)] }) });
	await flush();
	assert.deepEqual(plain(page.chart.data.datasets[0].data), [24]);
	page.choose("7d");
	page.requests[1].resolve({ ok: false, status: 503 });
	await flush();
	assert.deepEqual(plain(page.chart.data.labels), []);
	assert.deepEqual(plain(page.chart.data.datasets[0].data), []);
	assert.match(page.summary.textContent, /could not be loaded/);
	assert.equal(page.attributes.has("data-chart-empty"), true);
});

test("the summary says Analyzing while the first interval is pending and states the plain result once settled", async () => {
	const page = loadDashboard();
	page.requests[0].resolve({ ok: true, json: async () => ({ state: "available", pending: true, points: [point("2026-01-01T00:00:00Z", null, true)] }) });
	await flush();
	assert.match(page.summary.textContent, /^Analyzing/);
	page.choose("7d");
	page.requests[1].resolve({ ok: true, json: async () => ({ state: "available", pending: false, points: [point("2026-01-01T00:00:00Z", null, true)] }) });
	await flush();
	assert.match(page.summary.textContent, /^No valid measurements/);
});
test("repeated same-range refresh hints keep the active request and schedule one fresh read", async () => {
	const page = loadDashboard();
	const first = page.requests[0];
	page.refreshAll();
	page.refreshAll();
	assert.equal(page.requests.length, 1);
	assert.equal(first.signal.aborted, false);
	first.resolve({ ok: true, json: async () => ({ points: [point("2026-01-01T00:00:00Z", 24)] }) });
	await flush();
	assert.equal(page.requests.length, 2);
	assert.equal(first.signal.aborted, false);
	page.requests[1].resolve({ ok: true, json: async () => ({ points: [point("2026-01-01T00:00:00Z", 30)] }) });
	await flush();
	assert.deepEqual(plain(page.chart.data.datasets[0].data), [30]);
});

test("a chart in a hidden tab waits for the tab to be shown before fetching", async () => {
	const page = loadDashboard({ visible: false });
	assert.equal(page.requests.length, 0);
	page.showChart();
	assert.equal(page.requests.length, 1);
	page.requests[0].resolve({ ok: true, json: async () => ({ points: [point("2026-01-01T00:00:00Z", 30)] }) });
	await flush();
	assert.deepEqual(plain(page.chart.data.datasets[0].data), [30]);
});

test("new range requests abort obsolete work and only the latest range renders", async () => {
	const page = loadDashboard();
	page.choose("7d");
	page.choose("30d");
	assert.equal(page.requests[0].signal.aborted, true);
	assert.equal(page.requests[1].signal.aborted, true);
	assert.equal(page.requests[2].signal.aborted, false);
	page.requests[2].resolve({ ok: true, json: async () => ({ points: [point("2026-01-01T00:00:00Z", 30)] }) });
	await flush();
	assert.deepEqual(plain(page.chart.data.datasets[0].data), [30]);
	assert.match(page.summary.textContent, /last 30 days/);
});
