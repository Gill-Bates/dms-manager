//
// tests/layout/browser/forms.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Forms, tables and status displays (Requirements 31.2, 49.6, 33.4): every control has a name, every table a
// caption, a refused input is announced, and no value shows a state it does not have.
import { brokenReferences } from "./a11y-measure.mjs";
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, cspViolations, overflowsHorizontally, TEXT, watchCsp } from "./support.mjs";
// The spec changes server state (accounts, queue, sources, stored layout); each test starts from the server baseline.
test.use({ pristine: true });

const NAME_WAIT_MS = 1000;

test.use({ viewport: { width: 1280, height: 900 } });

const FORM_VIEWS = ["/ui/domains", "/ui/domains/example.net", "/ui/mailboxes", "/ui/aliases", "/ui/aliases/new", "/ui/logs", "/ui/administration"];

const CONTROLS = "main input:not([type=hidden]), main select, main textarea, main button";

/** Controls of the page, hidden ones included, whose name does not resolve through valid references; runs in the browser. */
function controlsWithoutResolvableName() {
	const text = (id) => document.getElementById(id)?.textContent.trim() ?? "";
	const unnamed = [];
	for (const control of document.querySelectorAll("main input:not([type=hidden]), main select, main textarea, main button")) {
		const labelledBy = (control.getAttribute("aria-labelledby") ?? "").split(/\s+/).filter(Boolean).map(text).join("");
		const labels = [...(control.labels ?? [])].map((label) => label.textContent.trim()).join("");
		const named = control.getAttribute("aria-label")?.trim() || labelledBy || labels || control.textContent.trim();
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
	test(`${href}: controls have accessible names, ARIA references resolve and tables have structure`, async ({ page }) => {
		await page.goto(href);
		await expect(page.locator("main#main-content")).toBeVisible();
		// The computed accessible name of every rendered control; hidden controls are covered by the structural check below.
		const controls = page.locator(CONTROLS).locator("visible=true");
		const count = await controls.count();
		expect(count, "no rendered control found").toBeGreaterThan(0);
		for (let index = 0; index < count; index += 1) {
			await expect.soft(controls.nth(index), `control ${index}`).toHaveAccessibleName(/\S/, { timeout: NAME_WAIT_MS });
		}
		expect(await page.evaluate(controlsWithoutResolvableName)).toEqual([]);
		expect(await page.evaluate(brokenReferences)).toEqual([]);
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
	await page.locator("#mailbox-create").getByRole("button", { name: "Stage changes", exact: true }).click();
	await expect(page.locator("#mailbox-address-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#create-local-part")).toBeFocused();

	await page.locator("#create-local-part").fill("account");
	await page.locator("#create-domain-trigger").click();
	await page.getByRole("option", { name: "example.org" }).click();
	await page.locator("#create-password").fill("A-sufficiently-long-password-1");
	await page.getByRole("tab", { name: "Mailbox settings" }).click();
	await page.locator("#create-quota_mib").fill("-1");
	await page.getByRole("tab", { name: "Address" }).click();
	await page.locator("#mailbox-create").getByRole("button", { name: "Stage changes", exact: true }).click();
	await expect(page.locator("#mailbox-settings-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#create-quota_mib")).toBeFocused();

	await page.goto("/ui/aliases/new");
	await page.getByRole("tab", { name: "Recipients" }).click();
	await page.locator("#alias-create").getByRole("button", { name: "Stage changes", exact: true }).click();
	await expect(page.locator("#alias-address-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#alias-local-part")).toBeFocused();
	await page.locator("#alias-local-part").fill("info");
	await page.locator("#alias-domain-trigger").click();
	await page.getByRole("option", { name: "example.org" }).click();
	await page.getByRole("tab", { name: "Recipients" }).click();
	await page.locator("#alias-create").getByRole("button", { name: "Stage changes", exact: true }).click();
	await expect(page.locator("#alias-recipients-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#alias-targets")).toBeFocused();
});

test("restoring a nested tab deep link keeps the selected child in the URL after transitions", async ({ page }) => {
	await page.goto("/ui/administration#admin-user-create");
	await expect(page.locator("#admin-users-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#admin-user-create-tab")).toHaveAttribute("aria-selected", "true");
	await expect.poll(() => page.evaluate(() => window.location.hash)).toBe("#admin-user-create");
});

test("a required field in a hidden tab opens its tab when submitting from the first tab", async ({ page }) => {
	await page.goto("/ui/mailboxes/new");
	await page.locator("#create-local-part").fill("account");
	await page.locator("#create-domain-trigger").click();
	await page.getByRole("option", { name: "example.org" }).click();
	await page.locator("#create-password").fill("A-sufficiently-long-password-1");
	await page.getByRole("tab", { name: "Mailbox settings" }).click();
	await page.locator("#create-quota_mib").fill("-1");
	await page.getByRole("tab", { name: "Address" }).click();
	await expect(page.locator("#mailbox-address-tab")).toHaveAttribute("aria-selected", "true");
	await page.locator("#mailbox-create").getByRole("button", { name: "Stage changes", exact: true }).click();
	await expect(page.locator("#mailbox-settings-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#create-quota_mib")).toBeFocused();

	await page.goto("/ui/aliases/new");
	await page.locator("#alias-local-part").fill("info");
	await page.locator("#alias-domain-trigger").click();
	await page.getByRole("option", { name: "example.org" }).click();
	await expect(page.locator("#alias-address-tab")).toHaveAttribute("aria-selected", "true");
	await page.locator("#alias-create").getByRole("button", { name: "Stage changes", exact: true }).click();
	await expect(page.locator("#alias-recipients-tab")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#alias-targets")).toBeFocused();
});

test("a refused input is announced as an error toast and the form keeps its place", async ({ page, allow }) => {
	allow.status(422, "/ui/mailboxes/create");
	await page.goto("/ui/mailboxes/new");
	await page.locator("#create-local-part").fill("no,address");
	await page.locator("#create-domain-trigger").click();
	await page.getByRole("option", { name: "example.org" }).click();
	await page.locator("#create-password").fill("A-sufficiently-long-password-1");
	await page.locator("#mailbox-create").getByRole("button", { name: "Stage changes", exact: true }).click();
	const toast = page.locator("[data-toast-alert] .ui-notification-error");
	await expect(toast).toBeVisible();
	await expect(toast).toContainText(TEXT.refused);
	await expect(page.locator("main")).not.toContainText(TEXT.refused);
	await page.getByRole("tab", { name: "Address" }).click();
	await expect(page.locator("#create-local-part")).toBeVisible();
	await expect(page.locator("#create-local-part")).toHaveValue("no,address");
	await expect(page.locator("#pending-changes .notification-badge")).toHaveCount(0);
});

test("a refused domain is bound to its field until the field is corrected", async ({ page, allow }) => {
	allow.status(422, "/ui/domains/add");
	await page.goto("/ui/domains");
	await page.getByRole("tab", { name: "Domains", exact: true }).click();
	await page.locator("#domain-add-open").click();
	const form = page.locator("#domain-add");
	const field = form.locator("#add-domain");
	await field.fill("not a domain");
	await form.locator("#domain-postmaster-password").fill("A-sufficiently-long-password-1");
	await form.getByRole("button", { name: "Stage changes", exact: true }).click();
	const error = form.locator("[data-form-error] .ui-notification-error");
	await expect(error).toBeVisible();
	await expect(field).toHaveAttribute("aria-invalid", "true");
	const described = await field.getAttribute("aria-describedby");
	expect(described.split(" ")).toContain(await error.getAttribute("id"));
	await field.pressSequentially("x");
	await expect(field).not.toHaveAttribute("aria-invalid");
	await expect(error).toHaveCount(0);
});
test("creating a domain with a generated password stages the domain and its postmaster", async ({ page }) => {
	await watchCsp(page);
	await page.goto("/ui/domains");
	await page.getByRole("tab", { name: "Domains", exact: true }).click();
	await page.locator("#domain-add-open").click();
	const form = page.locator("#domain-add");
	const secret = form.locator("#domain-postmaster-password");
	await form.locator("#add-domain").fill("browser.example.net");
	// A generated value must reach the form reactions like a typed one: one input and one change event.
	await secret.evaluate((element) => {
		element.dataset.events = "";
		for (const type of ["input", "change"]) element.addEventListener(type, () => { element.dataset.events += `${type} `; });
	});
	await form.getByRole("button", { name: "Generate password" }).click();
	await expect(secret).toHaveValue(/^(?=.*[A-Za-z])(?=.*[0-9])(?=.*[^A-Za-z0-9]).{16}$/);
	await expect(secret).toHaveAttribute("data-events", "input change ");
	await form.getByRole("button", { name: "Show password" }).click();
	await expect(secret).toHaveAttribute("type", "text");
	await form.locator('button[type="submit"]').click();
	await expect(page.locator("[data-toast-status] .ui-notification-success")).toContainText("postmaster@browser.example.net");
	await expect(page.locator("main .ui-notification-success")).toHaveCount(0);
	// The success answer swaps #view-body: the dialog is gone and the reopened form is empty and works again.
	await expect(page.locator("#domain-add-dialog")).not.toBeVisible();
	await expect(page.locator("#domain-add-open")).toBeFocused();
	await page.locator("#domain-add-open").click();
	await expect(secret).toHaveValue("");
	await form.getByRole("button", { name: "Generate password" }).click();
	await expect(secret).toHaveValue(/^(?=.*[A-Za-z])(?=.*[0-9])(?=.*[^A-Za-z0-9]).{16}$/);
	expect(await cspViolations(page)).toEqual([]);

	await page.goto("/ui/changes");
	const cart = page.locator("#changes-cart");
	await expect(cart).toContainText("Create domain browser.example.net with its postmaster mailbox");
	await expect(cart).toContainText("Postmaster mailbox");
	// Removed, because the changes spec expects to start without staged changes.
	await page.locator('[data-dialog-open^="discard-change-set-"]').click();
	await page.locator('dialog[id^="discard-change-set-"]').getByRole("button", { name: "Remove all" }).click();
	await expect(page.locator("#pending-changes .notification-badge")).toHaveCount(0);
});

test("a value that cannot be shown carries its state and no number", async ({ page, request }) => {
	await page.goto("/ui/mailboxes");
	// An unreadable usage reads "n/a" on screen; the state word stays in the cell for assistive technology.
	const unreadable = page.locator("main tbody td").filter({ hasText: /^n\/a \(Unknown: / }).first();
	await expect(unreadable.getByText("n/a", { exact: true })).toBeVisible();
	await expect(unreadable.locator(".u-visually-hidden")).toContainText(TEXT.unknown);
	try {
		const response = await request.post(`${CONTROL_URL}/external/queue?mode=unreadable`);
		expect(response.ok()).toBe(true);
		await page.goto("/ui/queue");
		await expect(page.locator("[data-queue-state]")).toHaveAttribute("data-queue-state", "unknown");
		await expect(page.locator("[data-queue-value]")).toHaveText(["n/a", "n/a", "n/a", "n/a"]);
	} finally {
		const response = await request.post(`${CONTROL_URL}/external/queue?counts=0,0,0,0`);
		expect(response.ok()).toBe(true);
	}
});


async function openDomainDialog(page) {
	await page.goto("/ui/domains");
	await page.getByRole("tab", { name: "Domains", exact: true }).click();
	await page.locator("#domain-add-open").click();
	return page.locator("#domain-add");
}
const RECT_TOLERANCE_PX = 1;
const ROW_TOLERANCE_PX = 2;
/** Boxes of the new-password field, its buttons and a plain text field of the same form; runs in the browser. */
function passwordGeometry([inputId, neighbourId]) {
	const box = (element) => {
		const { left, right, top, bottom, width } = element.getBoundingClientRect();
		return { left, right, top, bottom, width };
	};
	const input = document.getElementById(inputId);
	const group = input.closest(".ui-input-group");
	const dialog = input.closest("dialog");
	return {
		input: box(input),
		group: group ? box(group) : null,
		neighbour: box(document.getElementById(neighbourId)),
		toggle: box(group.querySelector("[data-password-toggle]")),
		generate: box(group.querySelector("[data-password-generate]")),
		padding: [...["Top", "Right", "Bottom", "Left"]].map((side) => Number.parseFloat(getComputedStyle(input)[`padding${side}`])),
		dialogOverflow: dialog.scrollWidth - dialog.clientWidth,
	};
}
// DMS-FORM-004: the input and its icon buttons are one joined row; the buttons sit behind the input and never over it.
for (const width of [1280, 375, 320]) {
	test(`${width}px: a new-password group fills the width of its neighbour, Show/Hide and Generate sit behind the input and nothing overflows`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		const form = await openDomainDialog(page);
		await expect(form.locator("#domain-postmaster-password")).toBeVisible();
		await expect(form.getByRole("button", { name: "Generate password", exact: true })).toBeVisible();
		const measure = () => page.evaluate(passwordGeometry, ["domain-postmaster-password", "add-domain"]);
		// The dialog animates in; each read is polled until its own geometry has settled.
		await expect.poll(async () => {
			const { group, neighbour } = await measure();
			return Math.max(Math.abs(group.left - neighbour.left), Math.abs(group.right - neighbour.right));
		}, { message: "the group fills the neighbour's width" }).toBeLessThanOrEqual(RECT_TOLERANCE_PX);
		await expect.poll(async () => {
			const { input, toggle, generate } = await measure();
			const behind = (button) => button.left >= input.right - RECT_TOLERANCE_PX && Math.abs(button.top - input.top) <= ROW_TOLERANCE_PX && Math.abs(button.bottom - input.bottom) <= ROW_TOLERANCE_PX;
			return behind(toggle) && behind(generate) && generate.left >= toggle.right - RECT_TOLERANCE_PX;
		}, { message: "Show/Hide then Generate behind the input in one row" }).toBe(true);
		const { input, group, padding, dialogOverflow } = await measure();
		expect(padding[1], "no padding reserved for an overlaid button").toBe(padding[3]);
		expect(input.left, "input starts at the group").toBeGreaterThanOrEqual(group.left - RECT_TOLERANCE_PX);
		expect(group.right, "group inside the viewport").toBeLessThanOrEqual(width);
		expect(dialogOverflow, "dialog does not scroll sideways").toBeLessThanOrEqual(0);
		expect(await overflowsHorizontally(page)).toBe(false);
	});
}
test("Generate is an icon button, Copy appears in the group after a generated password and goes again on an edit, and focus never falls with it", async ({ page }) => {
	const form = await openDomainDialog(page);
	const input = form.locator("#domain-postmaster-password");
	const generate = form.getByRole("button", { name: "Generate password", exact: true });
	const copy = form.getByRole("button", { name: "Copy to clipboard", exact: true });
	await expect(generate).toBeVisible();
	await expect(generate.locator(".material-icons")).toHaveText("autorenew");
	await expect(copy).toBeHidden();
	await generate.click();
	await expect(copy).toBeVisible();
	const [inputBox, copyBox] = await Promise.all([input.boundingBox(), copy.boundingBox()]);
	expect(copyBox.x, "Copy sits behind the input").toBeGreaterThan(inputBox.x + inputBox.width - RECT_TOLERANCE_PX);
	expect(Math.abs(copyBox.y - inputBox.y), "same row").toBeLessThanOrEqual(ROW_TOLERANCE_PX);
	await input.pressSequentially("x");
	await expect(copy).toBeHidden();
	await generate.click();
	await expect(copy).toBeVisible();
	await copy.focus();
	await expect(copy).toBeFocused();
	// A reset hides Copy while it holds focus; focus moves to Generate instead of the page.
	await form.evaluate((element) => element.reset());
	await expect(copy).toBeHidden();
	await expect(generate).toBeFocused();
	await form.getByRole("button", { name: "Show password" }).click();
	await expect(form.getByRole("button", { name: "Hide password" })).toHaveAttribute("aria-pressed", "true");
	await expect(input).toHaveAttribute("type", "text");
});
test("the copy button copies the generated password while it is hidden and announces it", async ({ page, context, browserName }) => {
	if (browserName === "chromium") {
		await context.grantPermissions(["clipboard-read", "clipboard-write"]);
	}
	const form = await openDomainDialog(page);
	const input = form.locator("#domain-postmaster-password");
	const status = form.locator("[data-password-status]");
	await form.getByRole("button", { name: "Generate password", exact: true }).click();
	const secret = await input.inputValue();
	await form.getByRole("button", { name: "Copy to clipboard", exact: true }).click();
	await expect(status).toHaveText("Password copied.");
	await expect(input).toHaveAttribute("type", "password");
	if (browserName === "chromium") {
		expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(secret);
	} else {
		// Only Chromium can grant clipboard-read; the other engines assert the announcement of a successful write.
		test.info().annotations.push({ type: "clipboard", description: `${browserName}: clipboard content not read back` });
	}
});
test("fields for a current or confirming password have a toggle but no Copy, Generate or requirements", async ({ page }) => {
	await page.goto("/ui/administration");
	const secrets = page.locator('[data-password-field="current"], [data-password-field="confirm"]');
	expect(await secrets.count()).toBeGreaterThan(0);
	for (const field of await secrets.all()) {
		await expect(field.locator("[data-password-toggle]")).toHaveCount(1);
		await expect(field.locator("[data-password-copy], [data-password-generate], [data-password-requirements]")).toHaveCount(0);
	}
	// Every password field is one joined group: the input and its Show/Hide toggle share a row.
	const passwords = page.locator('input[autocomplete="current-password"]');
	expect(await passwords.count()).toBeGreaterThan(0);
	for (const input of await passwords.all()) {
		const id = await input.getAttribute("id");
		await expect(input.locator("xpath=ancestor::*[contains(@class, 'ui-input-group')][1]").locator(`[data-password-toggle="${id}"]`), `${id}: toggle in its own group`).toHaveCount(1);
	}
});
const CHEVRON_MIN_EDGE_PX = 10;
const CHEVRON_MIN_PADDING_PX = 32;
test("a single-value select draws its chevron clear of the right edge and keeps its text out from under it", async ({ page }) => {
	const targets = [["/ui/logs", "#log-event"], ["/ui/logs", "#log-range"], ["/ui/administration", "#user-role"]];
	for (const width of [1280, 375]) {
		await page.setViewportSize({ width, height: 900 });
		for (const [href, selector] of targets) {
			await page.goto(href);
			const measured = await page.locator(selector).evaluate((select) => {
				const style = getComputedStyle(select);
				// Computed background-position-x is a list such as "calc(100% - 28px), calc(100% - 12px)".
				const edges = style.backgroundPositionX.split(",").map((part) => Number(/-\s*([\d.]+)px/.exec(part)?.[1]));
				return {
					appearance: style.appearance,
					padding: Number.parseFloat(style.paddingRight),
					nearestEdge: Math.min(...edges),
					layers: edges.length,
					repeat: style.backgroundRepeat,
					overflow: select.scrollWidth - select.clientWidth,
				};
			});
			const label = `${width}px ${selector}`;
			expect(measured.appearance, `${label}: native arrow replaced`).toBe("none");
			expect(measured.layers, `${label}: chevron drawn`).toBe(2);
			expect(measured.nearestEdge, `${label}: chevron distance from the edge`).toBeGreaterThanOrEqual(CHEVRON_MIN_EDGE_PX);
			expect(measured.padding, `${label}: text clears the chevron`).toBeGreaterThanOrEqual(CHEVRON_MIN_PADDING_PX);
			expect(measured.repeat, `${label}: no repeat`).toMatch(/^no-repeat(, no-repeat)?$/);
			expect(measured.overflow, `${label}: no clipping`).toBeLessThanOrEqual(0);
		}
	}
});
