//
// tests/layout/browser/components-a11y.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The computed accessible name, role and state of the shared components on the real pages (DMS-A11Y, DMS-MODAL, DMS-A11Y),
// found through role locators only, so markup changes that keep the semantics stay green. Control names across all views are in forms.spec.mjs; the macro markup itself is in tests/layout/test_macros.py.
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, overflowsHorizontally, resetTheme, setTheme, signIn } from "./support.mjs";
// Rechecks store results in the shared simulated DNS cache; the reset before each case hides them from the next one.
test.use({ viewport: { width: 1280, height: 900 }, pristine: true });
const TITLE = "Create domain";
// The edit page of a seeded domain; example.net is the first managed domain and example.org the second.
const EDIT = "/ui/domains/example.net";
const OTHER = "/ui/domains/example.org";
const section = (page, name) => page.locator(`#${name}-panel`);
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
test("the Domains page has no tab list and its pencil opens the edit page with the Status, DKIM, SPF and DMARC sections", async ({ page }) => {
	await page.goto("/ui/domains");
	await expect(page.getByRole("tablist")).toHaveCount(0);
	const edit = page.getByRole("table", { name: "Managed domains" }).getByRole("link", { name: /^Edit domain example\.net / });
	await expect(edit).toHaveAttribute("title", "Edit");
	await expect(edit.locator(".material-icons")).toHaveText("edit");
	await edit.click();
	await expect(page).toHaveURL(/\/ui\/domains\/example\.net$/);
	await expect(page.getByRole("heading", { level: 1, name: "Domain example.net" })).toBeVisible();
	for (const name of ["Status", "DKIM", "SPF", "DMARC"]) await expect(page.getByRole("heading", { level: 2, name, exact: true })).toBeVisible();
	await expect(page.getByRole("tablist")).toHaveCount(0);
	await expect(page.getByRole("combobox", { name: "Domain" })).toHaveCount(0);
	await page.getByRole("link", { name: "Back to domains" }).click();
	await expect(page).toHaveURL(/\/ui\/domains$/);
});
for (const theme of ["light", "dark"]) {
	for (const width of [320, 375, 1280]) {
		test(`the edit page fits a ${width}px viewport without horizontal overflow in the ${theme} theme`, async ({ page }) => {
			await page.setViewportSize({ width, height: 900 });
			await page.goto("/ui/dashboard");
			await setTheme(page, theme);
			await page.goto(EDIT);
			await expect(page.getByRole("heading", { level: 2, name: "DMARC", exact: true })).toBeVisible();
			expect(await overflowsHorizontally(page)).toBe(false);
			await resetTheme(page);
		});
	}
}
// DMS-AREA-001: the four sections of the domain page form a 2x2 grid in reading order above the shell breakpoint (Status, DKIM / SPF, DMARC) and one column below it.
test("the edit page lays its four sections out as a 2x2 grid at 1280 px and in one column at 375 px", async ({ page }) => {
	const boxes = () => page.evaluate(() => ["status", "dkim", "spf", "dmarc"].map((name) => {
		const box = document.querySelector(`#${name}-panel > .panel`).getBoundingClientRect();
		return { left: box.left, top: box.top, width: box.width };
	}));
	await page.setViewportSize({ width: 1280, height: 900 });
	await page.goto(EDIT);
	await expect(section(page, "dmarc")).toBeVisible();
	await expect(page.locator("[data-domain-sections] > div > .panel")).toHaveCount(4);
	const [status, dkim, spf, dmarc] = await boxes();
	expect(dkim.left).toBeGreaterThan(status.left + status.width - 1);
	expect(Math.abs(dkim.top - status.top)).toBeLessThan(2);
	expect(Math.abs(dkim.width - status.width)).toBeLessThan(2);
	expect(Math.abs(spf.left - status.left)).toBeLessThan(2);
	expect(spf.top).toBeGreaterThan(status.top);
	expect(Math.abs(dmarc.left - dkim.left)).toBeLessThan(2);
	expect(Math.abs(dmarc.top - spf.top)).toBeLessThan(2);
	expect(Math.abs(dmarc.width - spf.width)).toBeLessThan(2);
	await page.setViewportSize({ width: 375, height: 900 });
	const stacked = await boxes();
	expect(new Set(stacked.map((box) => Math.round(box.left))).size).toBe(1);
	for (let index = 1; index < stacked.length; index += 1) expect(stacked[index].top).toBeGreaterThan(stacked[index - 1].top);
});
test("the edit page of another managed domain names that domain in every section", async ({ page }) => {
	await page.goto(OTHER);
	await expect(page.getByRole("heading", { level: 1, name: "Domain example.org" })).toBeVisible();
	await expect(section(page, "spf").locator("dl.key-value dd").first()).toHaveText("example.org");
	await expect(section(page, "dmarc").locator("dl.key-value dd").first()).toHaveText("_dmarc.example.org");
});
test("the DKIM section evaluates the key itself, fills the domain and keeps the generator behind an explicit choice while DNS is unknown", async ({ page, allow }) => {
	allow.status(422, "/ui/domains/dkim-generate");
	await page.goto(EDIT);
	const panel = section(page, "dkim");
	// The domain is fixed by the URL, so the section has no picker.
	const first = "example.net";
	await expect(panel.getByRole("combobox", { name: "Domain" })).toHaveCount(0);
	// The record name sits in the "Record details" disclosure, which is closed on every load of the tab.
	const details = panel.locator("details[data-dkim-details]");
	await expect(details).not.toHaveAttribute("open", "");
	await expect(panel.getByText(`mail._domainkey.${first}`, { exact: true })).toBeHidden();
	await details.getByText("Record details", { exact: true }).click();
	await expect(panel.getByText(`mail._domainkey.${first}`, { exact: true })).toBeVisible();
	// The test server runs simulated, so DNS is never queried on load: the state is stated as unknown, not as a missing key.
	await expect(panel.locator("[data-dkim-result]")).toContainText("Unknown");
	await expect(panel.getByRole("button", { name: "Check again" })).toBeVisible();
	await expect(panel.getByRole("button", { name: "Verify" })).toHaveCount(0);
	await expect(panel.getByRole("button", { name: "Look up" })).toHaveCount(0);
	await expect(panel.getByText("DKIM key staging")).toHaveCount(0);
	const form = panel.getByRole("form", { name: "Generate DKIM key" });
	await expect(form).toBeHidden();
	await panel.getByText("Generate a new key anyway").click();
	await expect(form).toBeVisible();
	await expect(form.getByRole("textbox", { name: "Selector" })).toHaveValue("mail");
	await expect(panel.getByText("Key generated in staging only.")).toHaveCount(0);
	// The test server has no managed directory, so the explicit action must refuse in plain words.
	await form.getByRole("button", { name: "Generate DKIM key" }).click();
	await expect(page.getByText("DKIM key generation is unavailable: the managed directory is not configured.")).toBeVisible();
	await expect(page.getByText("Key generated in staging only.")).toHaveCount(0);
	await expect(page.getByText(/DKIM signing is active/)).toHaveCount(0);
});
// A DKIM recheck stores a result for its domain in the shared simulated DNS cache, so these cases use a domain no other case checks.
const dkimTab = async (page) => {
	await page.goto(EDIT);
	const panel = section(page, "dkim");
	await expect(panel.locator("form[aria-label='Check DKIM again'] input[name=domain]")).toHaveValue("example.net");
	await expect(panel).toHaveAttribute("data-dkim-state", "unknown");
	return section(page, "dkim");
};
// A key prepared with the manager's own generator but not yet published; the hook stages it for example.net.
test.describe("DKIM with a prepared key", () => {
	test.beforeEach(async ({ request }) => {
		expect((await request.post(`${CONTROL_URL}/external/dkim?mode=prepared&domain=example.net`)).ok()).toBe(true);
	});
	test.afterEach(async ({ request }) => {
		await request.post(`${CONTROL_URL}/external/dkim?mode=none`);
	});
	test("the section states the key as prepared, names its length, says the origin is unproven and offers the record to publish", async ({ page }) => {
		const panel = await dkimTab(page);
		await expect(panel.locator("[data-dkim-prepared]")).toHaveText("Key prepared, not yet published in DNS.");
		await expect(panel.locator("[data-dkim-local-key]")).toContainText(/Prepared key: .*bits/);
		await expect(panel.locator("[data-dkim-origin]")).toHaveAttribute("data-dkim-origin", "unproven");
		await expect(panel.locator("[data-dkim-origin]")).toContainText("Origin not proven");
		await expect(panel.getByText("does not sign mail")).toBeVisible();
		await expect(panel.getByRole("button", { name: "Check again" })).toBeVisible();
	});
	for (const width of [320, 375]) {
		test(`the whole prepared DKIM value is visible in its field and copyable at ${width}px`, async ({ page }) => {
			await page.setViewportSize({ width, height: 800 });
			const panel = await dkimTab(page);
			await panel.locator("details[data-dkim-details] summary").click();
			const value = panel.locator("#dkim-record-value");
			await expect(value).toBeVisible();
			await expect(value).toHaveValue(/^v=DKIM1; .*p=\S{100,}/);
			await expect.poll(() => value.evaluate((node) => node.scrollHeight <= node.clientHeight + 1)).toBe(true);
			const box = await value.boundingBox();
			expect(box.x).toBeGreaterThanOrEqual(0);
			expect(box.x + box.width).toBeLessThanOrEqual(width);
			await expect(panel.getByRole("button", { name: "Copy TXT record value" })).toBeVisible();
			expect(await overflowsHorizontally(page)).toBe(false);
		});
	}
	test("Check again keeps the prepared key unproven and unpublished", async ({ page }) => {
		const panel = await dkimTab(page);
		await panel.getByRole("button", { name: "Check again" }).click();
		await expect(panel).not.toHaveAttribute("data-dkim-state", "unknown");
		await expect(panel.locator("[data-dkim-prepared]")).toBeVisible();
		await expect(panel.locator("[data-dkim-origin]")).toHaveAttribute("data-dkim-origin", "unproven");
	});
});
test("the DKIM generator names its key strength before it is opened and states it with the selector rule once opened", async ({ page }) => {
	const panel = await dkimTab(page);
	const disclosure = panel.locator("details[data-dkim-generator-disclosure]");
	await expect(disclosure.locator("summary")).toHaveText("Generate a new key anyway (RSA 2048)");
	await expect(panel.locator("[data-dkim-generator-strength]")).toBeHidden();
	await disclosure.locator("summary").click();
	await expect(panel.locator("[data-dkim-generator-strength]")).toContainText("RSA 2048 key");
	await expect(disclosure.getByRole("textbox", { name: "Selector" })).toBeVisible();
	await expect(disclosure).toContainText("One DNS label of letters, digits and inner hyphens");
});
test("only an Administrator is offered the DKIM generator; the Operator reads why it is missing", async ({ page, newContext }) => {
	await expect((await dkimTab(page)).locator("[data-dkim-generator-disclosure]")).toHaveCount(1);
	const context = await newContext({ storageState: { cookies: [], origins: [] } });
	const operator = await context.newPage();
	await signIn(operator, "operator");
	await operator.goto(EDIT);
	const panel = section(operator, "dkim");
	await expect(panel.locator("[data-dkim-generator-denied]")).toContainText("Only an Administrator can generate a DKIM key.");
	await expect(panel.locator("[data-dkim-generator-disclosure], form[aria-label='Generate DKIM key']")).toHaveCount(0);
});
test("the Record details disclosure of the DKIM section opens and closes by keyboard", async ({ page }) => {
	await page.goto(EDIT);
	const panel = section(page, "dkim");
	const details = panel.locator("details[data-dkim-details]");
	const summary = details.locator("summary");
	await summary.focus();
	await page.keyboard.press("Enter");
	await expect(details).toHaveAttribute("open", "");
	await page.keyboard.press("Space");
	await expect(details).not.toHaveAttribute("open", "");
	await expect(summary).toBeFocused();
});
test("a DKIM recheck swaps the view in place without a reload and starts no polling", async ({ page }) => {
	await page.goto(EDIT);
	const panel = section(page, "dkim");
	await expect(panel).toHaveAttribute("data-dkim-state", "unknown");
	await expect(panel).not.toHaveAttribute("hx-get", /.*/);
	await page.evaluate(() => { window.__sameDocument = true; });
	const swapped = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui/domains/dkim-recheck" && response.request().method() === "POST");
	await panel.getByRole("button", { name: "Check again" }).click();
	expect((await swapped).ok()).toBe(true);
	// The simulated resolver answers the recheck, so the state after the swap is not the load state.
	await expect(section(page, "dkim")).not.toHaveAttribute("data-dkim-state", "unknown");
	await expect(section(page, "dkim").locator("[data-dkim-result]")).toBeVisible();
	await expect(section(page, "dkim")).not.toHaveAttribute("hx-get", /.*/);
	expect(await page.evaluate(() => window.__sameDocument), "the page was reloaded").toBe(true);
});
for (const theme of ["light", "dark"]) {
	for (const width of [320, 375, 1280]) {
		test(`the DKIM section fits a ${width}px viewport without horizontal overflow in the ${theme} theme`, async ({ page }) => {
			await page.setViewportSize({ width, height: 800 });
			await page.goto(EDIT);
			await setTheme(page, theme);
			try {
				const panel = section(page, "dkim");
				await panel.locator("details[data-dkim-details] summary").click();
				await expect(panel.locator("details[data-dkim-details]")).toHaveAttribute("open", "");
				expect(await overflowsHorizontally(page)).toBe(false);
			} finally {
				await resetTheme(page);
			}
		});
	}
}
test("the SPF section evaluates the record itself, fills the domain and keeps the builder behind an explicit choice while DNS is unknown", async ({ page }) => {
	await page.goto(EDIT);
	const panel = section(page, "spf");
	const other = "example.net";
	await expect(panel.getByRole("combobox", { name: "Domain" })).toHaveCount(0);
	// The test server runs simulated, so DNS is never queried on load: the state is stated as unknown, not as a missing record.
	await expect(panel.locator("[data-spf-result]")).toContainText("Unknown");
	await expect(panel.locator("dl.key-value dd").first()).toHaveText(other);
	await expect(panel.getByRole("button", { name: "Check again" })).toBeVisible();
	await expect(panel.getByRole("button", { name: "Verify" })).toHaveCount(0);
	await expect(panel.getByRole("button", { name: "Look up" })).toHaveCount(0);
	const form = panel.getByRole("form", { name: "Build SPF record" });
	await expect(form).toBeHidden();
	await panel.getByText("Build a new record anyway").click();
	await expect(form).toBeVisible();
	await expect(form.getByRole("combobox", { name: "Policy" })).toHaveValue("~all");
	await form.getByRole("button", { name: "Build record" }).click();
	await expect(panel.locator("[data-spf-built]")).toContainText("v=spf1 mx ~all");
	await expect(panel.locator("[data-spf-built]")).toContainText(other);
});
const dmarcTab = async (page) => {
	await page.goto(EDIT);
	return section(page, "dmarc");
};
const DMARC_SUMMARY = { unknown: "Show a suggested record anyway", correct: "Show the monitoring start record" };
test("the DMARC section fills its domain, names the state and offers the suggestion behind a disclosure", async ({ page }) => {
	const panel = await dmarcTab(page);
	const chosen = "example.net";
	await expect(panel.getByRole("heading", { level: 2, name: "DMARC" })).toBeVisible();
	await expect(panel.locator("dl.key-value dd").first()).toHaveText(`_dmarc.${chosen}`);
	// The reset clears the DNS cache, so a fresh page never shows the result of an earlier recheck.
	await expect(panel).toHaveAttribute("data-dmarc-state", "unknown");
	await expect(panel.locator("[data-dmarc-result] .ui-status")).toHaveText("Unknown");
	const disclosure = panel.locator("details[data-dmarc-suggestion-disclosure]");
	await expect(disclosure.locator("summary")).toHaveText(DMARC_SUMMARY.unknown);
	await expect(panel.locator("#dmarc-record-value")).toBeHidden();
	await disclosure.locator("summary").click();
	await expect(panel.locator("#dmarc-record-name")).toHaveValue(`_dmarc.${chosen}`);
	await expect(panel.locator("#dmarc-record-value")).toHaveValue(`v=DMARC1; p=none; rua=mailto:postmaster@${chosen}`);
	await expect(panel.locator("#dmarc-record-value")).toHaveAttribute("readonly", "");
});
test("a DMARC recheck swaps the panel in place to the evaluated record without a reload", async ({ page }) => {
	const panel = await dmarcTab(page);
	await page.evaluate(() => { window.__sameDocument = true; });
	const swapped = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui/domains/dmarc-recheck" && response.request().method() === "POST");
	await panel.getByRole("button", { name: "Check again" }).click();
	expect((await swapped).ok()).toBe(true);
	const result = section(page, "dmarc");
	await expect(result).toHaveAttribute("data-dmarc-state", "correct");
	await expect(result.locator("[data-dmarc-published]")).toContainText("v=DMARC1");
	await expect(result.locator("details[data-dmarc-suggestion-disclosure] summary")).toHaveText(DMARC_SUMMARY.correct);
	await expect(result).not.toHaveAttribute("hx-get", /.*/);
	expect(await page.evaluate(() => window.__sameDocument), "the page was reloaded").toBe(true);
});
test("the control reset clears a stored DMARC result", async ({ page, request }) => {
	const panel = await dmarcTab(page);
	await panel.getByRole("button", { name: "Check again" }).click();
	await expect(section(page, "dmarc")).toHaveAttribute("data-dmarc-state", "correct");
	expect((await request.post(`${CONTROL_URL}/external/reset`)).ok()).toBe(true);
	await expect(await dmarcTab(page)).toHaveAttribute("data-dmarc-state", "unknown");
});
test("the DMARC copy buttons put the field text on the clipboard and announce it", async ({ page, context, browserName }) => {
	// Only Chromium gates writeText behind a permission; the other engines allow it for a click.
	if (browserName === "chromium") await context.grantPermissions(["clipboard-read", "clipboard-write"]);
	const panel = await dmarcTab(page);
	await panel.locator("details[data-dmarc-suggestion-disclosure] summary").click();
	await expect(panel.locator("[data-copy-fallback]")).toBeHidden();
	for (const [button, field] of [["Copy TXT record name", "#dmarc-record-name"], ["Copy TXT record value", "#dmarc-record-value"]]) {
		const expected = await panel.locator(field).inputValue();
		await panel.getByRole("button", { name: button }).click();
		await expect(panel.locator("[data-copy-status]")).toHaveText("Copied to the clipboard.");
		// Paste into a scratch field: the permission-free way to read the real clipboard in every engine.
		const pasted = await page.evaluate(() => {
			const scratch = document.createElement("textarea");
			scratch.id = "clipboard-scratch";
			document.body.append(scratch);
			scratch.focus();
			return scratch.id;
		});
		await page.keyboard.press("ControlOrMeta+V");
		await expect(page.locator(`#${pasted}`)).toHaveValue(expected);
		await page.evaluate(() => { document.getElementById("clipboard-scratch").remove(); document.querySelector("[data-copy-status]").textContent = ""; });
	}
});
test.describe("without a secure clipboard", () => {
	test.beforeEach(async ({ page }) => {
		await page.addInitScript(() => Object.defineProperty(Navigator.prototype, "clipboard", { value: undefined, configurable: true }));
	});
	test("the DMARC section keeps the manual copy hint, hides the copy buttons and leaves the fields selectable", async ({ page }) => {
		const panel = await dmarcTab(page);
		await panel.locator("details[data-dmarc-suggestion-disclosure] summary").click();
		await expect(panel.locator("[data-copy-fallback]")).toBeVisible();
		await expect(panel.getByRole("button", { name: /^Copy TXT record/ })).toHaveCount(0);
		await panel.locator("#dmarc-record-value").focus();
		await page.keyboard.press("ControlOrMeta+A");
		expect(await panel.locator("#dmarc-record-value").evaluate((input) => input.selectionEnd - input.selectionStart)).toBe((await panel.locator("#dmarc-record-value").inputValue()).length);
	});
});
for (const theme of ["light", "dark"]) {
	for (const width of [320, 375, 1280]) {
		test(`the DMARC section with its suggestion open fits a ${width}px viewport without horizontal overflow in the ${theme} theme`, async ({ page }) => {
			await page.setViewportSize({ width, height: 800 });
			await page.goto(EDIT);
			await setTheme(page, theme);
			try {
				const panel = section(page, "dmarc");
				await panel.locator("details[data-dmarc-suggestion-disclosure] summary").click();
				await expect(panel.locator("#dmarc-record-value")).toBeVisible();
				expect(await overflowsHorizontally(page)).toBe(false);
				// The shell scrolls the page, so the document width alone proves nothing: the fields must stay inside the panel.
				const inside = await panel.evaluate((root) => [...root.querySelectorAll("input, button")].filter((node) => node.getClientRects().length).map((node) => node.getBoundingClientRect().right - root.getBoundingClientRect().right));
				expect(Math.max(...inside)).toBeLessThanOrEqual(1);
			} finally {
				await resetTheme(page);
			}
		});
	}
}
test("the Domains list has no Change column and names its refresh action with the refresh icon", async ({ page }) => {
	await page.goto("/ui/domains");
	const table = page.getByRole("table", { name: "Managed domains" });
	await expect(table.getByRole("columnheader")).toHaveText(["Domain", "DNS", "DKIM", "SPF", "TLS", "Actions"]);
	await expect(table.getByRole("button", { name: /^Check DNS records / }).first().locator(".material-icons")).toHaveText("refresh");
});
// The row actions of the Domains list stay on one line in the Actions cell; the table scrolls inside its container on a phone.
for (const width of [1280, 375]) {
	test(`the Edit, Remove and Check DNS actions of a managed domain share one line at ${width}px and Check DNS posts its own domain`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		await page.goto("/ui/domains");
		const row = page.getByRole("table", { name: "Managed domains" }).getByRole("row").filter({ has: page.getByRole("link", { name: /^Edit domain / }) }).filter({ has: page.getByRole("button", { name: /^Remove domain / }) }).filter({ has: page.getByRole("button", { name: /^Check DNS records / }) }).first();
		const edit = row.getByRole("link", { name: /^Edit domain / });
		const remove = row.getByRole("button", { name: /^Remove domain / });
		const check = row.getByRole("button", { name: /^Check DNS records \(SPF and DKIM\) of / });
		await expect(edit).toBeVisible();
		await expect(remove).toBeVisible();
		await expect(check).toBeVisible();
		const [e, a, b] = [await edit.boundingBox(), await remove.boundingBox(), await check.boundingBox()];
		expect(Math.abs(e.y - a.y)).toBeLessThan(2);
		expect(Math.abs(a.y - b.y)).toBeLessThan(2);
		expect(a.x).toBeGreaterThan(e.x + e.width - 1);
		expect(b.x).toBeGreaterThan(a.x + a.width - 1);
		const name = await row.getByRole("rowheader").innerText();
		const domain = name.split("\n")[0].trim();
		const posted = page.waitForRequest((request) => new URL(request.url()).pathname === "/ui/domains/dns-refresh" && request.method() === "POST");
		await check.click();
		expect(new URLSearchParams((await posted).postData() ?? "").get("domain")).toBe(domain);
	});
}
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
	// An unchecked or unknown DKIM/SPF state must never be painted as a pass.
	const undetermined = await table.locator(".ui-status").evaluateAll((nodes) => nodes
		.filter((node) => /not checked|not queried|unknown/i.test(node.textContent))
		.map((node) => ({ text: node.textContent.trim(), pass: node.classList.contains("ui-status-success") })));
	expect(undetermined.length).toBeGreaterThan(0);
	expect(undetermined.filter((badge) => badge.pass)).toEqual([]);
});
for (const theme of ["light", "dark"]) {
	test(`the icon-only row action "Check DNS" is named, has a tooltip and hides its glyph in the ${theme} theme`, async ({ page }) => {
		await page.goto("/ui/domains");
		await setTheme(page, theme);
		const buttons = page.getByRole("button", { name: /^Check DNS records \(SPF and DKIM\) of / });
		expect(await buttons.count()).toBeGreaterThan(0);
		await expect(buttons.first()).toHaveAttribute("title", "Check DNS");
		await expect(buttons.first().locator(".material-icons")).toHaveAttribute("aria-hidden", "true");
		const result = await new AxeBuilder({ page }).withRules(["label-content-name-mismatch"]).analyze();
		expect(result.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(" | ")}`)).toEqual([]);
		await resetTheme(page);
	});
}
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
