//
// tests/js/dashboard-layout.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the arrangement logic in app/static/js/dashboard-layout.js; the vectors mirror tests/web/test_dashboard.py.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/dashboard-layout.js", import.meta.url), "utf8");
const context = vm.createContext({});
vm.runInContext(SOURCE, context);
const { flow, move, GRID_COLUMNS } = context.DmsDashboardLayout;

test("the flow wraps at 12 columns and hidden tiles take no space", () => {
	const placed = flow([
		{ id: "a", w: 8, h: 2 },
		{ id: "b", w: 4, h: 1 },
		{ id: "c", w: 6, h: 1, hidden: true },
		{ id: "d", w: 4, h: 1 },
	]);
	assert.deepEqual(placed.map((item) => [item.id, item.x, item.y]), [["a", 0, 0], ["b", 8, 0], ["c", 0, 2], ["d", 0, 2]]);
	assert.equal(placed[2].hidden, true);
});

test("no placement leaves the grid", () => {
	const placed = flow([{ id: "a", w: 5, h: 1 }, { id: "b", w: 5, h: 1 }, { id: "c", w: 5, h: 1 }]);
	for (const item of placed) {
		assert.ok(item.x + item.w <= GRID_COLUMNS);
	}
});

test("move swaps a tile with its neighbour and stops at both ends", () => {
	const entries = [{ id: "a" }, { id: "b" }, { id: "c" }];
	assert.deepEqual(move(entries, "b", "up").map((item) => item.id), ["b", "a", "c"]);
	assert.deepEqual(move(entries, "b", "down").map((item) => item.id), ["a", "c", "b"]);
	assert.deepEqual(move(entries, "a", "up").map((item) => item.id), ["a", "b", "c"]);
	assert.deepEqual(move(entries, "c", "down").map((item) => item.id), ["a", "b", "c"]);
	assert.deepEqual(move(entries, "x", "up").map((item) => item.id), ["a", "b", "c"]);
});

test("move does not change its input", () => {
	const entries = [{ id: "a" }, { id: "b" }];
	move(entries, "a", "down");
	assert.deepEqual(entries.map((item) => item.id), ["a", "b"]);
});
