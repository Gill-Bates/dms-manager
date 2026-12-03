//
// tests/layout/browser/quota-usage.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Quota tile against the prototype's demo snapshot: one near-full, one unlimited and one unreadable mailbox.
// Two browser contexts (de-DE and en-US) must show different numbers in the table and the chart tooltip.
import { expect, test } from "./fixtures.mjs";
import { chartPointsReady, resetDashboardLayout, showOptionalTiles } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });

const CHART = "#chart-quota-usage";
const TILE = "#tile-quota-usage";
const CHARTED = 4;
const CONTEXTS = [
	{ locale: "de-DE", timezoneId: "Europe/Berlin" },
	{ locale: "en-US", timezoneId: "America/New_York" },
];

const chartReady = (page) => chartPointsReady(page, CHART, CHARTED);

async function tooltipLine(page) {
	await page.evaluate((selector) => {
		const chart = window.Chart.getChart(document.querySelector(selector));
		const active = [{ datasetIndex: 0, index: 0 }];
		chart.tooltip.setActiveElements(active, { x: 0, y: 0 });
		chart.setActiveElements(active);
		chart.update();
	}, CHART);
	await expect.poll(() => page.evaluate((selector) => window.Chart.getChart(document.querySelector(selector)).tooltip.body?.[0]?.lines[0] ?? "", CHART)).not.toBe("");
	return page.evaluate((selector) => window.Chart.getChart(document.querySelector(selector)).tooltip.body[0].lines[0], CHART);
}

async function readWidget(newContext, spec) {
	const context = await newContext({ ...spec, viewport: { width: 1280, height: 900 } });
	try {
		const page = await context.newPage();
		await showOptionalTiles(page, ["quota-usage"]);
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await page.locator(`${TILE} summary`).click();
		const rows = page.locator(`${TILE} [data-quota-row]`);
		await expect(rows).toHaveCount(6);
		const cell = (address, index) => page.locator(`${TILE} [data-address="${address}"] td`).nth(index);
		await expect(page.locator(`${TILE} [data-bytes][data-init]`).first()).toBeVisible();
		return {
			used: await cell("anna@example.org", 0).innerText(),
			percent: await cell("anna@example.org", 2).innerText(),
			unlimitedUsed: await cell("erika@example.net", 0).innerText(),
			unlimitedShare: await cell("erika@example.net", 2).innerText(),
			unknownStatus: await cell("frank@example.org", 3).innerText(),
			unknownShare: await cell("frank@example.org", 2).innerText(),
			tooltip: await tooltipLine(page),
			labels: await page.evaluate((selector) => window.Chart.getChart(document.querySelector(selector)).data.labels, CHART),
			max: await page.evaluate((selector) => Math.max(...window.Chart.getChart(document.querySelector(selector)).data.datasets[0].data), CHART),
			aria: await page.locator(CHART).getAttribute("aria-label"),
			state: await page.locator(TILE).getAttribute("data-tile-state"),
		};
	} finally {
		await resetDashboardLayout(context.pages()[0]);
		await context.close();
	}
}

test("the widget shows locale-specific numbers in the table and the chart tooltip", async ({ newContext }) => {
	const [german, english] = [await readWidget(newContext, CONTEXTS[0]), await readWidget(newContext, CONTEXTS[1])];
	expect(german.used).toMatch(/4,8\s?GiB/);
	expect(english.used).toMatch(/4\.8\s?GiB/);
	expect(german.tooltip).toContain("4,8");
	expect(english.tooltip).toContain("4.8");
	expect(german.tooltip).not.toBe(english.tooltip);
	expect(german.percent).not.toBe(english.percent);
	for (const result of [german, english]) {
		expect(result.percent).toMatch(/9\d/);
		expect(result.unlimitedUsed).toMatch(/GiB|MiB/);
		expect(result.unlimitedShare).toBe("–");
		expect(result.unknownStatus).toBe("Unreadable");
		expect(result.unknownShare).toBe("–");
		expect(result.labels).toHaveLength(CHARTED);
		expect(result.labels.join(" ")).not.toMatch(/frank|erika/);
		expect(result.max).toBeLessThanOrEqual(100);
		expect(result.aria).toMatch(/Quota usage per mailbox: \d.*anna@example\.org/);
		expect(result.state).toBe("simulated");
	}
});

test("the chart is sorted descending and refreshes through chart.update() on the same canvas", async ({ page }) => {
	await showOptionalTiles(page, ["quota-usage"]);
	await page.goto("/ui/dashboard");
	await chartReady(page);
	const values = await page.evaluate((selector) => window.Chart.getChart(document.querySelector(selector)).data.datasets[0].data, CHART);
	expect([...values].sort((first, second) => second - first)).toEqual(values);
	const canvas = await page.locator(CHART).elementHandle();
	await page.evaluate((selector) => {
		const chart = window.Chart.getChart(document.querySelector(selector));
		window.__quotaUpdates = 0;
		const original = chart.update.bind(chart);
		chart.update = (...args) => {
			window.__quotaUpdates += 1;
			return original(...args);
		};
	}, CHART);
	const fragment = page.waitForRequest((request) => request.url().endsWith("/ui/dashboard/tiles/quota-usage"));
	await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
	await fragment;
	await expect.poll(() => page.evaluate(() => window.__quotaUpdates)).toBeGreaterThan(0);
	expect(await canvas.evaluate((element, selector) => element === document.querySelector(selector), CHART)).toBe(true);
	await expect(page.locator(`${TILE} [data-quota-data] table`)).toBeAttached();
	await resetDashboardLayout(page);
});

test("quota monitoring is its own tab on the Mailboxes page and the Create mailbox button belongs to the Mailboxes tab", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	const tabs = page.getByRole("tablist", { name: "Mailbox management" });
	await expect(tabs.getByRole("tab")).toHaveText([/Mailboxes\s*$/, /Quota monitoring\s*$/]);
	const create = page.getByRole("link", { name: "Create mailbox" });
	await expect(create).toBeVisible();
	await expect(page.locator("[data-quota-section]")).toBeHidden();
	await tabs.getByRole("tab", { name: "Quota monitoring" }).click();
	await expect(page).toHaveURL(/\/ui\/mailboxes#quota$/);
	await expect(create).toBeHidden();
	await expect(page.locator("[data-quota-section]")).toBeVisible();
	await expect(page.getByRole("region", { name: "Quota usage per mailbox" }).getByRole("table", { name: "Quota usage per mailbox" })).toBeVisible();
	await expect(page.locator("[data-quota-row]")).toHaveCount(6);
	await tabs.getByRole("tab", { name: "Mailboxes" }).click();
	await expect(create).toBeVisible();
	await expect(page.locator("[data-quota-section]")).toBeHidden();
});

test("a deep link to #quota opens the Quota monitoring tab", async ({ page }) => {
	await page.goto("/ui/mailboxes#quota");
	await expect(page.getByRole("tab", { name: "Quota monitoring" })).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("[data-quota-section]")).toBeVisible();
	await expect(page.getByRole("link", { name: "Create mailbox" })).toBeHidden();
});
