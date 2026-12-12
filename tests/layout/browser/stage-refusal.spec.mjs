//
// tests/layout/browser/stage-refusal.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// A staging request the server refuses with 422 shows its plain-language reason as an error toast, not inside the
// submitting form, without a page load, and the refused entry is not staged. The refusal is real: the control port makes the inventory read of the adapter fail.
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });
test.use({ pristine: true });

const REFUSAL = "The current mailboxes and aliases could not be read from the mail server, so nothing was staged.";
const BADGE = "#pending-changes .notification-badge";

async function inventory(request, mode) {
	const answer = await request.post(`${CONTROL_URL}/external/inventory?mode=${mode}`);
	expect(answer.ok()).toBe(true);
}

test.afterEach(async ({ request }) => {
	await inventory(request, "readable");
});

/** Submits `form` while the inventory is unreadable and proves the refusal is a toast on the same page. */
async function expectRefusalToast(page, form, submit, path) {
	await expect(page.locator(BADGE)).toHaveCount(0);
	const url = page.url();
	const marker = await page.evaluate(() => (window.__stageRefusalMarker = crypto.randomUUID()));
	await inventory(page.request, "unreadable");
	const answered = page.waitForResponse((response) => response.url().endsWith(path) && response.request().method() === "POST");
	await submit.click();
	expect((await answered).status()).toBe(422);
	const toast = page.locator("[data-toast-alert] .ui-notification-error");
	await expect(toast).toBeVisible();
	await expect(toast).toContainText(REFUSAL);
	await expect(form.locator(".ui-notification-error")).toHaveCount(0);
	expect(page.url()).toBe(url);
	expect(await page.evaluate(() => window.__stageRefusalMarker)).toBe(marker);
	await expect(page.locator(BADGE)).toHaveCount(0);
}

test("a refused domain shows the reason as a toast", async ({ page, allow }) => {
	allow.status(422, "/ui/domains/add");
	await page.goto("/ui/domains");
	await page.getByRole("tab", { name: "Domains", exact: true }).click();
	await page.locator("#domain-add-open").click();
	const form = page.locator("#domain-add");
	await form.locator("#add-domain").fill("refused.example.net");
	await form.getByRole("button", { name: "Generate" }).click();
	await expectRefusalToast(page, form, form.locator('button[type="submit"]'), "/ui/domains/add");
	await expect(form.locator("#add-domain")).toHaveValue("refused.example.net");
});

test("a refused alias shows the reason as a toast", async ({ page, allow }) => {
	allow.status(422, "/ui/aliases/set");
	await page.goto("/ui/aliases/new");
	const form = page.locator("#alias-create");
	await form.locator("#alias-local-part").fill("refused");
	await form.locator("#alias-domain-trigger").click();
	await page.getByRole("option", { name: "example.org" }).click();
	await page.getByRole("tab", { name: "Recipients" }).click();
	await form.locator("#alias-targets").fill("anna@example.org");
	await expectRefusalToast(page, form, form.getByRole("button", { name: "Stage changes", exact: true }), "/ui/aliases/set");
	await expect(form.locator("#alias-local-part")).toHaveValue("refused");
});
test("a refused mailbox shows the reason as a toast", async ({ page, allow }) => {
	allow.status(422, "/ui/mailboxes/create");
	await page.goto("/ui/mailboxes/new");
	const form = page.locator("#mailbox-create");
	await page.locator("#create-local-part").fill("refused");
	await page.locator("#create-domain-trigger").click();
	await page.getByRole("option", { name: "example.org" }).click();
	await page.locator("#create-password").fill("A-sufficiently-long-password-1");
	await expectRefusalToast(page, form, form.getByRole("button", { name: "Stage changes", exact: true }), "/ui/mailboxes/create");
});

// DMS-TABLE-003: data that cannot be read is never shown as an empty table that reads as "no entries"; these pages state it as Unknown.
for (const href of ["/ui/mailboxes", "/ui/aliases"]) {
	test(`${href} states an unreadable inventory as Unknown and not as an empty table`, async ({ page }) => {
		await inventory(page.request, "unreadable");
		await page.goto(href);
		await expect(page.locator("main").getByRole("heading", { name: /Unknown/ }).first()).toBeVisible();
		await expect(page.locator("main .empty-state")).toHaveCount(0);
		await expect(page.locator("main table tbody tr")).toHaveCount(0);
	});
}
