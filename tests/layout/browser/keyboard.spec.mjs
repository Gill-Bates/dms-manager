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
// The walk is bounded by the stops the page offers plus this margin; reaching the bound without a closed cycle is an error.
const STEP_MARGIN = 20;
test.use({ viewport: { width: 1280, height: 900 } });
test.afterEach(async ({ page }) => {
	await resetTheme(page);
});
// Marks the stops the page should offer and returns their number; a radio group counts once.
function collectExpectedStops() {
	const selector = "a[href], area[href], button, input:not([type=hidden]), select, textarea, summary, iframe, [tabindex], [contenteditable]:not([contenteditable=false])";
	const groups = new Set();
	const expected = [...document.querySelectorAll(selector)].filter((element) => {
		if (element.disabled || element.tabIndex < 0 || element.closest("[inert]") || !element.checkVisibility({ visibilityProperty: true })) return false;
		if (element.localName === "summary" && element.parentElement?.querySelector(":scope > summary") !== element) return false;
		if (element.type === "radio" && element.name) {
			const members = [...element.form?.elements ?? document.querySelectorAll("input[type=radio]")].filter((member) => member.type === "radio" && member.name === element.name);
			const owner = members.find((member) => member.checked) ?? members[0];
			if (owner !== element || groups.has(element.name)) return false;
			groups.add(element.name);
		}
		return true;
	});
	window.__dmsTab = { seen: [], expected };
	return expected.length;
}
function visitFocus() {
	const active = document.activeElement;
	const { seen } = window.__dmsTab;
	if (active === document.body || active === document.documentElement) return { kind: "body", count: seen.length };
	const index = seen.indexOf(active);
	if (index >= 0) return { kind: "repeat", index, count: seen.length };
	seen.push(active);
	return { kind: "new", count: seen.length };
}
function describeMissed() {
	const { seen, expected } = window.__dmsTab;
	return expected.filter((element) => !seen.includes(element)).map((element) => `${element.localName} ${(element.getAttribute("aria-label") || element.textContent || element.id).trim().slice(0, 40)}`);
}
/** Tabs through the page until the focus returns to the first stop and judges every stop; an unclosed walk or a missed stop is an issue. */
async function walkTabOrder(page, { coverOnly = false } = {}) {
	const expected = await page.evaluate(collectExpectedStops);
	const maxSteps = expected + STEP_MARGIN;
	const issues = [];
	let closed = false;
	let previous = "";
	for (let step = 0; step < maxSteps && !closed; step += 1) {
		await page.keyboard.press("Tab");
		let visit = await page.evaluate(visitFocus);
		if (visit.kind === "body") {
			// The end of a document hands the focus to the browser; the next Tab must wrap to the first stop.
			await page.keyboard.press("Tab");
			visit = await page.evaluate(visitFocus);
			if (visit.kind === "repeat" && visit.index === 0) closed = true;
			else issues.push(`focus left the page after stop ${step} (${previous}) and the next Tab did not return to the first stop`);
			break;
		}
		if (visit.kind === "repeat") {
			if (visit.index === 0) closed = true;
			else issues.push(`stop ${step}: focus came back to stop ${visit.index} before the first stop`);
			break;
		}
		// A scroll into view may still be running; only a persistent cover counts.
		await expect.poll(async () => (await page.evaluate(measureFocus)).covered, { timeout: COVER_WAIT_MS }).toBe(false).catch(() => {});
		const focus = await page.evaluate(measureFocus);
		const name = `stop ${step}: ${focus.tag} ${focus.label}`;
		previous = name;
		if (!focus.rendered) issues.push(`${name}: not rendered`);
		else if (coverOnly) {
			// DMS-FOCUS-002 judges only the cover; Firefox also focuses scroll containers whose indicator is DMS-FOCUS-001's concern.
		} else if (!focus.best) issues.push(`${name}: no visible indicator (outline or box-shadow ring)`);
		else {
			if (focus.best.width < MIN_INDICATOR_PX) issues.push(`${name}: indicator ${focus.best.width}px thick`);
			if (!(focus.best.ratio >= MIN_INDICATOR_CONTRAST)) issues.push(`${name}: indicator contrast ${focus.best.ratio?.toFixed(2)}:1`);
		}
		if (focus.covered) issues.push(`${name}: covered by ${focus.coveredBy}`);
	}
	if (!closed && !issues.some((issue) => issue.startsWith("focus "))) issues.push(`the Tab walk did not close within ${maxSteps} steps (${expected} stops expected)`);
	if (closed) for (const missed of await page.evaluate(describeMissed)) issues.push(`never reached by Tab: ${missed}`);
	return { issues, expected };
}
for (const theme of ["light", "dark"]) {
	for (const href of ["/ui/dashboard", "/ui/mailboxes", "/ui/changes"]) {
		test(`every keyboard stop of ${href} shows a perceivable, uncovered focus indicator in the ${theme} theme`, async ({ page }) => {
			await page.goto(href);
			await setTheme(page, theme);
			await page.goto(href);
			const { issues, expected } = await walkTabOrder(page);
			expect(issues).toEqual([]);
			expect(expected).toBeGreaterThan(0);
		});
	}
}
const MANY_BUTTONS = 70;
const DEFECTIVE_STOP = 65;
const buttons = (extra) => Array.from({ length: MANY_BUTTONS }, (_, index) => `<button id="b${index}" ${extra(index)}>Button ${index}</button>`).join("");
test("the Tab walk judges stops beyond the sixtieth", async ({ page }) => {
	await page.setContent(`<style>button:focus{outline:3px solid #000}#b${DEFECTIVE_STOP}:focus{outline:none;box-shadow:none}</style>${buttons(() => "")}`);
	const { issues } = await walkTabOrder(page);
	expect(issues).toHaveLength(1);
	expect(issues[0]).toContain(`stop ${DEFECTIVE_STOP}: button Button ${DEFECTIVE_STOP}: no visible indicator`);
});
test("the Tab walk reports a focus loss before the cycle is closed", async ({ page }) => {
	await page.setContent(`<style>button:focus{outline:3px solid #000}</style>${buttons((index) => (index === 30 ? 'onfocus="this.blur()"' : ""))}`);
	const { issues } = await walkTabOrder(page);
	// Engines resume after the lost focus differently: a walk that does not return to the first stop, or one that skips the remaining stops.
	expect(issues.length).toBeGreaterThan(0);
	expect(issues.every((issue) => /^(focus left the page after stop|never reached by Tab: )/.test(issue))).toBe(true);
});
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

// DMS-FOCUS-002: at the narrowest width the sticky topbar and footer leave no focused element covered.
test.describe("at 320 px", () => {
	test.use({ viewport: { width: 320, height: 640 } });
	for (const href of ["/ui/dashboard", "/ui/mailboxes", "/ui/changes"]) {
		test(`no keyboard stop of ${href} is covered by a sticky element`, async ({ page }) => {
			await page.goto(href);
			const { issues, expected } = await walkTabOrder(page, { coverOnly: true });
			expect(issues).toEqual([]);
			expect(expected).toBeGreaterThan(0);
		});
	}
	// DMS-SCROLL-003: a wide table wrapper is a named tab stop and its content scrolls by arrow key.
	test("a table wrapper that scrolls sideways is reached by Tab and scrolls by keyboard", async ({ page }) => {
		await page.goto("/ui/mailboxes");
		const wrapper = page.locator(".table-wrap").first();
		await expect(wrapper).toHaveAttribute("role", "region");
		await expect(wrapper).toHaveAttribute("aria-label", /\S/);
		expect(await wrapper.evaluate((node) => node.scrollWidth > node.clientWidth)).toBe(true);
		const maxSteps = await page.evaluate(collectExpectedStops) + STEP_MARGIN;
		for (let step = 0; step < maxSteps && !(await wrapper.evaluate((node) => node === document.activeElement)); step += 1) await page.keyboard.press("Tab");
		await expect(wrapper).toBeFocused();
		await page.keyboard.press("ArrowRight");
		await expect.poll(() => wrapper.evaluate((node) => node.scrollLeft)).toBeGreaterThan(0);
	});
});

// DMS-MODAL-005: without an opener in the page the focus falls back to the main region.
test("a dialog whose opener left the page returns the focus to main#main-content", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	const opener = page.locator("tr", { hasText: REMOVABLE }).locator('button[data-dialog-open="remove-mailbox-dialog"]');
	await opener.click();
	const dialog = page.locator("dialog#remove-mailbox-dialog");
	await expect(dialog).toBeVisible();
	await opener.evaluate((node) => node.remove());
	await page.keyboard.press("Escape");
	await expect(dialog).toBeHidden();
	await expect(page.locator("main#main-content")).toBeFocused();
});
