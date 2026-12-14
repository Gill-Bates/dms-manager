//
// tests/layout/browser/diagnostics.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The shared fixture must catch each error class. Each test asserts the count and kind of what was recorded
// before `diagnostics.drain()` hands the findings over, so an additional unexpected problem fails the test.
import { REFUSED_STREAM_CONSOLE, diagnosticsTest, expect, test } from "./fixtures.mjs";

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

// Order-dependent by design (one worker per engine): the second test sees what the first one left behind.
test.describe.serial("request budgets", () => {
	test("a test may use up the CSP report budget", async ({ request }) => {
		const report = { "csp-report": { "violated-directive": "script-src-elem", "blocked-uri": "inline", "document-uri": "http://127.0.0.1/ui/login" } };
		const statuses = [];
		for (let sent = 0; sent < 31; sent += 1) statuses.push((await request.post("/csp-report", { headers: { "Content-Type": "application/csp-report" }, data: JSON.stringify(report) })).status());
		expect(statuses.at(-1), "the 31st report within a minute is refused").toBe(429);
	});
	test("the next test starts with a fresh CSP report budget", async ({ request }) => {
		const answer = await request.post("/csp-report", { headers: { "Content-Type": "application/csp-report" }, data: "{}" });
		expect(answer.status()).toBe(204);
	});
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
		// A stream abort without a following navigation is still reported; the engine may hold it until teardown.
		await expect.poll(() => diagnostics.pending.length + diagnostics.problems.length).toBe(1);
		const reported = [...diagnostics.pending.map((entry) => entry.problem), ...diagnostics.problems];
		expect(reported[0]).toMatch(/^request failed: GET \S+\/ui\/events\?probe=abort \(/);
		diagnostics.pending.splice(0);
		diagnostics.drain();
	}
});

test("an aborted event-stream request that allow.requestFailure names is not reported", async ({ page, diagnostics, allow }) => {
	allow.requestFailure("/ui/events?probe=allowed-abort");
	await page.route("**/ui/events?probe=allowed-abort", (route) => route.abort("aborted"));
	const failed = page.waitForEvent("requestfailed");
	await page.evaluate(() => fetch("/ui/events?probe=allowed-abort").catch(() => undefined));
	await failed;
	expect([...diagnostics.pending.map((entry) => entry.problem), ...diagnostics.problems]).toEqual([]);
});
test("a WebKit stream abort is tolerated only when that request was open at persisted pagehide", async ({ page, diagnostics, browserName }) => {
	test.skip(browserName !== "webkit", "This checks WebKit's Load request cancelled diagnostic.");
	const initialFailed = new Promise((resolve) => {
		page.on("requestfailed", (request) => {
			const url = new URL(request.url());
			if (url.pathname === "/ui/events" && !url.search) resolve(request);
		});
	});
	const initialRequest = page.waitForRequest((request) => new URL(request.url()).pathname === "/ui/events");
	await page.goto("/ui/domains");
	await initialRequest;
	const observedAt = Date.now();
	const pagehideTime = await page.evaluate(async () => {
		const event = new PageTransitionEvent("pagehide", { persisted: true });
		const timestamp = event.timeStamp >= performance.timeOrigin ? event.timeStamp : performance.timeOrigin + event.timeStamp;
		window.dispatchEvent(event);
		await window.__dmsPagehideHandled;
		return timestamp;
	});
	expect(observedAt).toBeLessThanOrEqual(pagehideTime);
	await initialFailed;
	expect(diagnostics.problems).toEqual([]);

	const lateRequestPromise = page.waitForRequest((request) => new URL(request.url()).searchParams.get("probe") === "after-pagehide");
	const lateFailed = new Promise((resolve) => {
		page.on("requestfailed", (request) => {
			if (new URL(request.url()).searchParams.get("probe") === "after-pagehide") resolve(request);
		});
	});
	const recorded = () => [...diagnostics.pending.map((entry) => entry.problem), ...diagnostics.problems];
	await page.evaluate(() => {
		window.__lateStreamController = new AbortController();
		fetch("/ui/events?probe=after-pagehide", { signal: window.__lateStreamController.signal }).catch(() => undefined);
	});
	await lateRequestPromise;
	expect(Date.now()).toBeGreaterThan(pagehideTime);
	await page.evaluate(() => window.__lateStreamController.abort());
	const failed = await lateFailed;
	expect(failed.failure()?.errorText).toBe("Load request cancelled");
	await expect.poll(() => recorded().length).toBe(1);
	expect(recorded()).toEqual([`request failed: GET ${failed.url()} (Load request cancelled)`]);
	diagnostics.pending.splice(0);
	diagnostics.drain();

	const earlierRequest = page.waitForRequest((request) => new URL(request.url()).searchParams.get("probe") === "before-pagehide");
	const earlierFailed = new Promise((resolve) => {
		page.on("requestfailed", (request) => {
			if (new URL(request.url()).searchParams.get("probe") === "before-pagehide") resolve(request);
		});
	});
	await page.evaluate(() => {
		window.__earlierStreamController = new AbortController();
		fetch("/ui/events?probe=before-pagehide", { signal: window.__earlierStreamController.signal }).catch(() => undefined);
	});
	await earlierRequest;
	await page.evaluate(() => window.__earlierStreamController.abort());
	const failedBeforePagehide = await earlierFailed;
	expect(failedBeforePagehide.failure()?.errorText).toBe("Load request cancelled");
	await expect.poll(() => recorded().length).toBe(1);
	await page.evaluate(async () => {
		window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true }));
		await window.__dmsPagehideHandled;
	});
	expect(recorded()).toEqual([`request failed: GET ${failedBeforePagehide.url()} (Load request cancelled)`]);
	diagnostics.pending.splice(0);
	diagnostics.drain();
});

test("an aborted favicon request without a navigation is recorded", async ({ page, diagnostics }) => {
	await page.route("**/static/img/favicon.svg?probe=abort", (route) => route.abort("aborted"));
	await page.evaluate(() => fetch("/static/img/favicon.svg?probe=abort").catch(() => undefined));
	await expect.poll(() => diagnostics.pending.length + diagnostics.problems.length).toBe(1);
	const reported = [...diagnostics.pending.map((entry) => entry.problem), ...diagnostics.problems];
	expect(reported[0]).toMatch(/^request failed: GET \S+\/static\/img\/favicon\.svg\?probe=abort \(/);
	diagnostics.pending.splice(0);
	diagnostics.drain();
});

test("a declared negative case is not recorded, a different status still is", async ({ page, allow, diagnostics }) => {
	allow.status(404, "/declared-4xx");
	await page.route("**/declared-4xx", (route) => route.fulfill({ status: 404, body: "none" }));
	await page.route("**/other-4xx", (route) => route.fulfill({ status: 404, body: "none" }));
	await page.evaluate(() => Promise.all([fetch("/declared-4xx"), fetch("/other-4xx")]));
	await expectRecorded(diagnostics, [[/^http 404: GET \S+\/other-4xx$/]]);
});

test("a declared status with a method and a count covers only that many responses of that method", async ({ page, allow, diagnostics }) => {
	allow.status(404, "/counted-4xx", { method: "POST", count: 1 });
	await page.route("**/counted-4xx", (route) => route.fulfill({ status: 404, body: "none" }));
	await page.evaluate(async () => {
		await fetch("/counted-4xx");
		await fetch("/counted-4xx", { method: "POST" });
		await fetch("/counted-4xx", { method: "POST" });
	});
	await expectRecorded(diagnostics, [[/^http 404: GET \S+\/counted-4xx$/], [/^http 404: POST \S+\/counted-4xx$/]]);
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
// An abort is tolerated only for a request that the navigation interrupted, not for one that failed on its own before an unrelated navigation.
test("a live-tail fetch aborted on its own stays reported when an unrelated request and navigation follow", async ({ page, diagnostics }) => {
	const failures = [];
	page.on("requestfailed", (request) => failures.push(request.url()));
	await page.route("**/ui/logs/tail?probe=own-abort", (route) => route.abort("aborted"));
	await page.evaluate(() => fetch("/ui/logs/tail?probe=own-abort").catch(() => undefined));
	await expect.poll(() => failures.filter((url) => url.endsWith("probe=own-abort")).length).toBe(1);
	await page.evaluate(() => fetch("/ui/login").then((response) => response.text()));
	await page.goto("/ui/login");
	const reported = [...diagnostics.pending.map((entry) => entry.problem), ...diagnostics.problems];
	expect(reported).toHaveLength(1);
	expect(reported[0]).toMatch(/^request failed: GET \S+\/ui\/logs\/tail\?probe=own-abort \(/);
	diagnostics.pending.splice(0);
	diagnostics.drain();
});
test("a live-tail fetch aborted on its own is reported at once by Chromium even when a navigation follows directly", async ({ page, diagnostics, browserName }) => {
	test.skip(browserName !== "chromium", "Firefox and WebKit may report a navigation abort before the navigation request.");
	const failures = [];
	page.on("requestfailed", (request) => failures.push(request.url()));
	await page.route("**/ui/logs/tail?probe=own-abort", (route) => route.abort("aborted"));
	await page.evaluate(() => fetch("/ui/logs/tail?probe=own-abort").catch(() => undefined));
	await expect.poll(() => failures.filter((url) => url.endsWith("probe=own-abort")).length).toBe(1);
	await page.goto("/ui/login");
	expect(diagnostics.pending).toEqual([]);
	expect(diagnostics.problems).toHaveLength(1);
	expect(diagnostics.problems[0]).toMatch(/^request failed: GET \S+\/ui\/logs\/tail\?probe=own-abort \(/);
	diagnostics.drain();
});

// DMS-EX-002: Chromium's stream abort is released only by a persisted pagehide that the request was in flight for.
test.describe("an aborted event stream", () => {
	test.skip(({ browserName }) => browserName !== "chromium", "the pagehide abort is Chromium's; Firefox follows DMS-EX-002 for NS_ERROR_ABORT");
	const open = async (page, probe) => {
		const started = page.waitForRequest((request) => request.url().endsWith(`/ui/events?probe=${probe}`));
		await page.evaluate((name) => {
			window[name] = new EventSource(`/ui/events?probe=${name}`);
			window.addEventListener("pagehide", (event) => event.persisted && window[name].close());
		}, probe);
		await started;
	};
	const aborted = (page, probe) => {
		const urls = [];
		page.on("requestfailed", (request) => urls.push(request.url()));
		return () => urls.filter((url) => url.endsWith(`probe=${probe}`)).length;
	};
	const persistedPagehide = (page) => page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true })));

	test("is not recorded after a persisted pagehide with the request in flight", async ({ page, diagnostics }) => {
		const failures = aborted(page, "hide");
		await open(page, "hide");
		await persistedPagehide(page);
		await expect.poll(failures).toBe(1);
		expect(diagnostics.pending).toEqual([]);
		expect(diagnostics.problems).toEqual([]);
	});

	test("is recorded when the stream is closed without a pagehide or a navigation", async ({ page, diagnostics }) => {
		const failures = aborted(page, "plain");
		await open(page, "plain");
		await page.evaluate(() => window.plain.close());
		await expect.poll(failures).toBe(1);
		await expect.poll(() => diagnostics.pending.length + diagnostics.problems.length).toBe(1);
		const reported = [...diagnostics.pending.map((entry) => entry.problem), ...diagnostics.problems];
		expect(reported[0]).toMatch(/^request failed: GET \S+\/ui\/events\?probe=plain \(net::ERR_ABORTED\)$/);
		diagnostics.pending.splice(0);
		diagnostics.drain();
	});

	test("a refused connection and an HTTP 503 are recorded", async ({ page, diagnostics }) => {
		await page.route("**/ui/events?probe=refused", (route) => route.abort("connectionrefused"));
		await page.route("**/ui/events?probe=unavailable", (route) => route.fulfill({ status: 503, body: "down" }));
		await page.evaluate(() => {
			for (const probe of ["refused", "unavailable"]) fetch(`/ui/events?probe=${probe}`).catch(() => undefined);
		});
		await expectRecorded(diagnostics, [[/^request failed: GET \S+\/ui\/events\?probe=refused \(net::ERR_CONNECTION_REFUSED\)$/], [/^http 503: GET \S+\/ui\/events\?probe=unavailable$/]]);
	});
});
// The sign-in setup runs on this base in the shared worker pool, so it must record and must not depend on the single-worker guard.
diagnosticsTest("the setup base records page errors without the serial-run guard", async ({ page, diagnostics }) => {
	await page.goto("/ui/login");
	await page.evaluate(() => setTimeout(() => { throw new Error("provoked setup error"); }, 0));
	await expectRecorded(diagnostics, [[/^pageerror: provoked setup error$/]]);
});
