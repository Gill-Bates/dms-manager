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
const { flow, flowGroups, firstFree, GRID_COLUMNS } = context.DmsDashboardLayout;

test("an added tile takes the first free spot instead of its stored position far below", () => {
	assert.deepEqual({ ...firstFree([], 3, 1) }, { x: 0, y: 0 });
	const placed = [{ x: 0, y: 0, w: 8, h: 2 }];
	assert.deepEqual({ ...firstFree(placed, 4, 1) }, { x: 8, y: 0 });
	assert.deepEqual({ ...firstFree(placed, 6, 1) }, { x: 0, y: 2 });
	assert.deepEqual({ ...firstFree([{ x: 0, y: 0, w: 12, h: 1 }, { x: 0, y: 1, w: 4, h: 1 }], 8, 1) }, { x: 4, y: 1 });
});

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

test("an empty entry list gives an empty placement", () => {
	assert.equal(flow([]).length, 0);
});

test("tiles that exactly fill a row stay together and the next row starts below the tallest tile", () => {
	const placed = flow([
		{ id: "a", w: 6, h: 1 },
		{ id: "b", w: 6, h: 3 },
		{ id: "c", w: 12, h: 2 },
		{ id: "d", w: 1, h: 1 },
	]);
	assert.deepEqual(placed.map((item) => [item.id, item.x, item.y]), [["a", 0, 0], ["b", 6, 0], ["c", 0, 3], ["d", 0, 5]]);
});

test("a hidden tile does not raise the height of its row", () => {
	const placed = flow([
		{ id: "a", w: 6, h: 1 },
		{ id: "b", w: 6, h: 5, hidden: true },
		{ id: "c", w: 12, h: 1 },
	]);
	assert.equal(placed[2].y, 1);
});

test("hero rows and dashboard tiles flow independently", () => {
	const placed = flowGroups(
		[{ id: "hero-a", w: 6, h: 1 }, { id: "hero-b", w: 6, h: 1 }],
		[{ id: "tile-a", w: 6, h: 2 }, { id: "tile-b", w: 6, h: 1 }],
	);
	assert.deepEqual(JSON.parse(JSON.stringify(placed.map(({ id, x, y }) => [id, x, y]))), [
		["hero-a", 0, 0], ["hero-b", 6, 0], ["tile-a", 0, 0], ["tile-b", 6, 0],
	]);
});

// The arrangement of a saved layout runs in the module's browser code; a DOM and GridStack stub observes the final grid positions.
const MAX_TILE_ROWS = 4;
const DEFAULT_PLACEMENT = {
	a: { x: 0, y: 0, w: 6, h: 2 },
	b: { x: 6, y: 0, w: 6, h: 2 },
	c: { x: 0, y: 2, w: 12, h: 1 },
};

function arrange(saved) {
	const noop = () => undefined;
	const slots = Object.entries(DEFAULT_PLACEMENT).map(([id, fallback]) => {
		const entry = saved[id] ?? fallback;
		const attributes = { "gs-x": entry.x, "gs-y": entry.y, "gs-w": entry.w, "gs-h": entry.h };
		return {
			dataset: {
				tileSlot: id,
				defaultX: String(fallback.x),
				defaultY: String(fallback.y),
				defaultW: String(fallback.w),
				defaultH: String(fallback.h),
				defaultHidden: "false",
			},
			hidden: false,
			gridstackNode: undefined,
			getAttribute: (name) => String(attributes[name]),
			hasAttribute: (name) => name === "hidden" && Boolean(entry.hidden),
		};
	});
	const control = () => ({ hidden: false, addEventListener: noop, focus: noop, querySelector: () => ({ hidden: false }) });
	const elements = {
		"dashboard-grid": {
			dataset: { maxTileRows: String(MAX_TILE_ROWS) },
			classList: { add: noop, remove: noop, toggle: noop },
			clientWidth: 1200,
			append: noop,
			querySelectorAll: (selector) => (selector.startsWith(":scope") ? slots : []),
		},
		"arrange-form": { dataset: {}, firstElementChild: null, querySelectorAll: () => [], addEventListener: noop },
	};
	const grid = {
		batchUpdate: noop,
		enableMove: noop,
		enableResize: noop,
		on: noop,
		update(slot, position) {
			slot.gridstackNode = { x: position.x, y: position.y, w: position.w, h: position.h };
		},
		makeWidget(slot, position) {
			this.update(slot, position);
		},
		removeWidget(slot) {
			slot.gridstackNode = undefined;
		},
	};
	const sandbox = vm.createContext({
		document: {
			body: {},
			getElementById: (id) => elements[id] ?? control(),
			querySelector: control,
			addEventListener: noop,
			// A zero width stands for unresolved custom properties, so the module uses its fallback geometry.
			createElement: () => ({ style: { setProperty: noop }, getBoundingClientRect: () => ({ width: 0 }), remove: noop }),
		},
		GridStack: { init: () => grid },
		requestAnimationFrame: () => 1,
		addEventListener: noop,
		MutationObserver: class { observe() { return undefined; } },
	});
	vm.runInContext(SOURCE, sandbox);
	return Object.fromEntries(slots.map((slot) => [slot.dataset.tileSlot, slot.hidden ? "hidden" : slot.gridstackNode]));
}

test("a valid saved layout is applied unchanged, including the inclusive bounds", () => {
	const touching = { a: { x: 0, y: 0, w: 4, h: 1 }, b: { x: 4, y: 0, w: 4, h: 1 }, c: { x: 8, y: 0, w: 4, h: 1 } };
	assert.deepEqual(arrange(touching), touching);
	const largest = { a: { x: 0, y: 0, w: 12, h: MAX_TILE_ROWS }, b: { x: 0, y: 4, w: 12, h: 1 }, c: { x: 0, y: 5, w: 1, h: 1 } };
	assert.deepEqual(arrange(largest), largest);
});

for (const [reason, invalid] of [
	["a negative x", { x: -1, y: 0, w: 4, h: 1 }],
	["a negative y", { x: 0, y: -1, w: 4, h: 1 }],
	["a width wider than the grid", { x: 0, y: 0, w: 13, h: 1 }],
	["a width of zero", { x: 0, y: 0, w: 0, h: 1 }],
	["a height taller than the row limit", { x: 0, y: 0, w: 4, h: MAX_TILE_ROWS + 1 }],
	["a height of zero", { x: 0, y: 0, w: 4, h: 0 }],
	["a fractional coordinate", { x: 0.5, y: 0, w: 4, h: 1 }],
	["a coordinate that is not a number", { x: 0, y: Number.NaN, w: 4, h: 1 }],
]) {
	test(`a saved tile with ${reason} falls back to its default while valid tiles are kept`, () => {
		const kept = { b: { x: 6, y: 0, w: 3, h: 1 }, c: { x: 0, y: 2, w: 12, h: 1 } };
		assert.deepEqual(arrange({ a: invalid, ...kept }), { a: DEFAULT_PLACEMENT.a, ...kept });
	});
}

test("overlapping tiles are pushed below the tiles they overlap, cascading in reading order", () => {
	const placed = arrange({ a: { x: 0, y: 0, w: 6, h: 2 }, b: { x: 3, y: 1, w: 6, h: 2 }, c: { x: 0, y: 3, w: 12, h: 1 } });
	assert.deepEqual(placed, { a: { x: 0, y: 0, w: 6, h: 2 }, b: { x: 3, y: 2, w: 6, h: 2 }, c: { x: 0, y: 4, w: 12, h: 1 } });
});

test("tiles at the same position are stacked in registry order", () => {
	const same = { x: 0, y: 0, w: 12, h: 1 };
	const placed = arrange({ a: same, b: same, c: same });
	assert.deepEqual(placed, { a: same, b: { ...same, y: 1 }, c: { ...same, y: 2 } });
});

test("a hidden tile leaves the grid and takes no part in the overlap resolution", () => {
	const row = { x: 0, y: 0, w: 12, h: 1 };
	const placed = arrange({ a: row, b: { ...row, hidden: true }, c: { ...row, y: 1 } });
	assert.deepEqual(placed, { a: row, b: "hidden", c: { ...row, y: 1 } });
});
