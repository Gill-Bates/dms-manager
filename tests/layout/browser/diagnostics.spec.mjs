//
// tests/layout/browser/diagnostics.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The shared fixture must catch each error class. Each test asserts the count and kind of what was recorded
// before `diagnostics.drain()` hands the findings over, so an additional unexpected problem fails the test.
import { expect, test } from "./fixtures.mjs";

/**
 * Waits for the required problems, asserts that every recorded one is expected and each kind stays within its count, then drains them.
 * An expectation is `[pattern, min, max]`; `max` defaults to `min`.
 */
async function expectRecorded(diagnostics, expected) {
	const required = expected.reduce((sum, [, min = 1]) => sum + min, 0);
	await expect.poll(() => diagnostics.problems.length).toBeGreaterThanOrEqual(required);
	const recorded = [...diagnostics.problems];
	const unexpected = recorded.filter((problem) => !expected.some(([pattern]) => pattern.test(problem)));
	expect(unexpected, `unexpected problems among: ${recorded.join(" | ")}`).toEqual([]);
	for (const [pattern, min = 1, max = min] of expected) {
		const count = recorded.filter((problem) => pattern.test(problem)).length;
		expect(count, `${pattern} in: ${recorded.join(" | ")}`).toBeGreaterThanOrEqual(min);
		expect(count, `${pattern} in: ${recorded.join(" | ")}`).toBeLessThanOrEqual(max);
	}
	diagnostics.drain();
}
test.beforeEach(async ({ page }) => {
	await page.goto("/ui/login");
});

test("an uncaught JavaScript error is recorded", async ({ page, diagnostics }) => {
	await page.evaluate(() => setTimeout(() => { throw new Error("provoked page error"); }, 0));
	await expectRecorded(diagnostics, [[/^pageerror: provoked page error$/]]);
});

test("a console error is recorded", async ({ page, diagnostics }) => {
	await page.evaluate(() => console.error("provoked console error"));
	await expectRecorded(diagnostics, [[/^console: provoked console error$/]]);
});

test("a CSP violation is recorded", async ({ page, diagnostics }) => {
	await page.evaluate(() => {
		const script = document.createElement("script");
		script.textContent = "window.__inline = true;";
		document.head.append(script);
	});
	// The page sends an enforced and a report-only policy, so the violation is reported twice; an engine may log each of them to the console.
	await expectRecorded(diagnostics, [[/^csp: script-src-elem inline$/, 2], [/^console: .*(Content[- ]Security[- ]Policy|Refused to)/i, 0, 2]]);
});

test("an unexpected server error is recorded", async ({ page, diagnostics }) => {
	await page.route("**/provoked-5xx", (route) => route.fulfill({ status: 503, body: "down" }));
	await page.evaluate(() => fetch("/provoked-5xx"));
	await expectRecorded(diagnostics, [[/^http 503: GET \S+\/provoked-5xx$/]]);
});

test("an unexpected client error is recorded", async ({ page, diagnostics }) => {
	await page.route("**/provoked-4xx", (route) => route.fulfill({ status: 404, body: "none" }));
	await page.evaluate(() => fetch("/provoked-4xx"));
	await expectRecorded(diagnostics, [[/^http 404: GET \S+\/provoked-4xx$/]]);
});

test("a failed request is recorded", async ({ page, diagnostics }) => {
	await page.route("**/provoked-failure", (route) => route.abort());
	await page.evaluate(() => fetch("/provoked-failure").catch(() => undefined));
	await expectRecorded(diagnostics, [[/^request failed: GET \S+\/provoked-failure \(/]]);
});

test("a declared negative case is not recorded, a different status still is", async ({ page, allow, diagnostics }) => {
	allow.status(404, "/declared-4xx");
	await page.route("**/declared-4xx", (route) => route.fulfill({ status: 404, body: "none" }));
	await page.route("**/other-4xx", (route) => route.fulfill({ status: 404, body: "none" }));
	await page.evaluate(() => Promise.all([fetch("/declared-4xx"), fetch("/other-4xx")]));
	await expectRecorded(diagnostics, [[/^http 404: GET \S+\/other-4xx$/]]);
});

test("a declaration needs a concrete URL part", async ({ allow }) => {
	expect(() => allow.status(404, "")).toThrow("non-empty URL part");
	expect(() => allow.requestFailure(undefined)).toThrow("non-empty URL part");
});
