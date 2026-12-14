//
// tests/js/change-password.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the requirements panel and the Copy button in app/static/js/password-field.js: it mirrors the server rules it can know.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { webcrypto } from "node:crypto";
import vm from "node:vm";
const SOURCE = readFileSync(new URL("../../app/static/js/password-field.js", import.meta.url), "utf8");
const KEYS = ["length", "strength", "upper", "lower", "digit", "special", "common"];
function harness(value, { minLength = 8, maxLength = 256 } = {}) {
	const listeners = {};
	const items = KEYS.map((key) => {
		const icon = { textContent: "" };
		const state = { textContent: "" };
		return { dataset: { req: key }, querySelector: (selector) => (selector === ".material-icons" ? icon : state) };
	});
	const summary = { textContent: "" };
	const summaryIcon = { textContent: "" };
	const panel = {
		dataset: { minLength: String(minLength), maxLength: String(maxLength) },
		querySelectorAll: () => items,
		querySelector: (selector) => (selector === "[data-req-summary]" ? summary : summaryIcon),
	};
	const copy = { hidden: true };
	const generate = { focused: false, focus() { this.focused = true; } };
	const input = { value, dataset: {}, closest: () => field, dispatchEvent() {} };
	const field = {
		querySelector: (selector) => ({
			"[data-password-requirements]": panel, input, "[data-password-copy]": copy, "[data-password-generate]": generate,
		})[selector],
	};
	const document = {
		activeElement: null,
		addEventListener: (type, handler) => ((listeners[type] ??= []).push(handler)),
		querySelectorAll: (selector) => (selector.includes("password-field=\"new\"") ? [field] : []),
		getElementById: () => input,
	};
	const window = { document, crypto: webcrypto, setTimeout, clearTimeout };
	vm.runInNewContext(SOURCE, { window, Array, Number, Set, String, Uint8Array, Event: class {} });
	const type = (isTrusted) => listeners.input.forEach((handler) => handler({ target: input, isTrusted }));
	const click = (target) => listeners.click.forEach((handler) => handler({ target }));
	return { items, summary, summaryIcon, input, copy, generate, document, type, click, panel, field };
}
const met = (value, options) => Object.fromEntries(harness(value, options).items.map((item) => [item.dataset.req, item.dataset.state]));
test("a common password and an over-long password are shown as not met", () => {
	assert.equal(met("Password1!").common, "invalid");
	assert.equal(met("Tr1cky-Pass!").common, "valid");
	assert.equal(met(`Aa1!${"x".repeat(253)}`).length, "invalid");
	assert.equal(met("Aa1!xxxx").length, "valid");
});
test("the minimum length comes from the field", () => {
	assert.equal(met("Aa1!xxxx", { minLength: 12 }).length, "invalid");
	assert.equal(met("Aa1!xxxxxxxx", { minLength: 12 }).length, "valid");
});
test("a missing character class is idle while three of four are present", () => {
	const states = met("Tr1cky-Pass!x");
	assert.equal(states.strength, "valid");
	const lowerOnly = met("abcdefghij");
	assert.equal(lowerOnly.strength, "invalid");
	assert.equal(lowerOnly.upper, "invalid");
	const three = met("Abcdefgh1");
	assert.equal(three.strength, "valid");
	assert.equal(three.special, "idle");
});
test("the summary reads by text and icon, empty then partial then complete", () => {
	const empty = harness("");
	empty.type(true);
	assert.equal(empty.summary.textContent, "Password requirements");
	assert.equal(empty.summaryIcon.textContent, "info");
	const partial = harness("abc");
	assert.equal(partial.summary.textContent, "1 of 3 requirements met");
	assert.equal(partial.summaryIcon.textContent, "cancel");
	const full = harness("Tr1cky-Pass!");
	assert.equal(full.summary.textContent, "All requirements met");
	assert.equal(full.summaryIcon.textContent, "check_circle");
});
test("Copy appears after Generate and disappears on real typing, handing focus to Generate", () => {
	const page = harness("");
	const button = { closest: (selector) => (selector === "[data-password-generate]" ? { dataset: { passwordGenerate: "x" }, closest: () => page.field } : null) };
	page.click(button);
	assert.equal(page.copy.hidden, false);
	assert.equal(page.input.dataset.passwordGenerated, "true");
	page.type(false);
	assert.equal(page.copy.hidden, false);
	page.document.activeElement = page.copy;
	page.type(true);
	assert.equal(page.copy.hidden, true);
	assert.equal(page.input.dataset.passwordGenerated, undefined);
	assert.equal(page.generate.focused, true);
});
