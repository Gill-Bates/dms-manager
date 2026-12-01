//
// tests/layout/browser/navigation.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Navigation, landmarks and the DMS offline indicator of the Web_GUI (Requirements 31.1, 31.2, 49.1, 33.4, 50.11).
import { expect, test } from "./fixtures.mjs";
import { TEXT, VIEWS, WIDTHS } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 800 } });

const NAVIGATION = "nav.app-nav";
const SKIP_LINK = 'a.u-visually-hidden[href="#main-content"]';

test("the sidebar reaches every view and marks the current one", async ({ page }) => {
	await page.goto("/ui/dashboard");
	await expect(page.locator("a.app-brand")).toContainText("DMS Manager");
	const navigation = page.locator(NAVIGATION);
	for (const [title, href] of VIEWS) {
		await test.step(title, async () => {
			await navigation.locator(`a[href="${href}"]`).click();
			await expect(page).toHaveURL(new RegExp(`${href}$`));
			await expect(navigation.locator(`a[href="${href}"]`)).toHaveAttribute("aria-current", "page");
			await expect(navigation.locator('a[aria-current="page"]')).toHaveCount(1);
			await expect(page.locator("main#main-content")).toBeVisible();
			await expect(page.getByRole("heading", { level: 1 })).not.toBeEmpty();
		});
	}
});

test("the page has the layout landmarks and the product name", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	await expect(page.locator("aside.app-sidebar")).toBeVisible();
	await expect(page.locator("header.app-topbar")).toBeVisible();
	await expect(page.locator("main#main-content")).toBeVisible();
	await expect(page).toHaveTitle(/DMS Manager/);
	await expect(page.locator("html")).toHaveAttribute("lang", /^[a-z]{2}$/);
});

test("the top bar stays at the top of the viewport while the content scrolls", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	await page.locator("main#main-content").evaluate((main) => {
		const filler = document.createElement("div");
		filler.style.height = "3000px";
		main.append(filler);
	});
	const content = page.locator("main#main-content");
	await content.evaluate((main) => main.scrollTo({ top: 1500, behavior: "instant" }));
	await expect.poll(() => content.evaluate((main) => main.scrollTop)).toBeGreaterThan(1000);
	await expect(page.locator("header.app-topbar")).toBeInViewport({ ratio: 1 });
	const top = await page.locator("header.app-topbar").evaluate((el) => el.getBoundingClientRect().top);
	expect(top).toBe(0);
});

test("the skip link is the first stop and moves the focus to the content", async ({ page }) => {
	await page.goto("/ui/domains");
	await page.keyboard.press("Tab");
	const skip = page.locator(SKIP_LINK);
	await expect(skip).toBeFocused();
	await expect(skip).toBeInViewport();
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/#main-content$/);
	await expect.poll(() => page.evaluate(() => document.activeElement?.id)).toBe("main-content");
});

test("every view shows one DMS offline indicator in the top bar and no other simulation mark", async ({ page }) => {
	for (const width of [WIDTHS[0], WIDTHS.at(-1)]) {
		await page.setViewportSize({ width, height: 800 });
		for (const [title, href] of VIEWS) {
			await test.step(`${title} at ${width}`, async () => {
				await page.goto(href);
				await expect(page.locator(".app-topbar #dms-offline")).toBeVisible();
				await expect(page.locator("#dms-offline")).toHaveText(TEXT.offline);
				await expect(page.locator(".ui-status", { hasText: TEXT.simulationMark })).toHaveCount(0);
			});
		}
	}
});

test("the services view identifies as a preview and the queue page renders", async ({ page }) => {
	await page.goto("/ui/system/services");
	await expect(page.locator("main")).toContainText(TEXT.conceptPreview);
	await page.goto("/ui/queue");
	await expect(page.locator("main h1")).toHaveText("Mail queue");
	await expect(page.locator("[data-queue-page]")).toBeVisible();
});

test("a request without a session is sent to the login page", async ({ newContext }) => {
	const context = await newContext({ storageState: { cookies: [], origins: [] } });
	const page = await context.newPage();
	await page.goto("/ui/dashboard");
	await expect(page).toHaveURL(/\/ui\/login$/);
	await expect(page.locator('input[name="password"]')).toBeVisible();
	await context.close();
});
