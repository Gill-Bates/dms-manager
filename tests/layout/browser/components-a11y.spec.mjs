//
// tests/layout/browser/components-a11y.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The computed accessible name, role and state of the shared components on the real pages (DMS-A11Y, DMS-MODAL, DMS-TABS):
// found through role locators only, so a markup change that keeps the semantics keeps the test green.
// Control names across all views are in forms.spec.mjs; the macro markup itself is in tests/layout/test_macros.py.
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, layoutIssues, overflowsHorizontally, resetTheme, setTheme, signIn } from "./support.mjs";
// Rechecks store results in the shared simulated DNS cache; the reset before each case hides them from the next one.
test.use({ viewport: { width: 1280, height: 900 }, pristine: true });
const TITLE = "Create domain";
const TABS = ["Domains", "DKIM", "SPF", "DMARC"];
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
test.describe("mobile tabs", () => {
	test.use({ viewport: { width: 320, height: 900 } });
	test("keyboard tab navigation keeps the selected tab visible without page overflow", async ({ page }) => {
		await page.goto("/ui/domains");
		const tablist = page.getByRole("tablist", { name: "Domain management" });
		const tabs = tablist.getByRole("tab");
		await tabs.first().focus();
		for (const name of TABS.slice(1)) {
			await page.keyboard.press("ArrowRight");
			const selected = tablist.getByRole("tab", { name, exact: true });
			await expect(selected).toBeFocused();
			await expect(selected).toHaveAttribute("aria-selected", "true");
			await expect(page.getByRole("tabpanel", { name, exact: true })).toBeVisible();
			await expect.poll(async () => selected.evaluate((tab) => {
				const stripElement = tab.closest("[role=tablist]");
				const strip = stripElement.getBoundingClientRect();
				const box = tab.getBoundingClientRect();
				const style = getComputedStyle(tab);
				const ring = style.outlineStyle === "none" ? 0 : Number.parseFloat(style.outlineWidth) + Number.parseFloat(style.outlineOffset);
				const left = strip.left + stripElement.clientLeft;
				const right = left + stripElement.clientWidth;
				const visible = box.left - ring >= left && box.right + ring <= right;
				return `${visible ? "visible" : "clipped"} box=${box.left.toFixed(2)}..${box.right.toFixed(2)} scrollport=${left.toFixed(2)}..${right.toFixed(2)} ring=${ring} scroll=${stripElement.scrollLeft.toFixed(2)}/${stripElement.scrollWidth}/${stripElement.clientWidth}`;
			})).toMatch(/^visible /);
		}
		const pageWidth = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
		expect(pageWidth).toBeLessThanOrEqual(0);
	});
});
test("the arrow keys move between the DKIM, SPF and DMARC tabs in both directions and show only the selected panel", async ({ page }) => {
	await page.goto("/ui/domains");
	const tablist = page.getByRole("tablist", { name: "Domain management" });
	const tab = (name) => tablist.getByRole("tab", { name, exact: true });
	await tab("DKIM").click();
	await expect(page.getByRole("tabpanel", { name: "DKIM", exact: true })).toBeVisible();
	let current = "DKIM";
	for (const [key, name] of [["ArrowRight", "SPF"], ["ArrowRight", "DMARC"], ["ArrowLeft", "SPF"], ["ArrowLeft", "DKIM"]]) {
		await page.keyboard.press(key);
		await expect(tab(name)).toBeFocused();
		await expect(tab(name)).toHaveAttribute("aria-selected", "true");
		await expect(tab(current)).toHaveAttribute("aria-selected", "false");
		await expect(page.getByRole("tabpanel")).toHaveCount(1);
		await expect(page.getByRole("tabpanel", { name, exact: true })).toBeVisible();
		current = name;
	}
});
test("the DKIM tab evaluates the key itself, fills the domain and keeps the generator behind an explicit choice while DNS is unknown", async ({ page, allow }) => {
	allow.status(422, "/ui/domains/dkim-generate");
	await page.goto("/ui/domains");
	await page.getByRole("tablist", { name: "Domain management" }).getByRole("tab", { name: "DKIM", exact: true }).click();
	const panel = page.getByRole("tabpanel", { name: "DKIM", exact: true });
	// The server preselects a managed domain; changing it reloads the tab for the chosen domain.
	// Firefox crashes the page when an option locator is evaluated, so the options are read from the select itself.
	const domain = panel.getByRole("combobox", { name: "Domain" });
	const first = await domain.inputValue();
	expect(first).not.toBe("");
	// The record name sits in the "Record details" disclosure, which is closed on every load of the tab.
	const details = panel.locator("details[data-dkim-details]");
	await expect(details).not.toHaveAttribute("open", "");
	await expect(panel.getByText(`mail._domainkey.${first}`, { exact: true })).toBeHidden();
	await details.getByText("Record details", { exact: true }).click();
	await expect(panel.getByText(`mail._domainkey.${first}`, { exact: true })).toBeVisible();
	const other = (await domain.evaluate((select) => [...select.options].map((option) => option.value))).find((value) => value !== first);
	await domain.selectOption(other);
	await expect(panel.getByRole("combobox", { name: "Domain" })).toHaveValue(other);
	await details.getByText("Record details", { exact: true }).click();
	await expect(panel.getByText(`mail._domainkey.${other}`, { exact: true })).toBeVisible();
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
	await page.goto("/ui/domains");
	await page.getByRole("tablist", { name: "Domain management" }).getByRole("tab", { name: "DKIM", exact: true }).click();
	const panel = page.getByRole("tabpanel", { name: "DKIM", exact: true });
	await panel.getByRole("combobox", { name: "Domain" }).selectOption("example.net");
	await expect(panel.locator("#dkim-panel")).toHaveAttribute("data-dkim-state", "unknown");
	return page.getByRole("tabpanel", { name: "DKIM", exact: true });
};
// A key prepared with the manager's own generator but not yet published; the hook stages it for example.net.
test.describe("DKIM with a prepared key", () => {
	test.beforeEach(async ({ request }) => {
		expect((await request.post(`${CONTROL_URL}/external/dkim?mode=prepared&domain=example.net`)).ok()).toBe(true);
	});
	test.afterEach(async ({ request }) => {
		await request.post(`${CONTROL_URL}/external/dkim?mode=none`);
	});
	test("the tab states the key as prepared, names its length, says the origin is unproven and offers the record to publish", async ({ page }) => {
		const panel = await dkimTab(page);
		await expect(panel.locator("[data-dkim-prepared]")).toHaveText("Key prepared, not yet published in DNS.");
		await expect(panel.locator("[data-dkim-local-key]")).toContainText(/Prepared key: .*bits/);
		await expect(panel.locator("[data-dkim-origin]")).toHaveAttribute("data-dkim-origin", "unproven");
		await expect(panel.locator("[data-dkim-origin]")).toContainText("Origin not proven");
		await expect(panel.getByText("does not sign mail")).toBeVisible();
		await expect(panel.getByRole("button", { name: "Check again" })).toBeVisible();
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
	await operator.goto("/ui/domains");
	await operator.getByRole("tablist", { name: "Domain management" }).getByRole("tab", { name: "DKIM", exact: true }).click();
	const panel = operator.getByRole("tabpanel", { name: "DKIM", exact: true });
	await panel.getByRole("combobox", { name: "Domain" }).selectOption("example.net");
	await expect(panel.locator("[data-dkim-generator-denied]")).toContainText("Only an Administrator can generate a DKIM key.");
	await expect(panel.locator("[data-dkim-generator-disclosure], form[aria-label='Generate DKIM key']")).toHaveCount(0);
});
test("the Record details disclosure of the DKIM tab opens and closes by keyboard", async ({ page }) => {
	await page.goto("/ui/domains");
	await page.getByRole("tablist", { name: "Domain management" }).getByRole("tab", { name: "DKIM", exact: true }).click();
	const panel = page.getByRole("tabpanel", { name: "DKIM", exact: true });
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
	await page.goto("/ui/domains");
	await page.getByRole("tablist", { name: "Domain management" }).getByRole("tab", { name: "DKIM", exact: true }).click();
	const panel = page.getByRole("tabpanel", { name: "DKIM", exact: true });
	await expect(panel.locator("#dkim-panel")).toHaveAttribute("data-dkim-state", "unknown");
	await expect(panel.locator("#dkim-panel")).not.toHaveAttribute("hx-get", /.*/);
	await page.evaluate(() => { window.__sameDocument = true; });
	const swapped = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui/domains/dkim-recheck" && response.request().method() === "POST");
	await panel.getByRole("button", { name: "Check again" }).click();
	expect((await swapped).ok()).toBe(true);
	// The simulated resolver answers the recheck, so the state after the swap is not the load state.
	await expect(page.getByRole("tabpanel", { name: "DKIM", exact: true }).locator("[data-dkim-result]")).toBeVisible();
	await expect(page.locator("#dkim-panel")).not.toHaveAttribute("hx-get", /.*/);
	expect(await page.evaluate(() => window.__sameDocument), "the page was reloaded").toBe(true);
});
for (const theme of ["light", "dark"]) {
	for (const width of [320, 375, 1280]) {
		test(`the DKIM tab fits a ${width}px viewport without horizontal overflow in the ${theme} theme`, async ({ page }) => {
			await page.setViewportSize({ width, height: 800 });
			await page.goto("/ui/domains");
			await setTheme(page, theme);
			try {
				await page.getByRole("tablist", { name: "Domain management" }).getByRole("tab", { name: "DKIM", exact: true }).click();
				const panel = page.getByRole("tabpanel", { name: "DKIM", exact: true });
				await panel.locator("details[data-dkim-details] summary").click();
				await expect(panel.locator("details[data-dkim-details]")).toHaveAttribute("open", "");
				expect(await overflowsHorizontally(page)).toBe(false);
			} finally {
				await resetTheme(page);
			}
		});
	}
}
test("the SPF tab evaluates the record itself, fills the domain and keeps the builder behind an explicit choice while DNS is unknown", async ({ page }) => {
	await page.goto("/ui/domains");
	await page.getByRole("tablist", { name: "Domain management" }).getByRole("tab", { name: "SPF", exact: true }).click();
	const panel = page.getByRole("tabpanel", { name: "SPF", exact: true });
	// The server preselects a managed domain; changing it reloads the tab for the chosen domain.
	// Firefox crashes the page when an option locator is evaluated, so the options are read from the select itself.
	const domain = panel.getByRole("combobox", { name: "Domain" });
	const first = await domain.inputValue();
	expect(first).not.toBe("");
	const other = (await domain.evaluate((select) => [...select.options].map((option) => option.value))).find((value) => value !== first);
	await domain.selectOption(other);
	await expect(panel.getByRole("combobox", { name: "Domain" })).toHaveValue(other);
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
	await page.goto("/ui/domains");
	await page.getByRole("tablist", { name: "Domain management" }).getByRole("tab", { name: "DMARC", exact: true }).click();
	return page.getByRole("tabpanel", { name: "DMARC", exact: true });
};
// The shared simulated DNS cache survives across tests, so the load state is Unknown or Correct and the summary follows it.
const DMARC_SUMMARY = { unknown: "Show a suggested record anyway", correct: "Show the monitoring start record" };
test("the DMARC tab fills its domain, names the state and offers the suggestion behind a disclosure", async ({ page }) => {
	const panel = await dmarcTab(page);
	const domain = panel.getByRole("combobox", { name: "Domain" });
	const chosen = await domain.inputValue();
	expect(chosen).not.toBe("");
	await expect(panel.getByRole("heading", { level: 2, name: "DMARC" })).toBeVisible();
	await expect(panel.locator("dl.key-value dd").first()).toHaveText(`_dmarc.${chosen}`);
	const state = await panel.locator("#dmarc-panel").getAttribute("data-dmarc-state");
	expect(Object.keys(DMARC_SUMMARY)).toContain(state);
	await expect(panel.locator("[data-dmarc-result]")).toContainText(state === "unknown" ? "Unknown" : "Correct");
	const disclosure = panel.locator("details[data-dmarc-suggestion-disclosure]");
	await expect(disclosure.locator("summary")).toHaveText(DMARC_SUMMARY[state]);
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
	const result = page.getByRole("tabpanel", { name: "DMARC", exact: true });
	await expect(result.locator("#dmarc-panel")).toHaveAttribute("data-dmarc-state", "correct");
	await expect(result.locator("[data-dmarc-published]")).toContainText("v=DMARC1");
	await expect(result.locator("details[data-dmarc-suggestion-disclosure] summary")).toHaveText(DMARC_SUMMARY.correct);
	await expect(result.locator("#dmarc-panel")).not.toHaveAttribute("hx-get", /.*/);
	expect(await page.evaluate(() => window.__sameDocument), "the page was reloaded").toBe(true);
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
	test("the DMARC tab keeps the manual copy hint, hides the copy buttons and leaves the fields selectable", async ({ page }) => {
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
		test(`the DMARC tab with its suggestion open fits a ${width}px viewport without horizontal overflow in the ${theme} theme`, async ({ page }) => {
			await page.setViewportSize({ width, height: 800 });
			await page.goto("/ui/domains");
			await setTheme(page, theme);
			try {
				await page.getByRole("tablist", { name: "Domain management" }).getByRole("tab", { name: "DMARC", exact: true }).click();
				const panel = page.getByRole("tabpanel", { name: "DMARC", exact: true });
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
// The disclosure appears after a DNS check; the last row keeps the other tests' Unknown domains untouched.
const checkLastDomain = async (page) => {
	const row = page.getByRole("table", { name: "Managed domains" }).getByRole("row").filter({ has: page.getByRole("button", { name: /^Check DNS records / }) }).last();
	const domain = (await row.getByRole("rowheader").innerText()).split("\n")[0].trim();
	const posted = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui/domains/dns-refresh" && response.request().method() === "POST");
	await row.getByRole("button", { name: /^Check DNS records / }).click();
	expect((await posted).ok()).toBe(true);
	return domain;
};
test("the Domains list has no Change column and names its refresh action with the refresh icon", async ({ page }) => {
	await page.goto("/ui/domains");
	const table = page.getByRole("table", { name: "Managed domains" });
	await expect(table.getByRole("columnheader")).toHaveText(["Domain", "DNS", "DKIM", "SPF", "TLS", "Actions"]);
	await expect(table.getByRole("button", { name: /^Check DNS records / }).first().locator(".material-icons")).toHaveText("refresh");
});
for (const width of [320, 375, 1280]) {
	test(`the DNS findings disclosure of the Domains list opens by keyboard without overflow at ${width}px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		await page.goto("/ui/domains");
		const domain = await checkLastDomain(page);
		const disclosure = page.locator("details[data-dns-warnings]");
		const summary = disclosure.locator("summary");
		await expect(summary).toHaveText(new RegExp(`^DNS details for ${domain}, \\d+ findings?$`));
		await expect(disclosure).not.toHaveAttribute("open", "");
		await expect(disclosure.locator("li").first()).toBeHidden();
		await summary.focus();
		await page.keyboard.press("Enter");
		await expect(disclosure).toHaveAttribute("open", "");
		await expect(disclosure.locator("li").first()).toBeVisible();
		expect(await overflowsHorizontally(page)).toBe(false);
		expect((await layoutIssues(page, { root: "main", label: `Domains findings ${width}px` })).lines).toEqual([]);
		await page.keyboard.press("Space");
		await expect(disclosure).not.toHaveAttribute("open", "");
		await expect(summary).toBeFocused();
	});
}
test.describe("touch", () => {
	test.use({ viewport: { width: 375, height: 812 }, hasTouch: true });
	test("the DNS findings disclosure opens and closes by tap", async ({ page }) => {
		await page.goto("/ui/domains");
		await checkLastDomain(page);
		const disclosure = page.locator("details[data-dns-warnings]");
		await disclosure.locator("summary").tap();
		await expect(disclosure).toHaveAttribute("open", "");
		await expect(disclosure.locator("li").first()).toBeVisible();
		await disclosure.locator("summary").tap();
		await expect(disclosure).not.toHaveAttribute("open", "");
	});
});
// The row actions of the Domains list stay on one line in the Actions cell; the table scrolls inside its container on a phone.
for (const width of [1280, 375]) {
	test(`the row actions of a managed domain share one line at ${width}px and Check DNS posts its own domain`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		await page.goto("/ui/domains");
		const row = page.getByRole("table", { name: "Managed domains" }).getByRole("row").filter({ has: page.getByRole("button", { name: /^Remove domain / }) }).filter({ has: page.getByRole("button", { name: /^Check DNS records / }) }).first();
		const remove = row.getByRole("button", { name: /^Remove domain / });
		const check = row.getByRole("button", { name: /^Check DNS records \(SPF and DKIM\) of / });
		await expect(remove).toBeVisible();
		await expect(check).toBeVisible();
		const [a, b] = [await remove.boundingBox(), await check.boundingBox()];
		expect(Math.abs(a.y - b.y)).toBeLessThan(2);
		expect(b.x).toBeGreaterThan(a.x + a.width - 1);
		const name = await row.getByRole("rowheader").innerText();
		expect(await check.evaluate((button) => new FormData(button.form).get("domain"))).toBe(name.split("\n")[0].trim());
		expect(await check.evaluate((button) => button.form?.getAttribute("hx-post"))).toBe("/ui/domains/dns-refresh");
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
