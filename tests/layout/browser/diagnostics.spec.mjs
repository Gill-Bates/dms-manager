//
// tests/layout/browser/diagnostics.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The shared fixture must catch each error class. Each test asserts the count and kind of what was recorded
// before `diagnostics.drain()` hands the findings over, so an additional unexpected problem fails the test.
import { REFUSED_STREAM_CONSOLE, expect, test } from "./fixtures.mjs";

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

test("an aborted event-stream request follows only the Firefox close exception", async ({ page, diagnostics, browserName }) => {
	await page.route("**/ui/events?probe=abort", (route) => route.abort("aborted"));
	await page.evaluate(() => fetch("/ui/events?probe=abort").catch(() => undefined));
	if (browserName === "firefox") {
		expect(diagnostics.problems).toEqual([]);
		diagnostics.drain();
	} else {
		await expectRecorded(diagnostics, [[/^request failed: GET \S+\/ui\/events\?probe=abort \(/]]);
	}
});

test("an aborted favicon request is recorded", async ({ page, diagnostics }) => {
	await page.route("**/static/img/favicon.svg?probe=abort", (route) => route.abort("aborted"));
	await page.evaluate(() => fetch("/static/img/favicon.svg?probe=abort").catch(() => undefined));
	await expectRecorded(diagnostics, [[/^request failed: GET \S+\/static\/img\/favicon\.svg\?probe=abort \(/]]);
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
	expect(() => allow.console(REFUSED_STREAM_CONSOLE, "")).toThrow("non-empty URL part");
	expect(() => allow.console("can\u2019t establish", "/ui/events")).toThrow("must be a RegExp");
});
test("the refused-stream console allowance hides only that message inside its window", async ({ page, allow, diagnostics }) => {
	const origin = new URL(page.url()).origin;
	const refused = (path) => `[JavaScript Error: "Firefox can\u2019t establish a connection to the server at ${origin}${path}." {file: "${origin}/static/js/live.js" line: 168}]`;
	const log = (text) => page.evaluate((message) => console.error(message), text);
	await log(refused("/ui/events"));
	await expectRecorded(diagnostics, [[/^console: \[JavaScript Error: "Firefox can\u2019t establish .*\/ui\/events\." /]]);
	const window = allow.console(REFUSED_STREAM_CONSOLE, "/ui/events");
	await page.route("**/provoked-5xx", (route) => route.fulfill({ status: 500, body: "down" }));
	await page.route("**/provoked-failure", (route) => route.abort());
	await log(refused("/ui/events"));
	await log(refused("/ui/logs/tail"));
	await log("provoked console error");
	await page.evaluate(() => Promise.all([fetch("/provoked-5xx"), fetch("/provoked-failure").catch(() => undefined)]));
	await expectRecorded(diagnostics, [
		[/^console: \[JavaScript Error: "Firefox can\u2019t establish .*\/ui\/logs\/tail\." /],
		[/^console: provoked console error$/],
		[/^http 500: GET \S+\/provoked-5xx$/],
		[/^request failed: GET \S+\/provoked-failure \(/],
	]);
	window.end();
	await log(refused("/ui/events"));
	await expectRecorded(diagnostics, [[/^console: \[JavaScript Error: "Firefox can\u2019t establish .*\/ui\/events\." /]]);
});
test("a live-tail fetch aborted by a navigation is not recorded, any other failure at its path still is", async ({ page, diagnostics }) => {
	const failures = [];
	page.on("requestfailed", (request) => failures.push(request.url()));
	await page.route("**/ui/logs/tail?probe=hang", () => {});
	await page.route("**/ui/logs/tail?probe=error", (route) => route.fulfill({ status: 500, body: "down" }));
	await page.route("**/ui/logs/tail?probe=timeout", (route) => route.abort("timedout"));
	await page.evaluate(() => {
		for (const probe of ["error", "timeout"]) fetch(`/ui/logs/tail?probe=${probe}`).catch(() => undefined);
	});
	await expectRecorded(diagnostics, [[/^http 500: GET \S+\/ui\/logs\/tail\?probe=error$/], [/^request failed: GET \S+\/ui\/logs\/tail\?probe=timeout \(/]]);
	await page.evaluate(() => {
		fetch("/ui/logs/tail?probe=hang").catch(() => undefined);
	});
	await page.goto("/ui/login");
	await expect.poll(() => failures.filter((url) => url.endsWith("probe=hang")).length).toBe(1);
	expect(diagnostics.pending).toEqual([]);
	expect(diagnostics.problems).toEqual([]);
});
test("a live-tail fetch aborted without any navigation is still reported", async ({ page, diagnostics }) => {
	await page.route("**/ui/logs/tail?probe=abort", (route) => route.abort("aborted"));
	await page.evaluate(() => fetch("/ui/logs/tail?probe=abort").catch(() => undefined));
	// An engine reports the injected abort as a plain failure at once or as an abort that waits for a navigation until teardown.
	await expect.poll(() => diagnostics.pending.length + diagnostics.problems.length).toBe(1);
	const reported = [...diagnostics.pending.map((entry) => entry.problem), ...diagnostics.problems];
	expect(reported[0]).toMatch(/^request failed: GET \S+\/ui\/logs\/tail\?probe=abort \(/);
	diagnostics.pending.splice(0);
	diagnostics.drain();
});
