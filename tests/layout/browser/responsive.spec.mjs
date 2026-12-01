//
// tests/layout/browser/responsive.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The mobile navigation, the data table as a deliberate scroll region, the theme choice (DMS-THEME-001 to 006) and
// the tiered contrast of text, icons and control boundaries (DMS-A11Y-001, DMS-COLOR-002) in both themes.
import { measureControlBoundaries, themeSnapshot } from "./a11y-measure.mjs";
import { expect, isolatedTest as test } from "./fixtures.mjs";
import { animationsSettled, expectContrastTiers, layoutIssues, overflowsHorizontally, resetTheme, setTheme } from "./support.mjs";

const HEIGHT = 900;
const CONTRAST_PAGES = ["/ui/dashboard", "/ui/mailboxes", "/ui/changes", "/ui/system"];
const BOUNDARY_PAGES = ["/ui/mailboxes/new", "/ui/aliases", "/ui/domains"];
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

test("the navigation is permanent on wide screens", async ({ page }) => {
	await page.setViewportSize({ width: 1280, height: HEIGHT });
	await page.goto("/ui/domains");
	await expect(page.locator("[data-nav-toggle]")).toBeHidden();
	await expect(page.locator("nav.app-nav")).toBeVisible();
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
