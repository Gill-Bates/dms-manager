//
// tests/layout/browser/typography.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The active typography of DESIGN.md 3.2 in the browser (DMS-PRIN-005, DMS-TYPE-003): the font files are requested and
// served, their faces are loaded, and representative components render with the defined families, never a fallback.
// Static references and file presence are in tests/layout/test_typography_assets.py; size, weight and line height per role are the design-contract specs.
import { expect, test } from "./fixtures.mjs";
import { measureRenderedFonts } from "./typography-measure.mjs";
test.use({ viewport: { width: 1280, height: 900 } });
const SANS = "IBM Plex Sans";
const MONO = "JetBrains Mono";
const FONT_FILE = /\/static\/vendor\/(ibm-plex-sans|jetbrains-mono)\/[^/]+\.woff2$/;
// The first family each representative element has to render with; every selector has to exist on its page.
const SAMPLES = [
	{ href: "/ui/domains", family: SANS, selectors: ["body", "main h1", ".app-nav a", ".ui-button", ".ui-table th", ".ui-table td", ".ui-status"] },
	{ href: "/ui/aliases", family: MONO, selectors: [".ui-table th.u-mono", ".ui-table .u-mono"] },
];
for (const { href, family, selectors } of SAMPLES) {
	test(`${href}: the font files are served, loaded and used by ${selectors.length} representative elements as ${family}`, async ({ page }) => {
		const fonts = [];
		page.on("response", (response) => {
			if (FONT_FILE.test(new URL(response.url()).pathname)) fonts.push({ path: new URL(response.url()).pathname, status: response.status() });
		});
		await page.goto(href);
		await expect(page.locator("main#main-content")).toBeVisible();
		await page.evaluate(() => document.fonts.ready);
		await expect.poll(() => fonts.length, { message: "the font files of the page are requested" }).toBeGreaterThan(0);
		expect(fonts.filter((font) => font.status !== 200), "every font request succeeds").toEqual([]);
		expect(fonts.some((font) => font.path.includes(family === SANS ? "ibm-plex-sans" : "jetbrains-mono")), `${family} is requested`).toBe(true);
		const rendered = await page.evaluate(measureRenderedFonts, selectors);
		for (const sample of rendered) {
			expect(sample.found, `${sample.selector} exists on ${href}`).toBe(true);
			expect(sample.family, `${sample.selector} family`).toBe(family);
			expect(sample.face, `${sample.selector} (weight ${sample.weight}) uses a loaded ${family} face, not a fallback`).toBe("loaded");
		}
	});
}
test("a form control and technical data keep the defined families side by side", async ({ page }) => {
	await page.goto("/ui/domains");
	await page.getByRole("button", { name: "Create domain" }).click();
	await expect(page.getByRole("dialog")).toBeVisible();
	await page.evaluate(() => document.fonts.ready);
	const [input, title] = await page.evaluate(measureRenderedFonts, ["dialog .ui-input", "dialog h2"]);
	expect([input.family, title.family]).toEqual([SANS, SANS]);
	expect([input.face, title.face]).toEqual(["loaded", "loaded"]);
});
