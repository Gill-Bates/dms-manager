//
// tests/layout/browser/forms.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Forms, tables and status displays (Requirements 31.2, 49.6, 33.4): every control has a name, every table a
// caption, a refused input is announced, and no value shows a state it does not have.
import { expect, test } from "./fixtures.mjs";
import { cspViolations, TEXT, watchCsp } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });

const FORM_VIEWS = ["/ui/domains", "/ui/mailboxes", "/ui/aliases", "/ui/logs", "/ui/administration", "/ui/drift"];

/** Controls without an accessible name; runs in the browser. */
function unnamedControls() {
	const unnamed = [];
	for (const control of document.querySelectorAll("main input:not([type=hidden]), main select, main textarea, main button")) {
		const named = control.getAttribute("aria-label")
			|| control.getAttribute("aria-labelledby")
			|| (control.labels && control.labels.length > 0)
			|| control.textContent.trim();
		if (!named) {
			unnamed.push(control.outerHTML.slice(0, 80));
		}
	}
	return unnamed;
}

/** Tables without caption or column headers; runs in the browser. */
function tablesWithoutStructure() {
	return [...document.querySelectorAll("main table")]
		.filter((table) => !table.querySelector("caption") || !table.querySelector("th[scope=col]"))
		.map((table) => table.outerHTML.slice(0, 80));
}

for (const href of FORM_VIEWS) {
	test(`${href}: controls have names and tables have structure`, async ({ page }) => {
		await page.goto(href);
		await expect(page.locator("main#main-content")).toBeVisible();
		expect(await page.evaluate(unnamedControls)).toEqual([]);
		expect(await page.evaluate(tablesWithoutStructure)).toEqual([]);
	});
}

test("required fields are marked for assistive technology", async ({ page }) => {
	await page.goto("/ui/mailboxes/new");
	const localPart = page.locator("#create-local-part");
	await expect(localPart).toHaveAttribute("required", "");
	await expect(page.locator('label[for="create-local-part"]')).toContainText(TEXT.required);
	await expect(page.locator("#create-domain-trigger")).toHaveAccessibleName(TEXT.required);
});

test("native validation opens the first invalid field tab, including nested tabs", async ({ page }) => {
	await page.goto("/ui/mailboxes/new");
	await page.getByRole("tab", { name: "Mailbox settings" }).click();
	await page.locator("#mailbox-create button[type=submit]").first().click();
	await expect(page.locator("#mailbox-address-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#create-local-part")).toBeFocused();

	await page.locator("#create-local-part").fill("account");
	await page.locator("#create-domain-trigger").click();
	await page.getByRole("option", { name: "example.org" }).click();
	await page.getByRole("tab", { name: "Mailbox settings" }).click();
	await page.locator("#mailbox-create button[type=submit]").first().click();
	await expect(page.locator("#mailbox-settings-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#create-password")).toBeFocused();

	await page.goto("/ui/aliases");
	await page.getByRole("tab", { name: "Create alias" }).click();
	await page.getByRole("tab", { name: "Recipients" }).click();
	await page.locator("#alias-set button[type=submit]").click();
	await expect(page.locator("#alias-address-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#alias-source")).toBeFocused();

	await page.locator("#alias-source").fill("info@example.org");
	await page.getByRole("tab", { name: "Recipients" }).click();
	await page.locator("#alias-set button[type=submit]").click();
	await expect(page.locator("#alias-recipients-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#alias-targets")).toBeFocused();
});

test("a refused input is announced as an alert and the form keeps its place", async ({ page, allow }) => {
	allow.status(422, "/ui/mailboxes/create");
	await page.goto("/ui/mailboxes/new");
	await page.locator("#create-local-part").fill("keine,adresse");
	await page.locator("#create-domain-trigger").click();
	await page.getByRole("option", { name: "example.org" }).click();
	await page.getByRole("tab", { name: "Mailbox settings" }).click();
	await page.locator("#create-password").fill("Ein-ausreichend-langes-passwort-1");
	await page.locator("#mailbox-create").getByRole("button", { name: "Stage changes", exact: true }).click();
	const alert = page.locator("main [role=alert]");
	await expect(alert).toBeVisible();
	await expect(alert).toContainText(TEXT.refused);
	await page.getByRole("tab", { name: "Address" }).click();
	await expect(page.locator("#create-local-part")).toBeVisible();
	await expect(page.locator("#create-local-part")).toHaveValue("keine,adresse");
	await expect(page.locator("#pending-changes [data-pending-count]")).toHaveCount(0);
});

test("creating a domain with a generated password stages the domain and its postmaster", async ({ page }) => {
	await watchCsp(page);
	await page.goto("/ui/domains");
	await page.getByRole("tab", { name: "Domains", exact: true }).click();
	const form = page.locator("#domain-add");
	const secret = form.locator("#domain-postmaster-password");
	await form.locator("#add-domain").fill("browser.example.net");
	await form.getByRole("button", { name: "Generate" }).click();
	await expect(secret).toHaveValue(/^.{20}$/);
	await form.getByRole("button", { name: "Show password" }).click();
	await expect(secret).toHaveAttribute("type", "text");
	await form.locator('button[type="submit"]').click();
	await expect(page.locator("main .ui-notification-success")).toContainText("postmaster@browser.example.net");
	// The success answer swaps #view-body; the buttons must work on the new form too.
	await expect(secret).toHaveValue("");
	await form.getByRole("button", { name: "Generate" }).click();
	await expect(secret).toHaveValue(/^.{20}$/);
	expect(await cspViolations(page)).toEqual([]);

	await page.goto("/ui/changes");
	await page.locator('main a[href^="/ui/changes/"]').first().click();
	const diff = page.locator("#diff");
	await expect(diff).toContainText("Create domain browser.example.net");
	await expect(diff).toContainText("Create mailbox postmaster@browser.example.net");
	// Discarded, because the workflow spec expects to start without staged changes.
	await page.getByRole("button", { name: "Discard change set" }).click();
	await page.locator("#discard-change-set-dialog").getByRole("button", { name: "Discard change set" }).click();
	await expect(page.locator("#pending-changes [data-pending-count]")).toHaveCount(0);
});

test("a value that cannot be shown carries its state and no number", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	await expect(page.locator("main .ui-status", { hasText: TEXT.unknown }).first()).toBeVisible();
	await page.goto("/ui/queue");
	await expect(page.locator("main .ui-status").first()).toBeVisible();
	await expect(page.locator("main")).not.toContainText(/\b0 Nachrichten\b/);
});

test("the status badges of the design system exist in every shade used on screen", async ({ page }) => {
	await page.goto("/ui/dashboard");
	const kinds = await page.locator(".ui-status").evaluateAll((nodes) =>
		[...new Set(nodes.flatMap((node) => [...node.classList].filter((name) => name.startsWith("ui-status-"))))]);
	expect(kinds.length).toBeGreaterThanOrEqual(2);
});
