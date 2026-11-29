//
// tests/layout/browser/keyboard.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Keyboard operation: visible focus on every stop and dialogs that take and return the focus (Requirements 31.6, 31.7).
import { expect, test } from "./fixtures.mjs";

const MIN_OUTLINE_PX = 2;
const STOPS = 60;
const MIN_STOPS = 10;

test.use({ viewport: { width: 1280, height: 900 } });

/** What the focused element looks like; runs in the browser. */
function focusAppearance() {
	const element = document.activeElement;
	const style = getComputedStyle(element);
	const box = element.getBoundingClientRect();
	return {
		tag: element.tagName.toLowerCase(),
		label: (element.getAttribute("aria-label") || element.textContent || element.id).trim().slice(0, 40),
		outlineStyle: style.outlineStyle,
		outlineWidth: Number.parseFloat(style.outlineWidth),
		visible: box.width > 0 && box.height > 0,
	};
}

for (const href of ["/ui/dashboard", "/ui/mailboxes", "/ui/changes"]) {
	test(`every keyboard stop of ${href} shows a focus outline`, async ({ page }) => {
		await page.goto(href);
		const seen = new Set();
		for (let stop = 0; stop < STOPS; stop += 1) {
			await page.keyboard.press("Tab");
			if (await page.evaluate(() => document.activeElement === document.body)) {
				break;
			}
			const focus = await page.evaluate(focusAppearance);
			expect(focus.visible, `stop ${stop}: ${focus.tag} ${focus.label}`).toBe(true);
			expect(focus.outlineStyle, `stop ${stop}: ${focus.tag} ${focus.label}`).not.toBe("none");
			expect(focus.outlineWidth, `stop ${stop}: ${focus.tag} ${focus.label}`).toBeGreaterThanOrEqual(MIN_OUTLINE_PX);
			seen.add(`${focus.tag}:${focus.label}`);
		}
		expect(seen.size).toBeGreaterThan(MIN_STOPS);
	});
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

test("a dialog takes the focus, closes with Escape and returns the focus to its button", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	const opener = page.locator('button[data-dialog-open="remove-mailbox-dialog"]').first();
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
	await page.locator('button[data-dialog-open="remove-mailbox-dialog"]').first().click();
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
