//
// tests/layout/browser/queue.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Mail queue monitoring: the /ui/queue page and the dashboard tile show counts, their meaning and the time of the
// last measurement, and keep 0, Unknown, Unsupported and an outdated reading apart. The simulated adapter is driven
// through the test server's /external/queue control request; the page offers no way to change the queue.
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, overflowsHorizontally, overviewValue, setTheme } from "./support.mjs";
// The spec changes server state (accounts, queue, sources, stored layout); each test starts from the server baseline.
test.use({ pristine: true });

test.use({ viewport: { width: 1280, height: 900 } });

const PAGE = "[data-queue-page]";
const LIVE = "#queue-live";
const CARD = "#card-mail-flow";
const COUNTS = "12,7,3,2";
const FIGURES = { total: "12", deferred: "7", active: "3", hold: "2" };
const NAMES = { total: "Waiting messages", deferred: "Deferred", active: "Active", hold: "Hold" };
const STALE_AGE = 300;

async function setQueue(request, query) {
	const answer = await request.post(`${CONTROL_URL}/external/queue?${query}`);
	expect(answer.ok()).toBe(true);
}

const figure = (page, name) => page.locator(`${PAGE} [data-queue-figure="${name}"]`);
const pageState = (page) => page.locator(`${PAGE} [data-queue-state]`);

test.afterEach(async ({ request }) => {
	await setQueue(request, "counts=0,0,0,0");
});

test("a known queue shows every figure with its description and the time of the last measurement", async ({ page, request }) => {
	await setQueue(request, `counts=${COUNTS}`);
	await page.goto("/ui/queue");
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "known");
	await expect(pageState(page)).toHaveAttribute("data-queue-stale", "false");
	for (const [name, value] of Object.entries(FIGURES)) {
		await expect(figure(page, name).locator("dt")).toHaveText(NAMES[name]);
		await expect(figure(page, name).locator("[data-queue-value]")).toHaveText(value);
		await expect(figure(page, name).locator(".queue-figure-note")).not.toBeEmpty();
	}
	await expect(page.locator(`${PAGE} [data-queue-measured]`)).toContainText(/Last successful measurement: \S+/);
	await expect(page.locator(`${PAGE} [data-queue-summary]`)).toContainText("Messages are waiting for delivery");
});

test("0, Unknown, Unsupported and an outdated reading are four different presentations", async ({ page, request }) => {
	const summary = page.locator(`${PAGE} [data-queue-summary]`);
	const total = figure(page, "total").locator("[data-queue-value]");
	await setQueue(request, "counts=0,0,0,0");
	await page.goto("/ui/queue");
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "zero");
	await expect(total).toHaveText("0");
	await expect(summary).toContainText("Queue empty");
	await expect(page.locator(`${PAGE} [data-queue-measured]`)).toContainText("Last successful measurement:");

	await setQueue(request, "mode=unreadable");
	await page.reload();
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "unknown");
	await expect(total).toHaveText("Unknown");
	await expect(total).not.toHaveText("0");
	await expect(summary).toContainText("could not be read");
	await expect(page.locator(`${PAGE} [data-queue-measured]`)).toContainText("Last successful measurement:");

	await setQueue(request, "mode=unsupported");
	await page.reload();
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "unsupported");
	await expect(total).toHaveText("Unsupported");
	await expect(summary).toContainText("not supported");

	await setQueue(request, `counts=${COUNTS}&age=${STALE_AGE}`);
	await page.reload();
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "stale");
	await expect(pageState(page)).toHaveAttribute("data-queue-stale", "true");
	await expect(total).toHaveText(FIGURES.total);
	await expect(summary).toContainText("Outdated");
});

test("an unreadable queue after a good reading keeps the last measurement time and shows no count", async ({ page, request }) => {
	await setQueue(request, `counts=${COUNTS}`);
	await page.goto("/ui/queue");
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "known");
	await setQueue(request, "mode=unreadable");
	await page.reload();
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "unknown");
	await expect(figure(page, "deferred").locator("[data-queue-value]")).toHaveText("Unknown");
	await expect(page.locator(`${PAGE} [data-queue-measured]`)).toContainText(/Last successful measurement: \S+/);
});

test("the page offers no way to change the queue", async ({ page, request }) => {
	await setQueue(request, `counts=${COUNTS}`);
	await page.goto("/ui/queue");
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "known");
	const page_ = page.locator(PAGE);
	await expect(page_.locator("button, input, select, textarea, form, [role='button'], [role='menuitem']")).toHaveCount(0);
	const actions = page_.locator("a, button").filter({ hasText: /delete|retry|requeue|flush|release/i });
	await expect(actions).toHaveCount(0);
	const response = await page.request.post("/ui/queue/delete", { failOnStatusCode: false, data: {} });
	expect([403, 404, 405]).toContain(response.status());
});

test("the figures refresh every 30 seconds without a reload", async ({ page, request }) => {
	await setQueue(request, "counts=0,0,0,0");
	await page.clock.install();
	await page.goto("/ui/queue");
	await expect(page.locator(LIVE)).toHaveAttribute("data-queue-refresh-seconds", "30");
	await expect(figure(page, "total").locator("[data-queue-value]")).toHaveText("0");
	await setQueue(request, `counts=${COUNTS}`);
	const refreshed = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui/queue" && response.request().method() === "GET");
	await page.clock.fastForward(31_000);
	await refreshed;
	await expect(figure(page, "total").locator("[data-queue-value]")).toHaveText(FIGURES.total);
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "known");
});

test.describe("dashboard mail-flow card", () => {
	const card = (page) => page.locator(CARD);
	const queued = (page) => overviewValue(page, "mail-flow", "Queued");
	const deferred = (page) => overviewValue(page, "mail-flow", "Deferred");
	test("shows the total and the deferred count with the quality of the reading", async ({ page, request }) => {
		await setQueue(request, `counts=${COUNTS}`);
		await page.goto("/ui/dashboard");
		await expect(queued(page)).toHaveText(FIGURES.total);
		await expect(deferred(page)).toHaveText(FIGURES.deferred);
		await expect(card(page)).not.toHaveAttribute("data-quality", /^(stale|unknown)$/);
		await expect(page.locator(`${CARD} a[href="/ui/queue"]`)).toBeVisible();
	});
	test("tells 0, Unknown and an outdated reading apart", async ({ page, request }) => {
		await setQueue(request, "counts=0,0,0,0");
		await page.goto("/ui/dashboard");
		await expect(queued(page)).toHaveText("0");
		await expect(deferred(page)).toHaveText("0");
		await setQueue(request, "mode=unreadable");
		await page.reload();
		await expect(card(page)).toHaveAttribute("data-quality", "unknown");
		await expect(queued(page)).toHaveText("Unknown");
		await expect(page.locator('[data-gap="queue"]')).toBeVisible();
		await setQueue(request, "mode=unsupported");
		await page.reload();
		await expect(card(page)).toHaveAttribute("data-quality", "unknown");
		await expect(queued(page)).toHaveText("Unknown");
		await setQueue(request, `counts=${COUNTS}&age=${STALE_AGE}`);
		await page.reload();
		await expect(card(page)).toHaveAttribute("data-quality", "stale");
		await expect(queued(page)).toHaveText(FIGURES.total);
		await expect(card(page).locator("[data-quality-label]")).not.toBeEmpty();
	});
});
test("the page is readable in the light and the dark theme", async ({ page, request }) => {
	await setQueue(request, `counts=${COUNTS}`);
	await page.goto("/ui/queue");
	const background = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
	const colors = {};
	for (const theme of ["light", "dark"]) {
		await setTheme(page, theme);
		await expect(figure(page, "total").locator("[data-queue-value]")).toBeVisible();
		await expect(figure(page, "deferred").locator(".queue-figure-note")).toBeVisible();
		colors[theme] = await background();
	}
	expect(colors.light).not.toBe(colors.dark);
});

test("the figures fit a narrow viewport without sideways scrolling", async ({ page, request }) => {
	await setQueue(request, `counts=${COUNTS}`);
	await page.setViewportSize({ width: 360, height: 740 });
	await page.goto("/ui/queue");
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "known");
	for (const name of Object.keys(FIGURES)) await expect(figure(page, name)).toBeVisible();
	expect(await overflowsHorizontally(page)).toBe(false);
});
