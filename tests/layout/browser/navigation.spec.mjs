//
// tests/layout/browser/navigation.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Navigation, landmarks and the DMS offline indicator of the Web_GUI (Requirements 31.1, 31.2, 49.1, 33.4, 50.11).
import { expect, test } from "./fixtures.mjs";
import { TEXT, VIEWS, WIDTHS, chartPointsReady, settled, signIn, unsafeHeaders, visit } from "./support.mjs";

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
			await expect(page).toHaveURL(new RegExp(`${href}$`));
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

test("the services view lists every switch with its access and the queue page renders", async ({ page }) => {
	await page.goto("/ui/system/services");
	await expect(page.locator("main h1")).toHaveText("System → Services");
	await expect(page.locator("main")).not.toContainText(/Preview|not connected to a real DMS/);
	await expect(page.locator("main .ui-table thead th")).toHaveText(["Service", "Description", "Default", "Written", "Running", "Access"]);
	await expect(serviceRow(page, "clamav")).toContainText("Changeable");
	await expect(serviceRow(page, "rspamd")).toContainText("Fixed by the setup");
	await expect(serviceRow(page, "imap")).toContainText(/Fixed\s+IMAP stays active/);
	await expect(serviceRow(page, "pop3")).toContainText("Not supported");
	// The page only reads the switches; changeable ones link to the settings page that stages them.
	await expect(page.locator("main form")).toHaveCount(0);
	await expect(page.getByRole("switch")).toHaveCount(0);
	await expect(serviceRow(page, "clamav").getByRole("link", { name: "Change on Anti-Spam" })).toHaveAttribute("href", "/ui/antispam");
	await expect(serviceRow(page, "imap").getByRole("link")).toHaveCount(0);
	await page.goto("/ui/queue");
	await expect(page.locator("main h1")).toHaveText("Mail queue");
	await expect(page.locator("[data-queue-page]")).toBeVisible();
});

test.describe("staging a service switch", () => {
	test.use({ pristine: true });
	test("a changeable switch is staged on the Anti-Spam filtering tab and marked on both pages", async ({ page }) => {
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
		await page.goto("/ui/system/services");
		await expect(serviceRow(page, "clamav")).toContainText("Staged");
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
	test("a switch staged in two open change sets shows the conflict hint without values and links to the changes", async ({ page, newContext }) => {
		const hint = serviceRow(page, "clamav").getByRole("link", { name: /Overlapping change: open changes disagree/ });
		await stageClamav(page);
		await visit(page, "/ui/system/services");
		await expect(serviceRow(page, "clamav")).toContainText("Staged");
		await expect(hint).toHaveCount(0);
		const context = await newContext({ storageState: { cookies: [], origins: [] } });
		const operator = await context.newPage();
		await signIn(operator, "operator");
		// The form of the second actor already shows the staged "on"; the opposite value is posted as the setting form does.
		const answer = await operator.request.post("/ui/antispam/settings", { headers: await unsafeHeaders(context), form: { key: "services.clamav.enabled", value: "false" } });
		expect(answer.ok(), `operator staging: ${answer.status()}`).toBe(true);
		await visit(page, "/ui/system/services");
		await expect(hint).toHaveCount(1);
		await expect(hint).toHaveAttribute("href", "/ui/changes");
		await expect(serviceRow(page, "clamav").locator("th")).not.toContainText(/enabled|disabled|true|false/i);
		await expect(serviceRow(page, "rspamd").getByRole("link", { name: /open changes disagree/ })).toHaveCount(0);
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
