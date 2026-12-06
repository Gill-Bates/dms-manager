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

test("the close icon button is a sized, reachable target that counts as No, and the question describes the dialog", async ({ page }) => {
	const prompt = page.getByRole("dialog", { name: "New setup detected" });
	await signInAsNewAdministrator(page, { prompt: true });
	await page.goto("/ui/dashboard");
	await expect(prompt).toBeVisible();
	await expect(prompt).toHaveAccessibleDescription("Do you want to start the setup wizard now?");
	const close = prompt.getByRole("button", { name: "Close dialog" });
	await close.focus();
	await expect(close).toBeFocused();
	// DMS-SIZE-004 on every pointer type, DMS-SIZE-002 (--target-min) when the pointer is coarse.
	const target = await close.evaluate((button) => {
		const probe = document.createElement("span");
		probe.style.cssText = "position:absolute;visibility:hidden;width:var(--target-min);height:var(--target-min)";
		document.body.append(probe);
		const minimum = probe.getBoundingClientRect().width;
		probe.remove();
		const box = button.getBoundingClientRect();
		return { width: box.width, height: box.height, minimum, coarse: matchMedia("(pointer: coarse)").matches };
	});
	const floor = target.coarse ? Math.max(24, target.minimum) : 24;
	expect(target.width, "close button width").toBeGreaterThanOrEqual(floor - 0.5);
	expect(target.height, "close button height").toBeGreaterThanOrEqual(floor - 0.5);
	await close.click();
	await expect(prompt).toBeHidden();
	await expect.poll(() => page.evaluate(() => window.sessionStorage.getItem("dms-manager-setup-prompt"))).toMatch(/^later:.+/);
	await page.reload();
	await page.waitForLoadState("load");
	await expect(page.locator("#setup-prompt")).toBeHidden();
	expect(await page.evaluate(() => window.localStorage.getItem("dms-manager-setup-prompt"))).toBeNull();
});
