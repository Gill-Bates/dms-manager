//
// tests/layout/browser/visual/reference-views.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Visual regression of the reference views (DMS-GATE-005): one page per page type, light and dark at 1280 and 375 px, Chromium only; comparison, snapshot path and tolerance live in playwright.config.mjs.
// A human accepts a reference image (.agents/reference/visual-baselines.md); a missing or different image fails and a run never regenerates it.
import { expect, test } from "../fixtures.mjs";
import { resetTheme, unsafeHeaders, visit } from "../support.mjs";
import { scrollContentToEnd, settled } from "./capture-helpers.mjs";

// The session of the shared server persists the theme choice; every test starts from the server baseline.
test.use({ pristine: true, colorScheme: "light", reducedMotion: "reduce", deviceScaleFactor: 1 });
// Pristine resets only at the start of a test; without this the last stored theme outlives the file for every later spec on the shared server.
test.afterEach(async ({ page }) => {
	await resetTheme(page);
});

const VIEWPORTS = { desktop: { width: 1280, height: 800 }, mobile: { width: 375, height: 812 } };
const THEMES = ["light", "dark"];
// Masked: build hash and version (per checkout), wall-clock stamps and the simulated mail-flow counters (new values per load).
// Everything else is fixed content; layout around a masked box is still compared.
const VOLATILE = (page) => [
	page.locator(".app-footer"),
	page.locator(".overview-meta, [data-actual-state-time]"),
	page.locator("#card-mail-flow .overview-foot-text").filter({ hasText: /^Last 24 h:/ }),
];

/** Stores the theme choice through the endpoint the toggle uses, so the page renders it from the first byte at either width. */
async function chooseTheme(page, theme) {
	const headers = await unsafeHeaders(page.context());
	const answer = await page.request.put("/api/v1/me/theme", { headers, data: { theme } });
	expect(answer.ok(), `storing the ${theme} theme answered ${answer.status()}`).toBe(true);
}

async function open(page, path, theme) {
	await chooseTheme(page, theme);
	await visit(page, path);
	await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
	await expect(page.locator("main#main-content")).toBeVisible();
	await settled(page);
}

async function expectView(page, name, theme, size) {
	await expect(page).toHaveScreenshot([`${name}-${theme}-${size}.png`], { mask: VOLATILE(page) });
}

for (const viewport of Object.values(VIEWPORTS)) {
	const size = viewport.width;
	for (const theme of THEMES) {
		test.describe(`${theme} ${viewport.width}px`, () => {
			test.use({ viewport });

			test(`login (signed out)`, async ({ newContext }) => {
				// The signed-out page follows the operating system; the emulated scheme stands for the user's choice.
				const context = await newContext({ storageState: { cookies: [], origins: [] }, viewport, colorScheme: theme, reducedMotion: "reduce", deviceScaleFactor: 1 });
				try {
					const page = await context.newPage();
					await page.goto("/ui/login");
					await expect(page.locator("form button[type=submit]")).toBeVisible();
					await expect(page.locator("html")).toHaveAttribute("data-theme", "system");
					expect(await page.evaluate(() => matchMedia("(prefers-color-scheme: dark)").matches)).toBe(theme === "dark");
					await settled(page);
					await expectView(page, "login", theme, size);
				} finally {
					await context.close();
				}
			});

			test("dashboard with the app shell", async ({ page }) => {
				await open(page, "/ui/dashboard", theme);
				await expectView(page, "dashboard", theme, size);
			});

			test("mail queue", async ({ page }) => {
				await open(page, "/ui/queue", theme);
				await expectView(page, "queue", theme, size);
			});

			test("list page with a data table", async ({ page }) => {
				await open(page, "/ui/domains", theme);
				await expect(page.locator("main table").first()).toBeVisible();
				await expectView(page, "domains-table", theme, size);
			});

			test("long list scrolled to the end", async ({ page }) => {
				await open(page, "/ui/mailboxes", theme);
				await scrollContentToEnd(page);
				await expectView(page, "mailboxes-end", theme, size);
			});
			test("open form dialog", async ({ page }) => {
				await open(page, "/ui/domains", theme);
				await page.locator("#domain-add-open").click();
				await expect(page.locator("#domain-add-dialog")).toBeVisible();
				await expect(page.locator("#add-domain")).toBeFocused();
				await settled(page);
				await expectView(page, "dialog-open", theme, size);
			});
		});
	}
}

// The refused-input layout does not depend on the width apart from wrapping, which the open dialog at 375 px covers.
for (const theme of THEMES) {
	test(`form dialog with a refused input (${theme} 1280px)`, async ({ page, allow }) => {
		allow.status(422, "/ui/domains/add");
		await page.setViewportSize(VIEWPORTS.desktop);
		await open(page, "/ui/domains", theme);
		await page.locator("#domain-add-open").click();
		await expect(page.locator("#add-domain")).toBeFocused();
		await page.locator("#add-domain").fill("not a domain");
		await page.locator("#domain-postmaster-password").fill("Ein-ausreichend-langes-passwort-1");
		await page.locator("#domain-add-dialog button[type=submit]").click();
		await expect(page.locator("#domain-add-dialog [role=alert]")).toBeVisible();
		await settled(page);
		await expectView(page, "dialog-error", theme, "1280");
	});
}
