//
// tests/layout/browser/logs.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Keyboard operation of the Logs view: category links, search and pagination replace the view through HTMX and must
// keep the keyboard focus on the matching control (or the result summary) and announce the new result.
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL } from "./support.mjs";
// The spec changes the simulated log lines; each test starts from the server baseline.
test.use({ pristine: true });
test.use({ viewport: { width: 1280, height: 900 } });
const LINES = 250;
const CATEGORIES = 'nav[aria-label="Log categories"]';
const ANNOUNCER = "#swap-announcer";
async function seedLogs(request, category) {
	const answer = await request.post(`${CONTROL_URL}/external/logs?category=${category}&count=${LINES}`);
	expect(answer.ok()).toBe(true);
}
test("a category chosen with the keyboard keeps the focus on its link and announces the category", async ({ page, request }) => {
	await seedLogs(request, "imap");
	await page.goto("/ui/logs?category=smtp");
	const imap = page.locator(`${CATEGORIES} a`, { hasText: "IMAP" });
	await imap.focus();
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/category=imap/);
	await expect(page.locator(`${CATEGORIES} a[aria-current="page"]`)).toHaveText("IMAP");
	await expect(page.locator(`${CATEGORIES} a[aria-current="page"]`)).toBeFocused();
	await expect(page.locator(ANNOUNCER)).toContainText(`IMAP, ${LINES} lines, page 1 of 3`);
});
test("a search submitted with Enter keeps the focus in the search field and announces the result", async ({ page, request }) => {
	await seedLogs(request, "smtp");
	await page.goto("/ui/logs?category=smtp");
	const field = page.getByRole("searchbox", { name: "Search" });
	await field.focus();
	await field.fill("line 24");
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/q=line\+24|q=line%2024/);
	await expect(page.getByRole("searchbox", { name: "Search" })).toBeFocused();
	await expect(page.getByRole("searchbox", { name: "Search" })).toHaveValue("line 24");
	await expect(page.locator(ANNOUNCER)).toContainText("line 24");
	await expect(page.locator(ANNOUNCER)).toContainText("11 lines");
});
test("pagination keeps the focus on Next and moves it to the result summary when the last page has no Next", async ({ page, request }) => {
	await seedLogs(request, "smtp");
	await page.goto("/ui/logs?category=smtp");
	await page.getByRole("link", { name: "Next" }).focus();
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/page=2/);
	await expect(page.getByRole("link", { name: "Next" })).toBeFocused();
	await expect(page.locator(ANNOUNCER)).toContainText("page 2 of 3");
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/page=3/);
	await expect(page.getByRole("link", { name: "Next" })).toHaveCount(0);
	await expect(page.locator("[data-focus-fallback]")).toBeFocused();
	await expect(page.locator("[data-focus-fallback]")).toContainText("page 3 of 3");
	await expect(page.locator(ANNOUNCER)).toContainText("page 3 of 3");
});
test("a mouse click on a pagination link does not move the focus", async ({ page, request }) => {
	await seedLogs(request, "smtp");
	await page.goto("/ui/logs?category=smtp");
	await page.evaluate(() => document.activeElement?.blur());
	await page.getByRole("link", { name: "Next" }).evaluate((link) => link.click());
	await expect(page).toHaveURL(/page=2/);
	await expect(page.locator("body")).toBeFocused();
});
