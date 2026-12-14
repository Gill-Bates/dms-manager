//
// tests/js/backup-restore.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//
// The restore button of a backup dialog stays disabled until password, confirmation and, for an upload, a file within the limit are given.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/backup-restore.js", import.meta.url), "utf8");

function load({ upload = false, limit = 100 } = {}) {
	const listeners = {};
	const password = { value: "" };
	const confirmed = { checked: false };
	const file = { files: [], dataset: { maxBytes: String(limit) } };
	const button = { disabled: true };
	const form = {
		querySelector: (selector) => ({
			'input[name="reauth_password"]': password,
			'input[name="confirmed"]': confirmed,
			'input[type="file"]': upload ? file : null,
			"[data-restore-submit]": button,
		})[selector] ?? null,
	};
	const doc = { addEventListener: (type, handler) => { listeners[type] = handler; } };
	vm.runInContext(SOURCE, vm.createContext({ document: doc, window: { setTimeout: (callback) => callback() } }));
	const fire = (type = "input") => listeners[type]({ target: { closest: (selector) => (selector === "[data-restore-form]" ? form : null) } });
	return { password, confirmed, file, button, fire };
}

test("a list restore needs the password and the confirmation", () => {
	const { password, confirmed, button, fire } = load();
	fire();
	assert.equal(button.disabled, true);
	password.value = "secret";
	fire();
	assert.equal(button.disabled, true);
	confirmed.checked = true;
	fire("change");
	assert.equal(button.disabled, false);
	password.value = "";
	fire();
	assert.equal(button.disabled, true);
});

test("an upload also needs a file that is not above the limit", () => {
	const { password, confirmed, file, button, fire } = load({ upload: true, limit: 100 });
	password.value = "secret";
	confirmed.checked = true;
	fire();
	assert.equal(button.disabled, true);
	file.files = [{ size: 101 }];
	fire("change");
	assert.equal(button.disabled, true);
	file.files = [{ size: 100 }];
	fire("change");
	assert.equal(button.disabled, false);
});
