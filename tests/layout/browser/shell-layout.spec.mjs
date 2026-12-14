//
// tests/layout/browser/shell-layout.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// App shell of every page in the navigation: footer, topbar and sidebar stay, content is reachable, never covered and
// nothing scrolls when it fits. Measured at the top and at the scroll end. The scroll architecture is the one of
// DMS-SHELL-002: wider than 48rem the document stays still and the content region scrolls.
import { expect, isolatedTest as test } from "./fixtures.mjs";

const VIEWPORTS = [
	{ width: 2560, height: 1300 },
	{ width: 1280, height: 900 },
	{ width: 1280, height: 500 },
	{ width: 360, height: 740 },
];

for (const viewport of VIEWPORTS) {
	test(`the app shell holds at ${viewport.width}x${viewport.height}`, async ({ page }) => {
		await page.setViewportSize(viewport);
		await page.goto("/ui/dashboard");
		const hrefs = await page.locator("nav.app-nav a").evaluateAll((links) => links.map((link) => link.getAttribute("href")));
		expect(hrefs.length).toBeGreaterThan(5);
		const issues = [];
		for (const href of hrefs) {
			await page.goto(href);
			await expect(page.locator("main#main-content")).toBeVisible();
			for (const position of ["top", "end"]) {
				const found = await page.evaluate(auditShell, { position });
				issues.push(...found.map((issue) => `${href} (${position}): ${issue}`));
			}
		}
		expect(issues).toEqual([]);
	});
}

// The scroll range is exactly what the content needs on every tab of the Anti-Spam page: no spare pixels at the end.
for (const viewport of [{ width: 1280, height: 900 }, { width: 1280, height: 500 }, { width: 375, height: 812 }]) {
	test(`the Anti-Spam page scrolls exactly its content at ${viewport.width}x${viewport.height}`, async ({ page }, testInfo) => {
		await page.setViewportSize(viewport);
		await page.goto("/ui/antispam");
		await expect(page.locator('[data-chart-tile="antispam-statistics"][data-chart-ready]')).toBeVisible();
		const tabs = page.getByRole("tab");
		const count = await tabs.count();
		expect(count).toBeGreaterThan(1);
		const issues = [];
		const measured = [];
		for (let index = 0; index < count; index += 1) {
			const tab = tabs.nth(index);
			await tab.click();
			await expect(tab).toHaveAttribute("aria-selected", "true");
			const found = await page.evaluate(measureScrollRange);
			measured.push({ tab: index + 1, range: found.range, spare: found.spare });
			issues.push(...found.issues.map((issue) => `tab ${index + 1}: ${issue}`));
		}
		await testInfo.attach("scroll-range", { body: JSON.stringify(measured), contentType: "application/json" });
		expect(issues).toEqual([]);
		// A viewport this small must scroll on some tab, otherwise the check above measured nothing.
		if (viewport.height <= 500 || viewport.width < 400) expect(measured.some((entry) => entry.range > 0)).toBe(true);
	});
}

test("signed-out pages have no app footer", async ({ newContext }) => {
	const context = await newContext({ storageState: { cookies: [], origins: [] } });
	const page = await context.newPage();
	await page.goto("/ui/login");
	await expect(page.locator("main#main-content")).toBeVisible();
	await expect(page.locator(".app-footer")).toHaveCount(0);
	await context.close();
});

/** Scroll range of the shell against the content extent, measured at the scroll end; runs in the browser. */
function measureScrollRange() {
	const root = document.documentElement;
	const shell = document.querySelector(".app-shell");
	const content = document.querySelector("main#main-content");
	const desktop = !window.matchMedia("(max-width: 48rem)").matches;
	const owners = desktop ? [content] : [shell];
	const issues = [];
	if (root.scrollHeight !== root.clientHeight) {
		issues.push(`the document scrolls (${root.scrollHeight} > ${root.clientHeight})`);
	}
	const owner = owners[0];
	owner.scrollTo({ top: owner.scrollHeight, behavior: "instant" });
	const children = [...content.children].filter((child) =>
		child.checkVisibility({ checkVisibilityCSS: true }) && !child.matches("dialog, [popover]")
		&& getComputedStyle(child).position !== "fixed" && child.getBoundingClientRect().height > 0);
	const lastBottom = Math.max(...children.map((child) => child.getBoundingClientRect().bottom));
	const padding = Number.parseFloat(getComputedStyle(content).paddingBottom);
	// Desktop: the content region ends where the footer starts. Mobile: the footer follows the content in the shell flow.
	const limit = desktop ? content.getBoundingClientRect().bottom : document.querySelector(".app-footer").getBoundingClientRect().top;
	const spare = limit - (lastBottom + padding);
	if (Math.abs(spare) > 1 && owner.scrollHeight > owner.clientHeight) {
		issues.push(`${spare.toFixed(1)} px between the last content element and the scroll end (range ${owner.scrollHeight - owner.clientHeight} px)`);
	}
	return { issues, range: owner.scrollHeight - owner.clientHeight, spare };
}

/** The violated shell rules at one scroll position; runs in the browser. */
function auditShell({ position }) {
	const TOLERANCE = 1;
	const root = document.documentElement;
	const shell = document.querySelector(".app-shell");
	const content = document.querySelector("main#main-content");
	// DMS-SHELL-002 breakpoint; the scroll owner is not assumed, every candidate is moved.
	const desktop = !window.matchMedia("(max-width: 48rem)").matches;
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
	// The last content element that is actually shown: hidden dialogs, fixed overlays and empty helpers do not count.
	const shown = [...content.children].filter((child) =>
		child.checkVisibility({ checkVisibilityCSS: true }) && !child.matches("dialog, [popover]")
		&& getComputedStyle(child).position !== "fixed" && child.getBoundingClientRect().height > 0);
	const lastElement = shown.reduce((latest, child) => (child.getBoundingClientRect().bottom >= latest.getBoundingClientRect().bottom ? child : latest), shown[0] ?? content);
	const last = lastElement.getBoundingClientRect();

	if (desktop && root.scrollHeight > viewportHeight + TOLERANCE) {
		issues.push(`the document scrolls on a wide screen (${root.scrollHeight} > ${viewportHeight})`);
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
	if (position === "end") {
		if (last.bottom > foot.top + TOLERANCE) {
			issues.push(`content ends under the footer (${Math.round(last.bottom)} > ${Math.round(foot.top)})`);
		}
		const x = last.left + last.width / 2;
		const y = Math.max(last.top, Math.min(last.bottom, foot.top) - 2);
		const hit = document.elementFromPoint(x, y);
		if (!hit || !(hit === lastElement || lastElement.contains(hit) || hit.contains(lastElement))) {
			issues.push(`the end of the content is covered by ${hit?.tagName.toLowerCase()}.${hit?.className}`);
		}
	}
	const padding = Number.parseFloat(getComputedStyle(content).paddingBottom);
	const scrolled = root.scrollTop + shell.scrollTop + content.scrollTop;
	const fits = last.bottom + scrolled + padding <= foot.top + TOLERANCE;
	const scrollable = Math.max(root.scrollHeight - root.clientHeight, shell.scrollHeight - shell.clientHeight, content.scrollHeight - content.clientHeight);
	if (fits && scrollable > TOLERANCE) {
		issues.push(`scrolls although the content fits (${scrollable}px of scroll range)`);
	}
	return issues;
}
