//
// tests/js/worker-limit.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Contract of workerLimit() in tests/layout/browser/support.mjs: it reads its environment at import time, so each case imports it in a child process.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { availableParallelism } from "node:os";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
const SUPPORT = fileURLToPath(new URL("../layout/browser/support.mjs", import.meta.url));
const CLEAN = ["CI", "DMS_MANAGER_SUITE", "DMS_MANAGER_WORKERS", "DMS_MANAGER_TEST_WORKERS", "DMS_MANAGER_RUN_LIMITED", "DMS_MANAGER_CI_WORKERS"];
function limit(env) {
	const base = Object.fromEntries(Object.entries(process.env).filter(([name]) => !CLEAN.includes(name)));
	const script = `import(${JSON.stringify(SUPPORT)}).then((m) => console.log(m.workerLimit()))`;
	const run = spawnSync(process.execPath, ["-e", script], { env: { ...base, ...env }, encoding: "utf8" });
	return { status: run.status, out: run.stdout.trim(), err: run.stderr };
}
test("one worker outside an isolated suite, whatever the budget says", () => {
	assert.equal(limit({}).out, "1");
	assert.equal(limit({ DMS_MANAGER_SUITE: "functional", DMS_MANAGER_TEST_WORKERS: "4", DMS_MANAGER_RUN_LIMITED: "1" }).out, "1");
	assert.equal(limit({ DMS_MANAGER_SUITE: "functional", CI: "1" }).out, "1");
});
test("an isolated suite uses the measured worker count only under the limiter wrapper", () => {
	const responsive = { DMS_MANAGER_SUITE: "responsive", DMS_MANAGER_TEST_WORKERS: "3" };
	assert.equal(limit({ ...responsive, DMS_MANAGER_RUN_LIMITED: "1" }).out, "3");
	assert.equal(limit(responsive).out, "1");
	assert.equal(limit({ ...responsive, DMS_MANAGER_RUN_LIMITED: "1", DMS_MANAGER_TEST_WORKERS: "x" }).out, "1");
});
test("on CI an isolated suite is capped by DMS_MANAGER_CI_WORKERS and the machine", () => {
	const cap = Math.min(2, availableParallelism());
	assert.equal(limit({ DMS_MANAGER_SUITE: "responsive", CI: "1", DMS_MANAGER_CI_WORKERS: "2" }).out, String(cap));
	assert.notEqual(limit({ DMS_MANAGER_SUITE: "responsive", CI: "1", DMS_MANAGER_CI_WORKERS: "0" }).status, 0);
});
test("a pinned worker count is validated", () => {
	assert.equal(limit({ DMS_MANAGER_WORKERS: "1" }).out, "1");
	assert.equal(limit({ DMS_MANAGER_SUITE: "responsive", DMS_MANAGER_WORKERS: "2" }).out, "2");
	for (const pinned of ["0", "-1", "1.5", "abc"]) {
		const run = limit({ DMS_MANAGER_SUITE: "responsive", DMS_MANAGER_WORKERS: pinned });
		assert.notEqual(run.status, 0, pinned);
		assert.match(run.err, /DMS_MANAGER_WORKERS must be a positive integer/);
	}
	const unisolated = limit({ DMS_MANAGER_WORKERS: "2" });
	assert.notEqual(unisolated.status, 0);
	assert.match(unisolated.err, /needs DMS_MANAGER_SUITE of an isolated suite/);
});
