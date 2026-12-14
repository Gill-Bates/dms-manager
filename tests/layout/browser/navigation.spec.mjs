//
// tests/layout/browser/navigation.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Navigation, landmarks and the DMS offline indicator of the Web_GUI (Requirements 31.1, 31.2, 49.1, 33.4, 50.11).
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, TEXT, VIEWS, WIDTHS, chartPointsReady, settled, signIn, unsafeHeaders, visit } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 800 } });

const NAVIGATION = "nav.app-nav";
const SKIP_LINK = 'a.u-visually-hidden[href="#main-content"]';

test("the sidebar reaches every view and marks the current one", async ({ page }) => {
	await page.goto("/ui/dashboard");
	await expect(page.locator("a.app-brand")).toContainText("DMS Manager");
	const navigation = page.locator(NAVIGATION);
	for (const [title, href] of VIEWS) {
		await test.step(title, async () => {
			await navigation.locator(`a[href="${href}"]`).click();
			await expect(page).toHaveURL((url) => `${url.pathname}${url.search}` === href);
			await expect(navigation.locator(`a[href="${href}"]`)).toHaveAttribute("aria-current", "page");
			await expect(navigation.locator('a[aria-current="page"]')).toHaveCount(1);
			await expect(page.locator("main#main-content")).toBeVisible();
			await expect(page.getByRole("heading", { level: 1 })).not.toBeEmpty();
		});
	}
});

test("the page has the layout landmarks and the product name", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	await expect(page.locator("aside.app-sidebar")).toBeVisible();
	await expect(page.locator("header.app-topbar")).toBeVisible();
	await expect(page.locator("main#main-content")).toBeVisible();
	await expect(page).toHaveTitle(/DMS Manager/);
	await expect(page.locator("html")).toHaveAttribute("lang", /^[a-z]{2}$/);
});

test("the top bar stays at the top of the viewport while the content scrolls", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	await page.locator("main#main-content").evaluate((main) => {
		const filler = document.createElement("div");
		filler.style.height = "3000px";
		main.append(filler);
	});
	const content = page.locator("main#main-content");
	await content.evaluate((main) => main.scrollTo({ top: 1500, behavior: "instant" }));
	await expect.poll(() => content.evaluate((main) => main.scrollTop)).toBeGreaterThan(1000);
	await expect(page.locator("header.app-topbar")).toBeInViewport({ ratio: 1 });
	const top = await page.locator("header.app-topbar").evaluate((el) => el.getBoundingClientRect().top);
	expect(top).toBe(0);
});

test("the skip link is the first stop and moves the focus to the content", async ({ page }) => {
	await page.goto("/ui/domains");
	await page.keyboard.press("Tab");
	const skip = page.locator(SKIP_LINK);
	await expect(skip).toBeFocused();
	await expect(skip).toBeInViewport();
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/#main-content$/);
	await expect.poll(() => page.evaluate(() => document.activeElement?.id)).toBe("main-content");
});

test("every view shows one DMS offline indicator in the top bar and no other simulation mark", async ({ page }) => {
	for (const width of [WIDTHS[0], WIDTHS.at(-1)]) {
		await page.setViewportSize({ width, height: 800 });
		for (const [title, href] of VIEWS) {
			await test.step(`${title} at ${width}`, async () => {
				await page.goto(href);
				await expect(page.locator(".app-topbar #dms-offline")).toBeVisible();
				await expect(page.locator("#dms-offline")).toHaveText(TEXT.offline);
				await expect(page.locator(".ui-status", { hasText: TEXT.simulationMark })).toHaveCount(0);
			});
		}
	}
});

function serviceRow(page, name) {
	return page.locator("main tr", { has: page.locator("th", { hasText: name }) });
}

async function setServiceCheck(request, checked, { announce = false } = {}) {
	const answer = await request.post(`${CONTROL_URL}/external/services?checked=${checked}${announce ? "&announce=on" : ""}`);
	expect(answer.ok()).toBe(true);
}
/** Opens the Details disclosure of one service row and returns the row; the closed disclosure is not in the accessibility tree. */
async function openServiceDetails(page, name) {
	const row = serviceRow(page, name);
	await row.locator("details > summary").click();
	await expect(row.locator("details")).toHaveAttribute("open", "");
	return row;
}

test("the services view lists every switch with its access and the queue page renders", async ({ page, request }) => {
	// A healthy row has no Details; the disclosures of the other rows are only reachable while their check is stale.
	await setServiceCheck(request, "fresh");
	await page.goto("/ui/system?tab=services");
	await expect(serviceRow(page, "rspamd").locator("details")).toHaveCount(0);
	await setServiceCheck(request, "stale");
	await page.goto("/ui/system?tab=services");
	await expect(page.locator("main h1")).toHaveText("System");
	await expect(page.getByRole("tab", { name: "Services" })).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("main")).not.toContainText(/Preview|not connected to a real DMS/);
	await expect(page.locator("main .ui-table thead th")).toHaveText(["Service", "Running", "Last check", "Details"]);
	const clamav = await openServiceDetails(page, "clamav");
	await expect(clamav).toContainText("Changeable");
	await expect(await openServiceDetails(page, "rspamd")).toContainText("Fixed by the setup");
	const imap = await openServiceDetails(page, "imap");
	await expect(imap).toContainText(/Fixed\s+IMAP stays active/);
	await expect(await openServiceDetails(page, "pop3")).toContainText("Not supported");
	// The page only reads the switches; changeable ones link to the settings page that stages them.
	await expect(page.locator("main form")).toHaveCount(0);
	await expect(page.getByRole("switch")).toHaveCount(0);
	await expect(clamav.getByRole("link", { name: "Change on Anti-Spam" })).toHaveAttribute("href", "/ui/antispam");
	await expect(imap.getByRole("link")).toHaveCount(0);
	await page.goto("/ui/queue");
	await expect(page.locator("main h1")).toHaveText("Mail queue");
	await expect(page.locator("[data-queue-page]")).toBeVisible();
});

// The dashboard widget links to one row; the browser scrolls the row into view and the row is the CSS target.
for (const width of [1280, 375]) {
	test(`a service row anchor scrolls its row into view on the services page at ${width} px`, async ({ page, request }) => {
		await setServiceCheck(request, "fresh");
		await page.setViewportSize({ width, height: 600 });
		await page.goto("/ui/system?tab=services");
		const heads = page.locator("main tbody th[id^='service-']");
		await expect(heads.first()).toBeVisible();
		const lastId = await heads.last().getAttribute("id");
		await expect(heads.last(), "the last row starts below the first screen").not.toBeInViewport();
		await page.goto(`/ui/system?tab=services#${lastId}`);
		await expect(page.locator(`#${lastId}`)).toBeInViewport();
		await expect(heads.first()).not.toBeInViewport();
		expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
	});
}
// The server observes DMS every 10 seconds and pushes a change over the event stream.
const PUSH_TIMEOUT = 25_000;
const SCENARIO_TIMEOUT_MS = 90_000;

/** The status badge of the Running column. */
const running = (row) => row.locator("td").first().locator(".ui-status");


/** Records the table fragment requests and every dms-live-sync of the page. */
async function recordServiceReloads(page) {
	const fragments = [];
	page.on("request", (request) => {
		const url = new URL(request.url());
		if (url.pathname === "/ui/system" && url.searchParams.get("tab") === "services" && request.headers()["hx-request"] === "true") fragments.push(request.url());
	});
	await page.addInitScript(() => {
		window.__liveSyncs = 0;
		// The event is dispatched on body without bubbling, so only the capture phase of an ancestor sees it.
		document.addEventListener("dms-live-sync", () => { window.__liveSyncs += 1; }, true);
	});
	return fragments;
}

test.describe("the services table follows the event stream", () => {
	test.use({ pristine: true });
	test("a state change reaches the table without a reload", async ({ page, request }) => {
		await setServiceCheck(request, "fresh");
		const fragments = await recordServiceReloads(page);
		await page.goto("/ui/system?tab=services");
		await page.evaluate(() => { window.__sameDocument = true; });
		const rspamd = serviceRow(page, "rspamd");
		await expect(running(rspamd)).toHaveText("Active");
		await setServiceCheck(request, "stale", { announce: true });
		await expect(running(rspamd)).toHaveText("Unknown", { timeout: PUSH_TIMEOUT });
		await expect(page.locator("[data-services-summary] [data-count='active']")).toHaveText("0");
		expect(await page.evaluate(() => window.__sameDocument), "the page was reloaded").toBe(true);
		expect(fragments.length).toBeGreaterThan(0);
	});
	test("a lost stream changes nothing and the restored stream reloads the table once", async ({ page, request }) => {
		test.setTimeout(SCENARIO_TIMEOUT_MS);
		await setServiceCheck(request, "fresh");
		const fragments = await recordServiceReloads(page);
		// An ended 200 event stream, as in changes.spec.mjs: engines differ in how they report a refused stream.
		await page.route("**/ui/events", (route) => route.fulfill({ status: 200, contentType: "text/event-stream", body: "" }));
		await page.goto("/ui/system?tab=services");
		await expect(page.locator("#live-status")).toHaveAttribute("data-state", "reconnecting");
		const rspamd = serviceRow(page, "rspamd");
		await expect(running(rspamd)).toHaveText("Active");
		await setServiceCheck(request, "stale", { announce: true });
		// No timer stands in for the stream while it is down.
		expect(fragments).toEqual([]);
		await expect(running(rspamd)).toHaveText("Active");
		await page.unroute("**/ui/events");
		await expect(page.locator("#live-status")).toHaveAttribute("data-state", "connected");
		await expect(running(rspamd)).toHaveText("Unknown");
		expect(await page.evaluate(() => window.__liveSyncs), "one resync per reconnect").toBe(1);
	});
});

test.describe("staging a service switch", () => {
	test.use({ pristine: true });
	test("a changeable switch is staged on the Anti-Spam filtering tab and marked on both pages", async ({ page, request }) => {
		await page.goto("/ui/antispam");
		await page.getByRole("tab", { name: "Filtering" }).click();
		await expect(page.getByRole("switch", { name: "Enable Postgrey greylisting" })).toBeVisible();
		const form = page.getByRole("form", { name: "Filtering settings", exact: true });
		await form.getByRole("button", { name: "Stage changes" }).click();
		await expect(page.locator("[data-toast-status] .ui-notification", { hasText: "No changes to stage." }).last()).toBeVisible();
		await expect(page.locator("#pending-changes .notification-badge")).toHaveCount(0);
		await form.getByRole("switch", { name: "Enable ClamAV virus scanning" }).check();
		await form.getByRole("button", { name: "Stage changes" }).click();
		await expect(page.locator("[data-toast-status] .ui-notification-success", { hasText: "1 change staged." }).last()).toBeVisible();
		await expect(page.locator("#services-clamav-enabled-title")).toContainText("Staged");
		await expect(page.locator("#pending-changes .notification-badge")).toHaveText("1");
		await setServiceCheck(request, "stale");
		await page.goto("/ui/system?tab=services");
		await expect(await openServiceDetails(page, "clamav")).toContainText("Staged");
	});
});
test.describe("page-ready helpers", () => {
	const SERIES = /\/api\/v1\/metrics\/timeseries\?/;
	test("settled waits for a shown chart whose series is still loading", async ({ page }) => {
		let release;
		let arrive;
		const held = new Promise((resolve) => { release = resolve; });
		const arrived = new Promise((resolve) => { arrive = resolve; });
		await page.route(SERIES, async (route) => {
			arrive();
			await held;
			await route.continue();
		});
		try {
			await visit(page, "/ui/antispam");
			await arrived;
			let done = false;
			const waiting = settled(page).then(() => { done = true; });
			await page.evaluate(() => undefined);
			await page.evaluate(() => undefined);
			expect(done, "settled returned while the chart series was in flight").toBe(false);
			release();
			await waiting;
			await expect(page.locator('[data-chart-tile="antispam-statistics"]')).toHaveAttribute("data-chart-ready", "");
		} finally {
			release();
		}
	});
	test("a chart counts as ready only when it is marked ready and not empty", async ({ page }) => {
		await page.setContent('<div id="probe" data-chart><canvas id="chart-probe"></canvas></div>');
		await page.evaluate(() => { window.Chart = { getChart: () => ({ data: { datasets: [{ data: new Array(24).fill(1) }] } }) }; });
		const probe = page.locator("#probe");
		const options = { timeout: 300 };
		await expect(chartPointsReady(page, "#chart-probe", 24, options), "data without data-chart-ready").rejects.toThrow();
		await probe.evaluate((element) => element.setAttribute("data-chart-ready", ""));
		await chartPointsReady(page, "#chart-probe", 24);
		await probe.evaluate((element) => element.setAttribute("data-chart-empty", ""));
		await expect(chartPointsReady(page, "#chart-probe", 24, options), "a failed load").rejects.toThrow();
	});
});
/** Stages the ClamAV switch on the Anti-Spam filtering tab as the signed-in actor of the page. */
async function stageClamav(page) {
	await visit(page, "/ui/antispam");
	await expect(page.locator('[data-chart-tile="antispam-statistics"][data-chart-ready]')).toBeVisible();
	await page.getByRole("tab", { name: "Filtering" }).click();
	const form = page.getByRole("form", { name: "Filtering settings", exact: true });
	await form.getByRole("switch", { name: "Enable ClamAV virus scanning" }).check();
	await form.getByRole("button", { name: "Stage changes" }).click();
	await expect(page.locator("[data-toast-status] .ui-notification-success", { hasText: "1 change staged." }).last()).toBeVisible();
}

test.describe("conflicting service switches", () => {
	test.use({ pristine: true });
	test("a switch staged in two open change sets shows the conflict hint without values and links to the changes", async ({ page, newContext, request }) => {
		const hint = serviceRow(page, "clamav").getByRole("link", { name: /Overlapping change: open changes disagree/ });
		await stageClamav(page);
		await setServiceCheck(request, "stale");
		await visit(page, "/ui/system?tab=services");
		await expect(await openServiceDetails(page, "clamav")).toContainText("Staged");
		await expect(hint).toHaveCount(0);
		const context = await newContext({ storageState: { cookies: [], origins: [] } });
		const operator = await context.newPage();
		await signIn(operator, "operator");
		// The form of the second actor already shows the staged "on"; the opposite value is posted as the setting form does.
		const answer = await operator.request.post("/ui/antispam/settings", { headers: await unsafeHeaders(context), form: { key: "services.clamav.enabled", value: "false" } });
		expect(answer.ok(), `operator staging: ${answer.status()}`).toBe(true);
		await visit(page, "/ui/system?tab=services");
		const clamav = await openServiceDetails(page, "clamav");
		await expect(hint).toHaveCount(1);
		await expect(hint).toHaveAttribute("href", "/ui/changes");
		await expect(clamav.locator("th")).not.toContainText(/enabled|disabled|true|false/i);
		const rspamd = await openServiceDetails(page, "rspamd");
		await expect(rspamd.getByRole("link", { name: /open changes disagree/ })).toHaveCount(0);
	});
});

test("a request without a session is sent to the login page", async ({ newContext }) => {
	const context = await newContext({ storageState: { cookies: [], origins: [] } });
	const page = await context.newPage();
	await page.goto("/ui/dashboard");
	await expect(page).toHaveURL(/\/ui\/login$/);
	await expect(page.locator('input[name="password"]')).toBeVisible();
	await context.close();
});

test.describe("toast slide animation", () => {
	/** Raises a success toast and holds its entry on the first frame in the same task, so it cannot finish unseen. */
	async function raise(page, motion) {
		await page.emulateMedia({ reducedMotion: motion });
		await page.goto("/ui/dashboard");
		const start = await page.evaluate(() => {
			const element = window.dmsToast.success("Saved", "Toast probe.");
			const [animation] = element.getAnimations();
			animation.pause();
			animation.currentTime = 0;
			const style = getComputedStyle(element);
			return { name: animation.animationName, transform: style.transform, opacity: style.opacity };
		});
		return { start, toast: page.locator("[data-toast-status] .ui-toast", { hasText: "Toast probe." }) };
	}

	test("a toast slides in from the inline end and a dismissed one is removed only after the exit finished", async ({ page }) => {
		const { start, toast } = await raise(page, "no-preference");
		expect(start.name).toBe("ui-toast-in");
		expect(start.opacity).toBe("0");
		// matrix(a, b, c, d, tx, ty): a positive tx is the travel towards the inline end in a left-to-right page.
		const travel = Number(/matrix\(.*,\s*(-?[\d.]+),\s*-?[\d.]+\)$/.exec(start.transform)?.[1]);
		expect(travel, `start transform ${start.transform}`).toBeGreaterThan(0);
		await toast.evaluate((element) => element.getAnimations()[0].finish());
		await expect.poll(() => toast.evaluate((element) => getComputedStyle(element).transform)).toBe("none");
		// The exit is held on its first frame in the same task as the click, so the end event cannot fire early.
		const exit = await toast.evaluate((element) => {
			element.querySelector(".ui-toast-close").click();
			const [animation] = element.getAnimations();
			animation.pause();
			return { name: animation.animationName, inert: element.inert };
		});
		expect(exit).toEqual({ name: "ui-toast-out", inert: true });
		await expect(toast).toHaveAttribute("data-leaving", "");
		await expect(toast).toBeAttached();
		await toast.evaluate((element) => element.getAnimations()[0].finish());
		await expect(toast).toHaveCount(0);
	});

	test("with reduced motion a toast fades without travel and a dismissed one leaves at once", async ({ page }) => {
		const { start, toast } = await raise(page, "reduce");
		expect(start.name).toBe("ui-toast-fade");
		expect(start.opacity).toBe("0");
		expect(start.transform).toBe("none");
		await toast.evaluate((element) => element.getAnimations()[0].finish());
		await toast.getByRole("button", { name: "Dismiss notification" }).click();
		await expect(toast).toHaveCount(0);
	});
});
