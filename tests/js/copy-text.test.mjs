//
// tests/js/copy-text.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
const SOURCE = readFileSync(new URL("../../app/static/js/copy-text.js", import.meta.url), "utf8");
function load(clipboard) {
	const button = { hidden: true };
	const hint = { hidden: false };
	const doc = {
		querySelectorAll: (selector) => (selector === "[data-copy-text][hidden]" ? [button] : selector === "[data-copy-fallback]" ? [hint] : []),
		addEventListener() {},
	};
	vm.runInContext(SOURCE, vm.createContext({ window: { document: doc, navigator: { clipboard } } }));
	return { button, hint };
}
test("the copy buttons appear and the manual-copy hint goes away when the Clipboard API exists", () => {
	const { button, hint } = load({ writeText: () => Promise.resolve() });
	assert.equal(button.hidden, false);
	assert.equal(hint.hidden, true);
});
test("without the Clipboard API the buttons stay hidden and the manual-copy hint stays visible", () => {
	const { button, hint } = load(undefined);
	assert.equal(button.hidden, true);
	assert.equal(hint.hidden, false);
});
