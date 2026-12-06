//
// tests/layout/browser/auth.setup.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// One login of the demo Administrator; the specs reuse the stored session.
import { diagnosticsTest as setup, expect } from "./fixtures.mjs";
import { CONTROL_URL, adminState, signIn } from "./support.mjs";

setup("sign in as the demo Administrator", async ({ page, request, browserName }) => {
	await signIn(page);
	await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
	await page.context().storageState({ path: adminState(browserName) });
	// The session is part of the baseline, so a reset keeps the stored sign-in valid.
	expect((await request.post(`${CONTROL_URL}/external/baseline`)).ok()).toBe(true);
});
