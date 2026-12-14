//
// tests/layout/browser/connection-notice.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// One page-level answer when the DMS is not connected: every page that depends on the mail server shows the same notice
// for a state, and the write controls it disables point at it. The state comes from /external/connection.
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, overflowsHorizontally } from "./support.mjs";
test.use({ pristine: true });
test.use({ viewport: { width: 1280, height: 900 } });
const TITLES = {
	"not-connected": "Mail server not connected",
	"version-unconfirmed": "Mail server version not confirmed",
	checking: "Mail server version not confirmed",
	"no-adapter": "No adapter for this mail server",
};
const PAGES = [
	["queue", "/ui/queue"],
	["dashboard", "/ui/dashboard"],
	["system", "/ui/system"],
	["services", "/ui/system?tab=services"],
	["domains", "/ui/domains"],
	["mailboxes", "/ui/mailboxes"],
	["aliases", "/ui/aliases"],
	["mail server settings", "/ui/system/mail-server"],
	["anti-spam", "/ui/antispam"],
];
const setConnection = async (request, state) => {
	expect((await request.post(`${CONTROL_URL}/external/connection?state=${state}`)).ok()).toBe(true);
};
test.afterEach(async ({ request }) => {
	await setConnection(request, "connected");
});
for (const [state, title] of Object.entries(TITLES)) {
	test(`"${state}" gives every dependent page the same notice and no horizontal overflow`, async ({ page, request }) => {
		await setConnection(request, state);
		for (const [name, url] of PAGES) {
			await page.goto(url);
			const notice = page.locator(`main section.unsupported-panel[aria-label="${title}"]`);
			await expect(notice.first(), `${name} shows the notice for ${state}`).toBeVisible();
			await expect(notice.first().getByRole("heading", { level: 2 })).toContainText(title);
			// A tabbed page repeats the notice per tab; no other connection title may appear next to it.
			const others = Object.values(TITLES).filter((other) => other !== title).map((other) => `main section.unsupported-panel[aria-label="${other}"]`);
			await expect(page.locator(others.join(", ")), `${name} shows one title only`).toHaveCount(0);
			if (state === "checking") await expect(notice.first().locator("[data-pending-only]").first()).toBeVisible();
			if (state === "version-unconfirmed") await expect(notice.first().locator("[data-pending-only]"), `${name} settled notice has no pending markup`).toHaveCount(0);
			expect(await overflowsHorizontally(page), `${name} does not overflow`).toBe(false);
		}
	});
}
test("a connected server shows no notice on any dependent page", async ({ page }) => {
	for (const [name, url] of PAGES) {
		await page.goto(url);
		const titled = Object.values(TITLES).map((title) => `main section.unsupported-panel[aria-label="${title}"]`);
		await expect(page.locator(titled.join(", ")), name).toHaveCount(0);
	}
});
// The disabled write controls name the notice that explains them.
const DISABLED = [
	["/ui/mailboxes", "Create mailbox", "mailboxes-connection-notice"],
	["/ui/domains", "Create domain", "domains-connection-notice"],
	["/ui/aliases", "Create alias", "aliases-connection-notice"],
];
for (const [url, name, notice] of DISABLED) {
	test(`${name} is disabled while not connected and described by the notice`, async ({ page, request }) => {
		await setConnection(request, "not-connected");
		await page.goto(url);
		const button = page.getByRole("button", { name, exact: true }).or(page.getByRole("link", { name, exact: true })).first();
		await expect(button).toBeDisabled();
		await expect(button).toHaveAttribute("aria-describedby", notice);
		await expect(page.locator(`#${notice}`)).toContainText(TITLES["not-connected"]);
	});
}
