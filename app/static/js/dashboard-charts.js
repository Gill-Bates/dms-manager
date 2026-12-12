//
// app/static/js/dashboard-charts.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// One Chart.js instance per canvas; the canvas is never an HTMX target, so later data goes through chart.update().
// A gap is a null value and the line is not bridged; timing comes from live.js.
"use strict";
(function initializeDashboardCharts(root) {
	const FETCH_TIMEOUT_MS = 10000;
	const RANGES = ["24h", "7d", "30d", "90d", "1y"];
	const DEFAULT_RANGE = "24h";
	const SERIES_COLORS = [1, 2, 3, 4, 5, 6, 7].map((number) => `--color-chart-series-${number}`);
	const LINE_WIDTH = 1.5;
	// Marker shapes and line patterns keep series distinct without relying on colour.
	const POINT_STYLES = ["circle", "triangle", "rect", "rectRot", "cross", "star", "crossRot"];
	const DASH_PATTERNS = [[], [6, 4], [2, 3], [10, 3, 2, 3]];
	// Not in POINT_STYLES, so an incomplete point never looks like another series' marker.
	const PARTIAL_POINT_STYLE = "rectRounded";
	const PHONE_MAX_WIDTH = 767;
	const TABLET_MAX_WIDTH = 991;
	const WIDE_VIEWPORT_FALLBACK = 1024;
	const WIDE_POINT_RADIUS = 3;
	const TABLET_POINT_RADIUS = 1.5;
	// An incomplete point stays visible on every viewport; the hit radius is separate from the drawn one.
	const PARTIAL_POINT_RADIUS = 3;
	const HOVER_POINT_RADIUS = 5;
	const HIT_POINT_RADIUS = 8;

	/**
	 * Turns one time-series answer per metric into chart labels and datasets.
	 * A point without a value, or flagged as a gap, becomes null so the chart shows an interruption, never a zero.
	 */
	function chartModel(answers) {
		const stamps = new Set();
		for (const answer of answers) {
			for (const point of answer.points || []) {
				stamps.add(point.ts);
			}
		}
		const ordered = [...stamps].sort();
		const lookups = answers.map((answer) => new Map((answer.points || []).map((point) => [point.ts, point])));
		const series = lookups.map((byStamp) => {
			return ordered.map((stamp) => {
				const point = byStamp.get(stamp);
				if (!point || point.gap) {
					return null;
				}
				if (typeof point.value === "number") {
					return point.value;
				}
				return typeof point.partial === "number" ? point.partial : null;
			});
		});
		const partial = lookups.map((byStamp) => {
			return ordered.map((stamp) => {
				const point = byStamp.get(stamp);
				const coverage = point && point.coverage;
				return point && !point.gap && typeof point.partial === "number" ? coverage || { valid: 0, expected: 0 } : null;
			});
		});
		const gaps = series.reduce((sum, values) => sum + values.filter((value) => value === null).length, 0);
		const mixed = answers.reduce((sum, answer) => sum + (answer.points || []).filter((point) => point.mixed).length, 0);
		const first = answers.find((answer) => answer.state !== undefined) || {};
		return {
			stamps: ordered,
			series,
			partial,
			gaps,
			mixed,
			points: ordered.length,
			state: first.state || "",
			reason: first.reason || "",
			pending: answers.some((answer) => answer.pending === true),
		};
	}

	const SPAN_TEXT = { "24h": "24 hours", "7d": "7 days", "30d": "30 days", "90d": "90 days", "1y": "year" };
	/** English has no message catalog here: one form for a count of 1, another otherwise. */
	function pick(count, one, other) {
		return count === 1 ? one : other;
	}
	const PENDING_SUMMARY = "Analyzing: the first measurement interval is being read.";
	function summarize(model, range) {
		const span = SPAN_TEXT[range] || SPAN_TEXT[DEFAULT_RANGE];
		if (!model.points) {
			return model.reason ? `No data: ${model.reason}` : `No data for the last ${span}.`;
		}
		const partial = model.partial.reduce((sum, values) => sum + values.filter(Boolean).length, 0);
		const note = partial ? ` ${partial} ${pick(partial, "point rests", "points rest")} on incomplete measurements (marked).` : "";
		const mixed = model.mixed ? ` ${model.mixed} ${pick(model.mixed, "point combines", "points combine")} several sources and ${pick(model.mixed, "is", "are")} not shown as a value.` : "";
		const points = `${model.points} ${pick(model.points, "data point", "data points")}`;
		const gaps = `${model.gaps} ${pick(model.gaps, "gap (break", "gaps (breaks")} in the line)`;
		return `${points} over the last ${span}, ${gaps}.${note}${mixed}`;
	}
	function emptySummary(model, range) {
		const span = SPAN_TEXT[range] || SPAN_TEXT[DEFAULT_RANGE];
		if (model.pending) {
			return PENDING_SUMMARY;
		}
		return model.points ? `No valid measurements in the last ${span}.` : summarize(model, range);
	}
	/** Axis text by range: time of day for 24 h, day and time for 7 d, the date beyond. */
	function axisLabel(stamp, range) {
		const locale = root.DmsLocale;
		const text = locale && locale.formatDay && range !== "24h" ? locale.formatDay(stamp, range === "7d") : null;
		return text === null || text === undefined ? hourLabel(stamp) : text;
	}
	function validRange(value) {
		return RANGES.includes(value) ? value : DEFAULT_RANGE;
	}

	/** Axis and tooltip text follow the browser locale and time zone; an unparsable stamp stays as it is. */
	function hourLabel(stamp) {
		const format = root.DmsLocale && root.DmsLocale.formatHour;
		const text = format ? format(stamp) : null;
		return text === null ? stamp : text;
	}
	function countLabel(value) {
		const format = root.DmsLocale && root.DmsLocale.formatNumber;
		const text = format ? format(value) : null;
		return text === null ? String(value) : text;
	}
	function splitList(value) {
		return (value || "").split(",").map((item) => item.trim()).filter(Boolean);
	}

	/** Options once from data-* attributes of the chart container. */
	function readConfig(container) {
		const data = container.dataset;
		return { url: data.chartUrl, metrics: splitList(data.chartMetrics), labels: splitList(data.chartLabels) };
	}

	/** A second cue per series that survives greyscale: line pattern and marker shape (DMS-CHART-004). */
	function seriesCue(index) {
		return { borderDash: DASH_PATTERNS[index % DASH_PATTERNS.length], pointStyle: POINT_STYLES[index % POINT_STYLES.length] };
	}
	/** Sum per series for the text alternative; a series without a valid value is unknown, one with gaps is a lower bound. */
	function totalsText(model, labels) {
		const parts = model.series.map((values, index) => {
			const valid = values.filter((value) => typeof value === "number");
			const label = labels[index] || `Series ${index + 1}`;
			if (!valid.length) {
				return `${label}: unknown`;
			}
			const sum = countLabel(valid.reduce((total, value) => total + value, 0));
			return valid.length < values.length ? `${label}: at least ${sum}` : `${label}: ${sum}`;
		});
		return `Totals of the values shown: ${parts.join("; ")}.`;
	}
	/**
	 * Resolves colour tokens to concrete colours of the active scheme. Tokens are light-dark() values that
	 * getPropertyValue returns unresolved, so each one is read back as the computed color of a probe element.
	 */
	function resolveColors(doc, view, names) {
		const probe = doc.createElement("span");
		probe.hidden = true;
		doc.body.appendChild(probe);
		try {
			return names.map((name) => {
				probe.style.color = "";
				probe.style.color = `var(${name})`;
				return view.getComputedStyle(probe).color;
			});
		} finally {
			probe.remove();
		}
	}
	const api = { chartModel, summarize, totalsText, axisLabel, validRange, RANGES, hourLabel, countLabel, readConfig, seriesCue, resolveColors, SERIES_COLORS, DASH_PATTERNS, LINE_WIDTH, PARTIAL_POINT_STYLE };
	root.DmsDashboardCharts = api;
	const doc = root.document;
	if (!doc || !doc.body) {
		return;
	}

	const instances = new WeakMap();
	const sequence = new WeakMap();
	const requests = new WeakMap();
	const selected = new Map();
	function isVisible(container) {
		return !container.closest("[hidden]") && container.getClientRects().length > 0;
	}
	function rangeOf(container) {
		return validRange(selected.get(container.dataset.chartTile) || container.dataset.chartRange);
	}

	function token(name) {
		return root.getComputedStyle(doc.documentElement).getPropertyValue(name).trim();
	}

	function applyTheme(chart) {
		const [text, grid, surface, strong, ...series] = resolveColors(doc, root, ["--color-text-muted", "--color-divider", "--color-surface", "--color-text", ...SERIES_COLORS]);
		chart.options.color = text;
		chart.options.scales.x.ticks.color = text;
		chart.options.scales.y.ticks.color = text;
		chart.options.scales.x.grid.color = grid;
		chart.options.scales.y.grid.color = grid;
		chart.data.datasets.forEach((dataset, index) => {
			const color = series[index % series.length];
			dataset.borderColor = color;
			dataset.backgroundColor = color;
		});
		Object.assign(chart.options.plugins.tooltip, { backgroundColor: surface, titleColor: strong, bodyColor: strong, borderColor: grid, borderWidth: 1 });
	}
	function isPartial(context) {
		const marks = context.chart && context.chart.$partial && context.chart.$partial[context.datasetIndex];
		return Boolean(marks && marks[context.dataIndex]);
	}
	// Chart.js resolves this on every update and resize; at radius 0 the dash pattern is the remaining series cue.
	function markerRadius() {
		const width = root.innerWidth || WIDE_VIEWPORT_FALLBACK;
		if (width <= PHONE_MAX_WIDTH) {
			return 0;
		}
		return width <= TABLET_MAX_WIDTH ? TABLET_POINT_RADIUS : WIDE_POINT_RADIUS;
	}
	function createChart(container) {
		const config = readConfig(container);
		const canvas = container.querySelector("canvas");
		if (!canvas || !root.Chart || !config.url || !config.metrics.length) {
			return null;
		}
		root.Chart.defaults.font.family = token("--font-sans");
		const chart = new root.Chart(canvas, {
			type: "line",
			data: {
				labels: [],
				datasets: config.metrics.map((metric, index) => ({
					label: config.labels[index] || metric,
					data: [],
					spanGaps: false,
					tension: 0,
					pointRadius: (context) => (isPartial(context) ? PARTIAL_POINT_RADIUS : markerRadius()),
					pointHoverRadius: HOVER_POINT_RADIUS,
					pointHitRadius: HIT_POINT_RADIUS,
					pointStyle: (context) => (isPartial(context) ? PARTIAL_POINT_STYLE : seriesCue(index).pointStyle),
					borderDash: seriesCue(index).borderDash,
					borderWidth: LINE_WIDTH,
				})),
			},
			options: {
				responsive: true,
				maintainAspectRatio: false,
				spanGaps: false,
				animation: false,
				interaction: { mode: "index", intersect: false },
				plugins: {
					legend: { position: "bottom" },
					tooltip: {
						callbacks: {
							title: (items) => {
								const stamp = items[0] && items[0].chart.$stamps ? items[0].chart.$stamps[items[0].dataIndex] : null;
								const text = root.DmsLocale && stamp ? root.DmsLocale.formatDateTime(stamp) : null;
								return text === null || text === undefined ? (items[0] ? items[0].label : "") : text;
							},
							label: (item) => `${item.dataset.label}: ${countLabel(item.parsed.y)}`,
							afterLabel: (item) => {
								const marks = item.chart.$partial && item.chart.$partial[item.datasetIndex];
								const coverage = marks && marks[item.dataIndex];
								return coverage ? `Incomplete: ${coverage.valid} of ${coverage.expected} measurements` : "";
							},
						},
					},
				},
				scales: {
					x: { ticks: { minRotation: 45, maxRotation: 45, autoSkip: true }, grid: {} },
					y: { beginAtZero: true, ticks: { precision: 0, callback: (value) => countLabel(value) }, grid: {} },
				},
			},
		});
		applyTheme(chart);
		return chart;
	}

	function fetchSeries(url, metric, range, signal) {
		const target = `${url}?metric=${encodeURIComponent(metric)}&range=${encodeURIComponent(range)}`;
		return root.fetch(target, { cache: "no-store", credentials: "same-origin", signal })
			.then((response) => (response.ok ? response.json() : Promise.reject(new Error(String(response.status)))));
	}

	function refresh(container) {
		const chart = instances.get(container);
		if (!chart || !isVisible(container)) {
			return Promise.resolve();
		}
		const config = readConfig(container);
		const range = rangeOf(container);
		const key = JSON.stringify([config.url, config.metrics, config.labels, range]);
		const summary = container.querySelector("[data-chart-summary]");
		const previous = requests.get(container);
		if (previous && previous.key === key) {
			previous.refreshAgain = true;
			return previous.promise;
		}
		const current = (sequence.get(container) || 0) + 1;
		previous?.controller.abort();
		const controller = new root.AbortController();
		const timer = root.setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
		const request = { controller, timer, key, refreshAgain: false, promise: null };
		requests.set(container, request);
		sequence.set(container, current);
		request.promise = Promise.all(config.metrics.map((metric) => fetchSeries(config.url, metric, range, controller.signal)))
			.then((answers) => {
				if (sequence.get(container) !== current) {
					return;
				}
				const model = chartModel(answers);
				chart.$stamps = model.stamps;
				chart.$partial = model.partial;
				chart.data.labels = model.stamps.map((stamp) => axisLabel(stamp, range));
				model.series.forEach((values, index) => {
					chart.data.datasets[index].data = values;
				});
				applyTheme(chart);
				chart.update();
				// A chart without a single valid value collapses to its one-line summary instead of an empty plot.
				const valid = model.series.some((values) => values.some((value) => value !== null));
				container.toggleAttribute("data-chart-empty", !valid);
				container.setAttribute("data-chart-ready", "");
				if (summary) {
					const totals = valid && container.hasAttribute("data-chart-totals") ? ` ${totalsText(model, config.labels)}` : "";
					summary.textContent = valid ? summarize(model, range) + totals : emptySummary(model, range);
				}
			})
			.catch(() => {
				if (sequence.get(container) === current) {
					chart.data.labels = [];
					chart.data.datasets.forEach((dataset) => { dataset.data = []; });
					chart.$stamps = [];
					chart.$partial = [];
					chart.update();
					container.setAttribute("data-chart-empty", "");
					if (summary) {
						summary.textContent = "The time series could not be loaded. It loads again with the next live update, range change or return to this tab.";
					}
				}
			})
			.finally(() => {
				root.clearTimeout(timer);
				if (requests.get(container) === request) {
					requests.delete(container);
					if (request.refreshAgain && !container.closest("[hidden]")) {
						refresh(container);
					}
				}
			});
		return request.promise;
	}

	function syncRangeButtons(container) {
		const range = rangeOf(container);
		for (const button of container.querySelectorAll("[data-chart-range]")) {
			button.setAttribute("aria-pressed", String(button.dataset.chartRange === range));
		}
	}
	function chooseRange(button) {
		const container = button.closest("[data-chart]");
		if (!container || !RANGES.includes(button.dataset.chartRange)) {
			return;
		}
		selected.set(container.dataset.chartTile, button.dataset.chartRange);
		syncRangeButtons(container);
		refresh(container);
	}
	doc.addEventListener("click", (event) => {
		const button = event.target.closest && event.target.closest("[data-chart-range]");
		if (button) {
			chooseRange(button);
		}
	});
	function refreshAll() {
		for (const container of doc.querySelectorAll("[data-chart]")) {
			refresh(container);
		}
	}

	function initialize() {
		for (const container of doc.querySelectorAll("[data-chart]")) {
			if (instances.has(container)) {
				continue;
			}
			const chart = createChart(container);
			if (chart) {
				instances.set(container, chart);
				syncRangeButtons(container);
				refresh(container);
			}
		}
	}
	function refreshShownTab(event) {
		const panelId = event.target?.getAttribute("aria-controls");
		const panel = panelId ? doc.getElementById(panelId) : null;
		if (!panel) return;
		for (const container of panel.querySelectorAll("[data-chart]")) {
			const chart = instances.get(container);
			if (chart) {
				chart.resize();
				refresh(container);
			}
		}
	}

	function startTiming() {
		const live = root.DmsLive && root.DmsLive.client;
		if (live) {
			live.subscribe(["dashboard.changed"], refreshAll, { resync: refreshAll });
		}
	}

	initialize();
	startTiming();
	doc.addEventListener("htmx:afterSettle", initialize);
	doc.addEventListener("shown.bs.tab", refreshShownTab);
	doc.addEventListener("visibilitychange", () => {
		if (!doc.hidden) {
			refreshAll();
		}
	});
	function redrawStyles() {
		for (const container of doc.querySelectorAll("[data-chart]")) {
			const chart = instances.get(container);
			if (chart) {
				applyTheme(chart);
				chart.resize();
				chart.update();
			}
		}
	}
	doc.addEventListener("dms:theme-change", redrawStyles);
	// Free Chart.js instances before HTMX removes their canvas, including out-of-band and nested swaps.
	doc.addEventListener("htmx:beforeCleanupElement", (event) => {
		const element = event.detail && event.detail.elt ? event.detail.elt : event.target;
		if (!element || element.nodeType !== 1 || !root.Chart) {
			return;
		}
		const canvases = element.matches("canvas") ? [element] : [...element.querySelectorAll("canvas")];
		for (const canvas of canvases) {
			const container = canvas.closest("[data-chart]");
			if (container) {
				const request = requests.get(container);
				if (request) {
					request.controller.abort();
					root.clearTimeout(request.timer);
					requests.delete(container);
				}
				// A late answer or the abort of that request must not update the destroyed chart.
				sequence.set(container, (sequence.get(container) || 0) + 1);
				const chart = root.Chart.getChart(canvas);
				if (chart) {
					chart.destroy();
				}
			}
		}
	});
	if (doc.fonts) {
		doc.fonts.ready.then(redrawStyles);
	}
})(typeof window === "undefined" ? globalThis : window);
