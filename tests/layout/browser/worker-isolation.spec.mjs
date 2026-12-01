//
// tests/layout/browser/worker-isolation.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The proof behind `isolatedTest`: a worker's server, session and stored theme are its own, so the engine server is untouched.
import { expect, isolatedTest as test } from "./fixtures.mjs";
import { adminState, resetTheme, serverOf, setTheme } from "./support.mjs";
test("a worker's own server shares no session and no stored theme with the engine server", async ({ page, newContext, baseURL, browserName }) => {
	expect(baseURL, "the worker must not use the engine server").not.toBe(serverOf(browserName).baseUrl);
	await page.goto("/ui/dashboard");
	await setTheme(page, "dark");
	const shared = await newContext({ baseURL: serverOf(browserName).baseUrl, storageState: adminState(browserName) });
	try {
		const other = await shared.newPage();
		await other.goto("/ui/dashboard");
		await expect(other.locator("html")).toHaveAttribute("data-theme", "system");
	} finally {
		await shared.close();
		await resetTheme(page);
	}
});
