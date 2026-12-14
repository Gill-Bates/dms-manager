//
// tests/layout/browser/queue.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Mail queue (/ui/queue and the dashboard tile): 0, Unknown, Unsupported and an outdated reading stay apart; only the tile shows a
// measurement time. The simulated adapter is driven through /external/queue; the page offers no way to change the queue.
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
// A number that cannot be shown reads "n/a"; the state is on the badge the figure references.
const NA = "n/a";

// The server observes DMS every 10 seconds and pushes a change over the event stream.
const PUSH_TIMEOUT = 25_000;

async function setQueue(request, query) {
	const answer = await request.post(`${CONTROL_URL}/external/queue?${query}`);
	expect(answer.ok()).toBe(true);
}

const figure = (page, name) => page.locator(`${PAGE} [data-queue-figure="${name}"]`);
const pageState = (page) => page.locator(`${PAGE} [data-queue-state]`);

test.afterEach(async ({ request }) => {
	await setQueue(request, "counts=0,0,0,0");
});

test("a known queue shows every figure with its description and no measurement time", async ({ page, request }) => {
	await setQueue(request, `counts=${COUNTS}`);
	await page.goto("/ui/queue");
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "known");
	await expect(pageState(page)).toHaveAttribute("data-queue-stale", "false");
	for (const [name, value] of Object.entries(FIGURES)) {
		await expect(figure(page, name).locator("dt")).toHaveText(NAMES[name]);
		await expect(figure(page, name).locator("[data-queue-value]")).toHaveText(value);
		await expect(figure(page, name).locator(".queue-figure-note")).not.toBeEmpty();
	}
	await expect(page.locator(`${PAGE} [data-queue-badge]`)).toHaveText("Messages waiting");
	await expect(page.locator(`${PAGE} [data-queue-summary], ${PAGE} [data-queue-measured]`)).toHaveCount(0);
});

test("simulated zero counts are labelled as simulated", async ({ page }) => {
	await page.goto("/ui/queue");
	await expect(page.locator("[data-queue-simulated]")).toContainText("Simulated data");
	await expect(page.locator("[data-queue-announcement]")).toHaveText("Simulated data: Queue empty.");
	await expect(page.locator("[data-queue-value]")).toHaveText(["0", "0", "0", "0"]);
});

test("0, Unknown, Unsupported and an outdated reading are four different presentations", async ({ page, request }) => {
	const badge = page.locator(`${PAGE} [data-queue-badge]`);
	const total = figure(page, "total").locator("[data-queue-value]");
	await setQueue(request, "counts=0,0,0,0");
	await page.goto("/ui/queue");
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "zero");
	await expect(total).toHaveText("0");
	await expect(badge).toHaveCount(0);

	await setQueue(request, "mode=unreadable");
	await page.reload();
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "unknown");
	await expect(total).toHaveText(NA);
	await expect(total).toHaveAttribute("aria-describedby", "queue-state-badge");
	await expect(badge.locator(".ui-status")).toHaveText("Unknown");
	await expect(badge.locator("[data-queue-reason]")).not.toBeEmpty();

	await setQueue(request, "mode=unsupported");
	await page.reload();
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "unsupported");
	await expect(total).toHaveText(NA);
	await expect(total).toHaveAttribute("aria-describedby", "queue-state-badge");
	await expect(badge).toHaveText("Not supported");

	await setQueue(request, `counts=${COUNTS}&age=${STALE_AGE}`);
	await page.reload();
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "stale");
	await expect(pageState(page)).toHaveAttribute("data-queue-stale", "true");
	await expect(total).toHaveText(FIGURES.total);
	await expect(total).not.toHaveAttribute("aria-describedby");
	await expect(badge).toHaveText("Unknown");
});

test("an unreadable queue after a good reading shows no count", async ({ page, request }) => {
	await setQueue(request, `counts=${COUNTS}`);
	await page.goto("/ui/queue");
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "known");
	await setQueue(request, "mode=unreadable");
	await page.reload();
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "unknown");
	await expect(figure(page, "deferred").locator("[data-queue-value]")).toHaveText(NA);
	await expect(page.locator(`${PAGE} [data-queue-badge] .ui-status`)).toHaveText("Unknown");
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

test("the figures follow a queue change pushed by the server without a reload", async ({ page, request }) => {
	await setQueue(request, "counts=0,0,0,0");
	await page.goto("/ui/queue");
	await expect(page.locator(LIVE)).not.toHaveAttribute("hx-trigger", /every/);
	await expect(figure(page, "total").locator("[data-queue-value]")).toHaveText("0");
	await setQueue(request, `counts=${COUNTS}`);
	await expect(figure(page, "total").locator("[data-queue-value]")).toHaveText(FIGURES.total, { timeout: PUSH_TIMEOUT });
	await expect(pageState(page)).toHaveAttribute("data-queue-state", "known");
});

test("only queue state changes are announced, not every refreshed count", async ({ page, request }) => {
	await setQueue(request, `counts=${COUNTS}`);
	await page.goto("/ui/queue");
	const announcement = page.locator(`${PAGE} [data-queue-announcement]`);
	await expect(announcement).toContainText("Messages waiting");

	// Count the announcement's own mutations: a rewrite of the same text still changes the node.
	await page.evaluate(() => {
		window.announcementMutations = 0;
		new MutationObserver((records) => {
			window.announcementMutations += records.length;
		}).observe(document.querySelector("[data-queue-announcement]"), { childList: true, characterData: true, subtree: true });
	});
	const mutations = () => page.evaluate(() => window.announcementMutations);

	await setQueue(request, "counts=8,4,3,1");
	await expect(figure(page, "total").locator("[data-queue-value]")).toHaveText("8", { timeout: PUSH_TIMEOUT });
	expect(await mutations()).toBe(0);

	await setQueue(request, "counts=0,0,0,0");
	await expect(announcement).toHaveText("Queue empty.", { timeout: PUSH_TIMEOUT });
	// Exactly one: the count-only push before it must not have added a second.
	expect(await mutations()).toBe(1);
});

test.describe("dashboard mail-flow card", () => {
	const card = (page) => page.locator(CARD);
	const queued = (page) => overviewValue(page, "mail-flow", "Queued");
	const deferred = (page) => card(page).locator(".ui-metric-note").filter({ hasText: /deferred/ });
	test("shows the total and the deferred count with the quality of the reading", async ({ page, request }) => {
		await setQueue(request, `counts=${COUNTS}`);
		await page.goto("/ui/dashboard");
		await expect(queued(page)).toHaveText(FIGURES.total);
		await expect(deferred(page)).toHaveText(`Messages in the queue, ${FIGURES.deferred} deferred`);
		await expect(card(page)).not.toHaveAttribute("data-quality", /^(stale|unknown)$/);
		await expect(page.locator(`${CARD} a[href="/ui/queue"]`)).toBeVisible();
	});
	test("tells 0, Unknown and an outdated reading apart", async ({ page, request }) => {
		await setQueue(request, "counts=0,0,0,0");
		await page.goto("/ui/dashboard");
		await expect(queued(page)).toHaveText("0");
		await expect(deferred(page)).toHaveCount(0);
		await setQueue(request, "mode=unreadable");
		await page.reload();
		await expect(card(page)).toHaveAttribute("data-quality", "unknown");
		await expect(queued(page)).toHaveText(NA);
		await expect(deferred(page)).toHaveCount(0);
		await card(page).getByRole("link", { name: /Mail flow/ }).click();
		await expect(pageState(page)).toHaveAttribute("data-queue-state", "unknown");
		await expect(figure(page, "deferred").locator("[data-queue-value]")).toHaveText(NA);
		await setQueue(request, "mode=unsupported");
		await page.goto("/ui/dashboard");
		await expect(card(page)).toHaveAttribute("data-quality", "unknown");
		await expect(queued(page)).toHaveText(NA);
		await setQueue(request, `counts=${COUNTS}&age=${STALE_AGE}`);
		await page.reload();
		await expect(card(page)).toHaveAttribute("data-quality", "stale");
		await expect(queued(page)).toHaveText(FIGURES.total);
		await expect(deferred(page)).toHaveText(`Messages in the queue, ${FIGURES.deferred} deferred (outdated)`);
		await card(page).getByRole("link", { name: /Mail flow/ }).click();
		await expect(pageState(page)).toHaveAttribute("data-queue-state", "stale");
		await expect(page.locator(`${PAGE} [data-queue-badge]`)).toHaveText("Unknown");
		await expect(figure(page, "total").locator("[data-queue-value]")).toHaveText(FIGURES.total);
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
