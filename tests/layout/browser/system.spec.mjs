//
// tests/layout/browser/system.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//
// The System page (DMS-TAB-002): the tab in the URL, reload and Back, the keys of the tab strip and the page without JavaScript.
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, visit } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });
const tab = (page, name) => page.getByRole("tab", { name, exact: true });

test("the active tab is in the URL and survives a reload and Back", async ({ page }) => {
	await page.goto("/ui/system");
	await expect(tab(page, "Overview")).toHaveAttribute("aria-selected", "true");
	await expect(page.getByRole("tabpanel")).toContainText("Versions and compatibility");
	await tab(page, "Services").click();
	await expect(page).toHaveURL(/\/ui\/system\?tab=services$/);
	await expect(tab(page, "Services")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#services-running")).toBeVisible();
	await page.reload();
	await expect(tab(page, "Services")).toHaveAttribute("aria-selected", "true");
	await page.goBack();
	await expect(page).toHaveURL(/\/ui\/system$/);
	await expect(tab(page, "Overview")).toHaveAttribute("aria-selected", "true");
	await page.goto("/ui/system?tab=unknown");
	await expect(tab(page, "Overview")).toHaveAttribute("aria-selected", "true");
});

test("the arrow keys, Home and End move between the tabs and Enter opens the focused one", async ({ page }) => {
	await page.goto("/ui/system");
	const strip = page.locator("[data-ui-url-tabs]");
	await expect(strip.locator("[role=tab][tabindex='-1']")).toHaveCount(1);
	await tab(page, "Overview").focus();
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
	await expect(page).toHaveURL(/\/ui\/system\?tab=services$/);
	await expect(tab(page, "Services")).toHaveAttribute("aria-selected", "true");
});

test("without JavaScript the page shows the tab of the URL and the tabs are links", async ({ newContext }) => {
	const context = await newContext({ javaScriptEnabled: false });
	const page = await context.newPage();
	await page.goto("/ui/system?tab=services");
	await expect(tab(page, "Services")).toHaveAttribute("aria-selected", "true");
	await expect(page.locator("#services-running")).toBeVisible();
	await expect(page.getByText("Versions and compatibility")).toHaveCount(0);
	await tab(page, "Overview").click();
	await expect(page).toHaveURL(/\/ui\/system\?tab=overview$/);
	await expect(page.getByText("Versions and compatibility")).toBeVisible();
});
test.describe("a service switch", () => {
	test.use({ pristine: true });
	test("stages on the Services tab, survives the live refresh and Anti-Spam offers none", async ({ page }) => {
		await page.goto("/ui/system?tab=services");
		const row = page.locator("main tr", { has: page.locator("th", { hasText: "clamav" }) });
		const toggle = row.getByRole("switch", { name: "Enable ClamAV" });
		await toggle.check();
		await expect(page.locator("[data-toast-status] .ui-notification-success", { hasText: "1 change staged." }).last()).toBeVisible();
		await expect(toggle).toBeChecked();
		await page.evaluate(() => document.body.dispatchEvent(new CustomEvent("dms-services-updated", { bubbles: true })));
		await expect(row.getByRole("switch", { name: "Enable ClamAV" })).toBeChecked();
		await expect(page.locator("#pending-changes .notification-badge")).toHaveText("1");
		await visit(page, "/ui/antispam");
		await expect(page.getByRole("switch", { name: /ClamAV|Postgrey/ })).toHaveCount(0);
	});
});
test.describe("the connection notice while the mail server is being read", () => {
	test.use({ pristine: true });
	const setConnection = async (request, state) => {
		expect((await request.post(`${CONTROL_URL}/external/connection?state=${state}`)).ok()).toBe(true);
	};
	test.afterEach(async ({ request }) => {
		await setConnection(request, "connected");
	});
	test("replaces itself once the connection is healthy", async ({ page, request }) => {
		await setConnection(request, "reading");
		await page.goto("/ui/system");
		const notice = page.locator("#system-connection-notice");
		await expect(notice).toContainText("Mail server is being read");
		await expect(notice).toHaveAttribute("data-pending-refresh", "");
		await setConnection(request, "connected");
		// The bounded refresh asks again after 5 s, so the state signal needs more than the default 5 s.
		await expect(notice).toHaveCount(0, { timeout: 12_000 });
		await expect(page.getByRole("tabpanel")).toContainText("Versions and compatibility");
	});
});
