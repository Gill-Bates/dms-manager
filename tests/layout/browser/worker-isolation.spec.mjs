//
// tests/layout/browser/worker-isolation.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The proof behind `isolatedTest`: a worker's server, session and stored theme are its own, so the engine server is untouched.
import { expect, isolatedTest as test, startOwnServer } from "./fixtures.mjs";
import { BROWSERS, adminState, resetTheme, serverOf, setTheme, signIn } from "./support.mjs";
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

// A session is a server-side row, so a session of one server is unknown to the other and the visitor is sent to the login.
async function landing(newContext, baseURL, storageState) {
	const context = await newContext({ baseURL, storageState });
	const page = await context.newPage();
	await page.goto("/ui/dashboard");
	return new URL(page.url()).pathname;
}
test("a session of the worker's server is rejected by the engine server and the other way round", async ({ newContext, ownServer, baseURL, browserName }) => {
	const engine = serverOf(browserName).baseUrl;
	// The controls: each session is accepted by its own server, so a rejection below is not a general failure.
	expect(await landing(newContext, baseURL, ownServer.session)).toBe("/ui/dashboard");
	expect(await landing(newContext, engine, adminState(browserName))).toBe("/ui/dashboard");
	expect(await landing(newContext, engine, ownServer.session)).toBe("/ui/login");
	expect(await landing(newContext, baseURL, adminState(browserName))).toBe("/ui/login");
});
test("a worker's server listens on ports of its own", async ({ ownServer }) => {
	const taken = BROWSERS.flatMap((engine) => [serverOf(engine).port, serverOf(engine).controlPort]);
	expect(ownServer.port).not.toBe(ownServer.controlPort);
	expect(taken).not.toContain(ownServer.port);
	expect(taken).not.toContain(ownServer.controlPort);
});
// Two servers of one test prove what two parallel workers rely on, without depending on how many workers the run has.
test("two worker servers share no ports, no session and no stored theme", async ({ page, ownServer, newContext }) => {
	const second = await startOwnServer();
	try {
		expect(new Set([ownServer.port, ownServer.controlPort, second.port, second.controlPort]).size).toBe(4);
		const context = await newContext({ baseURL: second.baseUrl });
		const other = await context.newPage();
		await signIn(other);
		await page.goto("/ui/dashboard");
		await setTheme(page, "dark");
		try {
			await other.goto("/ui/dashboard");
			await expect(other.locator("html")).toHaveAttribute("data-theme", "system");
			expect(await landing(newContext, second.baseUrl, ownServer.session)).toBe("/ui/login");
		} finally {
			await resetTheme(page);
		}
	} finally {
		await second.stop();
	}
});
