//
// tests/layout/browser/responsive.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Widths 360 to 1920 px without horizontal scrolling, the mobile navigation, light and dark mode and
// the 4.5:1 text contrast in both themes (Requirements 31.4, 31.5, 31.6, 49.1, 49.6).
import { expect, test } from "./fixtures.mjs";
import { VIEWS, WIDTHS, overflowsHorizontally, setTheme } from "./support.mjs";

const HEIGHT = 900;
const MIN_TEXT_CONTRAST = 4.5;
const NARROW = 360;

for (const width of WIDTHS) {
	test(`no view scrolls sideways at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: HEIGHT });
		for (const [title, href] of VIEWS) {
			await test.step(title, async () => {
				await page.goto(href);
				await expect(page.locator("main#main-content")).toBeVisible();
				await expect.poll(() => overflowsHorizontally(page), { message: `${title} at ${width} px` }).toBe(false);
			});
		}
	});
}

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

test("tables stay inside their container instead of widening the page", async ({ page }) => {
	await page.setViewportSize({ width: NARROW, height: HEIGHT });
	await page.goto("/ui/mailboxes");
	const wrap = page.locator(".table-wrap").first();
	await expect(wrap).toBeVisible();
	const scrolls = await wrap.evaluate((element) => element.scrollWidth > element.clientWidth);
	expect(scrolls).toBe(true);
	expect(await overflowsHorizontally(page)).toBe(false);
});

test.describe("themes", () => {
	test("the selection switches the theme and survives a reload", async ({ page }) => {
		await page.goto("/ui/domains");
		await setTheme(page, "dark");
		const dark = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
		await setTheme(page, "light");
		const light = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
		expect(light).not.toBe(dark);
		await setTheme(page, "dark");
		await page.reload();
		await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
		await expect(page.locator("html")).toHaveAttribute("data-bs-theme", "dark");
	});

	test("the system setting follows the operating system", async ({ page }) => {
		await page.emulateMedia({ colorScheme: "dark" });
		await page.goto("/ui/domains");
		await setTheme(page, "system");
		await expect.poll(() => page.evaluate(() => document.documentElement.dataset.bsTheme)).toBe("dark");
		await page.emulateMedia({ colorScheme: "light" });
		await expect.poll(() => page.evaluate(() => document.documentElement.dataset.bsTheme)).toBe("light");
	});

	for (const theme of ["light", "dark"]) {
		test(`text keeps a contrast of at least 4.5:1 in the ${theme} theme`, async ({ page }) => {
			await page.goto("/ui/dashboard");
			await setTheme(page, theme);
			for (const href of ["/ui/dashboard", "/ui/mailboxes", "/ui/changes", "/ui/system"]) {
				await page.goto(href);
				const worst = await page.evaluate(measureContrast);
				expect(worst.ratio, `${href}: ${worst.selector} "${worst.text}"`).toBeGreaterThanOrEqual(MIN_TEXT_CONTRAST);
			}
		});
	}
});

/** The lowest text contrast of the visible text elements of the page; runs in the browser. */
function measureContrast() {
	const parse = (value) => {
		const parts = value.match(/[\d.]+/g)?.map(Number) ?? [0, 0, 0, 0];
		return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
	};
	const luminance = ({ r, g, b }) => {
		const [red, green, blue] = [r, g, b].map((channel) => {
			const unit = channel / 255;
			return unit <= 0.03928 ? unit / 12.92 : ((unit + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
	};
	const background = (element) => {
		for (let node = element; node; node = node.parentElement) {
			const color = parse(getComputedStyle(node).backgroundColor);
			if (color.a > 0.99) {
				return color;
			}
		}
		return { r: 255, g: 255, b: 255, a: 1 };
	};
	let worst = { ratio: Infinity, selector: "", text: "" };
	const candidates = document.querySelectorAll(
		"h1, h2, h3, p, a, th, td, label, button, summary, dt, dd, .ui-status, .tile-value, .tile-caption, li",
	);
	for (const element of candidates) {
		const hasText = [...element.childNodes].some((node) => node.nodeType === 3 && node.textContent.trim());
		const box = element.getBoundingClientRect();
		const style = getComputedStyle(element);
		const clipped = box.width <= 1 || box.height <= 1 || style.clipPath !== "none";
		if (!hasText || clipped || style.visibility === "hidden" || element.disabled) {
			continue;
		}
		const lighter = Math.max(luminance(parse(style.color)), luminance(background(element)));
		const darker = Math.min(luminance(parse(style.color)), luminance(background(element)));
		const ratio = (lighter + 0.05) / (darker + 0.05);
		if (ratio < worst.ratio) {
			worst = { ratio, selector: element.tagName.toLowerCase() + (element.className ? `.${element.className}` : ""), text: element.textContent.trim().slice(0, 40) };
		}
	}
	return worst;
}
