//
// tests/layout/browser/roles.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Controls without a permission are not offered (Requirements 32.2, 23.7). The read-only demo user only reads.
import { expect, test } from "./fixtures.mjs";
import { signIn, unsafeHeaders } from "./support.mjs";
// The spec changes server state (accounts, queue, sources, stored layout); each test starts from the server baseline.
test.use({ pristine: true });

test.use({ viewport: { width: 1280, height: 900 }, storageState: { cookies: [], origins: [] } });

const WRITE_CONTROLS = 'main button[type="submit"], main [data-dialog-open], main [hx-post]';

test.beforeEach(async ({ page }) => {
	await signIn(page, "viewer");
});

test("the read-only user sees the data but no control that changes it", async ({ page }) => {
	await page.goto("/ui/mailboxes");
	await expect(page.locator("main table").first()).toBeVisible();
	await expect(page.locator("#mailbox-create")).toHaveCount(0);
	await expect(page.locator(WRITE_CONTROLS)).toHaveCount(0);
	await page.goto("/ui/aliases");
	await expect(page.locator("main table").first()).toBeVisible();
	await expect(page.locator(WRITE_CONTROLS)).toHaveCount(0);
});

test("the read-only user cannot administer accounts", async ({ page }) => {
	await page.goto("/ui/administration");
	await expect(page.locator("main#main-content")).toBeVisible();
	await expect(page.locator('main [hx-post*="/ui/administration"]')).toHaveCount(0);
	await expect(page.locator('main form button[type="submit"]')).toHaveCount(0);
});

// DMS-AREA-001: the Data tab (retention and reset of stored data) is offered only with settings.manage, which only an Administrator holds.
test("the Data tab of the Administration is not offered to the read-only user or the operator", async ({ page, newContext }) => {
	await page.goto("/ui/administration");
	await expect(page.getByRole("tablist", { name: /Administration/ })).toBeVisible();
	await expect(page.getByRole("tab", { name: "Data" })).toHaveCount(0);
	await expect(page.locator("#admin-data-pane")).toHaveCount(0);
	const context = await newContext({ storageState: { cookies: [], origins: [] } });
	const operator = await context.newPage();
	await signIn(operator, "operator");
	await operator.goto("/ui/administration");
	await expect(operator.locator("main#main-content")).toBeVisible();
	await expect(operator.getByRole("tab", { name: "Data" })).toHaveCount(0);
	await expect(operator.locator("#admin-data-pane")).toHaveCount(0);
	const response = await operator.request.post("/ui/administration/data/reset", { failOnStatusCode: false, headers: await unsafeHeaders(context), form: { target: "dashboard_metrics", confirm: "yes", reauth_password: "x" } });
	expect(response.ok(), `operator reset answered ${response.status()}`).toBe(false);
	await context.close();
});
test("the Administrator is offered the Data tab", async ({ newContext }) => {
	const context = await newContext({ storageState: { cookies: [], origins: [] } });
	const admin = await context.newPage();
	await signIn(admin, "admin");
	await admin.goto("/ui/administration");
	await expect(admin.getByRole("tab", { name: "Data" })).toBeVisible();
	await context.close();
});
// The overview cards are always rendered; the three optional tiles of app/services/tiles.py are in the page but hidden.
const DASHBOARD_TILES = ["spam-rate", "traffic-24h", "quota-usage"];
const CARDS = ["system", "mail-flow", "open-issues", "mailboxes"];

test("the read-only user has the dashboard but no write control on the Changes view", async ({ page }) => {
	await page.goto("/ui/dashboard");
	for (const card of CARDS) await expect(page.locator(`#card-${card}`)).toBeVisible();
	const tiles = page.locator("article[data-tile]");
	await expect(tiles).toHaveCount(DASHBOARD_TILES.length);
	expect((await tiles.evaluateAll((nodes) => nodes.map((node) => node.dataset.tile))).sort()).toEqual([...DASHBOARD_TILES].sort());
	await page.goto("/ui/changes");
	await expect(page.locator('main [hx-post^="/ui/changes/"]')).toHaveCount(0);
	await expect(page.locator("main form#deviations-adopt, main form#starting-point")).toHaveCount(0);
});
