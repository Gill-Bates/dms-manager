//
// tests/layout/browser/reflow.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The separate responsive checks that the width matrix does not replace (DMS-GATE-004, DMS-MEAS-001): text scale (root font size
// at 200 %), effective zoom (a CSS viewport reduced by Z at DPR Z, not the browser zoom feature), emulated touch input and
// landscape on a short viewport. Each judges clipping, overlap and reachability of every view (DMS-RESP-001, DMS-RESP-003,
// DMS-VP-004). Read-only pages; nothing here changes server state.
import { measureTextScale } from "./layout-measure.mjs";
import { expect, isolatedTest as test } from "./fixtures.mjs";
import { VIEWS, layoutIssues } from "./support.mjs";
const SCALE_TOLERANCE = 0.05;
/** Audit over every view: the views are judged together so one run lists every finding of the configuration. */
async function auditViews(page, label, prepare = async () => {}) {
	const findings = [];
	for (const [title, href] of VIEWS) {
		await test.step(title, async () => {
			await page.goto(href);
			await expect(page.locator("main#main-content")).toBeVisible();
			await prepare(title);
			findings.push(...(await layoutIssues(page, { label: `${title} (${label})` })).lines);
		});
	}
	expect(findings, findings.join("\n")).toEqual([]);
}
test.describe("text scale", () => {
	for (const width of [320, 1280]) {
		test(`root font size at 200 % keeps every view usable at ${width} px`, async ({ page }) => {
			await page.setViewportSize({ width, height: 900 });
			await auditViews(page, `${width} px, text 200 %`, async (title) => {
				const before = await page.evaluate(measureTextScale);
				await page.evaluate(() => {
					document.documentElement.style.fontSize = "200%";
				});
				// A scale that never reached the layout would make the check vacuous: rem sizes must follow the root.
				await expect.poll(async () => (await page.evaluate(measureTextScale)).root, { message: `${title}: root font size` }).toBeCloseTo(before.root * 2, 0);
				const after = await page.evaluate(measureTextScale);
				expect(after.heading / before.heading, `${title}: the heading follows the root font size`).toBeGreaterThan(2 - SCALE_TOLERANCE * 2);
			});
		});
	}
});
test.describe("effective zoom 400 %: 320x256 CSS px at DPR 4", () => {
	test.use({ viewport: { width: 320, height: 256 }, deviceScaleFactor: 4 });
	test("every view stays usable", async ({ page }) => {
		await page.goto(VIEWS[0][1]);
		expect(await page.evaluate(() => [window.innerWidth, window.devicePixelRatio])).toEqual([320, 4]);
		await auditViews(page, "effective zoom 400 %");
	});
});
test.describe("effective zoom 200 %: 640x360 CSS px at DPR 2", () => {
	test.use({ viewport: { width: 640, height: 360 }, deviceScaleFactor: 2 });
	test("every view stays usable", async ({ page }) => {
		await page.goto(VIEWS[0][1]);
		expect(await page.evaluate(() => [window.innerWidth, window.devicePixelRatio])).toEqual([640, 2]);
		await auditViews(page, "effective zoom 200 %");
	});
});
test.describe("emulated touch input at 390x844 CSS px", () => {
	test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
	test("every view stays usable and the navigation opens by tap", async ({ page }) => {
		await auditViews(page, "touch 390x844");
		await page.goto("/ui/domains");
		const toggle = page.locator("[data-nav-toggle]");
		await toggle.tap();
		await expect(toggle).toHaveAttribute("aria-expanded", "true");
		await expect(page.locator("nav.app-nav")).toBeVisible();
	});
});
test.describe("landscape on a short viewport: 640x360 CSS px", () => {
	test.use({ viewport: { width: 640, height: 360 } });
	test("every view stays usable", async ({ page }) => {
		await auditViews(page, "landscape 640x360");
	});
	test("an open dialog stays inside the viewport with all its controls reachable", async ({ page }) => {
		await page.goto("/ui/domains");
		await page.locator("#domain-add-open").click();
		const dialog = page.locator("#domain-add-dialog");
		await expect(dialog).toBeVisible();
		const box = await dialog.evaluate((element) => {
			const { top, bottom, left, right } = element.getBoundingClientRect();
			return { top, bottom, left, right, width: window.innerWidth, height: window.innerHeight };
		});
		expect(box.top, "dialog top").toBeGreaterThanOrEqual(0);
		expect(box.bottom, "dialog bottom").toBeLessThanOrEqual(box.height);
		expect(box.left, "dialog left").toBeGreaterThanOrEqual(0);
		expect(box.right, "dialog right").toBeLessThanOrEqual(box.width);
		const { lines } = await layoutIssues(page, { root: "#domain-add-dialog", label: "domain dialog (landscape 640x360)" });
		expect(lines, lines.join("\n")).toEqual([]);
	});
});
test("the open pending-changes menu stays inside a 320 px viewport", async ({ page }) => {
	await page.setViewportSize({ width: 320, height: 640 });
	await page.goto("/ui/dashboard");
	const menu = page.locator("[data-pending-menu]");
	await menu.locator("summary").click();
	await expect(menu).toHaveAttribute("open", "");
	const { lines } = await layoutIssues(page, { root: "[data-pending-menu]", label: "pending-changes menu (320 px)" });
	expect(lines, lines.join("\n")).toEqual([]);
});
