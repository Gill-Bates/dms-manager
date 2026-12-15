//
// tests/layout/browser/responsive.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The mobile navigation, the data table as a deliberate scroll region, the theme choice (DMS-THEME-001 to 006) and
// the tiered contrast of text, icons and control boundaries (DMS-A11Y-001, DMS-COLOR-002) in both themes.
import { measureContrast, measureControlBoundaries, measureFocus, themeSnapshot } from "./a11y-measure.mjs";
import { expect, isolatedTest as test } from "./fixtures.mjs";
import { CONTROL_URL, animationsSettled, expectContrastTiers, layoutIssues, overflowsHorizontally, resetTheme, setTheme } from "./support.mjs";

const HEIGHT = 900;
const CONTRAST_PAGES = ["/ui/dashboard", "/ui/mailboxes", "/ui/changes", "/ui/system"];
const BOUNDARY_PAGES = ["/ui/mailboxes/new", "/ui/aliases/new", "/ui/aliases", "/ui/domains", "/ui/domains/example.net"];
// Semantic roles of DESIGN.md section 3.5 that every theme must define.
const SEMANTIC_TOKENS = ["--color-canvas", "--color-surface", "--color-text", "--color-text-muted", "--color-divider", "--color-border", "--color-action-primary-bg", "--color-focus", "--color-success-bg", "--color-success-fg", "--color-warning-bg", "--color-warning-fg", "--color-danger-bg", "--color-danger-fg", "--color-info-bg", "--color-info-fg", "--color-neutral-bg", "--color-neutral-fg"];
const luminanceOf = (color) => {
	const [red, green, blue] = color.match(/[\d.]+/g).slice(0, 3).map((channel) => {
		const unit = Number(channel) / 255;
		return unit <= 0.03928 ? unit / 12.92 : ((unit + 0.055) / 1.055) ** 2.4;
	});
	return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
};
const snapshotOf = (page) => page.evaluate(themeSnapshot);
// Page-level sideways scrolling at 320 to 1920 px is judged for every view by responsive-matrix.spec.mjs (clipping and overlap included).
const NARROW = 360;
test("the navigation collapses behind a button on narrow screens", async ({ page }) => {
	await page.setViewportSize({ width: NARROW, height: HEIGHT });
	await page.goto("/ui/domains");
	const toggle = page.locator("[data-nav-toggle]");
	const navigation = page.locator("nav.app-nav");
	await expect(toggle).toBeVisible();
	await expect(toggle).toHaveAttribute("aria-expanded", "false");
	await expect(navigation).toBeHidden();
	await toggle.focus();
	await page.keyboard.press("Enter");
	await expect(toggle).toHaveAttribute("aria-expanded", "true");
	await expect(navigation).toBeVisible();
	await navigation.locator('a[href="/ui/mailboxes"]').click();
	await expect(page).toHaveURL(/\/ui\/mailboxes$/);
});

test("the narrow status bar follows its visible contents", async ({ page }) => {
	await page.setViewportSize({ width: NARROW, height: HEIGHT });
	await page.goto("/ui/domains");
	const bar = page.locator(".app-topbar");
	await expect(bar).toBeVisible();
	await page.locator("#dms-simulated").evaluate((node) => node.remove());
	await page.locator("#pending-changes").evaluate((node) => node.replaceChildren());
	await expect(bar).toBeHidden();
	await page.locator("#live-status").evaluate((node) => {
		node.textContent = "Live updates unavailable";
		node.hidden = false;
	});
	await expect(bar).toBeVisible();
	await expect(page.locator("#live-status")).toBeVisible();
});

test("the navigation is permanent on wide screens", async ({ page }) => {
	await page.setViewportSize({ width: 1280, height: 800 });
	await page.goto("/ui/dashboard");
	await expect(page.locator("[data-nav-toggle]")).toBeHidden();
	await expect(page.locator("nav.app-nav")).toBeVisible();
	await expect(page.getByRole("link", { name: "Administration", exact: true })).toBeInViewport();
	await expect(page.getByRole("link", { name: "About", exact: true })).toBeInViewport();
});

test("narrow navigation labels stay on one line at normal and double text size", async ({ page }) => {
	for (const width of [320, 360, 768]) {
		for (const scale of [100, 200]) {
			await page.setViewportSize({ width, height: HEIGHT });
			await page.goto("/ui/domains");
			await page.evaluate((percent) => { document.documentElement.style.fontSize = `${percent}%`; }, scale);
			await page.getByRole("button", { name: "Navigation", exact: true }).click();
			await animationsSettled(page);
			const labels = await page.locator("nav.app-nav a > span:not(.material-icons)").evaluateAll((nodes) => nodes.map((node) => {
				const range = document.createRange();
				range.selectNodeContents(node);
				return { text: node.textContent, lines: range.getClientRects().length, fits: node.getBoundingClientRect().right <= node.closest("a").getBoundingClientRect().right + 1 };
			}));
			const targetHeights = await page.locator("nav.app-nav a").evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().height));
			expect(Math.min(...targetHeights)).toBeGreaterThanOrEqual(44);
			expect(labels.length).toBeGreaterThan(5);
			expect(labels.filter((label) => label.lines !== 1 || !label.fits), `${width}px at ${scale}%`).toEqual([]);
			const columns = await page.locator("nav.app-nav a").evaluateAll((nodes) => new Set(nodes.map((node) => Math.round(node.getBoundingClientRect().left))).size);
			expect(columns, `${width}px at ${scale}%`).toBe(width === 768 || (width >= 360 && scale === 100) ? 2 : 1);
			expect(await overflowsHorizontally(page)).toBe(false);
		}
	}
});

// DMS-SHELL-004: the navigation collapses at 48rem (768 px) and narrower, so 767 and 768 are narrow and 769 is wide.
for (const [width, collapsed] of [[767, true], [768, true], [769, false]]) {
	test(`the navigation ${collapsed ? "collapses" : "is permanent"} at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: HEIGHT });
		await page.goto("/ui/domains");
		await expect(page.locator("[data-nav-toggle]")).toBeVisible({ visible: collapsed });
		await expect(page.locator("nav.app-nav")).toBeVisible({ visible: !collapsed });
		expect(await overflowsHorizontally(page)).toBe(false);
	});
}
test("resizing the open page across the breakpoint keeps the navigation reachable", async ({ page }) => {
	await page.setViewportSize({ width: 1280, height: HEIGHT });
	await page.goto("/ui/domains");
	const toggle = page.locator("[data-nav-toggle]");
	const navigation = page.locator("nav.app-nav");
	await expect(navigation).toBeVisible();
	await page.setViewportSize({ width: 360, height: HEIGHT });
	await expect(toggle).toBeVisible();
	await expect(navigation).toBeHidden();
	await toggle.click();
	await expect(navigation).toBeVisible();
	await page.setViewportSize({ width: 1280, height: HEIGHT });
	await expect(toggle).toBeHidden();
	await expect(navigation).toBeVisible();
	await navigation.locator('a[href="/ui/mailboxes"]').click();
	await expect(page).toHaveURL(/\/ui\/mailboxes$/);
	await page.setViewportSize({ width: 360, height: HEIGHT });
	await expect(toggle).toBeVisible();
	await expect(navigation).toBeHidden();
	await toggle.click();
	await navigation.locator('a[href="/ui/domains"]').click();
	await expect(page).toHaveURL(/\/ui\/domains$/);
	expect(await overflowsHorizontally(page)).toBe(false);
});
test("tables stay inside their container instead of widening the page", async ({ page }) => {
	await page.setViewportSize({ width: NARROW, height: HEIGHT });
	await page.goto("/ui/mailboxes");
	const wrap = page.locator(".table-wrap").first();
	await expect(wrap).toBeVisible();
	const scrolls = await wrap.evaluate((element) => element.scrollWidth > element.clientWidth);
	expect(scrolls).toBe(true);
	expect(await overflowsHorizontally(page)).toBe(false);
});
test("a data table that scrolls sideways is a named, keyboard reachable region whose last column can be reached", async ({ page }) => {
	await page.setViewportSize({ width: 320, height: HEIGHT });
	await page.goto("/ui/mailboxes");
	await expect(page.locator(".table-wrap").first()).toBeVisible();
	const { lines, regions } = await layoutIssues(page, { label: "mailboxes table (320 px)" });
	expect(lines, lines.join("\n")).toEqual([]);
	const table = regions.find((region) => region.selector.includes("table-wrap"));
	expect(table, `scroll regions: ${regions.map((region) => region.selector).join(", ")}`).toMatchObject({ named: true, tabbable: true, reachable: true, inViewport: true });
});
test("a page with tabs opens at its top on a narrow screen", async ({ page }) => {
	await page.setViewportSize({ width: 320, height: HEIGHT });
	await page.goto("/ui/mailboxes");
	await page.waitForFunction(() => document.readyState === "complete");
	await expect(page.getByRole("heading", { level: 1 })).toBeInViewport();
	expect(await page.evaluate(() => document.querySelector(".app-shell").scrollTop)).toBe(0);
});
test("contrast measurements sample text and control boundaries on an ambient gradient", async ({ page }) => {
	await page.setViewportSize({ width: 200, height: 100 });
	await page.setContent(`
		<style>
			body { margin: 0; }
			.app-main {
				position: relative;
				width: 200px;
				height: 100px;
				background-color: #000;
				background-image: radial-gradient(ellipse 50% 50% at 50% 50%, #fff 0%, transparent 100%);
			}
			#low-contrast-text,
			#low-contrast-control-wrap {
				position: absolute;
				left: 75%;
				top: 50%;
				transform: translate(-50%, -50%);
			}
			#low-contrast-text { color: #777; font: 16px sans-serif; }
			#low-contrast-control { width: 20px; height: 20px; padding: 0; border: 1px solid #999; background: transparent; }
		</style>
		<main class="app-main" id="contrast-fixture">
			<span id="low-contrast-text">Text</span>
			<div id="low-contrast-control-wrap"><input id="low-contrast-control"></div>
		</main>
	`);
	const text = await page.evaluate(measureContrast, { root: "#contrast-fixture" });
	expect(text.measured).toBe(1);
	expect(text.worst.ratio).toBeLessThan(4.5);
	const boundaries = await page.evaluate(measureControlBoundaries);
	expect(boundaries.measured).toBe(1);
	expect(boundaries.findings).toHaveLength(1);
	expect(Number(boundaries.findings[0].match(/: ([\d.]+):1$/)?.[1])).toBeLessThan(3);
});

/** What covers the focused close button and what its toast animates, sampled at the point measureFocus uses. */
function describeCover() {
	const element = document.activeElement;
	const box = element.getBoundingClientRect();
	const x = (Math.max(box.left, 0) + Math.min(box.right, window.innerWidth)) / 2;
	const y = (Math.max(box.top, 0) + Math.min(box.bottom, window.innerHeight)) / 2;
	const hit = document.elementFromPoint(x, y);
	const toast = element.closest(".ui-toast");
	return {
		box: { left: box.left, top: box.top, width: box.width, height: box.height },
		point: { x, y },
		hit: hit && `${hit.tagName.toLowerCase()}${hit.id ? `#${hit.id}` : ""}${hit.className ? `.${String(hit.className).split(/\s+/).join(".")}` : ""}`,
		animations: (toast?.getAnimations() ?? []).map((animation) => ({ name: animation.animationName ?? animation.constructor.name, playState: animation.playState, currentTime: animation.currentTime })),
	};
}
for (const [viewport, theme] of [{ width: 320, height: 640 }, { width: 375, height: 812 }].flatMap((size) => ["light", "dark"].map((choice) => [size, choice]))) {
	test(`persistent toast stacks stay reachable without covering controls at 200% text and ${viewport.width}px in the ${theme} theme`, async ({ page }) => {
		await page.setViewportSize(viewport);
		await page.goto("/ui/mailboxes/new");
		try {
			await setTheme(page, theme);
			const rootSize = await page.evaluate(() => Number.parseFloat(getComputedStyle(document.documentElement).fontSize));
			await page.evaluate(() => {
				document.documentElement.style.fontSize = "200%";
			});
			await expect.poll(() => page.evaluate(() => Number.parseFloat(getComputedStyle(document.documentElement).fontSize))).toBeCloseTo(rootSize * 2, 0);
			const themeToggle = page.locator("[data-theme-toggle]").first();
			// Late font loading can move the control after the page loaded, so it is scrolled into view explicitly first.
			await themeToggle.scrollIntoViewIfNeeded();
			await themeToggle.focus();
			expect((await page.evaluate(measureFocus)).covered).toBe(false);
			const message = "This persistent notification explains that the requested settings could not be verified and needs review before continuing. ".repeat(4);
			await page.evaluate((text) => {
				window.dmsToast.error("First failure", text);
				window.dmsToast.error("Second failure", text);
				window.dmsToast.warning("Review required", text);
			}, message);

			const region = page.locator(".ui-toast-region");
			const closeButtons = region.locator(".ui-toast-close");
			await expect(region.locator(".ui-toast")).toHaveCount(3);
			await animationsSettled(page);
			expect(await region.evaluate((element) => element.scrollHeight > element.clientHeight)).toBe(true);
			expect(await region.evaluate((element) => element.getBoundingClientRect().bottom)).toBeLessThanOrEqual(viewport.height);

			const focus = await page.evaluate(measureFocus);
			expect(focus.covered, JSON.stringify(focus)).toBe(false);
			for (let index = 0; index < 3; index += 1) {
				const close = closeButtons.nth(index);
				expect(await close.evaluate((element) => element.tabIndex)).toBe(0);
				await close.focus();
				await expect(close).toBeFocused();
				const closeFocus = await page.evaluate(measureFocus);
				expect(closeFocus.covered, JSON.stringify({ index, closeFocus, ...(closeFocus.covered && (await page.evaluate(describeCover))) })).toBe(false);
			}
		} finally {
			await resetTheme(page);
		}
	});
}

test.describe("themes", () => {
	test.afterEach(async ({ page }) => {
		await resetTheme(page);
	});

	/** The state a theme must reach: scheme, derived Bootstrap value and the body painted from the semantic tokens. */
	async function expectRendered(page, theme) {
		await expect
			.poll(async () => {
				const state = await snapshotOf(page);
				return [state.scheme, state.derived, state.canvas === state.tokens["--color-canvas"], state.text === state.tokens["--color-text"]];
			})
			.toEqual([theme, theme, true, true]);
		return snapshotOf(page);
	}

	test("the toggle selects light and dark with defined semantic values, and the choice survives a reload", async ({ page }) => {
		await page.goto("/ui/domains");
		const states = {};
		for (const theme of ["light", "dark"]) {
			await setTheme(page, theme);
			states[theme] = await expectRendered(page, theme);
			for (const name of SEMANTIC_TOKENS) {
				expect(states[theme].tokens[name], `${theme}: ${name}`).toBeTruthy();
			}
		}
		// Polarity, not mere difference: the page is lighter than its text in light and darker in dark.
		expect(luminanceOf(states.light.canvas)).toBeGreaterThan(luminanceOf(states.light.text));
		expect(luminanceOf(states.dark.canvas)).toBeLessThan(luminanceOf(states.dark.text));
		expect(Object.keys(states.dark.tokens)).toEqual(Object.keys(states.light.tokens));
		for (const name of ["--color-canvas", "--color-surface", "--color-text"]) {
			expect(states.dark.tokens[name], name).not.toBe(states.light.tokens[name]);
		}
		await page.reload();
		await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
		await expect.poll(async () => (await snapshotOf(page)).tokens).toEqual(states.dark.tokens);
		expect((await expectRendered(page, "dark")).derived).toBe("dark");
	});

	test("the system choice resolves the same values as the explicit themes and follows the operating system live", async ({ page }) => {
		await page.emulateMedia({ colorScheme: "light" });
		await page.goto("/ui/domains");
		await setTheme(page, "dark");
		const dark = await expectRendered(page, "dark");
		await setTheme(page, "light");
		const light = await expectRendered(page, "light");
		expect(dark.tokens).not.toEqual(light.tokens);

		await page.emulateMedia({ colorScheme: "dark" });
		await setTheme(page, "system");
		await expect(page.locator("html")).toHaveAttribute("data-theme", "system");
		await expect.poll(async () => (await snapshotOf(page)).tokens).toEqual(dark.tokens);
		const systemDark = await expectRendered(page, "dark");
		expect(systemDark.choice).toBe("system");

		// The preference changes while the page stays open: no reload, no new choice.
		await page.emulateMedia({ colorScheme: "light" });
		await expect.poll(async () => (await snapshotOf(page)).tokens).toEqual(light.tokens);
		const systemLight = await expectRendered(page, "light");
		expect(systemLight.choice).toBe("system");
		await page.emulateMedia({ colorScheme: "dark" });
		await expect.poll(async () => (await snapshotOf(page)).tokens).toEqual(dark.tokens);
	});

	test("without a stored choice the system theme applies, and the signed-out toggle persists its choice", async ({ newContext }) => {
		const context = await newContext({ storageState: { cookies: [], origins: [] }, colorScheme: "dark" });
		const page = await context.newPage();
		try {
			await page.goto("/ui/login");
			await expect(page.locator("html")).toHaveAttribute("data-theme", "system");
			expect((await expectRendered(page, "dark")).choice).toBe("system");
			await setTheme(page, "light");
			await expectRendered(page, "light");
			await page.reload();
			await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
			await expectRendered(page, "light");
		} finally {
			await context.close();
		}
	});

	for (const theme of ["light", "dark"]) {
		test(`text, icons and control boundaries keep their WCAG contrast tier in the ${theme} theme`, async ({ page }) => {
			await page.goto("/ui/dashboard");
			await setTheme(page, theme);
			await expectRendered(page, theme);
			for (const href of CONTRAST_PAGES) {
				await page.goto(href);
				await animationsSettled(page);
				await expectContrastTiers(page, "body", `${href} (${theme})`);
			}
			const viewport = page.viewportSize();
			await page.setViewportSize({ width: 360, height: HEIGHT });
			await page.goto("/ui/domains");
			await page.getByRole("button", { name: "Navigation", exact: true }).click();
			await animationsSettled(page);
			await expectContrastTiers(page, ".app-sidebar", `open navigation (${theme})`);
			await page.setViewportSize(viewport);
			// Decorative dividers and card frames carry no information and have no contrast demand (DMS-COLOR-002);
			// only functional control boundaries do.
			let measured = 0;
			for (const href of BOUNDARY_PAGES) {
				await page.goto(href);
				const boundaries = await page.evaluate(measureControlBoundaries);
				measured += boundaries.measured;
				expect(boundaries.findings, `${href}: control boundaries below 3:1`).toEqual([]);
			}
			expect(measured, "no control boundary was measured").toBeGreaterThan(0);
		});
	}
});
// DMS-SHELL-005: the footer is one line and the mobile header stays compact at every phone width, also at 200 % text.
const FOOTER_CASES = [320, 375, 430].flatMap((width) => ["light", "dark"].flatMap((theme) => [100, 200].map((zoom) => ({ width, theme, zoom }))));
for (const { width, theme, zoom } of FOOTER_CASES) {
	test(`the footer is a single line and the header stays compact at ${width}px in the ${theme} theme at ${zoom}% text`, async ({ page }) => {
		await page.setViewportSize({ width, height: 800 });
		await page.goto("/ui/dashboard");
		try {
			await setTheme(page, theme);
			await page.evaluate((percent) => {
				document.documentElement.style.fontSize = `${percent}%`;
			}, zoom);
			await expect.poll(() => page.evaluate(() => Number.parseFloat(getComputedStyle(document.documentElement).fontSize))).toBeGreaterThan(zoom === 200 ? 30 : 15);
			await expect(page.locator(".app-footer-build")).toHaveText(/^#[0-9a-zA-Z.-]+$/);
			const footer = await page.evaluate(() => {
				const line = document.querySelector(".app-footer-line");
				const tops = [];
				const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
				for (let node = walker.nextNode(); node; node = walker.nextNode()) {
					if (!node.textContent.trim() || !node.parentElement.checkVisibility() || node.parentElement.closest(".u-visually-hidden")) continue;
					const range = document.createRange();
					range.selectNodeContents(node);
					for (const rect of range.getClientRects()) if (rect.width > 0) tops.push(rect.top + rect.height / 2);
				}
				const rect = document.querySelector(".app-footer").getBoundingClientRect();
				return { spread: Math.max(...tops) - Math.min(...tops), count: tops.length, right: line.getBoundingClientRect().right, viewport: window.innerWidth, scrolls: line.scrollWidth > line.clientWidth + 1 && getComputedStyle(line).overflow === "visible", footerBottom: rect.bottom, innerHeight: window.innerHeight };
			});
			expect(footer.count).toBeGreaterThan(0);
			expect(footer.spread).toBeLessThan(2);
			expect(footer.right).toBeLessThanOrEqual(footer.viewport);
			expect(await overflowsHorizontally(page)).toBe(false);
			if (zoom === 100) {
				const header = await page.evaluate(() => document.querySelector(".app-sidebar").getBoundingClientRect().height + document.querySelector(".app-topbar").getBoundingClientRect().height);
				expect(header).toBeLessThan(150);
			}
		} finally {
			await resetTheme(page);
		}
	});
}
// DMS-BTN-005 and DMS-BTN-006: the primary page action is the right end of the header row and leads with the plus icon.
// Task 33.2: Domains and System at 200 % text keep the page free of sideways scrolling and of layout findings.
for (const [href, name] of [["/ui/domains", "Domains"], ["/ui/system", "System"], ["/ui/system?tab=services", "System services"]]) {
	for (const width of [375, 1280]) {
		test(`${name} stays inside the viewport and free of layout findings at ${width} px and 200% text`, async ({ page }) => {
			await page.setViewportSize({ width, height: HEIGHT });
			await page.goto(href);
			await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
			await expect.poll(() => page.evaluate(() => Number.parseFloat(getComputedStyle(document.documentElement).fontSize))).toBeGreaterThan(30);
			expect(await overflowsHorizontally(page)).toBe(false);
			const { lines } = await layoutIssues(page, { label: `${name} (${width} px, 200%)` });
			expect(lines).toEqual([]);
		});
	}
}
const ACTION_PAGES = [["/ui/domains", "Create domain"], ["/ui/aliases", "Create alias"], ["/ui/mailboxes", "Create mailbox"]];
for (const width of [320, 375, 1280]) {
	for (const [href, label] of ACTION_PAGES) {
		test(`the "${label}" action is right-aligned in the page header with a plus icon at ${width} px`, async ({ page }) => {
			await page.setViewportSize({ width, height: HEIGHT });
			await page.goto(href);
			const action = page.locator(".page-heading .page-actions").getByRole("button", { name: label, exact: true }).or(page.locator(".page-heading .page-actions").getByRole("link", { name: label, exact: true }));
			await expect(action).toBeVisible();
			const found = await page.evaluate(() => {
				const heading = document.querySelector(".page-heading");
				const title = heading.querySelector("h1").getBoundingClientRect();
				const control = heading.querySelector(".page-actions .ui-button").getBoundingClientRect();
				const tabs = heading.querySelector("[data-ui-tabs]")?.getBoundingClientRect() ?? null;
				const icon = heading.querySelector(".page-actions .ui-button > .material-icons");
				const iconRect = icon?.getBoundingClientRect();
				const text = [...heading.querySelector(".page-actions .ui-button").childNodes].find((node) => node.nodeType === Node.TEXT_NODE && node.textContent.trim());
				const range = document.createRange();
				range.selectNodeContents(text);
				const labelRect = range.getBoundingClientRect();
				return {
					content: heading.getBoundingClientRect().right, right: control.right, top: control.top, height: control.height, width: control.width, titleTop: title.top, titleBottom: title.bottom,
					tabsTop: tabs?.top ?? null, tabsBottom: tabs?.bottom ?? null, icon: icon ? { text: icon.textContent, hidden: icon.getAttribute("aria-hidden"), before: icon.nextSibling !== null && icon === icon.parentElement.firstElementChild, middle: iconRect.top + iconRect.height / 2 } : null,
					labelMiddle: labelRect.top + labelRect.height / 2,
				};
			});
			expect(Math.abs(found.right - found.content)).toBeLessThanOrEqual(1);
			expect(found.height).toBeGreaterThanOrEqual(44);
			expect(found.width).toBeGreaterThanOrEqual(44);
			if (width >= 1280) {
				expect(found.top).toBeGreaterThanOrEqual(found.titleTop - 1);
				expect(found.top).toBeLessThan(found.titleBottom);
				if (found.tabsTop !== null) expect(found.tabsTop).toBeGreaterThanOrEqual(Math.min(found.titleBottom, found.top + found.height) - 1);
			} else if (found.tabsBottom !== null) {
				expect(found.top).toBeGreaterThanOrEqual(found.tabsBottom - 1);
			}
			expect(found.icon).toMatchObject({ text: "add", hidden: "true", before: true });
			expect(Math.abs(found.icon.middle - found.labelMiddle)).toBeLessThan(4);
			expect(await overflowsHorizontally(page)).toBe(false);
		});
	}
}
// The first tab button's own box starts on the content edge shared by the page title, not inset by the strip's scroll padding.
const TAB_PAGES = ["/ui/mailboxes", "/ui/mailboxes/new", "/ui/aliases/new", "/ui/antispam", "/ui/administration"];
for (const width of [375, 1280]) {
	for (const href of TAB_PAGES) {
		test(`the first tab button starts on the content edge of ${href} at ${width} px`, async ({ page }) => {
			await page.setViewportSize({ width, height: HEIGHT });
			await page.goto(href);
			await expect(page.locator("[data-ui-tabs] .nav-link").first()).toBeVisible();
			const found = await page.evaluate(() => {
				const content = document.querySelector(".page-content");
				const style = getComputedStyle(content);
				const edge = content.getBoundingClientRect().left + parseFloat(style.paddingLeft);
				const title = document.querySelector("main h1, .page-heading h1").getBoundingClientRect().left;
				return [...document.querySelectorAll("[data-ui-tabs]")].filter((list) => list.getClientRects().length).map((list) => ({ id: list.id, first: list.querySelector(".nav-link").getBoundingClientRect().left, edge, title }));
			});
			expect(found.length).toBeGreaterThan(0);
			for (const list of found) {
				expect(Math.abs(list.first - list.title), `${list.id} against the page title`).toBeLessThanOrEqual(1);
				expect(Math.abs(list.first - list.edge), `${list.id} against the content edge`).toBeLessThanOrEqual(1);
			}
		});
	}
}

// DMS-AREA-001: the two stored-data tiles sit side by side above the shell breakpoint and stack below it.
for (const [width, columns] of [[1280, 2], [375, 1]]) {
	test(`the Administration Data tiles use ${columns} column(s) at ${width} px without overflow`, async ({ page }) => {
		await page.setViewportSize({ width, height: HEIGHT });
		await page.goto("/ui/administration");
		await page.getByRole("tab", { name: "Data" }).click();
		const tiles = page.locator("#admin-data-pane .tile-grid > .panel");
		await expect(tiles).toHaveCount(2);
		await expect(tiles.first()).toBeVisible();
		const boxes = await tiles.evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect()).map(({ left, top, width: w }) => ({ left, top, width: w })));
		if (columns === 2) {
			expect(Math.abs(boxes[0].top - boxes[1].top), "tiles share a row").toBeLessThanOrEqual(1);
			expect(boxes[1].left, "second tile right of the first").toBeGreaterThan(boxes[0].left + boxes[0].width - 1);
			expect(Math.abs(boxes[0].width - boxes[1].width), "equal widths").toBeLessThanOrEqual(1);
		} else {
			expect(Math.abs(boxes[0].left - boxes[1].left), "tiles share a column").toBeLessThanOrEqual(1);
			expect(boxes[1].top, "second tile below the first").toBeGreaterThan(boxes[0].top);
		}
		expect(await overflowsHorizontally(page)).toBe(false);
	});
}

// DMS-AREA-001: the four About tiles form a 2 x 2 grid on a desktop width and stack in one column on a phone.
for (const [width, columns] of [[1280, 2], [375, 1]]) {
	test(`the About tiles use ${columns} column(s) at ${width} px without overflow`, async ({ page }) => {
		await page.setViewportSize({ width, height: HEIGHT });
		await page.goto("/ui/about");
		const tiles = page.locator("main .tile-grid > .panel, #view-body .tile-grid > .panel");
		await expect(tiles).toHaveCount(4);
		await expect(tiles.first()).toBeVisible();
		const boxes = await tiles.evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect()).map(({ left, top, width: w }) => ({ left, top, width: w })));
		const lefts = new Set(boxes.map((box) => Math.round(box.left)));
		const tops = new Set(boxes.map((box) => Math.round(box.top)));
		expect(lefts.size, "distinct columns").toBe(columns);
		expect(tops.size, "distinct rows").toBe(4 / columns);
		if (columns === 2) {
			expect(Math.abs(boxes[0].top - boxes[1].top), "first row shares a top").toBeLessThanOrEqual(1);
			expect(Math.abs(boxes[2].top - boxes[3].top), "second row shares a top").toBeLessThanOrEqual(1);
			expect(Math.abs(boxes[0].left - boxes[2].left), "columns line up").toBeLessThanOrEqual(1);
		}
		expect(await overflowsHorizontally(page)).toBe(false);
	});
}

// DMS-AREA-001: the System tiles form two columns with one gap in both directions above the shell breakpoint, one column below it.
for (const [width, columns] of [[1280, 2], [375, 1]]) {
	test(`the System tiles use ${columns} column(s) at ${width} px, tables scroll inside their wrapper, nothing overflows`, async ({ page }) => {
		await page.setViewportSize({ width, height: HEIGHT });
		await page.goto("/ui/system");
		const tiles = page.locator("#view-body .tile-grid > .panel");
		await expect(tiles.first()).toBeVisible();
		expect(await tiles.count()).toBeGreaterThanOrEqual(4);
		const boxes = await tiles.evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect()).map(({ left, top, width: w, right, bottom }) => ({ left, top, width: w, right, bottom })));
		const lefts = new Set(boxes.map((box) => Math.round(box.left)));
		expect(lefts.size, "distinct columns").toBe(columns);
		if (columns === 2) {
			const columnGap = boxes[1].left - boxes[0].right;
			const rowGap = boxes[2].top - Math.max(boxes[0].bottom, boxes[1].bottom);
			expect(Math.abs(boxes[0].top - boxes[1].top), "first row shares a top").toBeLessThanOrEqual(1);
			expect(Math.abs(boxes[0].width - boxes[1].width), "equal widths").toBeLessThanOrEqual(1);
			expect(columnGap, "a gap separates the columns").toBeGreaterThan(0);
			expect(Math.abs(columnGap - rowGap), "column gap equals row gap").toBeLessThanOrEqual(1);
		} else {
			for (let index = 1; index < boxes.length; index += 1) expect(boxes[index].top, `tile ${index} below the previous one`).toBeGreaterThan(boxes[index - 1].bottom - 1);
		}
		const wrappers = page.locator("#view-body .tile-grid .table-wrap");
		for (let index = 0; index < await wrappers.count(); index += 1) {
			const wrapper = wrappers.nth(index);
			expect(await wrapper.evaluate((node) => getComputedStyle(node).overflowX), "a wide table scrolls in its wrapper").not.toBe("visible");
			expect(await wrapper.evaluate((node) => node.getBoundingClientRect().right <= document.documentElement.clientWidth + 1)).toBe(true);
		}
		expect(await overflowsHorizontally(page)).toBe(false);
	});
}
// DMS-TABLE-004: a data table column wraps between words, never inside a word, at a normal desktop width.
test("the services table breaks no word and keeps the Default line of an opened row on one line at 1280 px", async ({ page, request }) => {
	// Only rows with an Unknown check carry Details; the pinned time keeps a live reload from closing them.
	expect((await request.post(`${CONTROL_URL}/external/services?checked=stale`)).ok()).toBe(true);
	await page.setViewportSize({ width: 1280, height: HEIGHT });
	await page.goto("/ui/system?tab=services");
	const table = page.locator("main .ui-table");
	await expect(table.locator("tbody tr").first()).toBeVisible();
	await expect(table.locator("thead th")).toHaveText(["Service", "Running", "Last check", "Details", "Switch"]);
	const summaries = table.locator("tbody details > summary");
	const count = await summaries.count();
	expect(count).toBeGreaterThan(0);
	for (let index = 0; index < count; index += 1) await summaries.nth(index).click();
	await expect(table.locator("tbody details[open]")).toHaveCount(count);
	const measured = await table.evaluate((element) => {
		// Text of different sizes shares one line when the boxes overlap vertically; their tops differ.
		const lineTops = (root) => {
			const tops = [];
			const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
			for (let node = walker.nextNode(); node; node = walker.nextNode()) {
				for (const match of node.data.matchAll(/\S+/g)) {
					const range = document.createRange();
					range.setStart(node, match.index);
					range.setEnd(node, match.index + match[0].length);
					tops.push(...[...range.getClientRects()].map((rect) => ({ top: rect.top, bottom: rect.bottom })));
				}
			}
			return tops;
		};
		const brokenWords = [];
		for (const cell of element.querySelectorAll("tbody th, tbody td")) {
			const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
			for (let node = walker.nextNode(); node; node = walker.nextNode()) {
				for (const match of node.data.matchAll(/\S+/g)) {
					const range = document.createRange();
					range.setStart(node, match.index);
					range.setEnd(node, match.index + match[0].length);
					if (range.getClientRects().length > 1) brokenWords.push(match[0]);
				}
			}
		}
		const defaults = [...element.querySelectorAll("tbody details li")]
			.filter((item) => item.querySelector("strong")?.textContent.trim() === "Default:")
			.map((item) => {
				const tops = lineTops(item);
				return { fits: item.scrollWidth <= item.clientWidth + 1, singleLine: tops.length > 0 && tops.every((rect) => rect.top < tops[0].bottom && rect.bottom > tops[0].top) };
			});
		return { brokenWords, defaults, scrolls: element.parentElement.scrollWidth > element.parentElement.clientWidth + 1 };
	});
	expect(measured.brokenWords).toEqual([]);
	expect(measured.defaults.length).toBeGreaterThan(0);
	for (const line of measured.defaults) expect(line).toEqual({ fits: true, singleLine: true });
	expect(measured.scrolls).toBe(false);
});
test("the services table scrolls inside its container at 375 px instead of widening the page", async ({ page }) => {
	await page.setViewportSize({ width: 375, height: HEIGHT });
	await page.goto("/ui/system?tab=services");
	const table = page.locator("main .ui-table");
	await expect(table.locator("tbody tr").first()).toBeVisible();
	const measured = await table.evaluate((element) => ({
		containerScrolls: element.parentElement.scrollWidth > element.parentElement.clientWidth + 1,
		pageScrolls: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
	}));
	expect(measured).toEqual({ containerScrolls: true, pageScrolls: false });
});

// Compact Anti-Spam tiles: a tile row shares one height, the switch stays a touch target and nothing overflows.
for (const theme of ["light", "dark"]) {
	for (const width of [320, 375, 1280]) {
		test(`the Anti-Spam Filtering and Learning tiles are compact and contained at ${width} px in the ${theme} theme`, async ({ page }) => {
			await page.setViewportSize({ width, height: HEIGHT });
			await page.goto("/ui/antispam");
			await setTheme(page, theme);
			for (const name of ["Filtering", "Learning"]) {
				await page.getByRole("tab", { name }).click();
				const form = page.getByRole("form", { name: `${name} settings`, exact: true });
				const tiles = form.locator(".tile-grid > section");
				await expect(tiles.first()).toBeVisible();
				const boxes = await tiles.evaluateAll((nodes) => nodes.map((node) => {
					const { top, height, bottom } = node.getBoundingClientRect();
					return { top: Math.round(top), height, bottom };
				}));
				for (const box of boxes) expect(box.height, `${name} tile height`).toBeLessThan(width === 1280 ? 200 : 260);
				for (const box of boxes) {
					const sameRow = boxes.filter((other) => Math.abs(other.top - box.top) <= 1);
					for (const other of sameRow) expect(Math.abs(other.height - box.height), `${name} row heights`).toBeLessThanOrEqual(1);
				}
				const switchBox = await form.getByRole("switch").first().evaluate((node) => {
					const { width: w, height: h } = node.getBoundingClientRect();
					return { w, h };
				});
				expect(switchBox.w).toBeGreaterThanOrEqual(24);
				expect(switchBox.h).toBeGreaterThanOrEqual(24);
				expect(await overflowsHorizontally(page)).toBe(false);
			}
			await resetTheme(page);
		});
	}
}
