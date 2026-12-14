//
// app/static/js/locale-format.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The server emits UTC; timestamps and numbers are formatted here in the browser's locale and time zone.
// time[data-ts] carries an ISO-8601 datetime with Z, [data-number] the raw number, [data-bytes] a byte count shown in
// binary units; the text inside is the no-script fallback.
"use strict";
(function initializeLocaleFormat(root) {
	const DATE_TIME = { dateStyle: "medium", timeStyle: "medium" };
	const HOUR = { hour: "numeric", minute: "2-digit" };
	const CLOCK = { hour: "2-digit", minute: "2-digit", second: "2-digit" };
	const DAY = { day: "numeric", month: "short" };
	const DAY_HOUR = { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" };
	const BINARY = 1024;
	const BYTE_UNITS = ["B", "KiB", "MiB", "GiB", "TiB"];
	function parseUtc(text) {
		// Engines only guarantee millisecond fractions; audit stamps carry microseconds.
		const value = String(text || "").trim().replace(/(\.\d{3})\d+/, "$1");
		const hasOffset = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value);
		return new Date(hasOffset ? value : `${value.replace(" ", "T")}Z`);
	}
	function validDate(value) {
		const date = value instanceof Date ? value : parseUtc(value);
		return Number.isNaN(date.getTime()) ? null : date;
	}
	function formatDateTime(value) {
		return validDate(value)?.toLocaleString(undefined, DATE_TIME) ?? null;
	}
	function formatHour(value) {
		return validDate(value)?.toLocaleTimeString(undefined, HOUR) ?? null;
	}
	function formatClock(value) {
		return validDate(value)?.toLocaleTimeString(undefined, CLOCK) ?? null;
	}
	function formatDay(value, withHour) {
		return validDate(value)?.toLocaleString(undefined, withHour ? DAY_HOUR : DAY) ?? null;
	}
	function formatNumber(value, options) {
		const number = Number(value);
		return value === "" || value === null || value === undefined || !Number.isFinite(number)
			? null
			: new Intl.NumberFormat(undefined, options).format(number);
	}
	/** Binary units (KiB, MiB, GiB), the number in the browser locale; an unusable value gives null. */
	function formatBytes(bytes) {
		const number = bytes === "" || bytes === null || bytes === undefined ? Number.NaN : Number(bytes);
		if (!Number.isFinite(number)) {
			return null;
		}
		let value = number;
		let unit = 0;
		while (Math.abs(value) >= BINARY && unit < BYTE_UNITS.length - 1) {
			value /= BINARY;
			unit += 1;
		}
		const text = formatNumber(value, { maximumFractionDigits: unit === 0 ? 0 : 1 });
		return text === null ? null : `${text} ${BYTE_UNITS[unit]}`;
	}
	function numberOptions(node) {
		const options = {};
		if (node.dataset.numberStyle === "percent") {
			options.style = "percent";
		}
		if (node.dataset.fraction !== undefined) {
			const digits = Number(node.dataset.fraction);
			options.minimumFractionDigits = digits;
			options.maximumFractionDigits = digits;
		}
		return options;
	}
	function formatTime(node) {
		const value = node.getAttribute("datetime");
		return node.dataset.tsStyle === "clock" ? formatClock(value) : formatDateTime(value);
	}
	/** Formats every unprocessed node below `scope`; an invalid value keeps its fallback text. */
	function init(scope) {
		const base = scope || root.document;
		if (!base || !base.querySelectorAll) {
			return;
		}
		const nodes = [...base.querySelectorAll("time[data-ts]:not([data-init]), [data-number]:not([data-init]), [data-bytes]:not([data-init])")];
		if (base.matches && base.matches("time[data-ts], [data-number], [data-bytes]")) {
			nodes.unshift(base);
		}
		for (const node of nodes) {
			if (node.dataset.init) {
				continue;
			}
			const text = node.matches("time")
				? formatTime(node)
				: node.dataset.bytes !== undefined
					? formatBytes(node.dataset.bytes)
					: formatNumber(node.dataset.number, numberOptions(node));
			if (text !== null) {
				node.textContent = text;
				if (node.matches("time")) {
					node.title = node.getAttribute("datetime");
				}
			}
			node.dataset.init = "1";
		}
	}
	root.DmsLocale = { init, formatDateTime, formatHour, formatClock, formatDay, formatNumber, formatBytes, parseUtc };
	const doc = root.document;
	if (!doc || !doc.addEventListener) {
		return;
	}
	const run = () => init(doc);
	if (doc.readyState === "loading") {
		doc.addEventListener("DOMContentLoaded", run);
	} else {
		run();
	}
	doc.addEventListener("htmx:afterSwap", (event) => init(event.target));
	doc.addEventListener("htmx:afterSettle", (event) => init(event.target));
	doc.addEventListener("htmx:load", (event) => init(event.target));
})(typeof window === "undefined" ? globalThis : window);
