//
// app/static/js/quota-usage-chart.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Quota tile: a horizontal Chart.js bar chart built from the rows of the server-rendered table, which stays the text
// alternative. The canvas is never replaced while the tile keeps its structure; refreshes go through chart.update().
"use strict";
(function initializeQuotaUsageChart(root) {
	const FETCH_TIMEOUT_MS = 10000;
	const TILE_ID = "quota-usage";
	const TILE_URL = `/ui/dashboard/tiles/${TILE_ID}`;
	// While the first read is pending the tile asks again; the server settles the tile after `limit` attempts.
	const DEFAULT_INTERVAL_MS = 5000;
	const DEFAULT_LIMIT = 24;
	const BINARY = 1024;
	const UNITS = ["B", "KiB", "MiB", "GiB", "TiB"];
	const FULL = 100;
	const LEVEL_COLORS = { ok: "--color-success-fg", warning: "--color-warning-fg", critical: "--color-danger-fg" };

	/** Numbers follow the browser locale; an unusable value yields null so the server fallback text stays. */
	function formatNumber(value, options) {
		const number = Number(value);
		return value === "" || value === null || value === undefined || !Number.isFinite(number)
			? null
			: new Intl.NumberFormat(undefined, options).format(number);
	}

	/** Binary units (KiB, MiB, GiB), the number itself in the browser locale. */
	function formatBytes(bytes) {
		let value = optionalNumber(bytes);
		if (value === null) {
			return null;
		}
		let unit = 0;
		while (Math.abs(value) >= BINARY && unit < UNITS.length - 1) {
			value /= BINARY;
			unit += 1;
		}
		const text = formatNumber(value, { maximumFractionDigits: unit === 0 ? 0 : 1 });
		return text === null ? null : `${text} ${UNITS[unit]}`;
	}

	function formatPercent(ratio) {
		return formatNumber(ratio, { style: "percent", maximumFractionDigits: 0 });
	}

	function optionalNumber(value) {
		if (value === undefined || value === null || value === "") {
			return null;
		}
		const number = Number(value);
		return Number.isFinite(number) ? number : null;
	}

	/** The rows of the table: address, level and raw numbers (null when the row has none). */
	function readRows(scope) {
		return [...scope.querySelectorAll("[data-quota-row]")].map((row) => ({
			address: row.dataset.address || "",
			level: row.dataset.level || "unknown",
			used: optionalNumber(row.dataset.used),
			limit: optionalNumber(row.dataset.limit),
			ratio: optionalNumber(row.dataset.ratio),
		}));
	}

	/** Mailboxes with a measured ratio, highest first, at most `top`; bars clamp at 100 %, the text keeps the real value. */
	function chartModel(rows, top) {
		const shown = rows
			.filter((row) => row.ratio !== null)
			.sort((first, second) => second.ratio - first.ratio || first.address.localeCompare(second.address))
			.slice(0, top);
		return {
			rows: shown,
			labels: shown.map((row) => `${row.address} · ${formatPercent(row.ratio) ?? row.ratio}`),
			values: shown.map((row) => Math.min(FULL, row.ratio * FULL)),
			levels: shown.map((row) => row.level),
		};
	}

	function tooltipText(row) {
		const used = formatBytes(row.used) ?? "Unknown";
		const limit = formatBytes(row.limit) ?? "Unknown";
		return `${used} / ${limit} (${formatPercent(row.ratio) ?? row.ratio})`;
	}

	function summarize(model) {
		if (!model.rows.length) {
			return "No mailbox with a quota limit to chart.";
		}
		const critical = model.rows.filter((row) => row.level === "critical").length;
		const warning = model.rows.filter((row) => row.level === "warning").length;
		const count = formatNumber(model.rows.length) ?? String(model.rows.length);
		const first = model.rows[0];
		return `${count} mailboxes charted, ${formatNumber(critical) ?? critical} critical, ${formatNumber(warning) ?? warning} near the limit. Highest: ${first.address}, ${formatPercent(first.ratio) ?? first.ratio} used.`;
	}

	/** Replaces the server fallback text of every unprocessed [data-bytes] node below `scope`. */
	function formatBytesNodes(scope) {
		for (const node of scope.querySelectorAll("[data-bytes]:not([data-init])")) {
			const text = formatBytes(node.dataset.bytes);
			if (text !== null) {
				node.textContent = text;
			}
			node.dataset.init = "1";
		}
	}

	const api = { formatBytes, formatPercent, readRows, chartModel, summarize, tooltipText };
	root.DmsQuotaChart = api;
	const doc = root.document;
	if (!doc || !doc.body) {
		return;
	}

	const instances = new WeakMap();
	const sequence = { value: 0 };
	const pending = { attempt: 0, timer: null };
	let activeRequest = null;

	function token(name) {
		return root.getComputedStyle(doc.documentElement).getPropertyValue(name).trim();
	}

	// Tokens are unresolved light-dark() values; the probe's computed color resolves them in the active scheme.
	function color(name) {
		const probe = doc.createElement("span");
		probe.hidden = true;
		probe.style.color = `var(${name})`;
		doc.body.appendChild(probe);
		const value = root.getComputedStyle(probe).color;
		probe.remove();
		return value;
	}

	function localize(scope) {
		if (root.DmsLocale) {
			root.DmsLocale.init(scope);
		}
		formatBytesNodes(scope);
	}

	function applyModel(container, chart) {
		const model = chartModel(readRows(container), Number(container.dataset.quotaCount) || readRows(container).length);
		chart.$model = model;
		chart.data.labels = model.labels;
		chart.data.datasets[0].data = model.values;
		chart.data.datasets[0].backgroundColor = model.levels.map((level) => color(LEVEL_COLORS[level] || LEVEL_COLORS.ok));
		const text = color("--color-text-muted");
		const grid = color("--color-divider");
		chart.options.color = text;
		chart.options.scales.x.ticks.color = text;
		chart.options.scales.y.ticks.color = text;
		chart.options.scales.x.grid.color = grid;
		chart.options.scales.y.grid.color = grid;
		const summary = summarize(model);
		const status = container.querySelector("[data-quota-summary]");
		if (status) {
			status.textContent = summary;
		}
		const heading = container.closest("[data-tile]")?.querySelector(".ui-card-title");
		container.querySelector("canvas").setAttribute("aria-label", `${heading ? heading.textContent.trim() : TILE_ID}: ${summary}`);
	}

	function createChart(container) {
		const canvas = container.querySelector("canvas");
		if (!canvas || !root.Chart) {
			return null;
		}
		const stale = root.Chart.getChart(canvas);
		if (stale) {
			stale.destroy();
		}
		root.Chart.defaults.font.family = token("--font-sans");
		const chart = new root.Chart(canvas, {
			type: "bar",
			data: { labels: [], datasets: [{ label: "Quota used", data: [], borderWidth: 0 }] },
			options: {
				indexAxis: "y",
				responsive: true,
				maintainAspectRatio: false,
				animation: false,
				plugins: {
					legend: { display: false },
					tooltip: { callbacks: { label: (item) => tooltipText(chart.$model.rows[item.dataIndex]) } },
				},
				scales: {
					x: {
						min: 0,
						max: FULL,
						ticks: { callback: (value) => formatPercent(Number(value) / FULL) ?? String(value) },
						grid: {},
					},
					y: { ticks: { autoSkip: false }, grid: {} },
				},
			},
		});
		chart.$model = { rows: [] };
		applyModel(container, chart);
		chart.update();
		return chart;
	}

	function initialize() {
		localize(doc);
		for (const container of doc.querySelectorAll("[data-quota-chart]")) {
			if (!instances.has(container) && container.querySelector("canvas")) {
				const chart = createChart(container);
				if (chart) {
					instances.set(container, chart);
				}
			}
		}
	}

	function destroyIn(article) {
		cancelRefresh();
		for (const canvas of article.querySelectorAll("canvas")) {
			const chart = root.Chart && root.Chart.getChart(canvas);
			if (chart) {
				chart.destroy();
			}
		}
	}

	/** Same structure: swap the data region and update the chart. Otherwise the whole tile is replaced and rebuilt. */
	function apply(article, fresh) {
		const container = article.querySelector("[data-quota-chart]");
		const next = fresh.querySelector("[data-quota-chart]");
		const chart = container && instances.get(container);
		if (chart && next && next.querySelector("canvas")) {
			const data = container.querySelector("[data-quota-data]");
			const open = data.querySelector("details")?.open;
			const incoming = doc.importNode(next.querySelector("[data-quota-data]"), true);
			const details = incoming.querySelector("details");
			if (details && open !== undefined) {
				details.open = open;
			}
			data.replaceWith(incoming);
			container.dataset.quotaCount = next.dataset.quotaCount;
			article.dataset.tileState = fresh.dataset.tileState;
			localize(incoming);
			applyModel(container, chart);
			chart.update();
			return;
		}
		destroyIn(article);
		const replacement = doc.importNode(fresh, true);
		article.replaceWith(replacement);
		initialize();
	}

	/** Asks again while the tile is pending: stops when the page is hidden, the state is final or the limit is used up. */
	function schedulePending() {
		root.clearTimeout(pending.timer);
		const article = doc.getElementById(`tile-${TILE_ID}`);
		const limit = Number(article?.dataset.pendingLimit) || DEFAULT_LIMIT;
		if (!article || !article.hasAttribute("data-pending")) {
			pending.attempt = 0;
			return;
		}
		if (doc.hidden || pending.attempt >= limit) {
			return;
		}
		const interval = Number(article.dataset.pendingInterval) || DEFAULT_INTERVAL_MS;
		pending.timer = root.setTimeout(() => {
			pending.attempt += 1;
			refresh();
		}, interval);
	}

	function cancelRefresh() {
		if (activeRequest) {
			activeRequest.controller.abort();
			root.clearTimeout(activeRequest.timer);
			activeRequest = null;
		}
	}

	function refresh() {
		cancelRefresh();
		sequence.value += 1;
		const current = sequence.value;
		const article = doc.getElementById(`tile-${TILE_ID}`);
		if (!article || article.closest("[hidden]")) {
			return Promise.resolve();
		}
		const controller = new root.AbortController();
		const timer = root.setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
		activeRequest = { controller, timer };
		const url = pending.attempt > 0 ? `${TILE_URL}?pending=${pending.attempt}` : TILE_URL;
		return root.fetch(url, { cache: "no-store", credentials: "same-origin", headers: { "HX-Request": "true" }, signal: controller.signal })
			.then((response) => (response.ok ? response.text() : Promise.reject(new Error(String(response.status)))))
			.then((html) => {
				const fresh = new root.DOMParser().parseFromString(html, "text/html").querySelector(`#tile-${TILE_ID}`);
				if (fresh && sequence.value === current && article.isConnected) {
					apply(article, fresh);
				}
			})
			.catch(() => undefined)
			.finally(() => {
				root.clearTimeout(timer);
				if (activeRequest?.controller === controller) {
					activeRequest = null;
					schedulePending();
				}
			});
	}

	function startTiming() {
		const live = root.DmsLive && root.DmsLive.client;
		if (live) {
			live.subscribe(["dashboard.changed"], refresh, { resync: refresh });
		}
	}

	function redrawStyles() {
		for (const container of doc.querySelectorAll("[data-quota-chart]")) {
			const chart = instances.get(container);
			if (chart && container.isConnected) {
				applyModel(container, chart);
				chart.resize();
				chart.update();
			}
		}
	}

	initialize();
	startTiming();
	schedulePending();
	doc.body.addEventListener("htmx:load", initialize);
	doc.addEventListener("visibilitychange", () => {
		if (!doc.hidden) {
			refresh();
		}
	});
	doc.addEventListener("dms:theme-change", redrawStyles);
	// Free Chart.js instances before HTMX removes their canvas, including out-of-band and nested swaps.
	doc.addEventListener("htmx:beforeCleanupElement", (event) => {
		const element = event.detail && event.detail.elt ? event.detail.elt : event.target;
		if (element && element.nodeType === 1 && root.Chart) {
			if (element.matches("[data-quota-chart]") || element.querySelector("[data-quota-chart]")) {
				sequence.value += 1;
				cancelRefresh();
			}
			const canvases = element.matches("canvas") ? [element] : [...element.querySelectorAll("canvas")];
			for (const canvas of canvases) {
				if (canvas.closest("[data-quota-chart]")) {
					const chart = root.Chart.getChart(canvas);
					if (chart) {
						chart.destroy();
					}
				}
			}
		}
	});
	if (doc.fonts) {
		doc.fonts.ready.then(redrawStyles);
	}
})(typeof window === "undefined" ? globalThis : window);
