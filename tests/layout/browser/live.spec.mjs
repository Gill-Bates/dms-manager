//
// tests/layout/browser/live.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The live-update stream across page lifecycle: a page that returns from the back/forward cache must open a new stream.
import { expect, test } from "./fixtures.mjs";

const STREAM = "/ui/events";
const streamRequests = (page) => {
	const seen = [];
	const open = new Set();
	const isStream = (request) => new URL(request.url()).pathname === STREAM;
	page.on("request", (request) => {
		if (!isStream(request)) return;
		seen.push(request.url());
		open.add(request);
	});
	page.on("requestfinished", (request) => open.delete(request));
	page.on("requestfailed", (request) => open.delete(request));
	seen.open = open;
	return seen;
};
// Playwright engines do not keep pages in the back/forward cache, so the persisted transitions are dispatched as the browser would.
const transition = (page, type, persisted) => page.evaluate(([name, flag]) => window.dispatchEvent(new PageTransitionEvent(name, { persisted: flag })), [type, persisted]);

test("a persisted pagehide stops the stream and a persisted pageshow opens a new one", async ({ page }) => {
	const requests = streamRequests(page);
	await page.goto("/ui/domains");
	await expect.poll(() => requests.length).toBe(1);
	expect(requests.open.size).toBe(1);
	await transition(page, "pagehide", true);
	await expect.poll(() => requests.open.size).toBe(0);
	await transition(page, "pageshow", true);
	await expect.poll(() => requests.length).toBe(2);
	await expect.poll(() => requests.open.size).toBe(1);
});

test("a pageshow that is not a cache restore opens no second stream", async ({ page }) => {
	const requests = streamRequests(page);
	await page.goto("/ui/domains");
	await expect.poll(() => requests.length).toBe(1);
	await transition(page, "pageshow", false);
	await page.goto("/ui/aliases");
	await expect.poll(() => requests.length).toBe(2);
});

test("history navigation back to a page opens its stream again", async ({ page }) => {
	const requests = streamRequests(page);
	await page.goto("/ui/domains");
	await expect.poll(() => requests.length).toBe(1);
	await page.goto("/ui/aliases");
	await expect.poll(() => requests.length).toBe(2);
	await page.goBack();
	await expect(page).toHaveURL(/\/ui\/domains$/);
	await expect.poll(() => requests.length).toBe(3);
});
