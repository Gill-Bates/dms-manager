//
// tests/layout/browser/quota-usage.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Quota tile against the prototype's demo snapshot: one near-full, one unlimited and one unreadable mailbox.
// Two browser contexts (de-DE and en-US) must show different numbers in the table and the chart tooltip.
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, chartPointsReady, resetDashboardLayout, resetServerState, showOptionalTiles } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });
test.afterEach(async ({ page }) => {
	await resetDashboardLayout(page);
});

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
			otherUsed: [await cell("bernd@example.org", 0).innerText(), await cell("carla@example.net", 0).innerText(), await cell("dieter@example.com", 0).innerText()],
			unlimitedUsed: await cell("erika@example.net", 0).innerText(),
			unlimitedLimit: await cell("erika@example.net", 1).innerText(),
			unlimitedShare: await cell("erika@example.net", 2).innerText(),
			unlimitedStatus: await cell("erika@example.net", 3).innerText(),
			unknownUsed: await cell("frank@example.org", 0).innerText(),
			unknownLimit: await cell("frank@example.org", 1).innerText(),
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
	expect(german.otherUsed).toEqual([expect.stringMatching(/3,2\s?GiB/), expect.stringMatching(/1,1\s?GiB/), expect.stringMatching(/210\s?MiB/)]);
	expect(english.otherUsed).toEqual([expect.stringMatching(/3\.2\s?GiB/), expect.stringMatching(/1\.1\s?GiB/), expect.stringMatching(/210\s?MiB/)]);
	expect(german.tooltip).toContain("4,8");
	expect(english.tooltip).toContain("4.8");
	expect(german.tooltip).not.toBe(english.tooltip);
	expect(german.percent).not.toBe(english.percent);
	for (const result of [german, english]) {
		expect(result.percent).toMatch(/9\d/);
		expect(result.unlimitedUsed).toMatch(/GiB|MiB/);
		expect([result.unlimitedLimit, result.unlimitedShare, result.unknownUsed, result.unknownLimit, result.unknownShare]).toEqual(Array(5).fill("n/a"));
		expect(result.unlimitedStatus).toMatch(/^Disabled\s+No quota limit set$/);
		expect(result.unknownStatus).toMatch(/^Unknown\s+No reason was reported for this mailbox$/);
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
});

test("a real pointer over the first bar shows the tooltip inside the canvas and the viewport", async ({ page }) => {
	await showOptionalTiles(page, ["quota-usage"]);
	await page.goto("/ui/dashboard");
	await chartReady(page);
	await page.locator(CHART).scrollIntoViewIfNeeded();
	const point = await page.evaluate((selector) => {
		const canvas = document.querySelector(selector);
		const center = window.Chart.getChart(canvas).getDatasetMeta(0).data[0].getCenterPoint();
		const box = canvas.getBoundingClientRect();
		return { x: box.left + center.x, y: box.top + center.y };
	}, CHART);
	await page.mouse.move(point.x - 20, point.y);
	await page.mouse.move(point.x, point.y);
	const tooltip = () => page.evaluate((selector) => {
		const canvas = document.querySelector(selector);
		const { tooltip: shown } = window.Chart.getChart(canvas);
		const box = canvas.getBoundingClientRect();
		return {
			opacity: shown.opacity,
			line: shown.body?.[0]?.lines[0] ?? "",
			inCanvas: shown.x >= 0 && shown.y >= 0 && shown.x + shown.width <= box.width && shown.y + shown.height <= box.height,
			inViewport: box.left + shown.x >= 0 && box.top + shown.y >= 0
				&& box.left + shown.x + shown.width <= window.innerWidth && box.top + shown.y + shown.height <= window.innerHeight,
		};
	}, CHART);
	await expect.poll(async () => (await tooltip()).opacity).toBe(1);
	const shown = await tooltip();
	expect(shown.line).not.toBe("");
	expect(shown.inCanvas).toBe(true);
	expect(shown.inViewport).toBe(true);
	await page.mouse.move(2, 2);
	await expect.poll(async () => (await tooltip()).opacity).toBe(0);
	expect(await tooltipLine(page)).toBe(shown.line);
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
const READ_TIMEOUT_MS = 30000;
const ICON_MAX_WIDTH = 24;
const ANALYZING_WORD = ".ui-status-analyzing > span:not(.material-icons)";

async function holdQuotaRead(request, mode) {
	expect((await request.post(`${CONTROL_URL}/external/quota-read?mode=${mode}`)).ok()).toBe(true);
}

test("a pending first read shows Analyzing per row and the dashboard tile fills in without a reload", async ({ page, request }) => {
	await showOptionalTiles(page, ["quota-usage"]);
	await holdQuotaRead(request, "pending");
	try {
		await page.goto("/ui/dashboard");
		await expect(page.locator(`${TILE} [data-quota-row]`)).toHaveCount(6);
		await expect(page.locator(`${TILE} ${ANALYZING_WORD}`)).toHaveCount(6);
		await expect(page.locator(`${TILE} ${ANALYZING_WORD}`).first()).toHaveText("Analyzing");
		const pendingUsed = page.locator(`${TILE} [data-quota-row]`).first().locator("td").nth(0);
		await expect(pendingUsed.locator(".ui-status-analyzing")).toHaveCount(1);
		await expect(pendingUsed).not.toContainText(/n\/a|–/);
		const icon = page.locator(`${TILE} .ui-status-analyzing .material-icons`).first();
		await expect(icon).toHaveText("hourglass_empty");
		expect((await icon.boundingBox()).width).toBeLessThan(ICON_MAX_WIDTH);
		await holdQuotaRead(request, "ready");
		await expect(page.locator(`${TILE} .ui-status-analyzing`)).toHaveCount(0, { timeout: READ_TIMEOUT_MS });
		await expect(page.locator(TILE)).not.toHaveAttribute("data-pending", /.*/);
		await expect(page.locator(`${TILE} [data-address="anna@example.org"] td`).nth(0)).toHaveText(/\d\s?GiB/);
	} finally {
		await holdQuotaRead(request, "ready");
	}
});

test("the Quota monitoring tab shows Analyzing and replaces it with the result by itself", async ({ page, request }) => {
	await holdQuotaRead(request, "pending");
	try {
		await page.goto("/ui/mailboxes#quota");
		await expect(page.locator(`[data-quota-section] ${ANALYZING_WORD}`)).toHaveCount(6);
		await expect(page.locator("[data-quota-section]")).toHaveAttribute("aria-live", "polite");
		await holdQuotaRead(request, "ready");
		await expect(page.locator("[data-quota-section] .ui-status-analyzing")).toHaveCount(0, { timeout: READ_TIMEOUT_MS });
		await expect(page.locator("[data-quota-section]")).not.toHaveAttribute("data-pending-refresh", /.*/);
		await expect(page.locator("[data-quota-row]")).toHaveCount(6);
	} finally {
		await holdQuotaRead(request, "ready");
	}
});

test("the pending hourglass turns only when motion is allowed and never shows for a final state", async ({ page, request }) => {
	await holdQuotaRead(request, "pending");
	try {
		await page.goto("/ui/mailboxes#quota");
		const icon = page.locator("[data-quota-section] .ui-status-analyzing .material-icons").first();
		await page.emulateMedia({ reducedMotion: "no-preference" });
		await expect(icon).toHaveCSS("animation-name", "ui-status-flip");
		await page.emulateMedia({ reducedMotion: "reduce" });
		await expect(icon).toHaveCSS("animation-name", "none");
	} finally {
		await holdQuotaRead(request, "ready");
	}
	await page.reload();
	await expect(page.locator("[data-quota-row]")).toHaveCount(6);
	await expect(page.locator("[data-quota-section] .material-icons")).toHaveCount(0);
});

test("a mailbox without a limit shows the Disabled badge and every empty number slot says n/a and points to its status", async ({ page }) => {
	await page.goto("/ui/mailboxes#quota");
	const slots = (address, indexes) => indexes.map((index) => page.locator(`[data-quota-section] [data-address="${address}"] td`).nth(index));
	for (const [address, empty, word] of [["erika@example.net", [1, 2], "Disabled"], ["frank@example.org", [0, 1, 2], "Unknown"]]) {
		const status = page.locator(`[data-quota-section] [data-address="${address}"] td`).nth(3);
		await expect(status).toContainText(word);
		const stateId = await status.getAttribute("id");
		for (const slot of slots(address, empty)) {
			await expect(slot).toHaveText("n/a");
			await expect(slot.locator("span")).toHaveAttribute("aria-describedby", stateId);
		}
	}
	await expect(slots("erika@example.net", [0])[0].locator("[data-bytes]")).toBeVisible();
});

test.describe("usage below one MiB is shown in KiB", () => {
	test.use({ locale: "en-US" });

	test.beforeEach(async ({ request }) => {
		await holdQuotaRead(request, "kib");
	});

	// The reset restores the demo snapshot; the Ready mode alone would keep the KiB rows.
	test.afterEach(async ({ request }) => {
		await resetServerState(request);
	});

	test("the Quota monitoring table, the Storage usage column and the chart tooltip use KiB, and a mailbox without a limit stays Disabled", async ({ page }) => {
		await page.goto("/ui/mailboxes#quota");
		const row = (address) => page.locator(`[data-quota-section] [data-address="${address}"] td`);
		await expect(row("anna@example.org").nth(0)).toHaveText(/900\s?KiB/);
		await expect(row("anna@example.org").nth(1)).toHaveText(/1\s?MiB/);
		await expect(row("carla@example.net").nth(0)).toHaveText(/64\s?KiB/);
		await expect(row("erika@example.net").nth(0)).toHaveText(/8\s?KiB/);
		await expect(row("erika@example.net").nth(3)).toContainText(/Disabled\s+No quota limit set/);
		await page.goto("/ui/mailboxes");
		const usage = page.locator("main tbody tr").filter({ has: page.locator("th", { hasText: "anna@example.org" }) }).locator("td").nth(1);
		await expect(usage.locator("[data-bytes]")).toHaveText(/900\s?KiB/);
		await showOptionalTiles(page, ["quota-usage"]);
		await page.goto("/ui/dashboard");
		await chartPointsReady(page, CHART, 3);
		expect(await tooltipLine(page)).toMatch(/KiB/);
	});
});

test.describe("the Storage usage column of the Mailboxes list", () => {
	test.use({ locale: "en-US" });

	test("shows bytes in binary units, n/a with its reason hidden for assistive technology, and Analyzing while the read is pending", async ({ page, request }) => {
		const usage = (address) => page.locator("main tbody tr").filter({ has: page.locator("th", { hasText: address }) }).locator("td").nth(1);
		await page.goto("/ui/mailboxes");
		await expect(page.getByRole("columnheader", { name: "Storage usage" })).toBeVisible();
		await expect(usage("anna@example.org").locator("[data-bytes]")).toHaveText(/4\.8\s?GiB/);
		await expect(usage("bert@example.org")).toContainText("n/a");
		await expect(usage("bert@example.org").locator(".u-visually-hidden")).toContainText("Unknown");
		await holdQuotaRead(request, "pending");
		try {
			await page.goto("/ui/mailboxes");
			await expect(usage("anna@example.org").locator(".ui-status-analyzing")).toHaveCount(1);
			await expect(usage("anna@example.org")).not.toContainText(/n\/a|–|GiB/);
			// bert is not in the snapshot, so its read is not pending and stays n/a.
			await expect(usage("bert@example.org")).toContainText("n/a");
			await expect(usage("bert@example.org").locator(".ui-status-analyzing")).toHaveCount(0);
		} finally {
			await holdQuotaRead(request, "ready");
		}
	});
});
