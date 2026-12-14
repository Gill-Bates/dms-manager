//
// tests/layout/browser/system.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//
// The System page (DMS-TAB-002, DMS-BACKUP-001): the tab in the URL, reload and Back, the keys of the tab strip,
// the page without JavaScript, and the Backup tab: create, download, the restore dialogs and the upload limit.
import { expect, test } from "./fixtures.mjs";
import { DEMO_LOGIN, animationsSettled, layoutIssues, overflowsHorizontally, resetTheme, setTheme } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });
const tab = (page, name) => page.getByRole("tab", { name, exact: true });
const MIB = 1024 * 1024;
const UPLOAD_LIMIT_MIB = 32;
// A success toast closes after 6 s (DMS-TOAST-001).
const TOAST_CLOSE_MS = 10_000;

test("the active tab is in the URL and survives a reload and Back", async ({ page }) => {
	await page.goto("/ui/system");
	await expect(tab(page, "Overview")).toHaveAttribute("aria-selected", "true");
	await expect(page.getByRole("tabpanel")).toContainText("Versions and compatibility");
	await tab(page, "Backup").click();
	await expect(page).toHaveURL(/\/ui\/system\?tab=backup$/);
	await expect(tab(page, "Backup")).toHaveAttribute("aria-selected", "true");
	await expect(page.getByRole("tabpanel")).toContainText("Management data backups");
	await page.reload();
	await expect(tab(page, "Backup")).toHaveAttribute("aria-selected", "true");
	await tab(page, "Services").click();
	await expect(page).toHaveURL(/\/ui\/system\?tab=services$/);
	await expect(page.locator("#services-running")).toBeVisible();
	await page.goBack();
	await expect(page).toHaveURL(/\/ui\/system\?tab=backup$/);
	await expect(tab(page, "Backup")).toHaveAttribute("aria-selected", "true");
	await page.goto("/ui/system?tab=unknown");
	await expect(tab(page, "Overview")).toHaveAttribute("aria-selected", "true");
});

test("the arrow keys, Home and End move between the tabs and Enter opens the focused one", async ({ page }) => {
	await page.goto("/ui/system");
	const strip = page.locator("[data-ui-url-tabs]");
	await expect(strip.locator("[role=tab][tabindex='-1']")).toHaveCount(2);
	await tab(page, "Overview").focus();
	await page.keyboard.press("ArrowRight");
	await expect(tab(page, "Backup")).toBeFocused();
	await page.keyboard.press("End");
	await expect(tab(page, "Services")).toBeFocused();
	await page.keyboard.press("ArrowRight");
	await expect(tab(page, "Overview")).toBeFocused();
	await page.keyboard.press("ArrowLeft");
	await expect(tab(page, "Services")).toBeFocused();
	await page.keyboard.press("Home");
	await expect(tab(page, "Overview")).toBeFocused();
	await expect(page).toHaveURL(/\/ui\/system$/);
	await page.keyboard.press("ArrowRight");
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/\/ui\/system\?tab=backup$/);
	await expect(tab(page, "Backup")).toHaveAttribute("aria-selected", "true");
});

test("without JavaScript the page shows the tab of the URL and the tabs are links", async ({ newContext }) => {
	const context = await newContext({ javaScriptEnabled: false });
	const page = await context.newPage();
	await page.goto("/ui/system?tab=backup");
	await expect(tab(page, "Backup")).toHaveAttribute("aria-selected", "true");
	await expect(page.getByRole("tabpanel")).toContainText("Management data backups");
	await expect(page.getByText("Versions and compatibility")).toHaveCount(0);
	await tab(page, "Services").click();
	await expect(page).toHaveURL(/\/ui\/system\?tab=services$/);
	await expect(page.locator("#services-running")).toBeVisible();
});

async function createBackup(page) {
	await page.goto("/ui/system?tab=backup");
	await page.getByRole("button", { name: "Create management backup" }).click();
	await expect(page.locator(".ui-toast-region")).toContainText("created and verified");
	return page.locator("tbody tr").first();
}

test("a created backup is listed and downloads as an attachment", async ({ page }) => {
	const row = await createBackup(page);
	await expect(row.locator("th")).toContainText(".dmsbak");
	await expect(row.locator("td").nth(1)).not.toBeEmpty();
	await expect(row.locator("td.ui-cell-numeric")).toContainText(/\d/);
	const link = row.getByRole("link", { name: /^Download / });
	const response = await page.request.get(await link.getAttribute("href"));
	expect(response.status()).toBe(200);
	expect(response.headers()["content-disposition"]).toContain("attachment");
	expect((await response.body()).length).toBeGreaterThan(0);
});

test("the restore dialog names the file and enables Restore only with the password and the confirmation", async ({ page }) => {
	const row = await createBackup(page);
	const name = (await row.locator("th").innerText()).trim();
	const opener = row.getByRole("button", { name: `Restore ${name}` });
	await opener.click();
	const dialog = page.locator("#backup-restore-dialog");
	await expect(dialog).toBeVisible();
	await expect(dialog).toContainText(name);
	const submit = dialog.getByRole("button", { name: "Restore management backup" });
	await expect(submit).toBeDisabled();
	await dialog.locator("input[name=reauth_password]").fill("anything");
	await expect(submit).toBeDisabled();
	await dialog.getByRole("checkbox").check();
	await expect(submit).toBeEnabled();
	await dialog.locator("input[name=reauth_password]").fill("");
	await expect(submit).toBeDisabled();
	await page.keyboard.press("Escape");
	await expect(dialog).toBeHidden();
	await expect(opener).toBeFocused();
});

test("the upload dialog states the limit, accepts only .dmsbak and keeps Restore disabled for a file above the limit", async ({ page }) => {
	await page.goto("/ui/system?tab=backup");
	await page.getByRole("button", { name: "Restore from file" }).click();
	const dialog = page.locator("#backup-upload-dialog");
	await expect(dialog).toBeVisible();
	await expect(dialog).toContainText(`at most ${UPLOAD_LIMIT_MIB} MiB`);
	const file = dialog.locator("input[type=file]");
	await expect(file).toHaveAttribute("accept", ".dmsbak");
	const submit = dialog.getByRole("button", { name: "Restore management backup" });
	await dialog.locator("input[name=reauth_password]").fill("anything");
	await dialog.getByRole("checkbox").check();
	await expect(submit).toBeDisabled();
	await file.setInputFiles({ name: "big.dmsbak", mimeType: "application/octet-stream", buffer: Buffer.alloc((UPLOAD_LIMIT_MIB + 1) * MIB) });
	await expect(submit).toBeDisabled();
	await file.setInputFiles({ name: "small.dmsbak", mimeType: "application/octet-stream", buffer: Buffer.from("not a backup") });
	await expect(submit).toBeEnabled();
});

test("an upload that is no backup is refused with a message and replaces nothing", async ({ page, allow }) => {
	allow.status(422, "/ui/system/backup/restore-upload", { method: "POST", count: 1 });
	const row = await createBackup(page);
	const name = (await row.locator("th").innerText()).trim();
	await page.getByRole("button", { name: "Restore from file" }).click();
	const dialog = page.locator("#backup-upload-dialog");
	await dialog.locator("input[type=file]").setInputFiles({ name: "x.dmsbak", mimeType: "application/octet-stream", buffer: Buffer.from("not a backup") });
	await dialog.locator("input[name=reauth_password]").fill(DEMO_LOGIN);
	await dialog.getByRole("checkbox").check();
	await dialog.getByRole("button", { name: "Restore management backup" }).click();
	await expect(page.locator(".ui-toast-region")).toContainText("not a management backup");
	await expect(page.locator("tbody tr").filter({ hasText: name })).toHaveCount(1);
	await expect(page.locator(".ui-toast-region")).not.toContainText("restored");
});

for (const width of [320, 375, 1280]) {
	for (const theme of ["light", "dark"]) {
		test(`the Backup tab fits at ${width} px in the ${theme} theme and at 200% text, with the dialogs open`, async ({ page }) => {
			await page.setViewportSize({ width, height: 900 });
			await createBackup(page);
			await expect(page.locator(".ui-toast-region .ui-notification")).toHaveCount(0, { timeout: TOAST_CLOSE_MS });
			await setTheme(page, theme);
			await animationsSettled(page);
			expect(await overflowsHorizontally(page)).toBe(false);
			expect((await layoutIssues(page, { label: `Backup tab ${width} px ${theme}` })).lines).toEqual([]);
			for (const [open, dialog] of [[page.locator("tbody tr").first().getByRole("button", { name: /^Restore / }), "#backup-restore-dialog"], [page.getByRole("button", { name: "Restore from file" }), "#backup-upload-dialog"]]) {
				await open.click();
				await expect(page.locator(dialog)).toBeVisible();
				await animationsSettled(page);
				expect((await layoutIssues(page, { root: dialog, label: `${dialog} ${width} px ${theme}` })).lines).toEqual([]);
				await page.keyboard.press("Escape");
			}
			await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
			await expect.poll(() => page.evaluate(() => Number.parseFloat(getComputedStyle(document.documentElement).fontSize))).toBeGreaterThan(30);
			expect(await overflowsHorizontally(page)).toBe(false);
			expect((await layoutIssues(page, { label: `Backup tab ${width} px ${theme} 200%` })).lines).toEqual([]);
			await resetTheme(page);
		});
	}
}
