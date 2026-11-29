//
// tests/layout/browser/auth.setup.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// One login of the demo Administrator; the specs reuse the stored session.
import { expect, test as setup } from "@playwright/test";
import { ADMIN_STATE, signIn } from "./support.mjs";

setup("sign in as the demo Administrator", async ({ page }) => {
	await signIn(page);
	await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
	await page.context().storageState({ path: ADMIN_STATE });
});
