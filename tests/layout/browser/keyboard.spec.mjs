//
// tests/layout/browser/keyboard.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Keyboard operation: a perceivable focus indicator on every stop and dialogs that take and return the focus (Requirements 31.6, 31.7).
import { expect, test } from "./fixtures.mjs";

import { measureFocus } from "./a11y-measure.mjs";
import { resetTheme, setTheme } from "./support.mjs";

// A focus indicator is perceivable when it is at least this thick (WCAG 2.2 2.4.13) and at least 3:1 against its surroundings (1.4.11).
const MIN_INDICATOR_PX = 2;
const MIN_INDICATOR_CONTRAST = 3;
const COVER_WAIT_MS = 1500;
const STOPS = 60;
const MIN_STOPS = 10;

test.use({ viewport: { width: 1280, height: 900 } });
test.afterEach(async ({ page }) => {
	await resetTheme(page);
});

for (const theme of ["light", "dark"]) {
	for (const href of ["/ui/dashboard", "/ui/mailboxes", "/ui/changes"]) {
		test(`every keyboard stop of ${href} shows a perceivable, uncovered focus indicator in the ${theme} theme`, async ({ page }) => {
			await page.goto(href);
			await setTheme(page, theme);
			await page.goto(href);
			const seen = new Set();
			const issues = [];
			for (let stop = 0; stop < STOPS; stop += 1) {
				await page.keyboard.press("Tab");
				if (await page.evaluate(() => document.activeElement === document.body)) {
					break;
				}
				// A scroll into view may still be running; only a persistent cover counts.
				await expect.poll(async () => (await page.evaluate(measureFocus)).covered, { timeout: COVER_WAIT_MS }).toBe(false).catch(() => {});
				const focus = await page.evaluate(measureFocus);
				const name = `stop ${stop}: ${focus.tag} ${focus.label}`;
				if (!focus.rendered) issues.push(`${name}: not rendered`);
				else if (!focus.best) issues.push(`${name}: no visible indicator (outline or box-shadow ring)`);
				else {
					if (focus.best.width < MIN_INDICATOR_PX) issues.push(`${name}: indicator ${focus.best.width}px thick`);
					if (!(focus.best.ratio >= MIN_INDICATOR_CONTRAST)) issues.push(`${name}: indicator contrast ${focus.best.ratio?.toFixed(2)}:1`);
				}
				if (focus.covered) issues.push(`${name}: covered by ${focus.coveredBy}`);
				seen.add(`${focus.tag}:${focus.label}`);
			}
			expect(issues).toEqual([]);
			expect(seen.size).toBeGreaterThan(MIN_STOPS);
		});
	}
}

test("the tab order starts with the skip link and then the navigation", async ({ page }) => {
	await page.goto("/ui/domains");
	await page.keyboard.press("Tab");
	await expect(page.locator('a.u-visually-hidden[href="#main-content"]')).toBeFocused();
	await page.keyboard.press("Tab");
	await expect(page.locator("a.app-brand")).toBeFocused();
	await page.keyboard.press("Tab");
	await expect(page.locator("nav.app-nav a").first()).toBeFocused();
});

// A named mailbox, so the control under test is not whichever row happens to come first.
const REMOVABLE = "anna@example.org";
test("a dialog takes the focus, closes with Escape and returns the focus to its button", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	const opener = page.locator("tr", { hasText: REMOVABLE }).locator('button[data-dialog-open="remove-mailbox-dialog"]');
	await opener.focus();
	await page.keyboard.press("Enter");
	const dialog = page.locator("dialog#remove-mailbox-dialog");
	await expect(dialog).toBeVisible();
	await expect.poll(() => page.evaluate(() => document.activeElement?.closest("dialog")?.id)).toBe("remove-mailbox-dialog");
	await expect(dialog.locator("[data-fill-text='address']")).not.toBeEmpty();
	await page.keyboard.press("Escape");
	await expect(dialog).toBeHidden();
	await expect(opener).toBeFocused();
});

test("the page behind an open dialog takes no focus while tabbing", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	await page.locator("tr", { hasText: REMOVABLE }).locator('button[data-dialog-open="remove-mailbox-dialog"]').click();
	const dialog = page.locator("dialog#remove-mailbox-dialog");
	await expect(dialog).toBeVisible();
	for (let stop = 0; stop < 6; stop += 1) {
		await page.keyboard.press("Tab");
		const outside = await page.evaluate(() => {
			const active = document.activeElement;
			return active !== document.body && !active.closest("dialog") ? active.outerHTML.slice(0, 60) : "";
		});
		expect(outside).toBe("");
	}
});
