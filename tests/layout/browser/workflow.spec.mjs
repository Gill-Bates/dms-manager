//
// tests/layout/browser/workflow.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The navigable flow: stage, Pending-Changes hint, Review, Apply Status, Drift and Reconciliation against the
// simulated adapter (Requirements 33.9, 32.13, 49.1 to 49.9). Each scenario is one test with steps and starts from the baseline of the server.
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, overviewValue } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });
test.use({ pristine: true });
// A scenario walks through up to twenty page loads and two applies; the default 30 s is for one view.
const SCENARIO_TIMEOUT_MS = 90_000;

const NEW_ADDRESS = "neu@example.org";
const NEW_LOGIN = "ein-ausreichend-langes-passwort-1";
const DRIFT_ADDRESS = "anna@example.org";
const DRIFT_KEY = `mailbox.${DRIFT_ADDRESS}.quota`;
const KEPT_ADDRESS = "bert@example.org";
const KEPT_KEY = `mailbox.${KEPT_ADDRESS}.quota`;
const EXTERNAL_QUOTA_BYTES = 7340032;
const MAILBOXES_AFTER_APPLY = "51";
const REVIEW_COLUMNS = ["Setting", "Before", "After", "Action"];
const MENU_STATE = /Staged · not applied yet/;
const HINT = "#pending-changes [data-pending-count]";
const BADGE = "#pending-changes .notification-badge";
const COUNT = /^[1-9]\d*$/;

async function externalQuota(request, address) {
	const answer = await request.post(`${CONTROL_URL}/external/quota?address=${address}&bytes=${EXTERNAL_QUOTA_BYTES}`);
	expect(answer.ok()).toBe(true);
}

function rowOf(page, key) {
	return page.locator("main tr", { has: page.locator("th", { hasText: key }) });
}

/** Opens the Pending-Changes menu of the topbar so its text and links can be read. */
async function openPending(page) {
	const menu = page.locator("#pending-changes details");
	if ((await menu.getAttribute("open")) === null) {
		await menu.locator("summary").click();
	}
	await expect(menu).toHaveAttribute("open", "");
}

/** Review, plan and confirmation of the Change_Set behind the Pending-Changes hint. */
async function reviewAndApply(page) {
	await openPending(page);
	await page.locator('#pending-changes a.ui-button[href^="/ui/changes/"]').click();
	await expect(page).toHaveURL(/\/ui\/changes\/\d+$/);
	await expect(page.locator("#changes-title")).toBeVisible();
	await expect(page.locator("#diff table thead th")).toHaveText(REVIEW_COLUMNS);
	await page.locator('button[hx-post$="/prepare"]').click();
	await expect(page).toHaveURL(/\/ui\/changes\/\d+\/apply$/);
	await expect(page.locator("section:has(#plan-title) table")).toBeVisible();
	const confirmation = page.locator('#apply-confirm button[type="submit"]');
	await expect(confirmation).toBeVisible();
	await page.locator('#apply-confirm input[name="plan_read"]').check();
	await confirmation.click();
	await expect(page.locator("#state-title .ui-status-success")).toBeVisible();
}

test("a staged mailbox is reviewed, applied and shows on the dashboard and in the mailbox list", async ({ page }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await test.step("staging shows the Pending-Changes hint on every view", async () => {
		await page.goto("/ui/mailboxes");
		await expect(page.locator(HINT)).toHaveCount(0);
		await page.getByRole("link", { name: "Create mailbox" }).click();
		const [localPart, domain] = NEW_ADDRESS.split("@");
		await page.locator("#create-local-part").fill(localPart);
		await page.locator("#create-domain-trigger").click();
		await page.getByRole("option", { name: domain }).click();
		await page.getByRole("tab", { name: "Mailbox settings" }).click();
		await page.locator("#create-password").fill(NEW_LOGIN);
		await page.locator("#mailbox-create").getByRole("button", { name: "Stage changes", exact: true }).click();
		await expect(page).toHaveURL(/\/ui\/mailboxes$/);
		await expect(page.locator(BADGE)).toHaveText(COUNT);
		const staged = await page.locator(BADGE).innerText();
		await openPending(page);
		const hint = page.locator(HINT);
		await expect(hint).toBeVisible();
		await expect(hint).toContainText(MENU_STATE);
		await expect(hint).toHaveAttribute("data-pending-count", staged);
		await expect(hint.locator("a.ui-button")).toHaveCount(1);
		await expect(hint.locator("a.pending-link")).toHaveAttribute("href", "/ui/changes");
		await expect(hint).not.toContainText(/Configuration diff|Discard|Apply\b/);
		await expect(page.locator("main .ui-status-warning", { hasText: NEW_ADDRESS }).or(page.locator("main tr", { hasText: NEW_ADDRESS }))).toBeVisible();
		for (const href of ["/ui/aliases", "/ui/system", "/ui/dashboard"]) {
			await page.goto(href);
			await expect(page.locator(BADGE)).toHaveText(staged);
			await openPending(page);
			await expect(page.locator(HINT)).toContainText(MENU_STATE);
		}
		await expect(overviewValue(page, "open-issues", "Pending changes")).toHaveText(/^1\b/);
	});
	await test.step("Review, plan and confirmation lead to a verified Apply", async () => {
		await page.goto("/ui/changes");
		await expect(page.getByRole("main").getByRole("table")).toBeVisible();
		await page.goto("/ui/mailboxes");
		await reviewAndApply(page);
		await expect(page.locator("section:has(#result-title) table")).toBeVisible();
		await expect(page.locator("#dms-offline")).toBeVisible();
		await expect(page.locator(HINT)).toHaveCount(0);
	});
	await test.step("the applied change shows on the dashboard and in the mailbox list", async () => {
		await page.goto("/ui/dashboard");
		await expect(overviewValue(page, "mailboxes", "Mailboxes")).toHaveText(MAILBOXES_AFTER_APPLY);
		await page.goto("/ui/mailboxes");
		await expect(page.locator("main th[scope=row]", { hasText: NEW_ADDRESS })).toBeVisible();
	});
});
test("an external change appears in Configuration Drift and Restore_Desired_State resolves it", async ({ page, request }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await test.step("the drift shows desired and actual value", async () => {
		await externalQuota(request, DRIFT_ADDRESS);
		await page.goto("/ui/drift");
		const row = rowOf(page, DRIFT_KEY);
		await expect(row).toBeVisible();
		await expect(row.locator("td")).toHaveCount(5);
		await expect(row.locator('[hx-post="/ui/drift/restore"]')).toBeVisible();
		await page.getByText("Technical details", { exact: true }).click();
		await expect(page.locator("#states-title")).toBeVisible();
	});
	await test.step("Restore_Desired_State runs through Review and Apply and the drift is gone", async () => {
		await rowOf(page, DRIFT_KEY).locator('[hx-post="/ui/drift/restore"]').click();
		await expect(page.locator("#view-notices .ui-notification-success")).toBeVisible();
		await expect(page.locator(BADGE)).toHaveText(COUNT);
		await reviewAndApply(page);
		await expect(page.locator(HINT)).toHaveCount(0);
		await page.goto("/ui/drift");
		await expect(rowOf(page, DRIFT_KEY)).toHaveCount(0);
	});
});
test("Keep_Drift needs a reason and marks the deviation as known, and the three reconciliation options are offered", async ({ page, request }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await externalQuota(request, KEPT_ADDRESS);
	await page.goto("/ui/drift");
	await test.step("the three reconciliation options are offered", async () => {
		await expect(page.locator("form#drift-adopt")).toBeVisible();
		await expect(page.locator("form#drift-restore")).toBeVisible();
		await expect(rowOf(page, KEPT_KEY).locator('[data-dialog-open="keep-dialog"]')).toBeVisible();
	});
	await test.step("Keep_Drift with a reason marks the deviation as known", async () => {
		await rowOf(page, KEPT_KEY).locator('[data-dialog-open="keep-dialog"]').click();
		const dialog = page.locator("dialog#keep-dialog");
		await expect(dialog).toBeVisible();
		await expect(dialog.locator("[data-fill-text='key']")).toHaveText(KEPT_KEY);
		await dialog.locator('textarea[name="reason"]').fill("Quota is managed externally");
		await dialog.locator('button[type="submit"]').click();
		await expect(page.locator("#view-notices .ui-notification-success")).toBeVisible();
		await expect(rowOf(page, KEPT_KEY).locator(".ui-status-info")).toBeVisible();
	});
});
