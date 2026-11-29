//
// tests/js/locale-format.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of app/static/js/locale-format.js: UTC input, browser locale output, invalid values keep their text.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
const SOURCE = readFileSync(new URL("../../app/static/js/locale-format.js", import.meta.url), "utf8");
const context = vm.createContext({});
vm.runInContext(SOURCE, context);
const { formatDateTime, formatNumber, formatHour, parseUtc } = context.DmsLocale;
test("a stamp without offset is read as UTC", () => {
	assert.equal(parseUtc("2026-01-02 03:04:05").toISOString(), "2026-01-02T03:04:05.000Z");
	assert.equal(parseUtc("2026-01-02T03:04:05+02:00").toISOString(), "2026-01-02T01:04:05.000Z");
});
test("invalid values give null so the fallback text stays", () => {
	assert.equal(formatDateTime("not a date"), null);
	assert.equal(formatHour(""), null);
	assert.equal(formatNumber("abc"), null);
	assert.equal(formatNumber(""), null);
});
test("a number is formatted with the runtime locale", () => {
	assert.equal(formatNumber("1234567.5"), new Intl.NumberFormat(undefined).format(1234567.5));
	assert.equal(formatNumber("0.5", { style: "percent" }), new Intl.NumberFormat(undefined, { style: "percent" }).format(0.5));
});
