//
// tests/js/locale-format.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of app/static/js/locale-format.js: UTC input, browser locale output, invalid values keep their text.
// The module formats with the runtime default; each test pins that default and time zone so the process environment never decides.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
const SOURCE = readFileSync(new URL("../../app/static/js/locale-format.js", import.meta.url), "utf8");

function load(locale, timeZone = "UTC") {
	const context = vm.createContext({});
	vm.runInContext(`(function pinDefaults(locale, timeZone) {
		const NumberFormat = Intl.NumberFormat;
		Intl.NumberFormat = function (locales, options) { return new NumberFormat(locales ?? locale, options); };
		for (const name of ["toLocaleString", "toLocaleTimeString"]) {
			const original = Date.prototype[name];
			Date.prototype[name] = function (locales, options) { return original.call(this, locales ?? locale, { timeZone, ...options }); };
		}
	})`, context)(locale, timeZone);
	vm.runInContext(SOURCE, context);
	return context.DmsLocale;
}

test("a stamp without offset is read as UTC", () => {
	const { parseUtc } = load("en-GB");
	assert.equal(parseUtc("2026-01-02 03:04:05").toISOString(), "2026-01-02T03:04:05.000Z");
	assert.equal(parseUtc("2026-01-02T03:04:05+02:00").toISOString(), "2026-01-02T01:04:05.000Z");
	assert.equal(parseUtc("2026-01-02T03:04:05.250Z").toISOString(), "2026-01-02T03:04:05.250Z");
	assert.equal(parseUtc("2026-01-02T03:04:05.639072Z").toISOString(), "2026-01-02T03:04:05.639Z");
});

test("invalid values give null so the fallback text stays", () => {
	const { formatDateTime, formatDay, formatHour, formatNumber } = load("en-GB");
	assert.equal(formatDateTime("not a date"), null);
	assert.equal(formatHour(""), null);
	assert.equal(formatNumber("abc"), null);
	assert.equal(formatNumber(""), null);
	for (const missing of [null, undefined, new Date(Number.NaN)]) {
		assert.equal(formatDateTime(missing), null);
		assert.equal(formatHour(missing), null);
		assert.equal(formatDay(missing, true), null);
	}
	for (const missing of [null, undefined, Number.NaN, "NaN", "Infinity", "-Infinity"]) {
		assert.equal(formatNumber(missing), null);
	}
});

test("a number is formatted with the locale in effect", () => {
	assert.equal(load("de-DE").formatNumber("1234567.5"), "1.234.567,5");
	assert.equal(load("en-GB").formatNumber("1234567.5"), "1,234,567.5");
	assert.equal(load("de-DE").formatNumber("0.5", { style: "percent" }), "50\u00a0%");
	assert.equal(load("en-GB").formatNumber("0.5", { style: "percent" }), "50%");
});

test("zero, negative and large numbers keep their sign and grouping", () => {
	const german = load("de-DE");
	const british = load("en-GB");
	assert.equal(german.formatNumber("0"), "0");
	assert.equal(german.formatNumber(0), "0");
	assert.equal(german.formatNumber("-1234.5"), "-1.234,5");
	assert.equal(british.formatNumber("-1234.5"), "-1,234.5");
	assert.equal(german.formatNumber("1234567890123"), "1.234.567.890.123");
	assert.equal(british.formatNumber(1234567890123), "1,234,567,890,123");
});

test("fraction digits round half away from zero and pad with zeros", () => {
	const fixed = (digits) => ({ minimumFractionDigits: digits, maximumFractionDigits: digits });
	assert.equal(load("en-GB").formatNumber("2.5", fixed(0)), "3");
	assert.equal(load("en-GB").formatNumber("2.4", fixed(0)), "2");
	assert.equal(load("en-GB").formatNumber("0.125", fixed(2)), "0.13");
	assert.equal(load("de-DE").formatNumber("0.125", fixed(2)), "0,13");
	assert.equal(load("de-DE").formatNumber("1", fixed(2)), "1,00");
});

test("init formats number and time nodes and leaves invalid values and processed nodes alone", () => {
	const number = (value, dataset = {}) => ({ dataset: { number: value, ...dataset }, textContent: "fallback", matches: () => false });
	const time = (stamp) => ({
		dataset: {},
		textContent: "fallback",
		title: "",
		matches: (selector) => selector === "time",
		getAttribute: () => stamp,
	});
	const nodes = [
		number("1234.5", { fraction: "2" }),
		number("0.1234", { numberStyle: "percent", fraction: "1" }),
		number("abc"),
		{ ...number("5"), dataset: { number: "5", init: "1" } },
		time("2026-01-02T15:04:05Z"),
		time("not a date"),
	];
	const { init } = load("de-DE");
	init({ querySelectorAll: () => nodes });
	assert.deepEqual(nodes.map((node) => node.textContent), ["1.234,50", "12,3\u00a0%", "fallback", "fallback", "02.01.2026, 15:04:05", "fallback"]);
	assert.equal(nodes[4].title, "2026-01-02T15:04:05Z");
	assert.equal(nodes[5].title, "");
	assert.deepEqual(nodes.map((node) => node.dataset.init), ["1", "1", "1", "1", "1", "1"]);
});

test("byte counts show binary units in the browser locale and an unusable value gives null", () => {
	const { formatBytes, init } = load("de-DE");
	assert.equal(formatBytes(0), "0 B");
	assert.equal(formatBytes("1536"), "1,5 KiB");
	assert.equal(formatBytes(5 * 1024 ** 3), "5 GiB");
	for (const missing of [null, undefined, "", "n/a"]) assert.equal(formatBytes(missing), null);
	const node = { dataset: { bytes: "1048576" }, textContent: "1048576 B", matches: () => false };
	init({ querySelectorAll: () => [node] });
	assert.equal(node.textContent, "1 MiB");
});

test("dates are formatted from UTC input in the pinned locale", () => {
	const german = load("de-DE");
	const british = load("en-GB");
	assert.equal(german.formatDateTime("2026-01-02 03:04:05"), "02.01.2026, 03:04:05");
	assert.equal(british.formatDateTime("2026-01-02 03:04:05"), "2 Jan 2026, 03:04:05");
	assert.equal(german.formatHour("2026-01-02T15:04:05Z"), "15:04");
	assert.equal(british.formatHour("2026-01-02T15:04:05Z"), "15:04");
	assert.equal(german.formatDay("2026-01-02T15:04:05Z"), "2. Jan.");
	assert.equal(british.formatDay("2026-01-02T15:04:05Z"), "2 Jan");
	assert.equal(german.formatDay("2026-01-02T15:04:05Z", true), "2. Jan., 15:04");
	assert.equal(british.formatDay("2026-01-02T15:04:05Z", true), "2 Jan, 15:04");
});

test("UTC input is converted to the time zone in effect, across a day and year boundary", () => {
	const tokyo = load("en-GB", "Asia/Tokyo");
	assert.equal(tokyo.formatHour("2026-01-02 03:04:05"), "12:04");
	assert.equal(tokyo.formatDateTime("2025-12-31 23:59:59"), "1 Jan 2026, 08:59:59");
	assert.equal(tokyo.formatDay("2025-12-31T22:30:00Z"), "1 Jan");
	assert.equal(load("en-GB").formatDay("2025-12-31T22:30:00Z"), "31 Dec");
	assert.equal(load("en-GB").formatHour("2026-01-02T17:04:05+02:00"), "15:04");
});
test("the clock style shows seconds in the browser time zone and keeps the fallback for an invalid stamp", () => {
	const tokyo = load("en-GB", "Asia/Tokyo");
	assert.equal(tokyo.formatClock("2026-12-02T18:24:04.406Z"), "03:24:04");
	assert.equal(load("de-DE").formatClock("2026-12-02T18:24:04.406Z"), "18:24:04");
	assert.equal(load("en-GB").formatClock("not a date"), null);
});
