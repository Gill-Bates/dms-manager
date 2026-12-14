//
// tests/layout/browser/dialog.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The modal dialog of the create forms: open, the three ways to close it, focus return, a refused input that
// keeps the fields, success, a phone viewport and both themes.
import { expect, test } from "./fixtures.mjs";
import { themeSnapshot } from "./a11y-measure.mjs";
import { animationsSettled, cspViolations, expectContrastTiers, resetTheme, setTheme, watchCsp } from "./support.mjs";
test.use({ viewport: { width: 1280, height: 900 } });
const dialog = (page) => page.locator("#domain-add-dialog");
const opener = (page) => page.locator("#domain-add-open");
async function openDialog(page) {
	await page.goto("/ui/domains");
	await opener(page).click();
	await expect(dialog(page)).toBeVisible();
	await expect(dialog(page)).toHaveAttribute("aria-labelledby", "domain-add-dialog-title");
	await expect(page.locator("#add-domain")).toBeFocused();
}
test("the create form opens as a modal dialog and the page behind it stays out of reach", async ({ page }) => {
	await watchCsp(page);
	await page.goto("/ui/domains");
	await expect(page.locator("#domain-add")).toBeHidden();
	await openDialog(page);
	expect(await page.evaluate(() => document.querySelector("dialog:modal")?.id)).toBe("domain-add-dialog");
	expect(await page.evaluate(() => getComputedStyle(document.documentElement).overflow)).toBe("hidden");
	expect(await cspViolations(page)).toEqual([]);
});
test("Escape, the close button, Cancel and the backdrop close it and return focus to the trigger", async ({ page }) => {
	await openDialog(page);
	await page.keyboard.press("Escape");
	await expect(dialog(page)).toBeHidden();
	await expect(opener(page)).toBeFocused();
	await opener(page).click();
	await dialog(page).getByRole("button", { name: "Close dialog" }).click();
	await expect(dialog(page)).toBeHidden();
	await expect(opener(page)).toBeFocused();
	await opener(page).click();
	await dialog(page).getByRole("button", { name: "Cancel" }).click();
	await expect(dialog(page)).toBeHidden();
	await opener(page).click();
	await page.mouse.click(4, 4);
	await expect(dialog(page)).toBeHidden();
	await expect(opener(page)).toBeFocused();
});
test("a backdrop click does not discard typed input, and closing resets the form", async ({ page }) => {
	await openDialog(page);
	await page.locator("#add-domain").fill("typed.example.net");
	await page.mouse.click(4, 4);
	await expect(dialog(page)).toBeVisible();
	await page.keyboard.press("Escape");
	await expect(dialog(page)).toBeHidden();
	await opener(page).click();
	await expect(page.locator("#add-domain")).toHaveValue("");
});
test("a refused input is shown inside the dialog and keeps the fields", async ({ page, allow }) => {
	allow.status(422, "/ui/domains/add");
	await openDialog(page);
	await page.locator("#add-domain").fill("not a domain");
	await page.locator("#domain-postmaster-password").fill("Ein-ausreichend-langes-passwort-1");
	await dialog(page).locator('button[type="submit"]').click();
	await expect(dialog(page).locator("[role=alert]")).toBeVisible();
	await expect(dialog(page)).toBeVisible();
	await expect(page.locator("#add-domain")).toHaveValue("not a domain");
	await expect(page.locator("#domain-postmaster-password")).toHaveValue("Ein-ausreichend-langes-passwort-1");
	await dialog(page).getByRole("button", { name: "Cancel" }).click();
	await opener(page).click();
	await expect(dialog(page).locator("[role=alert]")).toHaveCount(0);
});
test("a successful create closes the dialog and updates the pending changes", async ({ page }) => {
	await openDialog(page);
	await page.locator("#add-domain").fill("dialog.example.net");
	await dialog(page).getByRole("button", { name: "Generate" }).click();
	// The create refreshes the badge twice: from the response header and again from the coalesced live event. A navigation in between aborts the second one.
	let refreshes = 0;
	page.on("requestfinished", (request) => {
		if (new URL(request.url()).pathname === "/ui/fragments/pending-changes") refreshes += 1;
	});
	await dialog(page).locator('button[type="submit"]').click();
	await expect(dialog(page)).toBeHidden();
	await expect(page.locator("[data-toast-status] .ui-notification-success")).toContainText("postmaster@dialog.example.net");
	await expect(page.locator("main .ui-notification-success")).toHaveCount(0);
	await expect(page.locator("#pending-changes .notification-badge")).toHaveText("1");
	await expect.poll(() => refreshes).toBe(2);
	await expect(opener(page)).toBeFocused();
	await page.locator("#pending-changes a").click();
	await expect(page).toHaveURL(/\/ui\/changes$/);
	await page.locator('[data-dialog-open^="discard-change-set-"]').click();
	await page.locator('dialog[id^="discard-change-set-"]').getByRole("button", { name: "Remove all" }).click();
	await expect(page.locator("#pending-changes .notification-badge")).toHaveCount(0);
});
test("a confirmation password does not survive closing and reopening the same dialog for the same user", async ({ page }) => {
	await page.goto("/ui/administration");
	const state = page.locator("#user-active-dialog");
	const trigger = page.locator('[data-dialog-open="user-active-dialog"]').first();
	await trigger.click();
	await expect(state).toBeVisible();
	await state.locator("#active-reauth_password").fill("Typed-confirmation-1");
	await page.keyboard.press("Escape");
	await expect(state).toBeHidden();
	await expect(state.locator("#active-reauth_password")).toHaveValue("");
	await trigger.click();
	await expect(state).toBeVisible();
	await expect(state.locator("#active-reauth_password")).toHaveValue("");
	await expect(state.locator('input[name="user_id"]')).not.toHaveValue("");
});
for (const theme of ["light", "dark"]) {
	test(`on a 390px phone the dialog fits the viewport and stays usable in the ${theme} theme`, async ({ page }) => {
		await page.setViewportSize({ width: 390, height: 700 });
		await page.goto("/ui/domains");
		await setTheme(page, theme);
		await expect.poll(async () => (await page.evaluate(themeSnapshot)).scheme).toBe(theme);
		await opener(page).click();
		await expect(dialog(page)).toBeVisible();
		const box = await dialog(page).boundingBox();
		expect(box.x).toBeGreaterThanOrEqual(0);
		expect(box.x + box.width).toBeLessThanOrEqual(390);
		expect(box.y + box.height).toBeLessThanOrEqual(700);
		expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
		// The dialog paints the surface and text tokens of the theme and keeps its WCAG tier for text and icons.
		await expect
			.poll(async () => {
				const state = await page.evaluate(themeSnapshot);
				const painted = await dialog(page).evaluate((node) => [getComputedStyle(node).backgroundColor, getComputedStyle(node).color]);
				return [painted[0] === state.tokens["--color-surface"], painted[1] === state.tokens["--color-text"]];
			})
			.toEqual([true, true]);
		await animationsSettled(page);
		await expectContrastTiers(page, "dialog[open]", `${theme} dialog`);
		await dialog(page).locator('button[type="submit"]').scrollIntoViewIfNeeded();
		await expect(dialog(page).locator('button[type="submit"]')).toBeInViewport();
		await page.keyboard.press("Escape");
		await expect(dialog(page)).toBeHidden();
		await resetTheme(page);
	});
}

// The reset dialog of the Administration Data tab asks for the account password and posts nothing without it.
for (const width of [1280, 375]) {
	test(`the Data reset dialog asks for the password, clears it on close and fits a ${width}px viewport`, async ({ page }) => {
		await page.setViewportSize({ width, height: 800 });
		await page.goto("/ui/administration");
		await page.getByRole("tab", { name: "Data" }).click();
		const reset = page.locator("#data-reset-dialog");
		const posts = [];
		page.on("request", (request) => {
			if (request.method() === "POST" && new URL(request.url()).pathname === "/ui/administration/data/reset") posts.push(request.url());
		});
		await expect(reset).toBeHidden();
		await page.locator('[data-dialog-open="data-reset-dialog"][data-fill-target="login_attempts"]').click();
		await expect(reset).toBeVisible();
		await expect(reset.locator("[data-fill-text='label']")).toHaveText("login attempts");
		const password = reset.getByLabel("Your password to confirm");
		await expect(password).toHaveAttribute("type", "password");
		await expect(password).toHaveAttribute("required", "");
		await reset.getByRole("button", { name: "Reset", exact: true }).click();
		await expect(reset).toBeVisible();
		await expect(password).toBeFocused();
		expect(await password.evaluate((input) => input.validity.valueMissing)).toBe(true);
		expect(posts).toEqual([]);
		const box = await reset.boundingBox();
		expect(box.x).toBeGreaterThanOrEqual(0);
		expect(box.x + box.width).toBeLessThanOrEqual(width);
		expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
		await password.fill("Typed-confirmation-2");
		await page.keyboard.press("Escape");
		await expect(reset).toBeHidden();
		await expect(password).toHaveValue("");
	});
}
