//
// tests/layout/browser/roles.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Controls without a permission are not offered (Requirements 32.2, 23.7). The read-only demo user only reads.
import { expect, test } from "./fixtures.mjs";
import { signIn } from "./support.mjs";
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
