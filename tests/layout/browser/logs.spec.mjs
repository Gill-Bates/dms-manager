//
// tests/layout/browser/logs.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Keyboard operation of the Logs view: category links, search and pagination replace the view through HTMX and must
// keep the keyboard focus on the matching control (or the result summary) and announce the new result.
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, resetTheme, setTheme } from "./support.mjs";
// The spec changes the simulated log lines; each test starts from the server baseline.
test.use({ pristine: true });
test.use({ viewport: { width: 1280, height: 900 } });
const LINES = 250;
const CATEGORIES = 'nav[aria-label="Log categories"]';
const ANNOUNCER = "#swap-announcer";
const BROWSER_ABORT = /\((?:NS_ERROR_ABORT|net::ERR_ABORTED|NS_BINDING_ABORTED|Load request cancelled)\)$/;
async function seedLogs(request, category) {
	const answer = await request.post(`${CONTROL_URL}/external/logs?category=${category}&count=${LINES}`);
	expect(answer.ok()).toBe(true);
}
test("a category chosen with the keyboard keeps the focus on its link and announces the category", async ({ page, request }) => {
	await seedLogs(request, "imap");
	await page.goto("/ui/logs?category=smtp");
	const imap = page.locator(`${CATEGORIES} a`, { hasText: "IMAP" });
	await imap.focus();
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/category=imap/);
	await expect(page.locator(`${CATEGORIES} a[aria-current="page"]`)).toHaveText("IMAP");
	await expect(page.locator(`${CATEGORIES} a[aria-current="page"]`)).toBeFocused();
	await expect(page.locator(ANNOUNCER)).toContainText(`IMAP, ${LINES} lines, page 1 of 3`);
});
test("a search submitted with Enter keeps the focus in the search field and announces the result", async ({ page, request }) => {
	await seedLogs(request, "smtp");
	await page.goto("/ui/logs?category=smtp");
	const field = page.getByRole("searchbox", { name: "Search" });
	await field.focus();
	await field.fill("line 24");
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/q=line\+24|q=line%2024/);
	await expect(page.getByRole("searchbox", { name: "Search" })).toBeFocused();
	await expect(page.getByRole("searchbox", { name: "Search" })).toHaveValue("line 24");
	await expect(page.locator(ANNOUNCER)).toContainText("line 24");
	await expect(page.locator(ANNOUNCER)).toContainText("11 lines");
});
test("pagination keeps the focus on Next and moves it to the result summary when the last page has no Next", async ({ page, request }) => {
	await seedLogs(request, "smtp");
	await page.goto("/ui/logs?category=smtp");
	await page.getByRole("link", { name: "Next" }).focus();
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/page=2/);
	await expect(page.getByRole("link", { name: "Next" })).toBeFocused();
	await expect(page.locator(ANNOUNCER)).toContainText("page 2 of 3");
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/page=3/);
	await expect(page.getByRole("link", { name: "Next" })).toHaveCount(0);
	await expect(page.locator("[data-focus-fallback]")).toBeFocused();
	await expect(page.locator("[data-focus-fallback]")).toContainText("page 3 of 3");
	await expect(page.locator(ANNOUNCER)).toContainText("page 3 of 3");
});
test("a mouse click on a pagination link does not move the focus", async ({ page, request }) => {
	await seedLogs(request, "smtp");
	await page.goto("/ui/logs?category=smtp");
	await page.evaluate(() => document.activeElement?.blur());
	await page.getByRole("link", { name: "Next" }).evaluate((link) => link.click());
	await expect(page).toHaveURL(/page=2/);
	await expect(page.locator("body")).toBeFocused();
});
for (const theme of ["light", "dark"]) {
	test(`the log categories read as one segmented filter with a distinct current option in the ${theme} theme`, async ({ page }) => {
		await page.goto("/ui/logs?category=spam");
		await setTheme(page, theme);
		const look = (locator) => locator.evaluate((link) => {
			const style = getComputedStyle(link);
			return { background: style.backgroundColor, decoration: style.textDecorationLine };
		});
		const current = await look(page.locator(`${CATEGORIES} a[aria-current="page"]`));
		const other = await look(page.locator(`${CATEGORIES} a:not([aria-current])`).first());
		expect(current.background).not.toBe(other.background);
		expect([current.decoration, other.decoration]).toEqual(["none", "none"]);
		await expect(page.locator(`${CATEGORIES}.ui-segmented`)).toBeVisible();
		await resetTheme(page);
	});
}

// Live tail. `/external/logs?style=events` seeds Dovecot lines: line n has the time 18:00:00 + n seconds and the kind
// success (n % 3 = 0), warning (1) or info (2); growing the count appends exactly the lines n >= old count.
// The server tails files that only grow, so each category below is only ever seeded with growing counts: a
// shrinking list inside one 2 s tail tick is not a log file behaviour and would lose lines.
const STATE = "[data-logs-state]";
const SHOW = "[data-logs-show]";
const TAIL_PATH = "/ui/logs/tail";
const stamp = (number) => {
	const seconds = number % 60;
	const minutes = Math.floor(number / 60);
	return `2026-12-02T18:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
};
const row = (page, number) => page.locator(`li.log-row:has(time.log-time[datetime^="${stamp(number)}"])`);
const rows = (page) => page.locator("[data-logs-list] > li.log-row");
const matching = (count, kind) => Array.from({ length: count }, (_, number) => number).filter((number) => number % 3 === kind).length;
async function seedEvents(request, category, count) {
	const answer = await request.post(`${CONTROL_URL}/external/logs?category=${category}&count=${count}&style=events`);
	expect(answer.ok()).toBe(true);
}
const tailRequests = (page) => {
	const seen = [];
	page.on("request", (item) => {
		if (new URL(item.url()).pathname === TAIL_PATH) seen.push(item.url());
	});
	return seen;
};
// Engines keep no back/forward cache, so the persisted transitions are dispatched as the browser would.
const transition = (page, type, persisted) => page.evaluate(([name, flag]) => window.dispatchEvent(new PageTransitionEvent(name, { persisted: flag })), [type, persisted]);
async function openLive(page, request, category, count, query = "") {
	await seedEvents(request, category, count);
	await page.goto(`/ui/logs?category=${category}${query}`);
	await expect(page.locator(STATE)).toHaveText("Live");
}
// Appending one line and seeing it proves a tail tick has consumed everything seeded before it.
async function settle(page, request, category, count) {
	await seedEvents(request, category, count);
	await expect(row(page, count - 1)).toBeVisible();
}

// Auto filter: the toolbar has no Search button; a changed select applies at once, typing after the debounce.
const SEARCH = () => "#log-q";
const filterRequests = (page) => {
	const seen = [];
	page.on("request", (item) => {
		const url = new URL(item.url());
		if (url.pathname === "/ui/logs" && item.headers()["hx-request"]) seen.push(url);
	});
	return seen;
};
test("the toolbar has no Search button and filters while typing, without a click", async ({ page, request }) => {
	await openLive(page, request, "imap", 30);
	await expect(page.getByRole("button", { name: "Search" })).toHaveCount(0);
	const requests = filterRequests(page);
	await page.locator(SEARCH()).pressSequentially("USER22@");
	await expect(rows(page)).toHaveCount(1);
	await expect(row(page, 22)).toBeVisible();
	await expect(page).toHaveURL(/q=USER22%40/);
	await expect(page.locator(ANNOUNCER)).toContainText("search USER22@, 1 lines");
	await expect(page.locator(SEARCH())).toBeFocused();
	await expect(page.locator(SEARCH())).toHaveValue("USER22@");
	// One burst of keystrokes is one request, not one per character.
	expect(requests.length).toBeLessThanOrEqual(2);
	await page.locator(SEARCH()).fill("");
	await expect(rows(page)).toHaveCount(30);
});
test("a text with regular expression characters is searched literally", async ({ page, request }) => {
	await openLive(page, request, "imap", 30);
	await page.locator(SEARCH()).fill(".*");
	await expect(page.locator("[data-logs-empty]")).toBeVisible();
	await page.locator(SEARCH()).fill("user2");
	await expect(rows(page)).toHaveCount(11);
});
test("choosing an event type or a time range filters at once and updates the address", async ({ page, request }) => {
	await openLive(page, request, "imap", 30);
	await page.getByLabel("Event type").selectOption("warning");
	await expect(rows(page)).toHaveCount(matching(30, 1));
	await expect(page).toHaveURL(/event=warning/);
	await page.getByLabel("Time range").selectOption("15m");
	await expect(page.locator("[data-logs-empty]")).toBeVisible();
	await expect(page).toHaveURL(/range=15m/);
	await expect(page.getByLabel("Event type")).toHaveValue("warning");
});
test("the caret and the focus stay in the search field while the results are replaced", async ({ page, request }) => {
	await openLive(page, request, "imap", 30);
	const field = page.locator(SEARCH());
	await field.fill("user2");
	await expect(page.locator(ANNOUNCER)).toContainText("search user2, 11 lines");
	await field.evaluate((input) => input.setSelectionRange(2, 2));
	await page.keyboard.type("X");
	await expect(page.locator(ANNOUNCER)).toContainText("search usXer2, 0 lines");
	await expect(field).toBeFocused();
	expect(await field.evaluate((input) => [input.value, input.selectionStart])).toEqual(["usXer2", 3]);
});
test("a newer filter request replaces a slower older one", async ({ page, request, diagnostics }) => {
	// htmx reports the replaced request as an abort; that is the behaviour under test.
	await openLive(page, request, "imap", 30);
	let release = () => {};
	const held = new Promise((resolve) => (release = resolve));
	let first = true;
	await page.route("**/ui/logs?*", async (route) => {
		if (first && route.request().headers()["hx-request"]) {
			first = false;
			await held;
		}
		// The held request was aborted by the newer one, so it is already handled.
		await route.continue().catch(() => {});
	});
	let oldRequest;
	try {
		const older = page.waitForRequest((item) => item.url().includes("q=user1"));
		await page.locator(SEARCH()).fill("user1");
		oldRequest = await older;
		await page.locator(SEARCH()).fill("user22@");
		await expect(rows(page)).toHaveCount(1);
	} finally {
		release();
		await page.unroute("**/ui/logs?*");
	}
	const problems = diagnostics.drain();
	const expectedFailure = `request failed: GET ${oldRequest.url()}`;
	const abort = problems.find((problem) => problem.startsWith(expectedFailure));
	expect(abort).toBeDefined();
	expect(abort).toMatch(BROWSER_ABORT);
	expect(problems).toContain("console: htmx:afterRequest, [object HTMLDivElement]");
	expect(problems).toContain("console: htmx:sendAbort, [object HTMLDivElement]");
	expect(problems).toHaveLength(3);
	await expect(row(page, 22)).toBeVisible();
	await expect(rows(page)).toHaveCount(1);
	await expect(page).toHaveURL(/q=user22%40/);
});
test("the live tail keeps the changed filter and shows each new event once", async ({ page, request }) => {
	await openLive(page, request, "imap", 12);
	const tails = tailRequests(page);
	await page.getByLabel("Event type").selectOption("warning");
	await expect(rows(page)).toHaveCount(matching(12, 1));
	await expect(page.locator(STATE)).toHaveText("Live");
	await seedEvents(request, "imap", 18);
	await expect(row(page, 16)).toBeVisible();
	await expect(rows(page)).toHaveCount(matching(18, 1));
	for (const other of [12, 14, 15, 17]) await expect(row(page, other)).toHaveCount(0);
	expect(tails.at(-1)).toContain("event=warning");
});
test("a new event is added at the top once, with its type shown as text", async ({ page, request }) => {
	await openLive(page, request, "imap", 6);
	await expect(rows(page)).toHaveCount(6);
	await seedEvents(request, "imap", 9);
	await expect(row(page, 8)).toBeVisible();
	await expect(rows(page)).toHaveCount(9);
	await expect(rows(page).first().locator("time.log-time")).toHaveAttribute("datetime", /^2026-12-02T18:00:08/);
	await expect(row(page, 6).locator(".ui-status")).toHaveText("Successful");
	await expect(row(page, 7).locator(".ui-status")).toHaveText("Warning");
	await expect(row(page, 8).locator(".ui-status")).toHaveText("Information");
	await expect(row(page, 7).locator(".log-title")).toHaveText("Authentication failed");
});

test("the event type filter keeps only matching events among the live ones", async ({ page, request }) => {
	await openLive(page, request, "imap", 12, "&event=warning");
	await expect(rows(page)).toHaveCount(matching(12, 1));
	await seedEvents(request, "imap", 18);
	await expect(row(page, 16)).toBeVisible();
	await expect(row(page, 13)).toBeVisible();
	await expect(rows(page)).toHaveCount(matching(18, 1));
	for (const other of [12, 14, 15, 17]) await expect(row(page, other)).toHaveCount(0);
});

test("a search keeps only matching events among the live ones", async ({ page, request }) => {
	await openLive(page, request, "imap", 21, "&q=user22%40");
	await expect(page.locator("[data-logs-empty]")).toBeVisible();
	await seedEvents(request, "imap", 27);
	await expect(row(page, 22)).toBeVisible();
	await expect(rows(page)).toHaveCount(1);
	await expect(page.locator("[data-logs-empty]")).toBeHidden();
});

test("opening an event shows its details and pauses the list until Show is used", async ({ page, request }) => {
	await openLive(page, request, "smtp", 6);
	await settle(page, request, "smtp", 7);
	const opened = row(page, 5);
	await opened.locator("summary").click();
	await expect(opened.locator(".log-title")).toHaveText("Login aborted");
	await expect(opened.locator("dl.log-facts dt", { hasText: "Detail" })).toHaveCount(1);
	await expect(opened.locator("dl.log-facts")).toContainText("imap-login · No authentication attempted");
	await expect(opened.locator(".log-detail")).toHaveCount(0);
	await expect(opened.locator("pre.log-lines")).toContainText("Login aborted: Logged out (no auth attempts in 0 secs): user=<user5@example.org>");
	await expect(opened.locator("dl.log-facts")).toContainText("9ca7caa6420a");
	await expect(page.locator(STATE)).toHaveText("Paused");
	await seedEvents(request, "smtp", 10);
	await expect(page.locator(SHOW)).toHaveText("3 new events · Show");
	await expect(row(page, 7)).toHaveCount(0);
	await page.locator(SHOW).click();
	await expect(row(page, 9)).toBeVisible();
	await expect(rows(page)).toHaveCount(10);
	await expect(page.locator(STATE)).toHaveText("Live");
	await expect(opened.locator("pre.log-lines")).toBeVisible();
});

test("pause keeps new events out of the list without losing them and resume shows each once", async ({ page, request }) => {
	await openLive(page, request, "smtp", 12);
	await settle(page, request, "smtp", 13);
	await page.getByRole("button", { name: "Live updates" }).click();
	await expect(page.locator(STATE)).toHaveText("Paused");
	await expect(page.getByRole("button", { name: "Live updates" })).toHaveAttribute("aria-pressed", "false");
	await seedEvents(request, "smtp", 16);
	await expect(page.locator(SHOW)).toHaveText("3 new events · Show");
	await expect(rows(page)).toHaveCount(13);
	await page.getByRole("button", { name: "Live updates" }).click();
	await expect(page.locator(STATE)).toHaveText("Live");
	await expect(rows(page)).toHaveCount(16);
	for (const added of [13, 14, 15]) await expect(row(page, added)).toHaveCount(1);
	await expect(page.locator(SHOW)).toBeHidden();
});

test("scrolling away from the newest events pauses and Show brings the missed events back", async ({ page, request }) => {
	await openLive(page, request, "security", 40);
	await settle(page, request, "security", 41);
	const owner = page.locator(".page-content");
	await owner.evaluate((node) => node.scrollTo(0, node.scrollHeight));
	await expect(page.locator(STATE)).toHaveText("Paused");
	await seedEvents(request, "security", 45);
	await expect(page.locator(SHOW)).toHaveText("4 new events · Show");
	await expect(rows(page)).toHaveCount(41);
	await owner.evaluate((node) => node.scrollTo(0, 0));
	await page.locator(SHOW).click();
	await expect(rows(page)).toHaveCount(45);
	await expect(page.locator(STATE)).toHaveText("Live");
	await expect(row(page, 44)).toBeInViewport();
});

test("the toggle and the event summary work from the keyboard", async ({ page, request }) => {
	await openLive(page, request, "smtp", 18);
	const toggle = page.locator("[data-logs-toggle]");
	await toggle.focus();
	await page.keyboard.press("Space");
	await expect(page.locator(STATE)).toHaveText("Paused");
	await expect(toggle).toBeFocused();
	await expect(toggle).toHaveAttribute("aria-pressed", "false");
	await page.keyboard.press("Space");
	await expect(page.locator(STATE)).toHaveText("Live");
	const summary = row(page, 16).locator("summary");
	await summary.focus();
	await page.keyboard.press("Enter");
	await expect(row(page, 16).locator("details")).toHaveAttribute("open", "");
	await expect(summary).toBeFocused();
});

test("Show hands the keyboard focus to the live toggle instead of dropping it", async ({ page, request }) => {
	await openLive(page, request, "smtp", 12);
	await settle(page, request, "smtp", 13);
	const toggle = page.locator("[data-logs-toggle]");
	await toggle.focus();
	await page.keyboard.press("Space");
	await expect(page.locator(STATE)).toHaveText("Paused");
	await seedEvents(request, "smtp", 15);
	await expect(page.locator(SHOW)).toHaveText("2 new events · Show");
	await page.keyboard.press("Tab");
	await expect(page.locator(SHOW)).toBeFocused();
	await page.keyboard.press("Enter");
	await expect(rows(page)).toHaveCount(15);
	await expect(page.locator(SHOW)).toBeHidden();
	await expect(toggle).toBeFocused();
	await expect(page.locator(STATE)).toHaveText("Live");
});
test("a failed tail fetch shows Update failed as text and the next success returns to Live", async ({ page, request, diagnostics }) => {
	await openLive(page, request, "smtp", 12);
	await settle(page, request, "smtp", 13);
	await page.route(`**${TAIL_PATH}**`, (route) => route.fulfill({ status: 500, body: "" }));
	await seedEvents(request, "smtp", 14);
	await expect(page.locator(STATE)).toHaveText("Update failed");
	await expect(rows(page)).toHaveCount(13);
	await page.unroute(`**${TAIL_PATH}**`);
	await seedEvents(request, "smtp", 15);
	await expect(page.locator(STATE)).toHaveText("Live");
	await expect(rows(page)).toHaveCount(15);
	const problems = diagnostics.drain();
	expect(problems).toContainEqual(expect.stringMatching(/^http 500: GET \S+\/ui\/logs\/tail\?/));
	expect(problems.every((problem) => /^http 500: GET \S+\/ui\/logs\/tail\?/.test(problem))).toBe(true);
});
test("a stream that ends shows Reconnecting, requests nothing meanwhile and catches up without duplicates", async ({ page, request, diagnostics }) => {
	const tails = tailRequests(page);
	await openLive(page, request, "smtp", 21);
	await settle(page, request, "smtp", 22);
	const before = tails.length;
	let attempts = 0;
	await page.route("**/ui/events", (route) => {
		attempts += 1;
		return route.fulfill({ status: 200, contentType: "text/event-stream", body: "" });
	});
	// A persisted pagehide closes the stream as a cache entry does; the lines below arrive while no stream is open.
	// An ended 200 event stream, not an HTTP 503 (covered in diagnostics.spec.mjs): engines differ in how they report a refused stream.
	await transition(page, "pagehide", true);
	await seedEvents(request, "smtp", 25);
	await transition(page, "pageshow", true);
	await expect(page.locator(STATE)).toHaveText("Reconnecting");
	await expect.poll(() => attempts).toBeGreaterThanOrEqual(2);
	expect(tails).toHaveLength(before);
	await expect(rows(page)).toHaveCount(22);
	await page.unroute("**/ui/events");
	await expect(page.locator(STATE)).toHaveText("Live");
	await expect(row(page, 24)).toBeVisible();
	await expect(rows(page)).toHaveCount(25);
	for (const added of [22, 23, 24]) await expect(row(page, added)).toHaveCount(1);
	const problems = diagnostics.drain();
	const eventUrl = new URL("/ui/events", page.url()).href;
	const abort = problems.find((problem) => problem.startsWith(`request failed: GET ${eventUrl} `));
	if (abort) expect(abort).toMatch(BROWSER_ABORT);
	expect(problems).toHaveLength(Number(Boolean(abort)));
});

test("a connected page sends no request of its own while timers run", async ({ page, request }) => {
	await page.clock.install();
	const pageRequests = [];
	page.on("request", (item) => {
		if (new URL(item.url()).pathname.startsWith("/ui/logs")) pageRequests.push(item.url());
	});
	await openLive(page, request, "imap", 30);
	await settle(page, request, "imap", 31);
	const before = pageRequests.length;
	// Short of the 45 s heartbeat timeout of live.js; a refresh timer of the Logs page would fire inside this window.
	await page.clock.runFor(40_000);
	await page.evaluate(() => 0);
	expect(pageRequests).toHaveLength(before);
	await expect(page.locator(STATE)).toHaveText("Live");
});


// Collapsed rows: one line (measured about 32 px) above 48rem, the client address shown once, long values cut by an ellipsis.
const LONG_IPV6 = "2001:0db8:85a3:0000:0000:8a2e:0370:7334:aaaa:bbbb:cccc:dddd";
const LONG_TITLE = "Authentication failed because the remote client closed the connection before the SASL exchange could finish";
const summaryOf = (page, number) => row(page, number).locator("summary");
const summaryBox = (summary) => summary.evaluate((node) => {
	const { height, width } = node.getBoundingClientRect();
	return { height, width };
});
// The seed has no IPv6 or long-title line, so the first row is rewritten in the page; this proves the CSS, not the server rendering.
const stretchRow = (summary) => summary.evaluate((node, [client, title]) => {
	node.querySelector(".log-client").textContent = client;
	node.querySelector(".log-title").textContent = title;
}, [LONG_IPV6, LONG_TITLE]);
const overflowOf = (page) => page.evaluate(() => ({
	page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
	wide: [...document.querySelectorAll("[data-logs-view] *")].filter((node) => node.getBoundingClientRect().right > document.documentElement.clientWidth + 1).length,
}));
test("a collapsed row is one line of 30 to 44 px with the client address shown once", async ({ page, request }) => {
	await openLive(page, request, "imap", 6);
	for (const number of [3, 4, 5]) {
		const summary = summaryOf(page, number);
		const box = await summaryBox(summary);
		expect(box.height).toBeGreaterThanOrEqual(30);
		expect(box.height).toBeLessThanOrEqual(44);
		await expect(summary.locator(".log-client")).toHaveText(`192.0.2.${number}`);
		expect((await summary.innerText()).split(`192.0.2.${number}`)).toHaveLength(2);
		await expect(summary.locator(".ip-enrichment-meta")).toHaveCount(0);
	}
	await expect(page.locator("[data-logs-list] .log-row-info > details > .log-summary")).not.toHaveCount(0);
	await expect(page.locator("[data-logs-view] .card-header, [data-logs-view] .ui-card-header")).toHaveCount(0);
});
test("an opened row shows the country and the ASN of its client once", async ({ page, request }) => {
	await page.route("**/ui/ip-enrichment", (route) => route.fulfill({ json: { data: { "192.0.2.5": { global: true, country: "DE", asn: 3320, provider: "Example Net" } } } }));
	await openLive(page, request, "imap", 6);
	const details = row(page, 5).locator("details");
	await summaryOf(page, 5).click();
	await expect(details).toHaveJSProperty("open", true);
	const fact = details.locator(".log-facts dd:has([data-ip-enrichment])");
	await expect(fact.locator(".ip-enrichment-meta")).toHaveCount(1);
	await expect(fact.locator(".ip-enrichment-meta")).toContainText("AS3320 · Example Net");
	const text = await fact.innerText();
	expect(text.match(/192\.0\.2\.5/g)).toHaveLength(1);
	expect(text.match(/AS3320/g)).toHaveLength(1);
});
test("the widest status word fits its column and a long client and title stay on one line", async ({ page, request }) => {
	await openLive(page, request, "imap", 6);
	const summary = summaryOf(page, 5);
	const badge = summary.locator(".log-badge .ui-status");
	await expect(badge).toHaveText("Information");
	const fit = await badge.evaluate((node) => ({ clipped: node.scrollWidth > node.clientWidth, width: node.getBoundingClientRect().width, column: parseFloat(getComputedStyle(document.documentElement).fontSize) * 7 }));
	expect(fit.clipped).toBe(false);
	expect(fit.width).toBeLessThanOrEqual(fit.column);
	await stretchRow(summary);
	const box = await summaryBox(summary);
	expect(box.height).toBeLessThanOrEqual(44);
	for (const part of [".log-client", ".log-title"]) {
		const cut = await summary.locator(part).evaluate((node) => ({ clipped: node.scrollWidth > node.clientWidth, style: getComputedStyle(node).textOverflow }));
		expect(cut, part).toEqual({ clipped: true, style: "ellipsis" });
	}
	expect(await overflowOf(page)).toEqual({ page: 0, wide: 0 });
});
for (const theme of ["light", "dark"]) {
	for (const width of [320, 375, 1280]) {
		for (const text of ["100%", "200%"]) {
			test(`log rows stay inside the viewport at ${width} px in the ${theme} theme with ${text} text`, async ({ page, request }) => {
				await page.setViewportSize({ width, height: 900 });
				await openLive(page, request, "imap", 6);
				await setTheme(page, theme);
				await stretchRow(summaryOf(page, 5));
				const wide = width > 768;
				await expect(summaryOf(page, 5).locator(".log-client")).toBeVisible({ visible: wide });
				await page.evaluate((size) => { document.documentElement.style.fontSize = size; }, text);
				expect(await overflowOf(page)).toEqual({ page: 0, wide: 0 });
				if (!wide) await expect(summaryOf(page, 5).locator(".log-title")).toHaveText(LONG_TITLE);
				await resetTheme(page);
			});
		}
	}
}
test.describe("on a phone", () => {
	test.use({ viewport: { width: 375, height: 812 } });
	test("the live list fits the viewport, scrolls only in the page and shows state and type as text", async ({ page, request }) => {
		await openLive(page, request, "security", 50);
		await seedEvents(request, "security", 53);
		await expect(row(page, 52)).toBeVisible();
		await expect(page.locator("[data-logs-toggle]")).toContainText("Live");
		await expect(row(page, 52).locator(".ui-status")).toHaveText("Warning");
		const fit = await page.evaluate(() => {
			const width = document.documentElement.clientWidth;
			const wide = [...document.querySelectorAll("[data-logs-view] *")].filter((node) => node.getBoundingClientRect().right > width + 1);
			const nested = [...document.querySelectorAll("[data-logs-view], [data-logs-view] *")].filter((node) => {
				const overflow = getComputedStyle(node).overflowY;
				return (overflow === "auto" || overflow === "scroll") && node.scrollHeight > node.clientHeight;
			});
			return { overflowing: document.documentElement.scrollWidth > width, wide: wide.length, nested: nested.length };
		});
		expect(fit).toEqual({ overflowing: false, wide: 0, nested: 0 });
	});
	test("scrolling the app shell away pauses the tail, adds no row and Show returns to the newest event", async ({ page, request }) => {
		await openLive(page, request, "security", 40);
		await settle(page, request, "security", 41);
		const shell = page.locator(".app-shell");
		await expect(shell).toHaveCSS("overflow-y", "auto");
		await shell.evaluate((node) => node.scrollTo(0, node.scrollHeight));
		await expect(page.locator(STATE)).toHaveText("Paused");
		await seedEvents(request, "security", 45);
		await expect(page.locator(SHOW)).toHaveText("4 new events · Show");
		await expect(rows(page)).toHaveCount(41);
		await page.locator(SHOW).click();
		await expect(rows(page)).toHaveCount(45);
		await expect(page.locator(STATE)).toHaveText("Live");
		await expect(row(page, 44)).toBeInViewport();
	});
});
