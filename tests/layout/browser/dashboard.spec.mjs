//
// tests/layout/browser/dashboard.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Dashboard: Standard_Layout without GridStack, tile fragments over HTMX, the chart canvas that is never replaced,
// gaps as interruptions, the keyboard arrangement and the CSP in the Report-Only run with Chart.js and GridStack
// (Requirements 50.1 to 50.12, 51.6, 25.8).
import { expect, test } from "./fixtures.mjs";
import { TEXT, cspViolations, overflowsHorizontally, setTheme, unsafeHeaders, watchCsp } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });

const TILES = ["mailboxes", "queue", "spam-rate", "dms-status", "traffic-24h", "pending-changes", "drift", "quota-usage"];
const TITLES = {
	mailboxes: "Mailboxes",
	queue: "Mail Queue",
	"spam-rate": "Spam rate",
	"dms-status": "DMS Status",
	"traffic-24h": "Mail traffic – last 24 hours",
	"pending-changes": "Pending Changes",
	drift: "Configuration Drift",
	"quota-usage": "Quota usage per mailbox",
};
const SIMULATED = ["mailboxes", "spam-rate", "dms-status", "traffic-24h", "quota-usage"];
const QUOTA_KEY = "mailbox.anna@example.org.quota";
const QUOTA_BYTES = 4096;
const DEMO_MAILBOXES = "50";
const CHART = "#chart-traffic-24h";
const HOURS = 24;
const WIDE = 6;

async function resetLayout(page) {
	const headers = await unsafeHeaders(page.context());
	await page.request.delete("/api/v1/me/dashboard-layout", { headers });
}

async function storedLayout(page) {
	return (await page.request.get("/api/v1/me/dashboard-layout")).json();
}

/** The chart is ready when it holds the 24 hourly points. */
function chartReady(page) {
	return expect
		.poll(() => page.evaluate((selector) => window.Chart?.getChart(document.querySelector(selector))?.data.datasets[0].data.length ?? 0, CHART))
		.toBe(HOURS);
}

const CONTENT = ".card-title, .ui-status, .tile-value, .tile-caption, .tile-empty, .tile a, .tile summary";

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

test.describe("Standard_Layout", () => {
	test("shows every tile with its state", async ({ page }) => {
		await resetLayout(page);
		await page.goto("/ui/dashboard");
		await expect(page.locator("article[data-tile]")).toHaveCount(TILES.length);
		for (const id of TILES) {
			const tile = page.locator(`#tile-${id}`);
			await expect(tile).toBeVisible();
			await expect(tile.getByRole("heading").first()).toHaveText(TITLES[id]);
			if (!SIMULATED.includes(id)) {
				await expect(tile.locator(".ui-status").first()).toBeVisible();
			}
		}
		await expect(page.locator("#view-body > p.text-muted").first()).toContainText(TEXT.defaultLayout);
	});

	test("simulated tiles show the demo values without a mark of their own", async ({ page }) => {
		await page.goto("/ui/dashboard");
		for (const id of SIMULATED) {
			await expect(page.locator(`#tile-${id}`)).toHaveAttribute("data-tile-state", TEXT.simulationMark);
			await expect(page.locator(`#tile-${id} .ui-status`)).toHaveCount(0);
		}
		await expect(page.locator("#tile-mailboxes .tile-value")).toHaveText(DEMO_MAILBOXES);
		await expect(page.locator("#tile-spam-rate .tile-value")).toContainText("%");
		await expect(page.locator("#tile-dms-status .tile-value")).not.toBeEmpty();
	});

	test("a tile without a proven interface shows its reason and no value", async ({ page }) => {
		await page.goto("/ui/dashboard");
		const queue = page.locator("#tile-queue");
		await expect(queue).toHaveAttribute("data-tile-state", TEXT.unavailable);
		await expect(queue.locator(".ui-status", { hasText: TEXT.unavailable })).toBeVisible();
		await expect(queue.locator(".tile-empty")).not.toBeEmpty();
		await expect(queue.locator(".tile-value")).toHaveCount(0);
	});

	test("no tile calls the Rspamd access read-only", async ({ page }) => {
		await page.goto("/ui/dashboard");
		await expect(page.locator("main")).not.toContainText(/read-only|readonly|schreibgeschützt|nur lesend/i);
	});

	test("the pending and drift tiles link to their views", async ({ page }) => {
		await page.goto("/ui/dashboard");
		await expect(page.locator('#tile-pending-changes a[href="/ui/changes"]')).toBeVisible();
		await expect(page.locator('#tile-drift a[href="/ui/drift"]')).toBeVisible();
	});

	test("dashboard fits a short desktop viewport and preserves the saved layout", async ({ page }) => {
		await resetLayout(page);
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await page.evaluate(() => {
			const chart = document.querySelector("#tile-traffic-24h .tile-chart");
			if (chart) {
				const placeholder = document.createElement("div");
				placeholder.className = "tile-placeholder";
				placeholder.innerHTML = '<span class="material-icons" aria-hidden="true">insert_chart</span><p class="tile-empty">The backend interface is not verified</p>';
				chart.replaceWith(placeholder);
			}
			const quota = document.querySelector("#tile-quota-usage .tile-chart");
			if (quota) {
				const empty = document.createElement("p");
				empty.className = "tile-empty";
				empty.dataset.quotaEmpty = "";
				empty.textContent = "No mailboxes to report.";
				quota.replaceWith(empty);
			}
		});
		await page.evaluate(async () => {
			await document.fonts.ready;
			await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
		});
		const heights = () => page.locator("[data-tile-slot]").evaluateAll((slots) =>
			slots.map((slot) => ({ id: slot.dataset.tileSlot, height: slot.getBoundingClientRect().height })));
		const original = await heights();
		await expect.poll(() => page.locator("#dashboard-grid").evaluate((grid) => grid.getBoundingClientRect().bottom <= document.querySelector(".page-content").getBoundingClientRect().bottom)).toBe(true);
		await expect.poll(() => page.locator("#dashboard-grid .tile").evaluateAll((tiles) => tiles.every((tile) => {
			const body = tile.querySelector(".card-body");
			return body && body.scrollHeight <= body.clientHeight + 1;
		}))).toBe(true);
		await expect.poll(() => page.locator("#dashboard-grid").evaluate((grid) => grid.querySelector("#tile-traffic-24h")?.innerText.includes("The backend interface is not verified") && grid.querySelector("#tile-quota-usage")?.innerText.includes("No mailboxes to report."))).toBe(true);
		await page.locator("[data-dashboard-edit]").click();
		await expect(page.locator("#dashboard-grid")).toHaveClass(/dashboard-grid-editing/);
		expect(await heights()).toEqual(original);
		await page.locator("[data-dashboard-cancel]").click();
		await page.setViewportSize({ width: 320, height: 568 });
		await expect(page.locator("#dashboard-grid")).toHaveClass(/dashboard-grid-stacked/);
		await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
		expect((await storedLayout(page)).is_default).toBe(true);
	});
});

test.describe("metric tile fragments", () => {
	test("refresh over HTMX from the tile endpoint and keep the chart canvas", async ({ page }) => {
		await watchCsp(page);
		await page.goto("/ui/dashboard");
		await chartReady(page);
		const canvasHandle = await page.locator(CHART).elementHandle();
		const value = page.locator("#tile-pending-changes .tile-value");
		await expect(value).toHaveText("0");
		const headers = await unsafeHeaders(page.context());
		const created = await (await page.request.post("/api/v1/change-sets", { headers })).json();
		try {
			const staged = await page.request.post(`/api/v1/change-sets/${created.id}/changes`, {
				headers,
				data: { key: QUOTA_KEY, value: QUOTA_BYTES },
			});
			expect(staged.ok()).toBe(true);
			const fragment = page.waitForRequest((request) => request.url().endsWith("/ui/dashboard/tiles/pending-changes"));
			await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-dashboard-changed")));
			expect((await fragment).headers()["hx-request"]).toBe("true");
			await expect(value).toHaveText("1");
			await expect(page.locator("#tile-pending-changes")).toContainText(TEXT.pending);
			expect(await canvasHandle.evaluate((element) => element.isConnected)).toBe(true);
			expect(await cspViolations(page)).toEqual([]);
		} finally {
			await page.request.delete(`/api/v1/change-sets/${created.id}`, { headers });
		}
		await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-dashboard-changed")));
		await expect(value).toHaveText("0");
	});

	test("are polled every 15 seconds through the shared live timer", async ({ page }) => {
		await page.clock.install();
		await page.goto("/ui/dashboard");
		await expect(page.locator("#tile-mailboxes")).toHaveAttribute("hx-get", "/ui/dashboard/tiles/mailboxes");
		await expect(page.locator("#tile-mailboxes")).toHaveAttribute("hx-trigger", /dms-dashboard-poll from:body/);
		await expect(page.locator("#tile-mailboxes")).not.toHaveAttribute("hx-trigger", /every 15s/);
		const fragment = page.waitForRequest((request) => request.url().endsWith("/ui/dashboard/tiles/mailboxes"));
		await page.clock.fastForward("00:16");
		await fragment;
	});

	test("the tile endpoint serves a known tile and refuses an unknown one", async ({ page }) => {
		const known = await page.request.get("/ui/dashboard/tiles/mailboxes");
		expect(known.ok()).toBe(true);
		expect(await known.text()).not.toContain("<html");
		expect((await page.request.get("/ui/dashboard/tiles/unknown")).status()).toBeGreaterThanOrEqual(400);
	});
});

test.describe("chart tile", () => {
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
});

test.describe("Content-Security-Policy", () => {
	test("raises no violation and sends no report with Chart.js and GridStack", async ({ page }) => {
		const reports = [];
		page.on("request", (request) => {
			if (request.url().endsWith("/csp-report")) {
				reports.push(request.url());
			}
		});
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
		await page.locator("#w-mailboxes").selectOption(String(WIDE));
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-cancel]").click();
		await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
		expect(await cspViolations(page)).toEqual([]);
		expect(reports).toEqual([]);
	});
});

test.describe("Edit dashboard", () => {
	test.afterEach(async ({ page }) => {
		await resetLayout(page);
	});

	test("pointer drag and resize persist after Done", async ({ page }) => {
		await resetLayout(page);
		await page.setViewportSize({ width: 1920, height: 1080 });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await page.locator("[data-dashboard-edit]").click();
		const tile = page.locator('[data-tile-slot="mailboxes"]');
		const placement = () => tile.evaluate((slot) => ({
			x: slot.gridstackNode.x, y: slot.gridstackNode.y, w: slot.gridstackNode.w, h: slot.gridstackNode.h,
		}));
		const before = await placement();
		const handle = await tile.locator("[data-dashboard-drag-handle]").boundingBox();
		expect(handle).not.toBeNull();
		await page.mouse.move(handle.x + handle.width / 2, handle.y + handle.height / 2);
		await page.mouse.down();
		const width = (await tile.boundingBox()).width;
		await page.mouse.move(handle.x + handle.width / 2 + width, handle.y + handle.height / 2, { steps: 16 });
		await page.mouse.up();
		await expect.poll(async () => {
			const moved = await placement();
			return moved.x !== before.x || moved.y !== before.y;
		}).toBe(true);
		const resize = await tile.locator(".ui-resizable-se").boundingBox();
		expect(resize).not.toBeNull();
		const height = (await tile.boundingBox()).height;
		await page.mouse.move(resize.x + resize.width / 2, resize.y + resize.height / 2);
		await page.mouse.down();
		await page.mouse.move(resize.x + resize.width / 2 + 180, resize.y + resize.height / 2 + height, { steps: 16 });
		await page.mouse.up();
		await expect.poll(async () => {
			const resized = await placement();
			return resized.w !== before.w || resized.h !== before.h;
		}).toBe(true);
		expect((await storedLayout(page)).is_default).toBe(true);
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => (await storedLayout(page)).is_default).toBe(false);
		const saved = (await storedLayout(page)).layout.find((entry) => entry.id === "mailboxes");
		expect(saved.x !== before.x || saved.y !== before.y).toBe(true);
		expect(saved.w !== before.w || saved.h !== before.h).toBe(true);
		await page.reload();
		await chartReady(page);
		expect(await placement()).toEqual({ x: saved.x, y: saved.y, w: saved.w, h: saved.h });
	});

	test("edit controls leave every tile's geometry and stored layout untouched", async ({ page }) => {
		await resetLayout(page);
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		const geometry = () => page.locator("[data-tile-slot]").evaluateAll((slots) => slots.map((slot) => {
			const box = slot.getBoundingClientRect();
			return [slot.dataset.tileSlot, slot.gridstackNode.x, slot.gridstackNode.y, slot.gridstackNode.w, slot.gridstackNode.h, box.width, box.height];
		}));
		const controls = page.locator("[data-dashboard-drag-handle], .ui-resizable-se").filter({ visible: true });
		await expect(controls).toHaveCount(0);
		const before = await geometry();
		await page.locator("[data-dashboard-edit]").click();
		await expect(controls).toHaveCount(TILES.length * 2);
		// A content change while editing re-runs the row fit, which must not count the controls.
		await page.locator("#tile-mailboxes .tile-caption").evaluate((caption) => caption.append(" "));
		await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
		expect(await geometry()).toEqual(before);
		await page.locator("[data-dashboard-cancel]").click();
		await expect(controls).toHaveCount(0);
		expect(await geometry()).toEqual(before);
		expect((await storedLayout(page)).is_default).toBe(true);
	});

	test("dragging to the lower edge scrolls the content area", async ({ page }) => {
		await resetLayout(page);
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
		const handle = await page.locator('[data-tile-slot="mailboxes"] [data-dashboard-drag-handle]').boundingBox();
		await page.mouse.move(handle.x + handle.width / 2, handle.y + handle.height / 2);
		await page.mouse.down();
		let nudge = 0;
		await expect.poll(async () => {
			nudge = 1 - nudge;
			await page.mouse.move(handle.x + handle.width / 2 + nudge, 540, { steps: 4 });
			return scrolled();
		}).toBeGreaterThan(0);
		await page.mouse.up();
		await page.locator("[data-dashboard-cancel]").click();
	});

	const EDIT_VIEWPORTS = [
		{ width: 1920, height: 1080, stacked: false },
		{ width: 768, height: 1024, stacked: true },
		{ width: 390, height: 844, stacked: true },
	];
	for (const { width, height, stacked } of EDIT_VIEWPORTS) {
		for (const theme of ["dark", "light"]) {
			test(`edit mode at ${width}x${height} in the ${theme} theme has no overflow and no covered content`, async ({ page }) => {
				await resetLayout(page);
				await page.setViewportSize({ width, height });
				await page.goto("/ui/dashboard");
				await chartReady(page);
				await setTheme(page, theme);
				await page.locator("[data-dashboard-edit]").click();
				await expect(page.locator("[data-dashboard-done]")).toBeVisible();
				const controls = page.locator("[data-dashboard-drag-handle], .ui-resizable-se").filter({ visible: true });
				await expect(controls).toHaveCount(stacked ? 0 : TILES.length * 2);
				expect(await overflowsHorizontally(page)).toBe(false);
				expect(await coveredContent(page)).toEqual([]);
				await page.locator("[data-dashboard-cancel]").click();
				expect(await overflowsHorizontally(page)).toBe(false);
			});
		}
	}

	test("the unavailable-chart placeholder and the quota empty state fill their card", async ({ page }) => {
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		// The simulated adapter always has chart data, so the real markup of both states is mounted into the tiles.
		await page.evaluate(() => {
			const placeholder = document.createElement("div");
			placeholder.className = "tile-placeholder";
			placeholder.innerHTML = '<span class="material-icons" aria-hidden="true">insert_chart</span><p class="tile-empty">Unavailable</p>';
			document.querySelector("#tile-traffic-24h .tile-chart").replaceWith(placeholder);
			const empty = document.createElement("p");
			empty.className = "tile-empty";
			empty.setAttribute("data-quota-empty", "");
			empty.textContent = "No mailboxes to report.";
			document.querySelector("#tile-quota-usage .tile-chart").replaceWith(empty);
		});
		for (const [id, selector] of [["traffic-24h", ".tile-placeholder"], ["quota-usage", "[data-quota-empty]"]]) {
			const card = await page.locator(`#tile-${id}`).boundingBox();
			const state = page.locator(`#tile-${id} ${selector}`);
			await expect(state).toBeVisible();
			const box = await state.boundingBox();
			expect(box.height, `${id} state fills the card body`).toBeGreaterThan(card.height * 0.4);
			expect(box.x).toBeGreaterThanOrEqual(card.x);
			expect(box.x + box.width).toBeLessThanOrEqual(card.x + card.width);
			expect(box.y + box.height).toBeLessThanOrEqual(card.y + card.height);
			expect(await page.locator(`#tile-${id} .tile-source`).isVisible()).toBe(true);
		}
	});

	test("a drag and a resize raise no CSP violation and send no report", async ({ page }) => {
		const reports = [];
		page.on("request", (request) => {
			if (request.url().endsWith("/csp-report")) {
				reports.push(request.url());
			}
		});
		await resetLayout(page);
		await watchCsp(page);
		await page.setViewportSize({ width: 1920, height: 1080 });
		await page.goto("/ui/dashboard");
		await chartReady(page);
		await page.locator("[data-dashboard-edit]").click();
		const tile = page.locator('[data-tile-slot="mailboxes"]');
		const handle = await tile.locator("[data-dashboard-drag-handle]").boundingBox();
		await page.mouse.move(handle.x + handle.width / 2, handle.y + handle.height / 2);
		await page.mouse.down();
		await page.mouse.move(handle.x + handle.width / 2 + 200, handle.y + handle.height / 2 + 120, { steps: 8 });
		expect(await cspViolations(page)).toEqual([]);
		await page.mouse.up();
		const resize = await tile.locator(".ui-resizable-se").boundingBox();
		await page.mouse.move(resize.x + resize.width / 2, resize.y + resize.height / 2);
		await page.mouse.down();
		await page.mouse.move(resize.x + resize.width / 2 + 120, resize.y + resize.height / 2 + 60, { steps: 8 });
		expect(await cspViolations(page)).toEqual([]);
		await page.mouse.up();
		await page.locator("[data-dashboard-cancel]").click();
		expect(await cspViolations(page)).toEqual([]);
		expect(reports).toEqual([]);
	});

	async function openWidgets(page) {
		await page.goto("/ui/dashboard");
		await page.locator("[data-dashboard-edit]").click();
		await page.locator("[data-dashboard-widgets]").click();
		await expect(page.locator("#dashboard-widgets")).toBeVisible();
	}

	test("hides a tile by keyboard, saves with Done and keeps the choice after a reload", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		await page.locator("#visible-drift").focus();
		await page.keyboard.press("Space");
		await expect(page.locator('[data-tile-slot="drift"]')).toBeHidden();
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => (await storedLayout(page)).is_default).toBe(false);
		expect((await storedLayout(page)).layout.find((entry) => entry.id === "drift").hidden).toBe(true);
		await page.reload();
		await expect(page.locator('[data-tile-slot="drift"]')).toBeHidden();
		await expect(page.locator('[data-tile-slot="mailboxes"]')).toBeVisible();
	});

	test("moves a tile with the keyboard and keeps the focus on the control", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		const before = (await storedLayout(page)).layout;
		const rank = (layout, id) => [...layout].sort((a, b) => a.y - b.y || a.x - b.x).findIndex((entry) => entry.id === id);
		const move = page.locator('[data-arrange-row="spam-rate"] [data-arrange-move="down"]');
		await move.focus();
		await page.keyboard.press("Enter");
		expect(await page.evaluate(() => document.activeElement?.closest("[data-arrange-row]")?.dataset.arrangeRow)).toBe("spam-rate");
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => (await storedLayout(page)).is_default).toBe(false);
		const after = (await storedLayout(page)).layout;
		expect(rank(after, "spam-rate")).toBe(rank(before, "spam-rate") + 1);
	});

	test("changes the width of a tile with the keyboard", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		const select = page.locator("#w-mailboxes");
		await select.focus();
		await select.selectOption(String(WIDE));
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-done]").click();
		await expect.poll(async () => (await storedLayout(page)).is_default).toBe(false);
		expect((await storedLayout(page)).layout.find((entry) => entry.id === "mailboxes").w).toBe(WIDE);
	});

	test("Cancel discards the unsaved change", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		await page.locator("#visible-queue").uncheck();
		await expect(page.locator('[data-tile-slot="queue"]')).toBeHidden();
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-cancel]").click();
		await expect(page.locator('[data-tile-slot="queue"]')).toBeVisible();
		expect((await storedLayout(page)).is_default).toBe(true);
	});

	test("Reset layout restores the default arrangement in the editing session", async ({ page }) => {
		await resetLayout(page);
		await openWidgets(page);
		await page.locator("#visible-queue").uncheck();
		await page.keyboard.press("Escape");
		await page.locator("[data-dashboard-reset]").click();
		await page.locator("[data-dashboard-widgets]").click();
		await expect(page.locator("#visible-queue")).toBeChecked();
		await expect(page.locator('[data-tile-slot="queue"]')).toBeVisible();
	});

	test("rejects an invalid layout without changing the stored one", async ({ page }) => {
		await page.goto("/ui/dashboard");
		const headers = await unsafeHeaders(page.context());
		const answer = await page.request.put("/api/v1/me/dashboard-layout", {
			headers,
			data: { version: 1, layout: [{ id: "mailboxes", x: 0, y: 0, w: 13, h: 1 }] },
		});
		expect(answer.status()).toBe(422);
		expect((await storedLayout(page)).is_default).toBe(true);
	});
});

test.describe("Edit dashboard on a touch tablet", () => {
	test.use({ viewport: { width: 1366, height: 1024 }, hasTouch: true, isMobile: true });

	test("grips are touch sized and cover no tile content", async ({ page }) => {
		await resetLayout(page);
		await page.goto("/ui/dashboard");
		await chartReady(page);
		expect(await page.evaluate(() => matchMedia("(pointer: coarse)").matches)).toBe(true);
		await page.locator("[data-dashboard-edit]").click();
		const controls = page.locator("[data-dashboard-drag-handle], .ui-resizable-se").filter({ visible: true });
		await expect(controls).toHaveCount(TILES.length * 2);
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

	test("the Standard_Layout is complete and every tile is usable", async ({ page }) => {
		await resetLayout(page);
		await page.goto("/ui/dashboard");
		expect(await page.evaluate(() => typeof window.GridStack)).toBe("undefined");
		await expect(page.locator("article[data-tile]")).toHaveCount(TILES.length);
		await chartReady(page);
		await expect(page.locator("#tile-mailboxes .tile-value")).toHaveText(DEMO_MAILBOXES);
	});

	test("the keyboard alternative for the arrangement is available", async ({ page }) => {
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
	return { metric: "mail.inbound", range, state: "simuliert", reason: "", simulated: true, points };
}
for (const spec of RANGE_LOCALES) {
	test.describe(`range selector ${spec.locale} / ${spec.timezoneId}`, () => {
		test.use({ locale: spec.locale, timezoneId: spec.timezoneId });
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
			await expect.poll(async () => (await labels())[0]).toMatch(spec.day);
			expect((await labels())[0]).not.toContain(":");
			await page.evaluate(() => {
				window.htmx?.trigger(document.body, "dms-dashboard-poll");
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
			expect(chart.styles[PARTIAL_INDEX]).toBe("rectRot");
			expect(chart.styles[0]).toBe("circle");
			await expect(page.locator("#tile-traffic-24h [data-chart-summary]")).toContainText("incomplete measurements");
			await expect(page.locator("#tile-traffic-24h [data-chart-summary]")).toContainText("combine several sources");
		});
	});
}
