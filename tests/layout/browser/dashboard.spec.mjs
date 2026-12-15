//
// tests/layout/browser/dashboard.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Dashboard: the operator overview (status header and four core cards), the optional tiles that "Edit dashboard"
// shows, tile fragments over HTMX, the chart canvas that is never replaced, gaps as interruptions, the widgets
// dialog, the stored layout v1 to v2 migration, viewport fit and the CSP with Chart.js and GridStack.
// The report screenshots of both states are attached to every run.
import { expect, test } from "./fixtures.mjs";
import {
	CONTROL_URL, DASHBOARD_LAYOUT_VERSION, OPTIONAL_TILES, chartPointsReady, cspViolations, layoutIssues, overflowsHorizontally, reportScreenshot, resetDashboardLayout, setTheme, showOptionalTiles, unsafeHeaders, watchCsp,
} from "./support.mjs";
// The spec changes server state (accounts, queue, sources, stored layout); each test starts from the server baseline.
test.use({ pristine: true });
test.use({ viewport: { width: 1280, height: 900 } });
const CARDS = ["system", "mail-flow", "open-issues", "mailboxes"];
const OPTIONAL = OPTIONAL_TILES;
const QUOTA_KEY = "mailbox.anna@example.org.quota";
const QUOTA_BYTES = 4096;
const CHART = "#chart-traffic-24h";
const HOURS = 24;
const FIT_VIEWPORTS = [{ width: 1440, height: 900 }, { width: 1366, height: 768 }];
const V1_CORE = [
	{ id: "mailboxes", x: 0, y: 0, w: 3, h: 1 },
	{ id: "queue", x: 3, y: 0, w: 3, h: 1 },
	{ id: "dms-status", x: 9, y: 0, w: 3, h: 1 },
	{ id: "pending-changes", x: 8, y: 1, w: 4, h: 1 },
	{ id: "drift", x: 8, y: 2, w: 4, h: 1 },
];
const V1_OPTIONAL = [
	{ id: "spam-rate", x: 6, y: 0, w: 3, h: 1 },
	{ id: "traffic-24h", x: 0, y: 1, w: 8, h: 2 },
	{ id: "quota-usage", x: 0, y: 3, w: 12, h: 2 },
];
const resetLayout = resetDashboardLayout;
/** Presses on the middle of a box and drags by an offset; the end point stays inside the viewport, because Firefox drops a release outside it. */
async function dragBox(page, box, dx, dy) {
	const { width, height } = page.viewportSize();
	const startX = box.x + box.width / 2;
	const startY = box.y + box.height / 2;
	await page.mouse.move(startX, startY);
	await page.mouse.down();
	await page.mouse.move(Math.min(startX + dx, width - 2), Math.min(startY + dy, height - 2), { steps: 16 });
	await page.mouse.up();
}
async function storedLayout(page) {
	return (await page.request.get("/api/v1/me/dashboard-layout")).json();
}
const showOptional = showOptionalTiles;
/**
 * "partial": no readable service status, queue, spam statistics, logs or quota source; "healthy": every service
 * has a current successful check; "core-partial", "core-failed", "rspamd-failed", "stale" and "profile-gaps" change
 * one aspect of that (see server.py).
 */
async function setSources(request, mode) {
	expect((await request.post(`${CONTROL_URL}/external/sources?mode=${mode}`)).ok()).toBe(true);
}
const chartReady = (page) => chartPointsReady(page, CHART, HOURS);
const settle = (page) => page.evaluate(async () => {
	await document.fonts.ready;
	await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
});
const CONTENT = ".ui-card-title, .ui-status, .tile-value, .tile-caption, .tile-empty, .tile a, .tile summary";
/** Names the tile content that a visible grip or resize handle covers. */
function coveredContent(page) {
	return page.evaluate((selector) => {
		const overlap = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
		const covered = [];
		const controls = document.querySelectorAll("[data-dashboard-drag-handle], .ui-resizable-se");
		for (const control of controls) {
			const box = control.getBoundingClientRect();
			if (box.width === 0 || box.height === 0) {
				continue;
			}
			for (const item of control.closest("[data-tile-slot]").querySelectorAll(selector)) {
				const rect = item.getBoundingClientRect();
				if (rect.width > 0 && overlap(box, rect)) {
					covered.push(`${control.className || "grip"} covers ${item.className || item.tagName}`);
				}
			}
		}
		return covered;
	}, CONTENT);
}
/** Elements of the overview that use the success colour: only a verified healthy state may show it. */
function greenElements(page) {
	return page.evaluate(() => {
		const probe = document.createElement("span");
		probe.style.color = "var(--color-success-fg)";
		probe.style.backgroundColor = "var(--color-success-bg)";
		document.body.append(probe);
		const green = new Set([getComputedStyle(probe).color, getComputedStyle(probe).backgroundColor]);
		probe.remove();
		const found = [];
		for (const element of document.querySelectorAll("#dashboard-overview, #dashboard-overview *")) {
			const style = getComputedStyle(element);
			for (const value of [style.color, style.backgroundColor, style.borderInlineStartColor, style.borderTopColor]) {
				if (green.has(value)) {
					found.push(`${element.className || element.tagName}: ${value}`);
				}
			}
		}
		return found;
	});
}
/** The overview and the grid measured against the content area, plus the horizontal document overflow. */
function fit(page) {
	return page.evaluate(() => {
		const content = document.querySelector(".page-content").getBoundingClientRect();
		const bottom = (selector) => document.querySelector(selector).getBoundingClientRect().bottom;
		const scroller = document.querySelector(".page-content");
		return {
			overview: bottom("#dashboard-overview") <= content.bottom,
			grid: bottom("#dashboard-grid") <= content.bottom,
			noScroll: scroller.scrollHeight <= scroller.clientHeight + 1,
			noHorizontal: document.documentElement.scrollWidth <= window.innerWidth,
		};
	});
}
async function shoot(page, state, device) {
	await settle(page);
	await reportScreenshot(page, { path: test.info().outputPath(`${state}-${device}.png`), fullPage: true });
}
test.describe("Operator overview", () => {
	test.beforeEach(async ({ page, request }) => {
		await setSources(request, "normal");
		await resetLayout(page);
	});
	test.afterEach(async ({ request }) => {
		await setSources(request, "normal");
	});
	test("healthy state: header, next action and four core cards, with no optional tile, chart, table or state badge", async ({ page, request }) => {
		await setSources(request, "healthy");
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/ui/dashboard");
		const header = page.locator("#card-system[data-overview-state]");
		await expect(header).toHaveAttribute("data-overview-state", "healthy");
		await expect(header.locator("[data-overview-label]")).toHaveText("Healthy");
		await expect(page.locator(".overview-card")).toHaveCount(CARDS.length);
		for (const id of CARDS) {
			await expect(page.locator(`#card-${id}`)).toBeVisible();
		}
		await expect(page.locator("article[data-tile]:visible")).toHaveCount(0);
		await expect(page.locator("#dashboard-overview canvas, #dashboard-overview table")).toHaveCount(0);
		await expect(page.locator('#card-mailboxes a[href="/ui/mailboxes"]')).toBeVisible();
		await expect(page.locator("#card-mailboxes .overview-sub")).toContainText("Simulated data");
		await expect(page.locator("#dashboard-overview .ui-status-success, #dashboard-overview .ui-status-danger")).toHaveCount(0);
		await expect(page.locator("main")).not.toContainText(/Available\b/);
		await expect(page.locator("main")).not.toContainText(/read-only|readonly/i);
		await shoot(page, "healthy", "desktop");
	});
	test("partial state: partially verified, one guided action, gaps with links and no green indicator", async ({ page, request }) => {
		await setSources(request, "partial");
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/ui/dashboard");
		const header = page.locator("#card-system[data-overview-state]");
		await expect(header).toHaveAttribute("data-overview-state", "partially_verified");
		await expect(header.locator("[data-overview-label]")).toHaveText("Partially verified");
		await expect(header).not.toContainText("Verification pending");
		await expect(header.locator("a.ui-card-hero-link")).toHaveAttribute("href", "/ui/system?tab=services");
		await expect(page.locator("#card-system")).toContainText("Core checks: Unknown");
		await expect(page.locator("#card-mail-flow .overview-sub")).toHaveCount(1);
		await expect(page.locator("#card-mail-flow .ui-status")).toHaveCount(0);
		await expect(page.locator("#card-mail-flow [data-gap], #card-mail-flow [data-overview-gaps]")).toHaveCount(0);
		await expect(page.locator("#card-mail-flow")).not.toContainText("statistics are not available");
		await expect(page.locator("#card-mail-flow-detail")).toHaveCount(0);
		await expect(page.locator("#card-mailboxes .overview-sub .ui-status")).toHaveCount(0);
		await expect(page.locator("#card-mailboxes [data-gap]")).toHaveCount(0);
		await expect(page.locator("#dashboard-overview .overview-card a")).toHaveCount(CARDS.length);
		expect(await greenElements(page)).toEqual([]);
		await expect(page.locator("#dashboard-overview canvas, #dashboard-overview table, article[data-tile]:visible, .tile-placeholder:visible")).toHaveCount(0);
		await expect(page.locator("main")).not.toContainText(/Available\b/);
		await shoot(page, "partial", "desktop");
	});
	for (const { width, height } of [{ width: 390, height: 844 }]) {
		test(`both states stay readable and unclipped at ${width}x${height}`, async ({ page, request }) => {
			await page.setViewportSize({ width, height });
			for (const state of ["healthy", "partial"]) {
				await setSources(request, state);
				await page.goto("/ui/dashboard");
				await expect(page.locator(".overview-card")).toHaveCount(CARDS.length);
				expect((await fit(page)).noHorizontal).toBe(true);
				expect(await page.locator(".overview-card, .overview-status").evaluateAll((items) => items.filter((item) => item.scrollWidth > item.clientWidth + 1).length)).toBe(0);
				await shoot(page, state, "390");
			}
		});
	}
	for (const state of ["healthy", "partial"]) {
		test(`fits after load and live resize in both desktop viewports in the ${state} state`, async ({ page, request }) => {
			await setSources(request, state);
			for (const { width, height } of FIT_VIEWPORTS) {
				await page.setViewportSize({ width, height });
				await page.goto("/ui/dashboard");
				await settle(page);
				await expect.poll(() => fit(page)).toEqual({ overview: true, grid: true, noScroll: true, noHorizontal: true });
				const other = FIT_VIEWPORTS.find((viewport) => viewport.width !== width);
				await page.setViewportSize(other);
				await expect.poll(() => fit(page)).toEqual({ overview: true, grid: true, noScroll: true, noHorizontal: true });
				await page.setViewportSize({ width, height });
				await expect.poll(() => fit(page)).toEqual({ overview: true, grid: true, noScroll: true, noHorizontal: true });
				expect((await storedLayout(page)).is_default).toBe(true);
			}
		});
	}
	test("the system card stays inside its box and links to the services page", async ({ page }) => {
		for (const width of [1440, 390]) {
			await page.setViewportSize({ width, height: 844 });
			await page.goto("/ui/dashboard");
			const card = page.locator("#card-system");
			await expect(card).not.toContainText(/Postfix|Dovecot|ClamAV/);
			await expect(card.locator("li, table")).toHaveCount(0);
			expect((await fit(page)).noHorizontal).toBe(true);
			expect(await page.locator(".overview-card").evaluateAll((items) => items.filter((item) => item.scrollWidth > item.clientWidth + 1).length)).toBe(0);
			await card.locator('a[href="/ui/system?tab=services"]').first().click();
			await expect(page).toHaveURL(/\/ui\/system\?tab=services$/);
			await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
		}
	});
});
test.describe("Mail server status", () => {
	test.beforeEach(async ({ page }) => {
		await resetLayout(page);
	});
	test.afterEach(async ({ request }) => {
		await setSources(request, "normal");
	});
	/** Opens the dashboard and returns the header; the state attribute is the state signal. */
	async function open(page, request, mode) {
		await setSources(request, mode);
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/ui/dashboard");
		return page.locator("#card-system[data-overview-state]");
	}
	test("every enabled core check answered: healthy, with the core checks named", async ({ page, request }) => {
		const header = await open(page, request, "healthy");
		await expect(header).toHaveAttribute("data-overview-state", "healthy");
		await expect(page.locator("#card-system")).toContainText("Core checks: 3 of 3 confirmed");
	});
	test("one unconfirmed core check is never healthy and stays recognizable", async ({ page, request }) => {
		const header = await open(page, request, "core-partial");
		await expect(header).toHaveAttribute("data-overview-state", "partially_verified");
		await expect(header.locator("[data-overview-label]")).toHaveText("Partially verified");
		await expect(page.locator("#card-system")).toContainText("Core checks: 2 of 3 confirmed");
		await expect(page.locator("#card-open-issues")).not.toContainText("Rspamd is down");
		expect(await greenElements(page)).toEqual([]);
	});
	test("a proven failed core check is degraded", async ({ page, request }) => {
		const header = await open(page, request, "core-failed");
		await expect(header).toHaveAttribute("data-overview-state", "degraded");
		await expect(header.locator("[data-overview-label]")).toHaveText("Degraded");
		await expect(page.locator("#card-system")).toContainText("Core checks: 2 of 3 confirmed (1 failed)");
		expect(await greenElements(page)).toEqual([]);
	});
	test("a failed Rspamd is reported separately and does not turn healthy core checks into an outage", async ({ page, request }) => {
		const header = await open(page, request, "rspamd-failed");
		await expect(header).toHaveAttribute("data-overview-state", "healthy");
		await expect(page.locator("#card-open-issues")).toContainText("Rspamd is down");
		await expect(page.locator("#card-system")).toContainText("Core checks: 3 of 3 confirmed");
	});
	test("an outdated successful check no longer counts as a current proof", async ({ page, request }) => {
		const header = await open(page, request, "stale");
		await expect(header).toHaveAttribute("data-overview-state", "partially_verified");
		await expect(page.locator("#card-system")).toContainText("(outdated)");
		expect(await greenElements(page)).toEqual([]);
	});
	test("services disabled in the profile or without a check do not block healthy and are labelled in the service list", async ({ page, request }) => {
		const header = await open(page, request, "profile-gaps");
		await expect(header).toHaveAttribute("data-overview-state", "healthy");
		const answer = await page.request.get("/ui/dashboard/tiles/dms-status");
		expect(answer.ok()).toBe(true);
		await page.setContent(await answer.text());
		await expect(page.locator("[data-services-state]")).toHaveAttribute("data-services-state", "healthy");
		await expect(page.locator(".ui-metric-value")).toContainText("All services healthy");
		await expect(page.locator("[data-services-caption]")).toHaveText(/^\d+ checked · \d+ not observable · \d+ disabled$/);
		// Only an affected service is listed, so disabled and unchecked services add no row.
		await expect(page.locator("li[data-service], .tile-service-scroll")).toHaveCount(0);
	});
	test("an unreadable service source is partially verified, never verification pending", async ({ page, request }) => {
		const header = await open(page, request, "partial");
		await expect(header).not.toHaveAttribute("data-overview-state", "verification_pending");
		await expect(header).toHaveAttribute("data-overview-state", "partially_verified");
	});
});
test.describe("overview and tile fragments", () => {
	test.beforeEach(async ({ page }) => {
		await resetLayout(page);
	});
	test("the overview refreshes over HTMX and shows a new pending change", async ({ page }) => {
		await page.goto("/ui/dashboard");
		const value = page.locator("#card-open-issues-detail li").first();
		await expect(value).toHaveText("0 pending changes");
		const headers = await unsafeHeaders(page.context());
		const created = await (await page.request.post("/api/v1/change-sets", { headers })).json();
		try {
			const staged = await page.request.post(`/api/v1/change-sets/${created.id}/changes`, {
				headers,
				data: { key: QUOTA_KEY, value: QUOTA_BYTES },
			});
			expect(staged.ok()).toBe(true);
			const fragment = page.waitForRequest((request) => request.url().endsWith("/ui/dashboard/overview"));
			await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-dashboard-changed")));
			expect((await fragment).headers()["hx-request"]).toBe("true");
			await expect(value).toHaveText("1 pending change");
		} finally {
			await page.request.delete(`/api/v1/change-sets/${created.id}`, { headers });
		}
		await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-dashboard-changed")));
		await expect(value).toHaveText("0 pending changes");
	});
	test("DMS-SCROLL-005: a refresh of the overview keeps the scroll position and the focused control", async ({ page }) => {
		await page.setViewportSize({ width: 1280, height: 420 });
		await page.goto("/ui/dashboard");
		const owner = page.locator("main.page-content");
		const focused = page.locator("#dashboard-overview a[href]").first();
		await focused.focus();
		const href = await focused.getAttribute("href");
		const offset = await owner.evaluate((node) => {
			node.scrollTop = 40;
			return node.scrollTop;
		});
		expect(offset, "the page must scroll for this check to mean anything").toBeGreaterThan(0);
		const refreshed = page.waitForResponse((response) => response.url().endsWith("/ui/dashboard/overview"));
		await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-dashboard-changed")));
		await refreshed;
		await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
		expect(await owner.evaluate((node) => node.scrollTop)).toBe(offset);
		expect(await page.evaluate(() => document.activeElement?.getAttribute("href") ?? null)).toBe(href);
	});
	test("the spam-rate tile shows the later value after a refresh and falls back to n/a again", async ({ page, request }) => {
		await setSources(request, "partial");
		await showOptional(page, ["spam-rate"]);
		await page.goto("/ui/dashboard");
		const tile = page.locator("#tile-spam-rate");
		await expect(tile.locator(".tile-empty")).toHaveCount(1);
		await expect(tile.locator(".tile-value")).toHaveCount(0);
		for (const [mode, expectValue] of [["normal", true], ["partial", false]]) {
			await setSources(request, mode);
			const refreshed = page.waitForRequest((item) => item.url().endsWith("/ui/dashboard/tiles/spam-rate"));
			await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-dashboard-changed")));
			await refreshed;
			if (expectValue) await expect(tile.locator(".tile-value")).toHaveText(/^\d+[.,]\d\s%$/);
			else await expect(tile.locator(".tile-empty")).toHaveCount(1);
		}
	});
	test("the overview and the optional tiles refresh on the live events and run no timer of their own", async ({ page }) => {
		await showOptional(page, ["spam-rate"]);
		await page.goto("/ui/dashboard");
		await expect(page.locator("#dashboard-overview")).toHaveAttribute("hx-get", "/ui/dashboard/overview");
		await expect(page.locator("#dashboard-overview")).toHaveAttribute("hx-trigger", /dms-live-sync from:body/);
		await expect(page.locator("#tile-spam-rate")).toHaveAttribute("hx-trigger", /dms-dashboard-changed from:body/);
		await expect(page.locator("#tile-spam-rate")).not.toHaveAttribute("hx-trigger", /dms-dashboard-poll|every /);
		const overview = page.waitForRequest((request) => request.url().endsWith("/ui/dashboard/overview"));
		const tile = page.waitForRequest((request) => request.url().endsWith("/ui/dashboard/tiles/spam-rate"));
		await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-dashboard-changed")));
		await overview;
		await tile;
	});
});
test.describe("chart tile", () => {
	test.beforeEach(async ({ page, request }) => {
		await setSources(request, "normal");
		await showOptional(page, ["traffic-24h"]);
	});
	test.afterEach(async ({ page }) => {
		await resetLayout(page);
	});
	test("updates through chart.update() on the same canvas and the same instance", async ({ page }) => {
		await page.goto("/ui/dashboard");
		await chartReady(page);
		const canvasHandle = await page.locator(CHART).elementHandle();
		await page.evaluate((selector) => {
			const chart = window.Chart.getChart(document.querySelector(selector));
			window.__chart = chart;
			window.__updates = 0;
			const original = chart.update.bind(chart);
			chart.update = (...args) => {
				window.__updates += 1;
				return original(...args);
			};
		}, CHART);
		const series = page.waitForRequest((request) => request.url().includes("/api/v1/metrics/timeseries"));
		await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
		await series;
		await expect.poll(() => page.evaluate(() => window.__updates)).toBeGreaterThan(0);
		expect(await canvasHandle.evaluate((element, selector) => element === document.querySelector(selector), CHART)).toBe(true);
		expect(await page.evaluate((selector) => window.Chart.getChart(document.querySelector(selector)) === window.__chart, CHART)).toBe(true);
		expect(await page.locator(CHART).count()).toBe(1);
	});
	test("redraws with the new colours when the operating system switches light and dark in system mode", async ({ page }) => {
		await page.emulateMedia({ colorScheme: "light" });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		// The chart copies resolved token colours into its options, so a theme change is observable only as a redraw.
		await page.evaluate((selector) => {
			const chart = window.Chart.getChart(document.querySelector(selector));
			window.__themeRedraws = 0;
			const original = chart.update.bind(chart);
			chart.update = (...args) => {
				window.__themeRedraws += 1;
				return original(...args);
			};
		}, CHART);
		expect(await page.evaluate(() => document.documentElement.getAttribute("data-theme"))).toBe("system");
		await page.emulateMedia({ colorScheme: "dark" });
		await expect.poll(() => page.evaluate(() => window.__themeRedraws)).toBeGreaterThan(0);
		expect(await page.evaluate(() => document.documentElement.getAttribute("data-theme"))).toBe("system");
	});
	test("draws series, grid and tooltip in the resolved token colours of the light and the dark theme", async ({ page }) => {
		const read = () => page.evaluate((selector) => {
			const chart = window.Chart.getChart(document.querySelector(selector));
			const probe = document.createElement("span");
			document.body.appendChild(probe);
			const resolve = (name) => {
				probe.style.color = `var(${name})`;
				return getComputedStyle(probe).color;
			};
			const tokens = { series: resolve("--color-chart-series-1"), grid: resolve("--color-divider"), surface: resolve("--color-surface") };
			probe.remove();
			const drawn = { series: chart.data.datasets[0].borderColor, grid: chart.options.scales.y.grid.color, surface: chart.options.plugins.tooltip.backgroundColor };
			return { tokens, drawn };
		}, CHART);
		const seen = [];
		for (const scheme of ["light", "dark"]) {
			await page.emulateMedia({ colorScheme: scheme });
			if (!seen.length) {
				await page.goto("/ui/dashboard");
				await chartReady(page);
			}
			await expect.poll(async () => {
				const { tokens, drawn } = await read();
				return JSON.stringify(drawn) === JSON.stringify(tokens) ? drawn : null;
			}).not.toBeNull();
			const { drawn } = await read();
			for (const value of Object.values(drawn)) {
				expect(value).toMatch(/^(rgb|color|oklch|lab)\(/);
				expect(value).not.toContain("light-dark(");
			}
			seen.push(drawn.series);
		}
		expect(seen[0]).not.toBe(seen[1]);
	});
	test("destroys the chart instance when HTMX removes its fragment", async ({ page }) => {
		await page.goto("/ui/dashboard");
		await chartReady(page);
		const removed = await page.evaluate((selector) => {
			const canvas = document.querySelector(selector);
			const host = canvas.closest("[data-chart]").parentElement;
			window.htmx.swap(host, "<p>replaced</p>", { swapStyle: "innerHTML" });
			return window.Chart.getChart(canvas) === undefined;
		}, CHART);
		expect(removed).toBe(true);
	});
	test("keeps the canvas through an HTMX refresh of the overview", async ({ page }) => {
		await page.goto("/ui/dashboard");
		await chartReady(page);
		const canvasHandle = await page.locator(CHART).elementHandle();
		const fragment = page.waitForRequest((request) => request.url().endsWith("/ui/dashboard/overview"));
		await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-dashboard-changed")));
		await fragment;
		expect(await canvasHandle.evaluate((element) => element.isConnected)).toBe(true);
	});
	test("shows a measurement gap as an interruption, never as zero", async ({ page }) => {
		await page.goto("/ui/dashboard");
		await chartReady(page);
		const result = await page.evaluate((selector) => {
			const chart = window.Chart.getChart(document.querySelector(selector));
			return chart.data.datasets.map((dataset, index) => {
				const meta = chart.getDatasetMeta(index);
				const missing = dataset.data.flatMap((value, position) => (value === null ? [position] : []));
				return {
					label: dataset.label,
					points: dataset.data.length,
					missing,
					zeros: dataset.data.filter((value) => value === 0).length,
					spanGaps: dataset.spanGaps,
					skipped: missing.map((position) => meta.data[position].skip),
					neighbours: missing.map((position) => [position - 1, position + 1].filter((n) => dataset.data[n] !== undefined && dataset.data[n] !== null).length),
				};
			});
		}, CHART);
		for (const dataset of result) {
			expect(dataset.points, dataset.label).toBe(HOURS);
			expect(dataset.missing.length, dataset.label).toBeGreaterThanOrEqual(1);
			expect(dataset.zeros, dataset.label).toBe(0);
			expect(dataset.spanGaps, dataset.label).toBe(false);
			expect(dataset.skipped.every(Boolean), dataset.label).toBe(true);
			expect(dataset.neighbours.every((count) => count === 2), dataset.label).toBe(true);
		}
	});
	test("has a text alternative", async ({ page }) => {
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await expect(page.locator(CHART)).toHaveAttribute("role", "img");
		await expect(page.locator(CHART)).toHaveAttribute("aria-label", /\S/);
		await expect(page.locator("[data-chart-summary]")).toContainText(/\d/);
	});
	test("DMS-CHART-008: a failed series load says so in the summary and keeps the previous drawing", async ({ page, allow }) => {
		allow.status(500, "/api/v1/metrics/timeseries");
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await page.route("**/api/v1/metrics/timeseries*", (route) => route.fulfill({ status: 500, json: { detail: "down" } }));
		await page.locator('[data-chart-range="7d"]').click();
		await expect(page.locator("#tile-traffic-24h [data-chart-summary]")).toContainText("The time series could not be loaded.");
		expect(await page.evaluate((selector) => window.Chart.getChart(document.querySelector(selector)).data.datasets[0].data.length, CHART)).toBe(HOURS);
		await expect(page.locator("#tile-traffic-24h .tile-chart-frame")).toBeVisible();
	});
	test("without a single valid value the plot collapses to one line", async ({ page }) => {
		await page.route("**/api/v1/metrics/timeseries*", (route) => route.fulfill({
			json: {
				metric: "mail.inbound",
				range: "24h",
				state: "simulated",
				reason: "",
				simulated: true,
				points: [{ ts: "2026-03-01T14:00:00Z", value: null, gap: true, mixed: false, partial: null }],
			},
		}));
		await page.goto("/ui/dashboard");
		const chart = page.locator("#tile-traffic-24h [data-chart]");
		await expect(chart).toHaveAttribute("data-chart-empty", "");
		await expect(chart.locator(".tile-chart-frame")).toBeHidden();
		await expect(chart.locator("[data-chart-summary]")).toContainText("No valid measurements");
	});
});
// DMS-CHART-002: a tap near a point, not exactly on its marker, opens the tooltip on a phone.
test.describe("chart tile on a touch phone", () => {
	test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
	test.beforeEach(async ({ page, request }) => {
		await setSources(request, "normal");
		await showOptional(page, ["traffic-24h"]);
	});
	test.afterEach(async ({ page }) => {
		await resetLayout(page);
	});
	test("a tap beside a point opens the tooltip of the nearest point", async ({ page }) => {
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await page.locator(CHART).scrollIntoViewIfNeeded();
		const NEAR_PX = 6;
		const target = await page.evaluate((selector) => {
			const canvas = document.querySelector(selector);
			const point = window.Chart.getChart(canvas).getDatasetMeta(0).data[12];
			const box = canvas.getBoundingClientRect();
			return { x: box.left + point.x, y: box.top + point.y };
		}, CHART);
		await page.touchscreen.tap(target.x + NEAR_PX, target.y + NEAR_PX);
		await expect.poll(() => page.evaluate((selector) => window.Chart.getChart(document.querySelector(selector)).tooltip.getActiveElements().length, CHART)).toBeGreaterThan(0);
	});
});
// The first drift check and the first chart interval are not finished: the tiles say Analyzing, never a zero or a gap.
test.describe("first reading pending", () => {
	test.beforeEach(async ({ page, request }) => {
		await setSources(request, "normal");
		await showOptional(page, ["traffic-24h"]);
	});
	test.afterEach(async ({ page, request }) => {
		await request.post(`${CONTROL_URL}/external/pending?drift=off&chart=off`);
		await resetLayout(page);
	});
	test("the drift tile fragment shows Analyzing until the first check completed", async ({ page, request }) => {
		expect((await request.post(`${CONTROL_URL}/external/pending?drift=on`)).ok()).toBe(true);
		// The drift tile is not an optional detail tile; the overview reads it and its fragment carries the state.
		const tile = await page.request.get("/ui/dashboard/tiles/drift");
		expect(tile.ok()).toBe(true);
		const html = await tile.text();
		expect(html).toContain("data-pending-refresh");
		expect(html).toContain("Analyzing");
		expect(html).not.toContain("data-drift-empty");
	});
	test("a chart whose first interval is pending says so in its summary", async ({ page, request }) => {
		expect((await request.post(`${CONTROL_URL}/external/pending?chart=on`)).ok()).toBe(true);
		await page.goto("/ui/dashboard");
		await expect(page.locator("#tile-traffic-24h [data-chart-summary]")).toContainText("Analyzing: the first measurement interval is being read.");
	});
});
test.describe("Anti-Spam statistics chart", () => {
	const FRAME = '[data-chart-tile="antispam-statistics"] .tile-chart-frame';
	const READY = '[data-chart-tile="antispam-statistics"][data-chart-ready]';
	test("the plot frame is 384 px high at 1280 px and the chart fills it", async ({ page }) => {
		await page.goto("/ui/antispam");
		await expect(page.locator(READY)).toBeVisible();
		const frame = await page.locator(FRAME).evaluate((element) => element.getBoundingClientRect().height);
		expect(Math.abs(frame - 384)).toBeLessThanOrEqual(2);
		const canvas = await page.locator("#chart-antispam-statistics").evaluate((element) => element.getBoundingClientRect().height);
		expect(Math.abs(canvas - frame)).toBeLessThanOrEqual(2);
	});
	test("the chart does not overflow sideways at 375 px", async ({ page }) => {
		await page.setViewportSize({ width: 375, height: 800 });
		await page.goto("/ui/antispam");
		await expect(page.locator(READY)).toBeVisible();
		expect(await overflowsHorizontally(page)).toBe(false);
	});
});
test.describe("Services widget", () => {
	const TILE = "#tile-dms-status";
	test.afterEach(async ({ page, request }) => {
		await setSources(request, "normal");
		await resetLayout(page);
	});
	async function showWidget(page) {
		const headers = await unsafeHeaders(page.context());
		const { layout } = await (await page.request.get("/api/v1/me/dashboard-layout")).json();
		const next = layout.map((entry) => (entry.id === "dms-status" ? { ...entry, hidden: false } : entry));
		const answer = await page.request.put("/api/v1/me/dashboard-layout", { headers, data: { version: DASHBOARD_LAYOUT_VERSION, layout: next } });
		expect(answer.ok()).toBe(true);
	}
	const bodyClipped = (page) => page.locator(`${TILE} .tile-body`).evaluate((body) => body.scrollHeight > body.clientHeight + 1);
	for (const width of [1280, 375]) {
		test(`one line when healthy, a labelled list for one affected service, nothing clipped or overflowing at ${width} px`, async ({ page, request }) => {
			await page.setViewportSize({ width, height: 900 });
			await showWidget(page);
			await setSources(request, "healthy");
			await page.goto("/ui/dashboard");
			await expect(page.locator(`${TILE} [data-services-state]`)).toHaveAttribute("data-services-state", "healthy");
			await expect(page.locator(`${TILE} .tile-service-scroll`)).toHaveCount(0);
			expect(await bodyClipped(page)).toBe(false);
			const healthyHeight = (await page.locator(TILE).boundingBox()).height;
			await setSources(request, "core-failed");
			await page.reload();
			await expect(page.locator(`${TILE} [data-services-state]`)).toHaveAttribute("data-services-state", "affected");
			const region = page.getByRole("region", { name: "Affected services" });
			await expect(region).toHaveAttribute("tabindex", "0");
			await expect(region.locator("li[data-service]")).toHaveCount(1);
			await expect(region.locator('li[data-service="submission"] a')).toHaveAttribute("href", "/ui/system?tab=services#service-submission");
			expect(await bodyClipped(page)).toBe(false);
			expect((await page.locator(TILE).boundingBox()).height, "the affected list fits the tile").toBeGreaterThanOrEqual(healthyHeight - 1);
			expect(await overflowsHorizontally(page)).toBe(false);
		});
	}
	for (const width of [1280, 375]) {
		test(`eleven or more affected services stay in one labelled list without clipping or overflow at ${width} px`, async ({ page, request }) => {
			await page.setViewportSize({ width, height: 900 });
			await showWidget(page);
			await setSources(request, "many-affected");
			await page.goto("/ui/dashboard");
			const region = page.getByRole("region", { name: "Affected services" });
			await expect(region.locator("li[data-service]").nth(10)).toBeAttached();
			expect(await region.locator("li[data-service]").count()).toBeGreaterThanOrEqual(11);
			await expect(page.locator(`${TILE} [data-services-state]`)).toHaveAttribute("data-services-state", "affected");
			expect(await bodyClipped(page)).toBe(false);
			expect(await overflowsHorizontally(page)).toBe(false);
		});
	}
	test("the Services widget follows services.updated from an affected list to the healthy line", async ({ page, request }) => {
		await page.setViewportSize({ width: 1280, height: 900 });
		await showWidget(page);
		await setSources(request, "many-affected");
		await page.goto("/ui/dashboard");
		await expect(page.getByRole("region", { name: "Affected services" }).locator("li[data-service]")).not.toHaveCount(0);
		expect(await bodyClipped(page)).toBe(false);
		await setSources(request, "healthy");
		const refreshed = page.waitForRequest((item) => item.url().endsWith("/ui/dashboard/tiles/dms-status"));
		await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-services-updated")));
		await refreshed;
		await expect(page.locator(`${TILE} [data-services-state]`)).toHaveAttribute("data-services-state", "healthy");
		await expect(page.locator(`${TILE} .tile-service-scroll`)).toHaveCount(0);
	});
	test("an affected service links to its row on the Services page", async ({ page, request }) => {
		await showWidget(page);
		await setSources(request, "core-failed");
		await page.goto("/ui/dashboard");
		await page.locator(`${TILE} li[data-service="submission"] a`).click();
		await expect(page).toHaveURL(/\/ui\/system\?tab=services#service-submission$/);
		await expect(page.locator("#service-submission")).toBeVisible();
	});
});
test.describe("optional tiles without data", () => {
	test.afterEach(async ({ page, request }) => {
		await setSources(request, "normal");
		await resetLayout(page);
	});
	test("an unreadable source shows one line instead of an empty chart or a data-less table", async ({ page, request }) => {
		await setSources(request, "partial");
		await showOptional(page);
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/ui/dashboard");
		for (const id of ["traffic-24h", "spam-rate", "quota-usage"]) {
			const tile = page.locator(`#tile-${id}`);
			await expect(tile).toBeVisible();
			await expect(tile.locator("canvas, table")).toHaveCount(0);
			await expect(tile.locator(".tile-empty")).toHaveCount(1);
			await expect(tile.locator(".tile-empty")).not.toBeEmpty();
			// A missing source is "Unavailable", never a read error and never a claim about the mail server.
			await expect(tile.locator("[data-tile-reason-kind]")).toHaveAttribute("data-tile-reason-kind", "unavailable");
			if (id === "spam-rate") {
				// A number slot reads "n/a" and the kind sits on the badge it references.
				await expect(tile.locator(".tile-empty")).toHaveText("n/a");
				await expect(tile.locator(".tile-empty")).toHaveAttribute("aria-describedby", "tile-spam-rate-kind");
				await expect(tile.locator("#tile-spam-rate-kind")).toHaveText("Unavailable");
			} else {
				await expect(tile.locator(".tile-empty")).toHaveText("Unavailable");
			}
			await expect(tile).not.toContainText(/Unreadable|could not be read|DMS 17/);
		}
		expect(await page.locator("#dashboard-grid .tile .tile-body").evaluateAll((bodies) => bodies.filter((body) => body.scrollHeight > body.clientHeight + 1).length)).toBe(0);
		expect(await overflowsHorizontally(page)).toBe(false);
	});
});
test.describe("Content-Security-Policy", () => {
	test("raises no violation and sends no report with Chart.js and GridStack", async ({ page }) => {
		const reports = [];
		page.on("request", (request) => {
			if (request.url().endsWith("/csp-report")) {
				reports.push(request.url());
			}
		});
		await resetLayout(page);
		await showOptional(page, ["traffic-24h"]);
		await watchCsp(page);
		const response = await page.goto("/ui/dashboard");
		const headers = response.headers();
		expect(headers["content-security-policy"]).toContain("script-src 'self'");
		expect(headers["content-security-policy"]).not.toContain("unsafe-inline");
		expect(headers["content-security-policy"]).not.toContain("unsafe-eval");
		expect(headers["content-security-policy-report-only"]).toContain("report-uri /csp-report");
		expect(await page.evaluate(() => typeof window.GridStack)).not.toBe("undefined");
		await chartReady(page);
		await page.locator("[data-dashboard-edit]").click();
		await expect(page.locator("[data-dashboard-done]")).toBeVisible();
		await page.locator("[data-dashboard-widgets]").click();
		await expect(page.locator("#dashboard-widgets")).toBeVisible();
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-cancel]").click();
		await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
		expect(await cspViolations(page)).toEqual([]);
		expect(reports).toEqual([]);
		await resetLayout(page);
	});
});
test.describe("stored layout migration", () => {
	test.afterEach(async ({ page }) => {
		await resetLayout(page);
	});
	async function putV1(page, optional) {
		const headers = await unsafeHeaders(page.context());
		return page.request.put("/api/v1/me/dashboard-layout", { headers, data: { version: 1, layout: [...V1_CORE, ...optional] } });
	}
	test("a version 1 layout with default optional tiles becomes the version 2 standard layout", async ({ page }) => {
		await resetLayout(page);
		expect((await putV1(page, V1_OPTIONAL)).ok()).toBe(true);
		const stored = await storedLayout(page);
		for (const entry of stored.layout.filter((item) => OPTIONAL.includes(item.id))) {
			expect(entry.hidden, entry.id).toBe(true);
		}
		await page.goto("/ui/dashboard");
		await expect(page.locator("article[data-tile]:visible")).toHaveCount(0);
		await expect(page.locator(".overview-card")).toHaveCount(CARDS.length);
	});
	test("an arranged version 1 layout keeps the placement of its optional tiles", async ({ page }) => {
		await resetLayout(page);
		const arranged = V1_OPTIONAL.map((entry) => (entry.id === "traffic-24h" ? { ...entry, w: 6 } : entry));
		expect((await putV1(page, arranged)).ok()).toBe(true);
		const traffic = (await storedLayout(page)).layout.find((entry) => entry.id === "traffic-24h");
		expect(traffic.w).toBe(6);
		expect(traffic.hidden).toBe(false);
		await page.goto("/ui/dashboard");
		await expect(page.locator("#tile-traffic-24h")).toBeVisible();
	});
});
test.describe("Edit dashboard", () => {
	test.afterEach(async ({ page, request }) => {
		await setSources(request, "normal");
		await resetLayout(page);
	});
	async function openWidgets(page) {
		await page.goto("/ui/dashboard");
		await page.locator("[data-dashboard-edit]").click();
		await page.locator("[data-dashboard-widgets]").click();
		await expect(page.locator("#dashboard-widgets")).toBeVisible();
	}
	test("offers the four hero cards, shown, and the three optional tiles, hidden by default", async ({ page }) => {
		await resetLayout(page);
		await page.goto("/ui/dashboard");
		await page.locator("[data-dashboard-edit]").click();
		await expect(page.locator("[data-dashboard-done]")).toBeVisible();
		await expect(page.locator("#dashboard-overview [data-dashboard-drag-handle], #dashboard-overview .ui-resizable-se")).toHaveCount(0);
		await expect(page.locator("[data-tile-slot]:visible")).toHaveCount(0);
		await page.locator("[data-dashboard-widgets]").click();
		await expect(page.locator("[data-arrange-row]")).toHaveCount(CARDS.length + OPTIONAL.length);
		for (const id of CARDS) {
			await expect(page.locator(`#visible-${id}`)).toHaveAttribute("data-visible", "true");
		}
		for (const id of OPTIONAL) {
			await expect(page.locator(`#visible-${id}`)).toHaveAttribute("data-visible", "false");
		}
		await expect(page.locator("#dashboard-overview")).toBeVisible();
		await expect(page.locator(".overview-card")).toHaveCount(CARDS.length);
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-cancel]").click();
		expect((await storedLayout(page)).is_default).toBe(true);
	});
	test("shows an optional tile, saves with Done as version 2 and keeps the choice after a reload", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		await page.locator("#visible-traffic-24h").click();
		await expect(page.locator('[data-tile-slot="traffic-24h"]')).toBeVisible();
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => (await storedLayout(page)).is_default).toBe(false);
		const stored = (await storedLayout(page)).layout;
		expect(stored.find((entry) => entry.id === "traffic-24h").hidden).toBe(false);
		for (const id of ["queue", "dms-status", "pending-changes", "drift"]) {
			expect(stored.find((entry) => entry.id === id).hidden, id).toBe(true);
		}
		await page.reload();
		await expect(page.locator('[data-tile-slot="traffic-24h"]')).toBeVisible();
		await expect(page.locator('[data-tile-slot="spam-rate"]')).toBeHidden();
		await chartReady(page);
	});
	test("an added widget takes the first free spot instead of its default row far below", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		await page.locator("#visible-dms-status").click();
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => (await storedLayout(page)).is_default).toBe(false);
		const added = (await storedLayout(page)).layout.find((entry) => entry.id === "dms-status");
		expect([added.x, added.y]).toEqual([0, 0]);
	});
	test("hides and shows a hero card, saves with Done and keeps the choice after a reload", async ({ page }) => {
		const shownCards = () => page.locator(".overview-card:visible").evaluateAll((cards) => cards.map((card) => card.dataset.card));
		await resetLayout(page);
		await openWidgets(page);
		await page.locator("#visible-open-issues").click();
		await expect(page.locator("#card-open-issues")).toBeHidden();
		expect(await shownCards()).toEqual(["system", "mail-flow", "mailboxes"]);
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => (await storedLayout(page)).is_default).toBe(false);
		await page.reload();
		expect(await shownCards()).toEqual(["system", "mail-flow", "mailboxes"]);
		await page.locator("[data-dashboard-edit]").click();
		await page.locator("[data-dashboard-widgets]").click();
		await expect(page.locator("#visible-open-issues")).toHaveAttribute("data-visible", "false");
		await page.locator("#visible-open-issues").click();
		await expect(page.locator("#card-open-issues")).toBeVisible();
		for (const id of CARDS) {
			await page.locator(`#visible-${id}`).click();
		}
		await expect(page.locator(".overview-card:visible")).toHaveCount(0);
		await expect(page.locator("#overview-cards")).toBeHidden();
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-cancel]").click();
		expect(await shownCards()).toEqual(["system", "mail-flow", "mailboxes"]);
	});
	test("pointer drag and resize persist after Done", async ({ page }) => {
		const reports = [];
		page.on("request", (request) => {
			if (request.url().endsWith("/csp-report")) reports.push(request.url());
		});
		await resetLayout(page);
		await showOptional(page, ["spam-rate", "traffic-24h"]);
		await watchCsp(page);
		await page.setViewportSize({ width: 1920, height: 1080 });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await page.locator("[data-dashboard-edit]").click();
		const tile = page.locator('[data-tile-slot="spam-rate"]');
		const placement = () => tile.evaluate((slot) => ({
			x: slot.gridstackNode.x, y: slot.gridstackNode.y, w: slot.gridstackNode.w, h: slot.gridstackNode.h,
		}));
		const before = await placement();
		const handle = await tile.locator("[data-dashboard-drag-handle]").boundingBox();
		expect(handle).not.toBeNull();
		await dragBox(page, handle, 0, 520);
		await expect.poll(async () => {
			const moved = await placement();
			return moved.x !== before.x || moved.y !== before.y;
		}).toBe(true);
		const afterMove = await placement();
		expect(await cspViolations(page)).toEqual([]);
		await tile.locator(".ui-resizable-se").scrollIntoViewIfNeeded();
		const resize = await tile.locator(".ui-resizable-se").boundingBox();
		expect(resize).not.toBeNull();
		await dragBox(page, resize, 400, 240);
		await expect.poll(async () => {
			const resized = await placement();
			return resized.w !== afterMove.w || resized.h !== afterMove.h;
		}).toBe(true);
		const edited = await placement();
		expect(await cspViolations(page)).toEqual([]);
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => (await storedLayout(page)).layout.find((entry) => entry.id === "spam-rate").w).toBe(edited.w);
		const saved = (await storedLayout(page)).layout.find((entry) => entry.id === "spam-rate");
		expect({ x: saved.x, y: saved.y, w: saved.w, h: saved.h }).toEqual(edited);
		await page.reload();
		await chartReady(page);
		expect(await placement()).toEqual(edited);
		expect(await cspViolations(page)).toEqual([]);
		expect(reports).toEqual([]);
	});
	for (const [width, height] of [[1440, 900], [1366, 768], [390, 844]]) {
		test(`tile geometry stays stable and unclipped through a metrics refresh at ${width}x${height}`, async ({ page }) => {
			await resetLayout(page);
			await showOptional(page);
			await page.setViewportSize({ width, height });
			await page.goto("/ui/dashboard");
			await chartReady(page);
			await settle(page);
			const changes = await page.evaluate(() => new Promise((resolve) => {
				const snapshot = () => [...document.querySelectorAll("[data-tile-slot], #dashboard-overview")].map((slot) => {
					const box = slot.getBoundingClientRect();
					return [slot.dataset.tileSlot ?? "overview", Math.round(box.x), Math.round(box.y), Math.round(box.width), Math.round(box.height)].join(":");
				}).join("|");
				let last = snapshot();
				let changed = 0;
				let frames = 0;
				let foreign = false;
				const step = () => {
					if (foreign) {
						resolve(changed);
						return;
					}
					const now = snapshot();
					if (now !== last) {
						changed += 1;
						last = now;
					}
					frames += 1;
					if (frames === 300) {
						resolve(changed);
						return;
					}
					requestAnimationFrame(step);
				};
				// The frames are sampled from the swap of the refreshed fragment on, so a refresh that never arrives fails instead of passing vacuously.
				// A request that starts after that swap is another refresh (a service check the live stream reports) and ends the window, because its own swap may change a tile.
				document.body.addEventListener("htmx:afterSwap", () => {
					document.body.addEventListener("htmx:beforeRequest", () => { foreign = true; }, { once: true });
					requestAnimationFrame(step);
				}, { once: true });
				document.body.dispatchEvent(new CustomEvent("dms-dashboard-changed"));
			}));
			expect(changes).toBe(0);
			// A refresh that ended the window is still in flight; the page must not unload while it runs.
			await expect(page.locator(".htmx-request")).toHaveCount(0);
			expect(await page.locator("#dashboard-grid .tile .tile-body").evaluateAll((bodies) => bodies.filter((body) => body.scrollHeight > body.clientHeight + 1).length)).toBe(0);
			expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
		});
	}
	test("the grid geometry follows the CSS tokens and the text size", async ({ page }) => {
		await resetLayout(page);
		await showOptional(page);
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await settle(page);
		const readCell = () => page.locator("#dashboard-grid").evaluate((grid) => {
			const probe = document.createElement("div");
			probe.style.setProperty("width", "var(--dashboard-cell-height)");
			grid.append(probe);
			const expected = probe.getBoundingClientRect().width;
			probe.remove();
			return { expected, actual: grid.gridstack.getCellHeight(), margin: grid.gridstack.opts.margin };
		});
		const base = await readCell();
		expect(base.actual).toBe(base.expected);
		await page.evaluate(() => {
			document.documentElement.style.setProperty("font-size", "200%");
			window.dispatchEvent(new Event("resize"));
		});
		await expect.poll(async () => (await readCell()).actual).toBe(base.expected * 2);
		const zoomed = await readCell();
		expect(zoomed.expected).toBe(base.expected * 2);
		expect(zoomed.margin).toBe(base.margin * 2);
		await page.evaluate(() => document.getElementById("dashboard-grid").style.setProperty("--dashboard-cell-height", "10rem"));
		await page.evaluate(() => window.dispatchEvent(new Event("resize")));
		await expect.poll(async () => (await readCell()).actual).toBe(base.expected * 2 * 10 / 14);
	});
	test("fitting leaves the saved layout alone and edit mode restores the saved placements and manual sizes", async ({ page }) => {
		await resetLayout(page);
		await showOptional(page);
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await settle(page);
		const geometry = () => page.locator("[data-tile-slot]:visible").evaluateAll((slots) => slots.map((slot) => {
			const box = slot.getBoundingClientRect();
			return [slot.dataset.tileSlot, slot.gridstackNode.x, slot.gridstackNode.y, slot.gridstackNode.w, slot.gridstackNode.h, box.width, box.height];
		}));
		const controls = page.locator("[data-dashboard-drag-handle], .ui-resizable-se").filter({ visible: true });
		await expect(controls).toHaveCount(0);
		const saved = (await storedLayout(page)).layout;
		const before = await geometry();
		await page.setViewportSize({ width: 1366, height: 768 });
		await settle(page);
		expect((await storedLayout(page)).layout).toEqual(saved);
		await page.setViewportSize({ width: 1440, height: 900 });
		await settle(page);
		expect(await geometry()).toEqual(before);
		await page.locator("[data-dashboard-edit]").click();
		await expect(controls).toHaveCount(OPTIONAL.length * 2);
		await page.locator("#tile-spam-rate .tile-caption, #tile-spam-rate .tile-value").first().evaluate((node) => node.append(" "));
		await settle(page);
		expect(await geometry()).toEqual(before);
		await page.locator("[data-dashboard-cancel]").click();
		await expect(controls).toHaveCount(0);
		expect(await geometry()).toEqual(before);
		expect((await storedLayout(page)).layout).toEqual(saved);
	});
	test("dragging to the lower edge scrolls the content area", async ({ page }) => {
		await resetLayout(page);
		await showOptional(page);
		await page.setViewportSize({ width: 1280, height: 600 });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await page.locator("[data-dashboard-edit]").click();
		const scrolled = () => page.locator("#dashboard-grid").evaluate((grid) => {
			let element = grid.parentElement;
			while (element && !/(auto|scroll)/.test(getComputedStyle(element).overflowY)) {
				element = element.parentElement;
			}
			return (element ?? document.scrollingElement).scrollTop;
		});
		await page.locator('[data-tile-slot="spam-rate"] [data-dashboard-drag-handle]').scrollIntoViewIfNeeded();
		const reached = await scrolled();
		const handle = await page.locator('[data-tile-slot="spam-rate"] [data-dashboard-drag-handle]').boundingBox();
		await page.mouse.move(handle.x + handle.width / 2, handle.y + handle.height / 2);
		await page.mouse.down();
		// The footer sits below the scrolling content area; the auto-scroll needs the dragged tile to overlap that area's lower edge.
		const area = await page.locator("main").boundingBox();
		const edge = area.y + area.height - 8;
		let nudge = 0;
		await expect.poll(async () => {
			nudge = 1 - nudge;
			await page.mouse.move(handle.x + handle.width / 2 + nudge, edge, { steps: 4 });
			return scrolled();
		}).toBeGreaterThan(reached);
		await page.mouse.up();
		await page.locator("[data-dashboard-cancel]").click();
	});
	const EDIT_VIEWPORTS = [
		{ width: 1920, height: 1080, stacked: false },
		{ width: 768, height: 1024, stacked: true },
		{ width: 390, height: 844, stacked: true },
	];
	for (const { width, height, stacked } of EDIT_VIEWPORTS) {
		for (const theme of width === 1920 ? ["dark", "light"] : ["dark"]) {
			test(`edit mode at ${width}x${height} in the ${theme} theme has no overflow and no covered content`, async ({ page }) => {
				await resetLayout(page);
				await showOptional(page);
				await page.setViewportSize({ width, height });
				await page.goto("/ui/dashboard");
				await chartReady(page);
				await setTheme(page, theme);
				await page.locator("[data-dashboard-edit]").click();
				await expect(page.locator("[data-dashboard-done]")).toBeVisible();
				const controls = page.locator("[data-dashboard-drag-handle], .ui-resizable-se").filter({ visible: true });
				await expect(controls).toHaveCount(stacked ? 0 : OPTIONAL.length * 2);
				expect(await overflowsHorizontally(page)).toBe(false);
				expect(await coveredContent(page)).toEqual([]);
				await page.locator("[data-dashboard-cancel]").click();
				expect(await overflowsHorizontally(page)).toBe(false);
			});
		}
	}
	test("hides a shown tile by keyboard, saves with Done and keeps the choice after a reload", async ({ page }) => {
		await resetLayout(page);
		await showOptional(page);
		await openWidgets(page);
		await page.locator("#visible-quota-usage").focus();
		await page.keyboard.press("Space");
		await expect(page.locator('[data-tile-slot="quota-usage"]')).toBeHidden();
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => (await storedLayout(page)).layout.find((entry) => entry.id === "quota-usage").hidden).toBe(true);
		await page.reload();
		await expect(page.locator('[data-tile-slot="quota-usage"]')).toBeHidden();
		await expect(page.locator('[data-tile-slot="traffic-24h"]')).toBeVisible();
	});
	test("a widget visibility button is operated by keyboard and exposes its state as an action name", async ({ page }) => {
		await resetLayout(page);
		await page.goto("/ui/dashboard");
		await page.locator("[data-dashboard-edit]").click();
		await page.locator("[data-dashboard-widgets]").click();
		const toggle = page.locator(`#visible-${OPTIONAL[0]}`);
		await expect(toggle).not.toHaveAttribute("aria-pressed", /.*/);
		await expect(toggle).toHaveAccessibleName(/^Add widget: /);
		await toggle.focus();
		await page.keyboard.press("Enter");
		await expect(toggle).toHaveAccessibleName(/^Remove widget: /);
		await expect(toggle).toHaveText("Remove");
		await expect(toggle).toBeFocused();
		await page.keyboard.press("Space");
		await expect(toggle).toHaveAccessibleName(/^Add widget: /);
		await expect(toggle).toHaveAttribute("data-visible", "false");
	});
	test("the widgets dialog lists every widget as a title and one Add or Remove button and nothing else", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		const rows = page.locator("#arrange-form [data-arrange-row]");
		await expect(rows).toHaveCount(CARDS.length + OPTIONAL.length);
		for (const row of await rows.all()) {
			await expect(row.locator("button")).toHaveCount(1);
			await expect(row.locator("button")).toHaveAccessibleName(/^(Add|Remove) widget: \S/);
		}
		await expect(page.locator("#dashboard-widgets [data-arrange-move], #dashboard-widgets [data-arrange-width]")).toHaveCount(0);
	});
	for (const width of [320, 375, 768]) {
		test(`the widgets dialog keeps every title readable and every button on its row at ${width} px`, async ({ page }) => {
			await resetLayout(page);
			await page.setViewportSize({ width, height: 800 });
			await openWidgets(page);
			const geometry = await page.locator("#arrange-form [data-arrange-row]").evaluateAll((rows) => rows.map((row) => {
				const title = row.querySelector(".arrange-title");
				const button = row.querySelector("button");
				const range = document.createRange();
				range.selectNodeContents(title);
				const lines = new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size;
				const box = row.getBoundingClientRect();
				const buttonBox = button.getBoundingClientRect();
				return {
					id: row.dataset.arrangeRow,
					titleWidth: title.getBoundingClientRect().width,
					lines,
					buttonInside: buttonBox.left >= box.left && buttonBox.right <= box.right,
					buttonRight: buttonBox.left >= title.getBoundingClientRect().right - 1,
				};
			}));
			for (const row of geometry) {
				expect(row.titleWidth, `${row.id} title is not squeezed`).toBeGreaterThanOrEqual(100);
				expect(row.lines, `${row.id} title does not wrap letter by letter`).toBeLessThanOrEqual(2);
				expect(row.buttonInside, `${row.id} button inside its row`).toBe(true);
				expect(row.buttonRight, `${row.id} button right of its title`).toBe(true);
			}
			expect(await overflowsHorizontally(page)).toBe(false);
		});
	}
	test("Done saves the widgets chosen in the dialog and they survive a reload", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		const [first, second] = OPTIONAL;
		await page.locator(`#visible-${first}`).click();
		await page.locator("#visible-mail-flow").click();
		await expect(page.locator(`#visible-${first}`)).toHaveText("Remove");
		await expect(page.locator("#visible-mail-flow")).toHaveText("Add");
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => {
			const layout = (await storedLayout(page)).layout;
			return [layout.find((entry) => entry.id === first).hidden, layout.find((entry) => entry.id === "mail-flow").hidden, layout.find((entry) => entry.id === second).hidden];
		}).toEqual([false, true, true]);
		await page.reload();
		await expect(page.locator(`[data-tile-slot="${first}"]`)).toBeVisible();
		await expect(page.locator('[data-card="mail-flow"]')).toBeHidden();
		await page.locator("[data-dashboard-edit]").click();
		await page.locator("[data-dashboard-widgets]").click();
		await expect(page.locator("#visible-mail-flow")).toHaveAccessibleName("Add widget: Mail flow");
	});
	test("Cancel discards the unsaved change", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		await page.locator("#visible-spam-rate").click();
		await expect(page.locator('[data-tile-slot="spam-rate"]')).toBeVisible();
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-cancel]").click();
		await expect(page.locator('[data-tile-slot="spam-rate"]')).toBeHidden();
		expect((await storedLayout(page)).is_default).toBe(true);
	});
	test("Reset layout hides the optional tiles again in the editing session", async ({ page }) => {
		await resetLayout(page);
		await showOptional(page);
		await openWidgets(page);
		await expect(page.locator("#visible-quota-usage")).toHaveAttribute("data-visible", "true");
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-reset]").click();
		await page.locator("[data-dashboard-widgets]").click();
		await expect(page.locator("#visible-quota-usage")).toHaveAttribute("data-visible", "false");
		await expect(page.locator('[data-tile-slot="quota-usage"]')).toBeHidden();
	});
});
test.describe("Edit dashboard on a touch tablet", () => {
	test.use({ viewport: { width: 1366, height: 1024 }, hasTouch: true, isMobile: true });
	test("grips are touch sized and cover no tile content", async ({ page }) => {
		await resetLayout(page);
		await showOptional(page);
		await page.goto("/ui/dashboard");
		await chartReady(page);
		expect(await page.evaluate(() => matchMedia("(pointer: coarse)").matches)).toBe(true);
		await page.locator("[data-dashboard-edit]").click();
		const controls = page.locator("[data-dashboard-drag-handle], .ui-resizable-se").filter({ visible: true });
		await expect(controls).toHaveCount(OPTIONAL.length * 2);
		for (const box of await controls.evaluateAll((items) => items.map((item) => item.getBoundingClientRect().toJSON()))) {
			expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(32);
		}
		expect(await overflowsHorizontally(page)).toBe(false);
		expect(await coveredContent(page)).toEqual([]);
		await page.locator("[data-dashboard-cancel]").click();
		await resetLayout(page);
	});
});
test.describe("without GridStack", () => {
	test.beforeEach(async ({ page, allow }) => {
		allow.requestFailure("/static/vendor/gridstack/");
		await page.route("**/static/vendor/gridstack/**", (route) => route.abort());
	});
	test.afterEach(async ({ page }) => {
		await resetLayout(page);
	});
	test("the overview is complete and a shown optional tile is usable", async ({ page }) => {
		await resetLayout(page);
		await showOptional(page, ["traffic-24h"]);
		await page.goto("/ui/dashboard");
		expect(await page.evaluate(() => typeof window.GridStack)).toBe("undefined");
		await expect(page.locator(".overview-card")).toHaveCount(CARDS.length);
		await expect(page.locator("article[data-tile]:visible")).toHaveCount(1);
		await chartReady(page);
	});
	test("concurrent saves are serialised, the newest state wins and a failure is shown as unsaved", async ({ page, allow }) => {
		allow.status(500, "/api/v1/me/dashboard-layout");
		await resetLayout(page);
		const [first] = OPTIONAL;
		const bodies = [];
		let release;
		const held = new Promise((resolve) => {
			release = resolve;
		});
		let inFlight = 0;
		let maxInFlight = 0;
		let failNext = false;
		await page.route("**/api/v1/me/dashboard-layout", async (route) => {
			if (route.request().method() !== "PUT") {
				await route.continue();
				return;
			}
			bodies.push(route.request().postDataJSON().layout.find((entry) => entry.id === first));
			inFlight += 1;
			maxInFlight = Math.max(maxInFlight, inFlight);
			if (failNext) {
				inFlight -= 1;
				await route.fulfill({ status: 500, contentType: "application/json", body: "{}" });
				return;
			}
			// The first save reaches the server and its answer is held back, so a second PUT before the release is a real overlap.
			const response = await route.fetch();
			if (bodies.length === 1) {
				await held;
			}
			inFlight -= 1;
			await route.fulfill({ response });
		});
		try {
			await page.goto("/ui/dashboard");
			await page.locator("[data-dashboard-widgets]").click();
			const toggle = page.locator(`#visible-${first}`);
			const hiddenAfterFirstClick = (await toggle.getAttribute("data-visible")) === "true";
			await toggle.click();
			await expect.poll(() => bodies.length).toBe(1);
			await toggle.click();
			await toggle.click();
			await toggle.click();
			expect(bodies, "no second save may start while the first is unanswered").toHaveLength(1);
			release();
			await expect.poll(() => bodies.length).toBe(2);
			expect(bodies.map((entry) => entry.hidden)).toEqual([hiddenAfterFirstClick, !hiddenAfterFirstClick]);
			expect(maxInFlight).toBe(1);
			await expect(page.locator("[data-dashboard-status]")).toHaveText("Dashboard layout saved.");
			failNext = true;
			await toggle.click();
			await expect(page.locator("[data-dashboard-unsaved]")).toBeVisible();
			await expect(page.locator("#arrange-form")).toHaveAttribute("data-save-state", "unsaved");
			failNext = false;
			await toggle.click();
			await expect(page.locator("[data-dashboard-unsaved]")).toBeHidden();
		} finally {
			release();
		}
	});
	test("a widget control is available without GridStack", async ({ page }) => {
		await page.goto("/ui/dashboard");
		const control = page.locator("[data-dashboard-edit], [data-dashboard-widgets]").filter({ visible: true });
		await expect(control.first(), "an arrangement control must be visible without GridStack (Requirement 50.6, 50.10)").toBeVisible();
	});
});
const RANGE_STAMPS = ["2026-03-01T14:00:00Z", "2026-03-02T14:00:00Z", "2026-03-03T14:00:00Z", "2026-03-04T14:00:00Z"];
const RANGE_LOCALES = [
	{ locale: "de-DE", timezoneId: "Europe/Berlin", axis: /15:00/, day: /\./, title: /15:00/ },
	{ locale: "en-US", timezoneId: "America/New_York", axis: /9:00\s?AM/, day: /Mar/, title: /9:00/ },
];
const RANGE_KEYS = ["24h", "7d", "30d", "90d", "1y"];
const PARTIAL_INDEX = 1;
const GAP_INDEX = 2;
const MIXED_INDEX = 3;
function rangePayload(range) {
	const points = RANGE_STAMPS.map((ts, index) => ({
		ts,
		value: index === GAP_INDEX || index === MIXED_INDEX ? null : 10 + index,
		gap: index === GAP_INDEX,
		mixed: index === MIXED_INDEX,
		partial: index === PARTIAL_INDEX ? 11 : null,
		coverage: index === PARTIAL_INDEX ? { valid: 1, expected: 3 } : { valid: 3, expected: 3 },
	}));
	return { metric: "mail.inbound", range, state: "simulated", reason: "", simulated: true, points };
}
for (const spec of RANGE_LOCALES) {
	test.describe(`range selector ${spec.locale} / ${spec.timezoneId}`, () => {
		test.use({ locale: spec.locale, timezoneId: spec.timezoneId });
		test.beforeEach(async ({ page }) => {
			await resetLayout(page);
			await showOptional(page, ["traffic-24h"]);
		});
		test.afterEach(async ({ page }) => {
			await resetLayout(page);
		});
		test("switches the range, formats axis and tooltip per locale and keeps the range after an HTMX refresh", async ({ page }) => {
			await page.route("**/api/v1/metrics/timeseries*", (route) => {
				const range = new URL(route.request().url()).searchParams.get("range");
				return route.fulfill({ json: rangePayload(range) });
			});
			const labels = () => page.evaluate((selector) => window.Chart.getChart(document.querySelector(selector)).data.labels, CHART);
			await page.goto("/ui/dashboard");
			await expect.poll(async () => (await labels()).length).toBe(RANGE_STAMPS.length);
			const week = page.locator('[data-chart-range="7d"]');
			await week.focus();
			await page.keyboard.press("Enter");
			await expect(week).toHaveAttribute("aria-pressed", "true");
			await expect(page.locator('[data-chart-range="24h"]')).toHaveAttribute("aria-pressed", "false");
			await expect.poll(async () => (await labels())[0]).toMatch(spec.axis);
			const tooltip = await page.evaluate((selector) => {
				const chart = window.Chart.getChart(document.querySelector(selector));
				const callbacks = chart.options.plugins.tooltip.callbacks;
				const item = (dataIndex) => ({ chart, dataIndex, datasetIndex: 0, label: "" });
				return { title: callbacks.title([item(0)]), partial: callbacks.afterLabel(item(1)), whole: callbacks.afterLabel(item(0)) };
			}, CHART);
			expect(tooltip.title).toMatch(spec.title);
			expect(tooltip.partial).toContain("1");
			expect(tooltip.whole).toBe("");
			await page.locator('[data-chart-range="1y"]').click();
			// The 7d label also matches spec.day, so wait for the 1y label (no time of day) before asserting.
			await expect.poll(async () => (await labels())[0]).toMatch(spec.day);
			await expect.poll(async () => (await labels())[0]).not.toContain(":");
			await page.evaluate(() => {
				window.htmx?.trigger(document.body, "dms-dashboard-changed");
				document.body.dispatchEvent(new Event("htmx:load"));
			});
			await expect(page.locator('[data-chart-range="1y"]')).toHaveAttribute("aria-pressed", "true");
			expect((await labels())[0]).toMatch(spec.day);
		});
		test("offers five ranges as a keyboard-operable toggle group and marks partial, gap and mixed values", async ({ page }) => {
			const requested = [];
			await page.route("**/api/v1/metrics/timeseries*", (route) => {
				const range = new URL(route.request().url()).searchParams.get("range");
				requested.push(range);
				return route.fulfill({ json: rangePayload(range) });
			});
			await page.goto("/ui/dashboard");
			const group = page.locator('#tile-traffic-24h [role="group"][aria-label="Time range"]');
			const buttons = group.locator("[data-chart-range]");
			await expect(buttons).toHaveCount(RANGE_KEYS.length);
			await expect(group.locator('[data-chart-range][aria-pressed="true"]')).toHaveCount(1);
			await expect(buttons.first()).toHaveAttribute("aria-pressed", "true");
			await buttons.first().focus();
			await page.keyboard.press("Tab");
			await page.keyboard.press("Space");
			await expect(buttons.nth(1)).toHaveAttribute("aria-pressed", "true");
			await expect(buttons.first()).toHaveAttribute("aria-pressed", "false");
			await expect.poll(() => requested.includes("7d")).toBe(true);
			const chart = await page.evaluate((selector) => {
				const instance = window.Chart.getChart(document.querySelector(selector));
				const dataset = instance.data.datasets[0];
				const style = (dataIndex) => dataset.pointStyle({ chart: instance, datasetIndex: 0, dataIndex });
				return {
					data: dataset.data,
					styles: dataset.data.map((_, index) => style(index)),
					spanGaps: dataset.spanGaps,
					summary: document.querySelector("#tile-traffic-24h [data-chart-summary]").textContent,
				};
			}, CHART);
			expect(chart.data[PARTIAL_INDEX]).toBe(11);
			expect(chart.data[GAP_INDEX]).toBeNull();
			expect(chart.data[MIXED_INDEX]).toBeNull();
			expect(chart.spanGaps).toBe(false);
			expect(chart.styles[PARTIAL_INDEX]).toBe("rectRounded");
			expect(chart.styles[0]).toBe("circle");
			await expect(page.locator("#tile-traffic-24h [data-chart-summary]")).toContainText("incomplete measurements");
			await expect(page.locator("#tile-traffic-24h [data-chart-summary]")).toContainText("several sources");
		});
	});
}

/** Groups the visible shared components by their `ui-*` classes and returns the groups whose members differ in a measured property. */
function inconsistentComponents(page) {
	return page.evaluate(() => {
		const MEASURED = {
			".ui-button, .ui-icon-button": ["height", "borderTopLeftRadius", "borderTopWidth", "fontFamily", "fontSize", "fontWeight", "paddingTop", "paddingLeft"],
			".ui-status": ["borderTopLeftRadius", "fontFamily", "fontSize", "fontWeight", "paddingTop", "paddingLeft"],
			".ui-segmented-option": ["height", "borderTopLeftRadius", "fontFamily", "fontSize", "fontWeight"],
			".ui-card": ["borderTopLeftRadius", "borderTopWidth", "borderTopColor", "backgroundColor", "paddingTop", "paddingLeft", "boxShadow"],
		};
		const groups = new Map();
		for (const [selector, properties] of Object.entries(MEASURED)) {
			for (const element of document.querySelectorAll(selector)) {
				const box = element.getBoundingClientRect();
				if (box.width === 0 || box.height === 0 || element.closest("dialog:not([open])")) continue;
				const variant = [...element.classList].filter((name) => name.startsWith("ui-")).sort().join(".");
				const style = getComputedStyle(element);
				const key = `${selector} ${variant}`;
				const entry = groups.get(key) ?? { count: 0, values: new Map(), properties };
				entry.count += 1;
				for (const property of properties) {
					const seen = entry.values.get(property) ?? new Set();
					// The rendered height: computed min-height reads "auto" for a flex item and "0px" otherwise.
					seen.add(property === "height" ? `${box.height.toFixed(1)}px` : style[property]);
					entry.values.set(property, seen);
				}
				groups.set(key, entry);
			}
		}
		const differing = [];
		for (const [key, { values }] of groups) {
			for (const [property, seen] of values) {
				if (seen.size > 1) differing.push(`${key}: ${property} is ${[...seen].join(" | ")}`);
			}
		}
		return { groups: [...groups].map(([key, { count }]) => ({ key, count })), differing };
	});
}
/** Resolves the effective colour scheme by reading a `light-dark()` probe, so it holds for the used scheme and not for a declared one. */
function effectiveScheme(page) {
	return page.evaluate(() => {
		const probe = document.createElement("span");
		probe.style.color = "light-dark(rgb(1, 0, 0), rgb(0, 0, 1))";
		document.body.append(probe);
		const color = getComputedStyle(probe).color;
		probe.remove();
		return color === "rgb(1, 0, 0)" ? "light" : "dark";
	});
}
/** Structural properties of the shared components that no theme may change (DMS-THEME-003). */
function structureOfComponents(page) {
	return page.evaluate(() => {
		const PROPERTIES = ["minHeight", "borderTopLeftRadius", "borderTopWidth", "paddingTop", "paddingLeft", "fontFamily", "fontSize", "fontWeight"];
		return [...document.querySelectorAll(".ui-card, .ui-button, .ui-status, .ui-segmented-option")]
			.filter((element) => element.getBoundingClientRect().width > 0)
			.map((element) => {
				const style = getComputedStyle(element);
				return `${element.id || [...element.classList].join(".")}: ${PROPERTIES.map((property) => style[property]).join(" ")}`;
			});
	});
}
test.describe("Design consistency of the dashboard", () => {
	test.beforeEach(async ({ page, request }) => {
		await resetLayout(page);
		await showOptional(page);
		await setSources(request, "normal");
	});
	test.afterEach(async ({ request }) => {
		await setSources(request, "normal");
	});
	test("at 320 px both states and the optional tiles have no page overflow and no clipped or unreachable control", async ({ page, request }) => {
		await page.setViewportSize({ width: 320, height: 640 });
		for (const state of ["healthy", "partial"]) {
			await setSources(request, state);
			await page.goto("/ui/dashboard");
			await settle(page);
			expect(await overflowsHorizontally(page), `${state}: page scrolls sideways`).toBe(false);
			const { lines } = await layoutIssues(page, { root: "main", label: `dashboard ${state} (320 px)` });
			expect(lines).toEqual([]);
		}
	});
	test("one shared component with one variant renders with the same height, radius, border and font everywhere on the page", async ({ page }) => {
		await page.goto("/ui/dashboard");
		await chartReady(page);
		const { groups, differing } = await inconsistentComponents(page);
		// A vacuous run would pass: the four core cards alone make a group of several members.
		expect(groups.some(({ key, count }) => key.startsWith(".ui-card") && count >= CARDS.length), "no card group measured").toBe(true);
		expect(groups.some(({ key }) => key.startsWith(".ui-button")), "no button measured").toBe(true);
		expect(differing).toEqual([]);
	});
	test("the effective colour scheme follows the choice and a system preference change, and no theme changes a component's structure", async ({ page }) => {
		await page.emulateMedia({ colorScheme: "light" });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		const baseline = await structureOfComponents(page);
		expect(baseline.length).toBeGreaterThan(CARDS.length);
		const cases = [
			{ choice: "light", media: "dark", expected: "light" },
			{ choice: "dark", media: "light", expected: "dark" },
			{ choice: "system", media: "dark", expected: "dark" },
			{ choice: "system", media: "light", expected: "light" },
		];
		for (const { choice, media, expected } of cases) {
			await setTheme(page, choice);
			await page.emulateMedia({ colorScheme: media });
			await expect.poll(() => effectiveScheme(page), { message: `choice ${choice}, system preference ${media}` }).toBe(expected);
			expect(await structureOfComponents(page), `choice ${choice}, system preference ${media}`).toEqual(baseline);
		}
	});
});
