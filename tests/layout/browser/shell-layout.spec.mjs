//
// tests/layout/browser/shell-layout.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// App shell of every page in the navigation: the document never scrolls, footer, topbar and sidebar stay,
// content is never covered and nothing scrolls when it fits. Measured at the top and at the scroll end.
import { expect, test } from "./fixtures.mjs";

const VIEWPORTS = [
	{ width: 2560, height: 1300 },
	{ width: 1280, height: 900 },
	{ width: 1280, height: 500 },
	{ width: 360, height: 740 },
];
const DESKTOP_MIN_WIDTH = 769;

for (const viewport of VIEWPORTS) {
	test(`the app shell holds at ${viewport.width}x${viewport.height}`, async ({ page }) => {
		await page.setViewportSize(viewport);
		await page.goto("/ui/dashboard");
		const hrefs = await page.locator("nav.app-nav a").evaluateAll((links) => links.map((link) => link.getAttribute("href")));
		expect(hrefs.length).toBeGreaterThan(5);
		const desktop = viewport.width >= DESKTOP_MIN_WIDTH;
		const issues = [];
		for (const href of hrefs) {
			await page.goto(href);
			await expect(page.locator("main#main-content")).toBeVisible();
			for (const position of ["top", "end"]) {
				const found = await page.evaluate(auditShell, { position, desktop });
				issues.push(...found.map((issue) => `${href} (${position}): ${issue}`));
			}
		}
		expect(issues).toEqual([]);
	});
}

test("signed-out pages have no app footer", async ({ browser }) => {
	const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
	const page = await context.newPage();
	await page.goto("/ui/login");
	await expect(page.locator("main#main-content")).toBeVisible();
	await expect(page.locator(".app-footer")).toHaveCount(0);
	await context.close();
});

/** The violated shell rules at one scroll position; runs in the browser. */
function auditShell({ position, desktop }) {
	const TOLERANCE = 1;
	const root = document.documentElement;
	const shell = document.querySelector(".app-shell");
	const content = document.querySelector("main#main-content");
	const owner = desktop ? content : shell;
	for (const element of [root, shell, content]) {
		element.scrollTo({ top: position === "end" ? element.scrollHeight : 0, behavior: "instant" });
	}
	const issues = [];
	const viewportHeight = root.clientHeight;
	const footer = document.querySelector(".app-footer");
	const topbar = document.querySelector(".app-topbar").getBoundingClientRect();
	const sidebar = document.querySelector(".app-sidebar").getBoundingClientRect();
	const main = content.getBoundingClientRect();
	const foot = footer.getBoundingClientRect();
	const last = content.lastElementChild.getBoundingClientRect();

	if (root.scrollHeight > viewportHeight + TOLERANCE) {
		issues.push(`the document scrolls (${root.scrollHeight} > ${viewportHeight})`);
	}
	if (Math.abs(foot.bottom - viewportHeight) > TOLERANCE || foot.top < 0) {
		issues.push(`footer not at the viewport bottom (${Math.round(foot.top)}..${Math.round(foot.bottom)} of ${viewportHeight})`);
	} else if (!footer.contains(document.elementFromPoint(foot.left + foot.width / 2, foot.top + foot.height / 2))) {
		issues.push("footer is covered");
	}
	if (topbar.top < -TOLERANCE || topbar.bottom > foot.top + TOLERANCE || (desktop && topbar.top > TOLERANCE)) {
		issues.push(`topbar not persistent (${Math.round(topbar.top)}..${Math.round(topbar.bottom)})`);
	}
	if (desktop) {
		if (Math.abs(sidebar.top) > TOLERANCE || sidebar.bottom > foot.top + TOLERANCE) {
			issues.push(`sidebar not persistent (${Math.round(sidebar.top)}..${Math.round(sidebar.bottom)})`);
		}
		if (main.left < sidebar.right - TOLERANCE) {
			issues.push("content under the sidebar");
		}
		if (main.bottom > foot.top + TOLERANCE) {
			issues.push("the content scroll area reaches under the footer");
		}
	}
	if (position === "top" && main.top < topbar.bottom - TOLERANCE) {
		issues.push("content under the topbar");
	}
	if (position === "end" && last.bottom > foot.top + TOLERANCE) {
		issues.push(`content ends under the footer (${Math.round(last.bottom)} > ${Math.round(foot.top)})`);
	}
	const padding = parseFloat(getComputedStyle(content).paddingBottom);
	const fits = last.bottom + owner.scrollTop + padding <= foot.top + TOLERANCE;
	if (fits && owner.scrollHeight > owner.clientHeight + TOLERANCE) {
		issues.push(`scrolls although the content fits (${owner.scrollHeight} > ${owner.clientHeight})`);
	}
	return issues;
}
