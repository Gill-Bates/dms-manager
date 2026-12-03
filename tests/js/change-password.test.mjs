//
// tests/js/change-password.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the requirement checklist in app/static/js/change-password.js: it mirrors the server rules it can know.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/change-password.js", import.meta.url), "utf8");
const KEYS = ["length", "upper", "lower", "digit", "special", "strength", "common"];

function states(value) {
	const listeners = {};
	const items = KEYS.map((key) => {
		const icon = { textContent: "" };
		const state = { textContent: "" };
		return { dataset: { req: key }, icon, state, querySelector: (selector) => (selector === ".material-icons" ? icon : state) };
	});
	const input = { value, removeAttribute() {}, closest: () => form };
	const strength = { dataset: {} };
	const nodes = {
		"#new_password": input,
		"#confirm_password": { value: "", removeAttribute() {}, setAttribute() {} },
		"#confirm_password-error": { textContent: "", hidden: true },
		"#new_password-strength": strength,
		"#new_password-requirements": { querySelectorAll: () => items },
		"#new_password-error": { hidden: false },
	};
	const form = { querySelector: (selector) => nodes[selector] };
	const document = { addEventListener: (type, handler) => (listeners[type] = handler) };
	vm.runInNewContext(SOURCE, { document });
	listeners.input({ target: input });
	return { items, level: strength.dataset.level };
}

test("a common password and an over-long password are shown as not met", () => {
	const met = (value) => Object.fromEntries(states(value).items.map((item) => [item.dataset.req, item.dataset.state]));
	assert.equal(met("Password1!").common, "invalid");
	assert.equal(met("Tr1cky-Pass!").common, "valid");
	assert.equal(met(`Aa1!${"x".repeat(253)}`).length, "invalid");
	assert.equal(met("Aa1!xxxx").length, "valid");
});
