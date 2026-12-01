//
// tests/layout/browser/components-a11y.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The computed accessible name, role and state of the shared components on the real pages (DMS-A11Y, DMS-MODAL, DMS-TABS):
// found through role locators only, so a markup change that keeps the semantics keeps the test green.
// Control names across all views are in forms.spec.mjs; the macro markup itself is in tests/layout/test_macros.py.
import { expect, test } from "./fixtures.mjs";
import { resetTheme } from "./support.mjs";
test.use({ viewport: { width: 1280, height: 900 } });
const TITLE = "Create domain";
const TABS = ["Domains", "DNS check", "TLS check"];
test("the create dialog is a named modal dialog with a named form and a named close control", async ({ page }) => {
	await page.goto("/ui/domains");
	await expect(page.getByRole("dialog")).toHaveCount(0);
	await page.getByRole("button", { name: TITLE }).click();
	const dialog = page.getByRole("dialog", { name: TITLE });
	await expect(dialog).toBeVisible();
	await expect(dialog.getByRole("heading", { level: 2, name: TITLE })).toBeVisible();
	await expect(dialog.getByRole("form", { name: TITLE })).toBeVisible();
	await expect(dialog.getByRole("button", { name: "Close dialog" })).toBeVisible();
	await expect(dialog.getByRole("button", { name: "Cancel" })).toBeVisible();
	// Modal state: the browser treats the dialog as modal, so the page behind it is inert (reach by keyboard: keyboard.spec.mjs).
	expect(await dialog.evaluate((element) => element.matches(":modal"))).toBe(true);
	await dialog.getByRole("button", { name: "Cancel" }).click();
	await expect(page.getByRole("dialog")).toHaveCount(0);
});
test("the tab list names its tabs, exposes the selected state and names the panel after the selected tab", async ({ page }) => {
	await page.goto("/ui/domains");
	const tablist = page.getByRole("tablist", { name: "Domain management" });
	await expect(tablist).toBeVisible();
	await expect(tablist.getByRole("tab")).toHaveCount(TABS.length);
	await expect(tablist.getByRole("tab", { selected: true })).toHaveCount(1);
	for (const name of TABS) {
		await test.step(name, async () => {
			const tab = tablist.getByRole("tab", { name, exact: true });
			await tab.click();
			await expect(tab).toHaveAttribute("aria-selected", "true");
			await expect(tablist.getByRole("tab", { selected: true })).toHaveCount(1);
			// The visible panel is exposed as a tabpanel whose accessible name is the tab it belongs to.
			await expect(page.getByRole("tabpanel", { name, exact: true })).toBeVisible();
			await expect(page.getByRole("tabpanel")).toHaveCount(1);
		});
	}
});
test("tables are exposed with a name and column headers, and status words stay readable text", async ({ page }) => {
	await page.goto("/ui/domains");
	const table = page.getByRole("table", { name: "Managed domains" });
	await expect(table).toBeVisible();
	expect(await table.getByRole("columnheader").count()).toBeGreaterThan(0);
	await expect(page.getByRole("table")).toHaveCount(await page.locator("main table").count());
	// A status badge carries its meaning as text, never as colour alone.
	const badges = page.locator("main .ui-status");
	const texts = await badges.allTextContents();
	expect(texts.every((text) => text.trim().length > 0)).toBe(true);
});
test("the theme toggle is a named button whose name follows its state", async ({ page }) => {
	await page.goto("/ui/dashboard");
	const toggle = page.getByRole("button", { name: /^Theme: /i });
	await expect(toggle).toHaveCount(1);
	const first = await toggle.getAttribute("aria-label");
	try {
		await toggle.click();
		await expect(toggle).toBeEnabled();
		await expect.poll(() => toggle.getAttribute("aria-label"), { message: "the toggle name follows the new theme" }).not.toBe(first);
		await expect(toggle).toHaveAccessibleName(/^Theme: \w+\. Switch to \w+$/);
	} finally {
		// The choice is saved for the account; put the baseline back.
		await resetTheme(page);
	}
});
