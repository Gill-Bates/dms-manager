//
// tests/layout/browser/changes.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The Changes view against the simulated adapter: stage, count, cart, review, one confirmation, and deviations of the mail server
// with their decisions (Requirements 33.9, 32.13, 49). Each scenario starts from the server baseline.
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, layoutIssues, overflowsHorizontally, resetTheme, setTheme, settled, signIn, unsafeHeaders, visit } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });
test.use({ pristine: true });

// A scenario walks through up to twenty page loads and two applies; the default 30 s is for one view.
const SCENARIO_TIMEOUT_MS = 90_000;
const NEW_ADDRESS = "new@example.org";
const NEW_DOMAIN = "cart.example.net";
const NEW_LOGIN = "a-sufficiently-long-password-1";
const DRIFT_ADDRESS = "anna@example.org";
const KEPT_ADDRESS = "bert@example.org";
const EXTERNAL_QUOTA_BYTES = 7340032;
// Local parts at the 64 character limit: the longest address the cart has to wrap.
const LONG_LOCAL = "wrap-long-local-part-in-the-cart-and-not-in-the-page-sideways-ok";
// Alias targets must be existing mailboxes of the browser server, or staging refuses them.
const ALIAS_TARGET = "anna@example.org";
const CART_ALIAS = "cart-alias@example.org";
const SECOND_ALIAS = "second-apply@example.org";
const ALIAS_COUNT = 20;
const CART_COLUMNS = ["Change", "Before", "After", "Action"];
const BADGE = "#pending-changes .notification-badge";
const COUNT = /^[1-9]\d*$/;
const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function externalQuota(request, address) {
	const answer = await request.post(`${CONTROL_URL}/external/quota?address=${address}&bytes=${EXTERNAL_QUOTA_BYTES}`);
	expect(answer.ok()).toBe(true);
}

// The panel and its table wrapper must both fit: either one scrolling sideways hides the Result column.
async function historyOverflow(page) {
	return page.locator("#changes-history").evaluate((panel) => Math.max(panel.scrollWidth - panel.clientWidth, ...[...panel.querySelectorAll(".table-wrap")].map((wrap) => wrap.scrollWidth - wrap.clientWidth)));
}
function rowOf(page, title) {
	return page.locator("main tr", { has: page.locator("th", { hasText: title }) });
}

/** A plain plan is applied by the one click of the cart; no second Apply button exists. */
async function reviewAndApply(page) {
	await settled(page);
	await page.getByRole("button", { name: "Review and apply" }).first().click();
	await expect(page).toHaveURL(/\/ui\/changes$/);
	await expectApplied(page);
	await expect(page.getByRole("button", { name: /^Apply / })).toHaveCount(0);
}
/** Stage the removal of an existing mailbox; its plan keeps the explicit confirmation. */
async function stageRemoval(page, address) {
	await visit(page, "/ui/mailboxes");
	await page.locator("tr", { hasText: address }).locator('button[data-dialog-open="remove-mailbox-dialog"]').click();
	await page.locator("#remove-confirm_address").fill(address);
	await page.locator("dialog#remove-mailbox-dialog").getByRole("button", { name: "Stage removal" }).click();
	await expect(page.locator("dialog#remove-mailbox-dialog")).toBeHidden();
}

/** A fully verified apply answers with a toast only: no result box, and the cart is empty. */
async function expectApplied(page) {
	await expect(page.locator("[data-toast-status] .ui-notification-success", { hasText: /applied and verified/ }).last()).toBeVisible();
	await expect(page.locator("#changes-results section[id^='changes-result-']")).toHaveCount(0);
	await expect(page.locator("#changes-cart")).toContainText("Nothing staged");
	await expect(page.locator("main section.panel")).toHaveCount(1);
	// The answer's live refreshes (bell, progress) finish before the next page load would abort them.
	await settled(page);
}

async function stageMailbox(page) {
	await visit(page, "/ui/mailboxes");
	await page.getByRole("link", { name: "Create mailbox" }).click();
	const [localPart, domain] = NEW_ADDRESS.split("@");
	await page.locator("#create-local-part").fill(localPart);
	await page.locator("#create-domain-trigger").click();
	await page.getByRole("option", { name: domain }).click();
	await page.locator("#create-password").fill(NEW_LOGIN);
	await page.locator("#mailbox-create").getByRole("button", { name: "Stage changes", exact: true }).click();
	await expect(page).toHaveURL(/\/ui\/mailboxes$/);
}

async function stageDomain(page) {
	await visit(page, "/ui/domains");
	await page.getByRole("tab", { name: "Domains", exact: true }).click();
	await page.locator("#domain-add-open").click();
	const form = page.locator("#domain-add");
	await form.locator("#add-domain").fill(NEW_DOMAIN);
	await form.getByRole("button", { name: "Generate" }).click();
	await form.locator('button[type="submit"]').click();
	await expect(page.locator("[data-toast-status] .ui-notification-success")).toContainText(`postmaster@${NEW_DOMAIN}`);
}

const STAGED_TEXT = "change staged.";

/** A staged setting is a one-time answer: a success toast only, never also inline in the page. */
async function expectStagedToast(page) {
	await expect(page.locator("[data-toast-status] .ui-notification-success", { hasText: STAGED_TEXT }).last()).toBeVisible();
	await expect(page.locator("main", { hasText: STAGED_TEXT })).toHaveCount(0);
}

/** Stages alias changes through the form endpoint of the Aliases view; each is one operation of the cart. */
async function stageAliases(page, sources) {
	const badge = page.locator(BADGE);
	const before = await badge.count() ? Number(await badge.textContent()) : 0;
	const headers = await unsafeHeaders(page.context());
	for (const source of sources) {
		const answer = await page.request.post("/ui/aliases/set", { headers, form: { source, kind: "address", targets: ALIAS_TARGET } });
		expect(answer.ok(), `staging ${source}: ${answer.status()} ${await answer.text()}`).toBe(true);
	}
	// The page learns about the change from its live stream; leaving it before the counter refreshed would abort that fragment request.
	await expect(badge).toHaveText(String(before + sources.length));
}
async function saveTheme(page, theme) {
	const saved = await page.request.put("/api/v1/me/theme", { headers: await unsafeHeaders(page.context()), data: { theme } });
	expect(saved.ok()).toBe(true);
}

async function stageAntispamValue(page, toggle, form, enabled) {
	if (await toggle.isChecked() !== enabled) {
		await toggle.focus();
		await page.keyboard.press("Space");
	}
	await expect(toggle).toBeChecked({ checked: enabled });
	const submitted = page.waitForRequest((request) => request.url().endsWith("/ui/antispam/filtering") && request.method() === "POST");
	await form.getByRole("button", { name: "Stage changes" }).click();
	const request = await submitted;
	const values = new URLSearchParams(request.postData() ?? "").getAll("spam.greylisting.enabled");
	expect(values).toEqual(enabled ? ["false", "true"] : ["false"]);
	await expectStagedToast(page);
}

test("antispam switches submit staged values by keyboard and mobile touch", async ({ page, browserName, newContext }) => {
	await page.request.post(`${CONTROL_URL}/external/sources?mode=healthy`);
	for (const theme of ["light", "dark"]) {
		for (const width of [1280, 375]) {
			await page.setViewportSize({ width, height: 812 });
			await saveTheme(page, theme);
			await visit(page, "/ui/antispam");
			await page.getByRole("tab", { name: "Filtering" }).click();
			const form = page.getByRole("form", { name: "Filtering settings", exact: true });
			const toggle = form.getByRole("switch", { name: "Enable Greylisting" });
			await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
			await expect(toggle).toBeVisible();
			if (width === 375) {
				// boundingBox() rounds absolute quad corners to float32 in Firefox, so an exact 24 px control can read 23.99997 at a fractional offset.
				const bounds = await toggle.evaluate((el) => {
					const { width, height } = el.getBoundingClientRect();
					return { width, height };
				});
				expect(bounds.width).toBeGreaterThanOrEqual(24);
				expect(bounds.height).toBeGreaterThanOrEqual(24);
			}
			await stageAntispamValue(page, toggle, form, true);
			await stageAntispamValue(page, toggle, form, false);
		}
	}
	if (browserName === "chromium") {
		const context = await newContext({ viewport: { width: 375, height: 812 }, hasTouch: true });
		const mobilePage = await context.newPage();
		await visit(mobilePage, "/ui/antispam");
		await mobilePage.getByRole("tab", { name: "Filtering" }).click();
		const form = mobilePage.getByRole("form", { name: "Filtering settings", exact: true });
		const toggle = form.getByRole("switch", { name: "Enable Greylisting" });
		const submitted = mobilePage.waitForRequest((request) => request.url().endsWith("/ui/antispam/filtering") && request.method() === "POST");
		await toggle.tap();
		await expect(toggle).toBeChecked({ checked: true });
		const stageRequest = submitted;
		await form.getByRole("button", { name: "Stage changes" }).tap();
		const values = new URLSearchParams((await stageRequest).postData() ?? "").getAll("spam.greylisting.enabled");
		expect(values).toEqual(["false", "true"]);
		await expectStagedToast(mobilePage);
	}
});

// DMS-SIZE-002: a 24 px switch sits in a row of at least 44 px under a coarse pointer, and a tap in the row outside the switch toggles it.
// Firefox cannot emulate pointer: coarse, so there only the row height and a click in the row are proven (engine gap).
test("the Anti-Spam switch is 24 px high inside a hit area of at least 44 px under touch", async ({ page, browserName, newContext }) => {
	await page.request.post(`${CONTROL_URL}/external/sources?mode=healthy`);
	const touch = browserName !== "firefox";
	const context = await newContext({ viewport: { width: 375, height: 812 }, ...(touch ? { hasTouch: true } : {}) });
	const mobilePage = await context.newPage();
	await visit(mobilePage, "/ui/antispam");
	await mobilePage.getByRole("tab", { name: "Filtering" }).click();
	const form = mobilePage.getByRole("form", { name: "Filtering settings", exact: true });
	const toggle = form.getByRole("switch", { name: "Enable Greylisting" });
	const row = toggle.locator("xpath=ancestor::label[1]");
	await expect(toggle).toBeVisible();
	expect(await mobilePage.evaluate(() => matchMedia("(pointer: coarse)").matches)).toBe(touch);
	const sizes = await toggle.evaluate((node) => {
		const control = node.getBoundingClientRect();
		const label = node.closest("label").getBoundingClientRect();
		return { visible: control.height, row: label.height, offset: control.top - label.top };
	});
	expect(sizes.visible).toBeCloseTo(24, 1);
	expect(sizes.row).toBeGreaterThanOrEqual(44);
	// The point lies inside the row but outside the 24 px switch itself.
	const before = await toggle.isChecked();
	const position = { x: 20, y: 2 };
	expect(sizes.offset).toBeGreaterThan(position.y);
	if (touch) await row.tap({ position });
	else await row.click({ position });
	await expect(toggle).toBeChecked({ checked: !before });
});
// DMS-AREA-001: the tiles of an option area form a two-column grid above the shell breakpoint and one column below it, with one Stage changes button at the end.
const boxOf = (locator) => locator.evaluate((el) => {
	const { left, right, top, width } = el.getBoundingClientRect();
	return { left, right, top, width };
});

for (const [width, columns] of [[1280, 2], [375, 1]]) {
	test(`the Anti-Spam filtering area is ${columns} column(s) with one Stage changes button at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		await visit(page, "/ui/antispam");
		await page.getByRole("tab", { name: "Filtering" }).click();
		const form = page.getByRole("form", { name: "Filtering settings", exact: true });
		await expect(form.getByRole("button", { name: "Stage changes" })).toHaveCount(1);
		await expect(page.getByRole("button", { name: "Stage changes" }).locator("visible=true")).toHaveCount(1);
		const tiles = form.locator(".tile-grid > section");
		expect(await tiles.count()).toBeGreaterThanOrEqual(3);
		const boxes = await Promise.all((await tiles.all()).map(boxOf));
		const lefts = new Set(boxes.map((box) => Math.round(box.left)));
		expect(lefts.size, `columns of ${JSON.stringify(boxes)}`).toBe(columns);
		expect(Math.abs(boxes[0].top - boxes[1].top) <= 1).toBe(columns === 2);
		for (const box of boxes) expect(Math.abs(box.width - boxes[0].width)).toBeLessThanOrEqual(1);
		const button = await boxOf(form.getByRole("button", { name: "Stage changes" }));
		const area = await boxOf(form);
		expect(Math.abs(button.right - area.right)).toBeLessThanOrEqual(1);
		if (columns === 1) expect(Math.abs(button.width - area.width)).toBeLessThanOrEqual(1);
		expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
	});
}

async function tabTo(page, target, limit = 60) {
	for (let step = 0; step < limit; step += 1) {
		if (await target.evaluate((element) => element === document.activeElement)) return;
		await page.keyboard.press("Tab");
	}
	await expect(target).toBeFocused();
}

test("staged changes are grouped, trimmed, reviewed once and applied from the Changes view", async ({ page }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await test.step("staging shows the operation count on every view", async () => {
		await visit(page, "/ui/dashboard");
		await expect(page.locator(BADGE)).toHaveCount(0);
		await stageMailbox(page);
		// The mailbox and its password are one change, however many values are stored.
		await expect(page.locator(BADGE)).toHaveText("1");
		await stageDomain(page);
		await expect(page.locator(BADGE)).toHaveText("2");
		await visit(page, "/ui/aliases");
		await stageAliases(page, [CART_ALIAS]);
		await expect(page.locator(BADGE)).toHaveText("3");
		for (const href of ["/ui/aliases", "/ui/system", "/ui/mailboxes", "/ui/dashboard"]) {
			await visit(page, href);
			await expect(page.locator(BADGE)).toHaveText("3");
		}
		// The dashboard tile counts change sets, the badge counts operations.
		await expect(page.locator("#card-open-issues-detail li").first()).toHaveText("1 pending change");
	});
	await test.step("the cart shows one row per change and never the password", async () => {
		await settled(page);
		await page.locator("#pending-changes a").click();
		await expect(page).toHaveURL(/\/ui\/changes$/);
		await expect(page.locator("#changes-cart table thead th").first()).toHaveText(CART_COLUMNS[0]);
		await expect(page.locator("#changes-cart table").first().locator("thead th")).toHaveText(CART_COLUMNS);
		await expect(page.locator("#changes-cart tbody tr")).toHaveCount(3);
		const mailbox = rowOf(page, NEW_ADDRESS);
		await expect(mailbox).toContainText(`Create mailbox ${NEW_ADDRESS} with password`);
		await expect(mailbox).toContainText("New password set");
		await expect(rowOf(page, NEW_DOMAIN)).toContainText(`Create domain ${NEW_DOMAIN} with its postmaster mailbox`);
		await expect(page.locator("main")).not.toContainText(NEW_LOGIN);
	});
	await test.step("removing one change leaves the others staged", async () => {
		await rowOf(page, CART_ALIAS).getByRole("button", { name: /^Remove/ }).click();
		await expect(rowOf(page, CART_ALIAS)).toHaveCount(0);
		await expect(page.locator("#changes-cart tbody tr")).toHaveCount(2);
		await expect(page.locator(BADGE)).toHaveText("2");
		// The removal's live hint refreshes the cart; a review started meanwhile would be swapped away.
		await settled(page);
	});
	await test.step("the one click applies the plain plan and shows no second Apply button", async () => {
		await page.getByRole("button", { name: "Review and apply" }).click();
		await expectApplied(page);
		await expect(page.getByRole("button", { name: /^Apply / })).toHaveCount(0);
	});
	await test.step("a fully verified apply shows no result box; the run is in the history with its details", async () => {
		await expect(page.locator(BADGE)).toHaveCount(0);
		await expect(page.locator("#changes-results section[id^='changes-result-']")).toHaveCount(0);
		await expect(page.locator("#changes-results")).not.toContainText("Result of the changes by");
		const history = page.locator("#changes-history tbody tr.ui-row-detail", { hasText: `Create mailbox ${NEW_ADDRESS}` });
		await expect(history).toHaveCount(1);
		await expect(history).toBeHidden();
		await history.locator("xpath=preceding-sibling::tr[1]").getByRole("button", { name: /^Details for change set/ }).click();
		await expect(history).toBeVisible();
		await expect(history).toContainText(`Create domain ${NEW_DOMAIN}`);
		await expect(history).not.toContainText(CART_ALIAS);
		await expect(history).toContainText("Journal");
		await expect(history).toContainText("Execution plan");
	});
	await test.step("after a second apply both runs are in the history and no result box appears", async () => {
		await visit(page, "/ui/aliases");
		await stageAliases(page, [SECOND_ALIAS]);
		await visit(page, "/ui/changes");
		await reviewAndApply(page);
		await expect(page.locator("#changes-results section[id^='changes-result-']")).toHaveCount(0);
		await expect(page.locator("#changes-history tbody tr.ui-row-detail", { hasText: `Create alias ${SECOND_ALIAS}` })).toHaveCount(1);
		await expect(page.locator("#changes-history tbody tr.ui-row-detail", { hasText: `Create mailbox ${NEW_ADDRESS}` })).toHaveCount(1);
	});
	await test.step("the history table is compact: one-line rows and a timestamp that never wraps", async () => {
		const ROW_MAX_PX = 44;
		const TOLERANCE_PX = 1;
		const rows = page.locator("#changes-history table.ui-table-compact > tbody > tr:not(.ui-row-detail)");
		await expect(rows.first()).toBeVisible();
		const measured = await rows.evaluateAll((list) => list.map((row) => {
			const cell = row.cells[0];
			return { rowHeight: row.getBoundingClientRect().height, lines: cell.querySelector("time").getClientRects().length, overflow: cell.scrollWidth - cell.clientWidth };
		}));
		expect(measured.length).toBeGreaterThan(0);
		for (const { rowHeight, lines, overflow } of measured) {
			expect(lines).toBe(1);
			expect(overflow).toBeLessThanOrEqual(TOLERANCE_PX);
			expect(rowHeight).toBeLessThanOrEqual(ROW_MAX_PX + TOLERANCE_PX);
		}
	});
	await test.step("the history is operable by keyboard and shows its details without sideways scrolling", async () => {
		await visit(page, "/ui/changes");
		const toggle = page.locator("#changes-history [data-row-toggle]").first();
		const detail = page.locator(`#${await toggle.getAttribute("aria-controls")}`);
		await toggle.focus();
		await expect(toggle).toBeFocused();
		await page.keyboard.press("Enter");
		await expect(toggle).toHaveAttribute("aria-expanded", "true");
		await expect(detail).toBeVisible();
		expect(await historyOverflow(page)).toBeLessThanOrEqual(1);
		await page.keyboard.press("Enter");
		await expect(toggle).toHaveAttribute("aria-expanded", "false");
		await expect(detail).toBeHidden();
	});
	await test.step("the history never scrolls sideways at 1280 px and 375 px, collapsed or opened, in both themes", async () => {
		try {
			for (const width of [1280, 375]) {
				await page.setViewportSize({ width, height: width === 375 ? 812 : 900 });
				for (const theme of ["light", "dark"]) {
					const saved = await page.request.put("/api/v1/me/theme", { headers: await unsafeHeaders(page.context()), data: { theme } });
					expect(saved.ok()).toBe(true);
					await visit(page, "/ui/changes");
					await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
					await expect(page.locator("#changes-history .ui-status").first()).toBeVisible();
					for (const opened of [false, true]) {
						if (opened) {
							for (const button of await page.locator("#changes-history [data-row-toggle]").all()) {
								await button.click();
							}
							await expect(page.locator('#changes-history [data-row-toggle][aria-expanded="false"]')).toHaveCount(0);
							await page.locator("#changes-history .ui-row-detail details").evaluateAll((list) => list.forEach((element) => { element.open = true; }));
						}
						expect(await historyOverflow(page), `Recent changes scrolls sideways (${width} px, ${theme}, opened: ${opened})`).toBeLessThanOrEqual(1);
					}
					expect(await overflowsHorizontally(page), `Changes view overflows the page (${width} px, ${theme})`).toBe(false);
					const issues = await layoutIssues(page, { label: `Changes result (${width} px, ${theme})` });
					expect(issues.lines, issues.lines.join("\n")).toEqual([]);
				}
			}
		} finally {
			await resetTheme(page);
			await page.setViewportSize({ width: 1280, height: 900 });
		}
	});
	await test.step("the applied mailbox shows in the mailbox list", async () => {
		await visit(page, "/ui/mailboxes");
		await expect(page.locator("main th[scope=row]", { hasText: NEW_ADDRESS })).toBeVisible();
	});
});

test("the main flow works with the keyboard alone and focus stays visible", async ({ page }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await stageMailbox(page);
	await visit(page, "/ui/changes");
	const review = page.getByRole("button", { name: "Review and apply" });
	await tabTo(page, review);
	await expect(review).toBeFocused();
	expect(await review.evaluate((element) => element.matches(":focus-visible"))).toBe(true);
	await page.keyboard.press("Enter");
	await expectApplied(page);
	await expect(page.getByRole("button", { name: /^Apply / })).toHaveCount(0);
	// After the swap focus lands on the view's result target, visibly, never on the document body; the toast itself never takes focus.
	const notice = page.locator("#view-heading[data-focus-target]");
	await expect(notice).toBeFocused();
	await expect(notice).toBeVisible();
	await expect.poll(() => page.evaluate(() => {
		const active = document.activeElement;
		return Boolean(active && active !== document.body && active.getClientRects().length > 0);
	})).toBe(true);
});

test("the Changes view has no axe WCAG A/AA violation", async ({ page }) => {
	await stageMailbox(page);
	await visit(page, "/ui/changes");
	await expect(page.locator("#changes-cart tbody tr")).toHaveCount(1);
	const results = await new AxeBuilder({ page }).withTags(AXE_TAGS).analyze();
	expect(results.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`)).toEqual([]);
});

test("an external change appears under the deviations and Restore puts it into the cart", async ({ page, request }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	const title = `Quota of ${DRIFT_ADDRESS}`;
	await test.step("the deviation shows the saved and the current value", async () => {
		await externalQuota(request, DRIFT_ADDRESS);
		await visit(page, "/ui/changes");
		const row = rowOf(page, title);
		await expect(row).toBeVisible();
		await expect(row.locator("td")).toHaveCount(4);
		await expect(row.getByRole("button", { name: /^Restore/ })).toBeVisible();
	});
	await test.step("Restore runs through review and apply and the deviation is gone", async () => {
		await rowOf(page, title).getByRole("button", { name: /^Restore/ }).click();
		await expect(page.locator("[data-toast-status] .ui-notification-success").last()).toBeVisible();
		await expect(page.locator(BADGE)).toHaveText(COUNT);
		await reviewAndApply(page);
		await expect(page.locator(BADGE)).toHaveCount(0);
		await visit(page, "/ui/changes");
		await expect(page.locator("#changes-deviations").locator("tr", { hasText: title })).toHaveCount(0);
	});
});

test("Keep needs a reason and marks the difference as known", async ({ page, request }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	const title = `Quota of ${KEPT_ADDRESS}`;
	await externalQuota(request, KEPT_ADDRESS);
	await visit(page, "/ui/changes");
	await test.step("the decisions are offered", async () => {
		await expect(page.locator("form#deviations-adopt")).toBeVisible();
		await expect(rowOf(page, title).locator('[data-dialog-open="keep-dialog"]')).toBeVisible();
	});
	await test.step("Keep with a reason marks the difference as known", async () => {
		await rowOf(page, title).locator('[data-dialog-open="keep-dialog"]').click();
		const dialog = page.locator("dialog#keep-dialog");
		await expect(dialog).toBeVisible();
		await dialog.locator('textarea[name="reason"]').fill("Quota is managed externally");
		await dialog.locator('button[type="submit"]').click();
		await expect(page.locator("[data-toast-status] .ui-notification-success").last()).toBeVisible();
		await expect(rowOf(page, title).locator(".ui-status-info")).toBeVisible();
	});
});

test("a missing starting point is explained in Changes and badged on the dashboard, and applying stays locked", async ({ page, request }) => {
	expect((await request.post(`${CONTROL_URL}/external/starting-point?mode=missing`)).ok()).toBe(true);
	try {
		await visit(page, "/ui/changes");
		const panel = page.locator("#changes-starting-point");
		await expect(panel.getByRole("heading", { name: "Starting point required" })).toBeVisible();
		await expect(panel).toContainText("Save these settings before applying changes.");
		await expect(panel.locator("[data-starting-point-source]")).toContainText("Simulated adapter");
		const save = panel.getByRole("button", { name: "Save starting point" });
		await expect(save).toBeVisible();
		const disclosure = panel.locator("details.starting-point-preview");
		await expect(disclosure).not.toHaveAttribute("open", "");
		await expect(save).toHaveJSProperty("type", "submit");
		const actionPrecedesPreview = await save.evaluate(
			(button, selector) => Boolean(button.compareDocumentPosition(document.querySelector(selector)) & Node.DOCUMENT_POSITION_FOLLOWING),
			"#changes-starting-point details.starting-point-preview",
		);
		expect(actionPrecedesPreview).toBe(true);
		await setTheme(page, "dark");
		await disclosure.locator("summary").click();
		const previewTable = panel.getByRole("table", { name: "Setting values from the simulated adapter" });
		await expect(previewTable).toBeVisible();
		await expect(previewTable.locator("thead th")).toHaveText(["Setting", "Value"]);
		const tableRegion = panel.getByRole("region", { name: "Starting point settings" });
		const scrollable = await tableRegion.evaluate((region) => region.scrollHeight > region.clientHeight);
		if (scrollable) {
			await expect(tableRegion).toHaveAttribute("tabindex", "0");
			await tableRegion.focus();
			await page.keyboard.press("End");
			await expect.poll(() => tableRegion.evaluate((region) => region.scrollTop)).toBeGreaterThan(0);
		}
		await disclosure.locator("summary").click();
		await expect(disclosure).not.toHaveAttribute("open", "");
		await setTheme(page, "light");
		for (const width of [320, 375]) {
			await page.setViewportSize({ width, height: 812 });
			await disclosure.locator("summary").click();
			const mobileTable = panel.getByRole("table", { name: "Setting values from the simulated adapter" });
			const fitsRegion = await mobileTable.evaluate((table) => {
				const region = table.closest("[role='region']");
				return table.getBoundingClientRect().width <= region.clientWidth + 1;
			});
			expect(fitsRegion).toBe(true);
			await expect(mobileTable.locator("thead th").nth(1)).toBeInViewport();
			await expect(save).toBeVisible();
			await expect(save).toBeInViewport();
			expect(await overflowsHorizontally(page)).toBe(false);
			await disclosure.locator("summary").click();
		}
		await resetTheme(page);
		await visit(page, "/ui/dashboard");
		const card = page.locator("#card-open-issues");
		await expect(card.locator(".overview-sub-badge")).toContainText("No starting point");
		await expect(card.locator('a[href="/ui/changes"]')).toHaveCount(1);
		expect((await request.post(`${CONTROL_URL}/external/starting-point?mode=saved`)).ok()).toBe(true);
		await visit(page, "/ui/changes");
		await expect(page.locator("#changes-starting-point")).toHaveCount(0);
	} finally {
		await request.post(`${CONTROL_URL}/external/starting-point?mode=saved`);
	}
});

test("an empty cart explains itself, offers no review and has no axe violation", async ({ page }) => {
	await visit(page, "/ui/changes");
	await expect(page.locator("#changes-cart")).toContainText("Nothing staged");
	await expect(page.locator("#changes-cart section.panel")).toHaveCount(0);
	await expect(page.getByRole("button", { name: "Review and apply" })).toHaveCount(0);
	await expect(page.locator(BADGE)).toHaveCount(0);
	const results = await new AxeBuilder({ page }).withTags(AXE_TAGS).analyze();
	expect(results.violations.map((violation) => violation.id)).toEqual([]);
});
for (const { label, viewport } of [{ label: "375 px", viewport: { width: 375, height: 812 } }, { label: "1280 px", viewport: { width: 1280, height: 900 } }]) {
	test(`twenty staged operations with long addresses stay readable and apply at ${label}`, async ({ page }) => {
		test.setTimeout(SCENARIO_TIMEOUT_MS * 2);
		await page.setViewportSize(viewport);
		const sources = Array.from({ length: ALIAS_COUNT - 1 }, (_, index) => (index === 0 ? `${LONG_LOCAL}@example.org` : `bulk-${index}@example.org`));
		await visit(page, "/ui/aliases");
		await stageAliases(page, sources);
		// The removal keeps the explicit confirmation, so the review panel is part of the layout check.
		await stageRemoval(page, KEPT_ADDRESS);
		try {
			for (const theme of ["light", "dark"]) {
				await saveTheme(page, theme);
				await visit(page, "/ui/changes");
				await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
				await expect(page.locator(BADGE)).toHaveText(String(ALIAS_COUNT));
				await expect(page.locator("#changes-cart tbody tr")).toHaveCount(ALIAS_COUNT);
				const issues = await layoutIssues(page, { label: `Changes cart with ${ALIAS_COUNT} operations (${label}, ${theme})` });
				expect(issues.lines, issues.lines.join("\n")).toEqual([]);
				await settled(page);
			}
			await page.getByRole("button", { name: "Review and apply" }).first().click();
			await expect(page.locator("#changes-review #review-title")).toHaveText("Ready to apply");
			// While the plan is shown its Apply button is the only one: the cart's trigger is hidden.
			await expect(page.getByRole("button", { name: /^(Apply |Review and apply)/ })).toHaveCount(1);
			// The review toast is dismissed like a user would; a fixed desktop toast covers the top bar controls until then (plan.md, Slice 5).
			await page.getByRole("button", { name: "Dismiss notification" }).click();
			await expect(page.locator(".ui-toast")).toHaveCount(0);
			// The pinned top bar legitimately covers whatever scrolled beneath it; measure from the top of the page.
			await page.evaluate(() => document.querySelectorAll("*").forEach((element) => { if (element.scrollTop > 0) element.scrollTop = 0; }));
			const review = await layoutIssues(page, { label: `Changes review (${label}, dark)` });
			expect(review.lines, review.lines.join("\n")).toEqual([]);
			await page.locator("#changes-review").getByRole("button", { name: `Apply ${ALIAS_COUNT} changes` }).click();
			await expectApplied(page);
			await expect(page.locator("#changes-results section[id^='changes-result-']")).toHaveCount(0);
			await expect(page.locator("#changes-history .ui-status").first()).toBeVisible();
		} finally {
			await resetTheme(page);
		}
	});
}
test("a change staged in one tab reaches the cart and the counter of another tab without a reload", async ({ page, context }) => {
	await visit(page, "/ui/changes");
	await expect(page.locator("#changes-cart")).toContainText("Nothing staged");
	const other = await context.newPage();
	await other.goto("/ui/aliases");
	// The stream of the first tab must be open before the event, or the hint is lost by design and only a resync would show it.
	await expect(page.locator("#live-status")).toBeHidden();
	await stageAliases(other, ["tabs@example.org"]);
	await expect(page.locator("#changes-cart tbody tr")).toHaveCount(1);
	await expect(page.locator(BADGE)).toHaveText("1");
	await other.close();
});
test("a stream that ends is shown, cannot be mistaken for live data and the cart resyncs once after the reconnect", async ({ page, context }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	const fragments = [];
	// An ended 200 event stream, not an HTTP 503 (covered in diagnostics.spec.mjs): engines differ in how they report a refused stream.
	page.on("request", (request) => {
		if (new URL(request.url()).pathname === "/ui/changes/cart") fragments.push(request.url());
	});
	await page.route("**/ui/events", (route) => route.fulfill({ status: 200, contentType: "text/event-stream", body: "" }));
	await visit(page, "/ui/changes");
	const status = page.locator("#live-status");
	await expect(status).toBeVisible();
	await expect(status).toHaveAttribute("data-state", "reconnecting");
	await expect(status).toContainText("interrupted");
	await expect(page.locator("#changes-cart")).toContainText("Nothing staged");
	const other = await context.newPage();
	await other.goto("/ui/aliases");
	await stageAliases(other, ["lost@example.org"]);
	await other.close();
	// While the stream is down the cart is not refreshed by anything else: no timer stands in for it.
	expect(fragments).toEqual([]);
	await page.unroute("**/ui/events");
	await expect(status).toHaveAttribute("data-state", "connected");
	await expect(page.locator("#changes-cart tbody tr")).toHaveCount(1);
	await expect(page.locator(BADGE)).toHaveText("1");
	expect(fragments).toHaveLength(1);
});
test("the Changes view starts no timer and has no timed or load-triggered fragment", async ({ page }) => {
	await page.addInitScript(() => {
		window.__timers = [];
		for (const name of ["setInterval", "setTimeout"]) {
			const original = window[name];
			window[name] = (...args) => (window.__timers.push({ name, delay: Number(args[1] ?? 0) }), original(...args));
		}
	});
	await visit(page, "/ui/aliases");
	await stageAliases(page, ["timer@example.org"]);
	await visit(page, "/ui/changes");
	await expect(page.locator("#changes-cart tbody tr")).toHaveCount(1);
	await page.getByRole("button", { name: "Review and apply" }).click();
	await expectApplied(page);
	const triggers = await page.locator("[hx-trigger]").evaluateAll((nodes) => nodes.map((node) => node.getAttribute("hx-trigger") ?? ""));
	expect(triggers.length).toBeGreaterThan(0);
	expect(triggers.filter((trigger) => /\bevery\b|\bload\b|\bintersect\b/.test(trigger))).toEqual([]);
	const timers = await page.evaluate(() => window.__timers);
	expect(timers.filter(({ name }) => name === "setInterval")).toEqual([]);
	// One-shot delays of the shell only: htmx settle (0, 20), the live coalescing window (300), toast dismissal (6000), the stream heartbeat (45000).
	expect(timers.filter(({ delay }) => ![0, 20, 300, 6000, 45_000].includes(delay))).toEqual([]);
});
test("removing a domain asks for its name and stages it with its mailboxes and aliases", async ({ page }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await visit(page, "/ui/domains");
	await page.getByRole("tab", { name: "Domains", exact: true }).click();
	await page.locator("tr", { hasText: "example.org" }).locator('button[data-dialog-open^="remove-domain-dialog-"]').click();
	const dialog = page.locator("dialog[open]");
	await expect(dialog).toContainText("will be staged for removal together with");
	// Requirement 17.8 is not proven against the real DMS: the dialog must not claim that mail data is deleted.
	await expect(dialog).toContainText("The review shows whether apply deletes or retains mailbox data");
	await expect(dialog).not.toContainText("cannot be undone");
	await dialog.getByLabel("Enter the domain name to confirm").fill("example.org");
	await dialog.getByRole("button", { name: "Stage removal" }).click();
	await expect(page.locator("[data-toast-status] .ui-notification-success")).toContainText(/Removal of example\.org staged: \d+ mailbox/);
	await expect(page.locator("dialog[open]")).toHaveCount(0);
	await visit(page, "/ui/changes");
	await expect(page.locator("#changes-cart")).not.toContainText("Nothing staged");
});

// Conflicts between open change sets: the operator stages in a second change set, the administrator sees the conflict at the affected change.
const CONFLICT_NOTE = "Review and apply stay blocked while this change set has conflicts.";
const CONFLICT_TOAST = "cannot be reviewed or applied yet";

/** Signs in a second actor in its own context and stages one form post as that actor; returns the actor's page. */
async function stageAs(newContext, name, path, form) {
	const context = await newContext({ storageState: { cookies: [], origins: [] } });
	const page = await context.newPage();
	await signIn(page, name);
	const answer = await page.request.post(path, { headers: await unsafeHeaders(context), form });
	expect(answer.ok(), `${name} staging ${path}: ${answer.status()} ${await answer.text()}`).toBe(true);
	return page;
}

async function stageQuotaAsAdmin(page, address, mebibytes) {
	const answer = await page.request.post("/ui/mailboxes/quota", { headers: await unsafeHeaders(page.context()), form: { address, quota_mib: String(mebibytes) } });
	expect(answer.ok(), `quota staging: ${answer.status()} ${await answer.text()}`).toBe(true);
}

async function stageMailboxRemovalAsAdmin(page, address) {
	const answer = await page.request.post("/ui/mailboxes/remove", { headers: await unsafeHeaders(page.context()), form: { address, confirm_address: address } });
	expect(answer.ok(), `removal staging: ${answer.status()} ${await answer.text()}`).toBe(true);
}

const ownBlock = (page) => page.locator("#changes-cart section", { has: page.getByRole("heading", { name: /^Your changes/ }) });
/** The row of the signed-in administrator's own change set; the other editor's block lists its rows too. */
const conflictRow = (page, text) => ownBlock(page).locator("tbody tr", { hasText: text });

test("overlapping and shared-dependency conflicts show at the affected change, block review and resolve by removing the entry", async ({ page, newContext, allow }) => {
	allow.status(422, "/prepare");
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	const quotaTitle = `Quota of ${DRIFT_ADDRESS}`;
	await stageQuotaAsAdmin(page, DRIFT_ADDRESS, 3);
	await stageAs(newContext, "operator", "/ui/mailboxes/quota", { address: DRIFT_ADDRESS, quota_mib: "7" });
	await test.step("the overlap is named at the entry without any value", async () => {
		await visit(page, "/ui/changes");
		const row = conflictRow(page, quotaTitle);
		await expect(row).toContainText("Overlapping change");
		await expect(row).toContainText(/Change Set #\d+/);
		await expect(row).toContainText("also staged by operator");
		await expect(row).toContainText(`Setting: ${quotaTitle}`);
		await expect(row).not.toContainText("7 MiB");
		await expect(page.locator("#changes-cart")).toContainText(CONFLICT_NOTE);
	});
	await test.step("Review and apply is refused with a plain toast and changes nothing", async () => {
		const answered = page.waitForResponse((response) => response.url().endsWith("/prepare") && response.request().method() === "POST");
		await ownBlock(page).getByRole("button", { name: "Review and apply" }).click();
		expect((await answered).status()).toBe(422);
		const toast = page.locator("[data-toast-alert] .ui-notification-error");
		await expect(toast).toContainText(CONFLICT_TOAST);
		await expect(toast).not.toContainText("unresolved_conflicts");
		await expect(page.locator("#changes-results")).not.toContainText("Changes applied");
		await expect(page.locator("#changes-cart")).toContainText(CONFLICT_NOTE);
		await expect(conflictRow(page, quotaTitle)).toHaveCount(1);
	});
	await test.step("removing the conflicting entry resolves the conflict and review is possible", async () => {
		await settled(page);
		await conflictRow(page, quotaTitle).getByRole("button", { name: /^Remove/ }).click();
		await expect(conflictRow(page, quotaTitle)).toHaveCount(0);
		await expect(page.locator("#changes-cart")).not.toContainText(CONFLICT_NOTE);
		await settled(page);
		await stageQuotaAsAdmin(page, KEPT_ADDRESS, 4);
		await visit(page, "/ui/changes");
		await expect(ownBlock(page)).not.toContainText(CONFLICT_NOTE);
		await expect(ownBlock(page)).not.toContainText("Overlapping change");
		await ownBlock(page).getByRole("button", { name: "Review and apply" }).click();
		await expect(ownBlock(page)).toHaveCount(0);
		await expect(page.locator("#changes-history")).toContainText(`Set quota of ${KEPT_ADDRESS}`);
	});
});

test("a mailbox removal that another change set depends on shows the shared dependency", async ({ page, newContext }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await stageAs(newContext, "operator", "/ui/mailboxes/quota", { address: DRIFT_ADDRESS, quota_mib: "7" });
	await stageMailboxRemovalAsAdmin(page, DRIFT_ADDRESS);
	await visit(page, "/ui/changes");
	const row = conflictRow(page, DRIFT_ADDRESS);
	await expect(row).toContainText("Shared dependency");
	await expect(row).toContainText(/Change Set #\d+/);
	await expect(row).toContainText(`Quota of ${DRIFT_ADDRESS}`);
	await expect(page.locator("#changes-cart")).toContainText(CONFLICT_NOTE);
});

test("an outdated revision offers the update and the hint is gone after it", async ({ page, request }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await stageQuotaAsAdmin(page, DRIFT_ADDRESS, 3);
	await externalQuota(request, KEPT_ADDRESS);
	await visit(page, "/ui/changes");
	// Adopting the mail server's values moves the configuration revision past the staged base.
	await page.locator("form#deviations-adopt").getByRole("button", { name: "Use the mail server's values" }).click();
	await expect(page.locator("form#deviations-adopt")).toHaveCount(0);
	await settled(page);
	await visit(page, "/ui/changes");
	await expect(page.locator("#changes-cart")).toContainText("Outdated revision");
	const update = page.getByRole("button", { name: "Update to the latest state" });
	await expect(update).toBeVisible();
	await update.click();
	await expect(page.locator("#changes-cart")).not.toContainText("Outdated revision");
	await expect(page.getByRole("button", { name: "Update to the latest state" })).toHaveCount(0);
});
test("a change set of a connected mail server offers Check again and Remove all, enabled and without a connection notice", async ({ page }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await visit(page, "/ui/aliases");
	await stageAliases(page, [CART_ALIAS]);
	await visit(page, "/ui/changes");
	await expect(page.locator("#changes-cart tbody tr")).toHaveCount(1);
	await expect(page.locator("#changes-connection-notice")).toHaveCount(0);
	await expect(page.locator(".changes-waiting")).toHaveCount(0);
	const checkAgain = page.getByRole("button", { name: /^Check again/ });
	await expect(checkAgain).toBeEnabled();
	await expect(checkAgain).not.toHaveAttribute("aria-describedby", /.*/);
	await expect(page.getByRole("button", { name: "Review and apply" })).toBeEnabled();
	const recheck = page.waitForResponse((answer) => /\/ui\/changes\/\d+\/recheck$/.test(answer.url()) && answer.request().method() === "POST");
	await checkAgain.click();
	expect((await recheck).ok()).toBe(true);
	await expect(page.locator("#changes-cart tbody tr")).toHaveCount(1);
	await expect(page.locator(BADGE)).toHaveText("1");
	await settled(page);
	// A connected set is removed, not discarded: the blocked wording must not leak into the connected view.
	await expect(page.getByRole("button", { name: "Discard", exact: true })).toHaveCount(0);
	await page.getByRole("button", { name: "Remove all", exact: true }).click();
	const dialog = page.locator("dialog[id^='discard-change-set-']");
	await expect(dialog).toBeVisible();
	await expect(dialog.getByRole("button", { name: "Discard", exact: true })).toHaveCount(0);
	await dialog.getByRole("button", { name: "Remove all", exact: true }).click();
	await expect(page.locator("#changes-cart")).toContainText("Nothing staged");
	await expect(page.locator(BADGE)).toHaveCount(0);
});
test("a change set without a mail server connection is blocked: Check again and review are disabled and Discard replaces Remove all", async ({ page, request }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await visit(page, "/ui/aliases");
	await stageAliases(page, [CART_ALIAS]);
	expect((await request.post(`${CONTROL_URL}/external/connection?state=not-connected`)).ok()).toBe(true);
	try {
		await visit(page, "/ui/changes");
		await expect(page.locator(".changes-waiting")).toContainText("Waiting for the mail server");
		const checkAgain = page.getByRole("button", { name: /^Check again/ });
		await expect(checkAgain).toBeDisabled();
		await expect(checkAgain).toHaveAttribute("aria-describedby", /.+/);
		await expect(page.getByRole("button", { name: "Review and apply" })).toBeDisabled();
		await expect(page.getByRole("button", { name: "Remove all", exact: true })).toHaveCount(0);
		await page.getByRole("button", { name: "Discard", exact: true }).click();
		const dialog = page.locator("dialog[id^='discard-change-set-']");
		await expect(dialog).toBeVisible();
		await dialog.getByRole("button", { name: "Discard", exact: true }).click();
		await expect(page.locator("#changes-cart")).toContainText("Nothing staged");
	} finally {
		await request.post(`${CONTROL_URL}/external/connection?state=connected`);
	}
});
