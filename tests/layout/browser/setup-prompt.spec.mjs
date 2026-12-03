//
// tests/layout/browser/setup-prompt.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The first-start dialog is dismissed for one sign-in only: a new sign-in in the same tab shows it again.
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, test } from "./fixtures.mjs";
import { HEALTH_TIMEOUT_MS, NEW_PASSWORD, ORIGIN, flow, login, signInAsNewAdministrator, startServer, stopServer, waitUntilServing } from "./onboarding-flow.mjs";

test.use({ baseURL: ORIGIN, storageState: { cookies: [], origins: [] } });
test.setTimeout(HEALTH_TIMEOUT_MS + 60_000);
test.beforeEach(async () => {
	flow.root = mkdtempSync(path.join(tmpdir(), "dms-e2e-setup-prompt-"));
	flow.server = startServer();
	await waitUntilServing();
});
test.afterEach(async ({ page }) => {
	try {
		await page.close();
	} finally {
		try {
			await stopServer();
		} finally {
			if (flow.root) rmSync(flow.root, { recursive: true, force: true });
		}
	}
});

test("No hides the dialog for this sign-in only; a new sign-in in the same tab shows it again", async ({ page }) => {
	const prompt = page.getByRole("dialog", { name: "New setup detected" });
	await signInAsNewAdministrator(page, { prompt: true });
	await page.goto("/ui/dashboard");
	await prompt.getByRole("button", { name: "No" }).click();
	await expect(prompt).toBeHidden();
	await page.reload();
	await expect(page.locator("#setup-prompt")).toBeHidden();
	// Clearing the cookie ends the session without the logout button; the tab keeps its sessionStorage.
	await page.context().clearCookies();
	await login(page, flow.adminName, NEW_PASSWORD);
	await page.waitForURL((url) => !url.pathname.endsWith("/login"));
	await page.goto("/ui/dashboard");
	await expect(prompt).toBeVisible();
});
