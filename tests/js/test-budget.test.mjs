//
// tests/js/test-budget.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of the budget calculation in tools/test-budget.mjs with pinned machine figures.
import assert from "node:assert/strict";
import { test } from "node:test";
import { computeBudget } from "../../tools/test-budget.mjs";

const pinned = (overrides) => ({ cores: 16, ramMb: 65536, load1: 0, ...overrides });

test("budget follows the pinned cores and RAM", () => {
	const budget = computeBudget(pinned(), {});
	assert.deepEqual([budget.budgetCores, budget.coresPerRun, budget.slots], [8, 4, 2]);
	assert.equal(budget.playwrightWorkers, 4);
	assert.equal(computeBudget(pinned({ ramMb: 3072 }), {}).playwrightWorkers, 2);
});

test("every figure is at least 1 on the smallest machine", () => {
	const budget = computeBudget(pinned({ cores: 1, ramMb: 1, load1: 5 }), {});
	for (const key of ["budgetCores", "coresPerRun", "slots", "runCores", "playwrightWorkers", "pytestWorkers", "nodeConcurrency"]) {
		assert.equal(budget[key], 1, key);
	}
});

test("an invalid override is rejected with the variable name", () => {
	assert.throws(() => computeBudget(pinned(), { DMS_MANAGER_TEST_SLOTS: "0" }), /DMS_MANAGER_TEST_SLOTS/);
});
