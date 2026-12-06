//
// tests/layout/browser/visual/wizard-views.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Visual regression of the setup wizard (DMS-GATE-005, user decision 6): every step, light and dark at
// 1280 and 375 px. Chromium only; the first-start application of onboarding-flow.mjs runs on a data directory of its own.
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, test as base } from "../fixtures.mjs";
import {
	HEALTH_TIMEOUT_MS, ORIGIN, expectStep, fillIdentity, flow, passProfile, passRecovery, reachSummary, signInAsNewAdministrator, startServer, stopServer, waitUntilServing, wizard,
} from "../onboarding-flow.mjs";
import { animationsSettled, settled as pageSettled, visit } from "../support.mjs";

// A refused postmaster login check answers 422 by design when the activation runs.
const test = base.extend({
	loginRefusals: [async ({ allow }, use) => {
		allow.status(422, "/ui/setup/activation/postmaster-login");
		await use();
	}, { auto: true }],
});
test.use({ baseURL: ORIGIN, storageState: { cookies: [], origins: [] }, reducedMotion: "reduce", deviceScaleFactor: 1 });
// Each test starts its own server, whose time counts toward the test; the walk through six views keeps the usual 30 s on top of it.
test.setTimeout(HEALTH_TIMEOUT_MS + 60_000);

const VIEWPORTS = [{ width: 1280, height: 800 }, { width: 375, height: 812 }];
const THEMES = ["light", "dark"];

test.beforeEach(async () => {
	flow.root = mkdtempSync(path.join(tmpdir(), "dms-e2e-visual-wizard-"));
	flow.server = startServer();
	await waitUntilServing();
});
test.afterEach(async ({ page }) => {
	try {
		// The live-update stream of an open page would end abruptly with the stopped server and show up as a failed request.
		await page.close();
	} finally {
		try {
			await stopServer();
		} finally {
			if (flow.root) rmSync(flow.root, { recursive: true, force: true });
		}
	}
});

// Footer: version and build hash. Wall-clock stamps and generated names are masked by their data attributes where a step shows them.
const VOLATILE = (page) => [page.locator(".app-footer"), page.locator("[data-recovery-state], .overview-meta, [data-actual-state-time]")];

async function settled(page) {
	await page.evaluate(() => document.fonts.ready);
	await expect.poll(() => page.evaluate(() => [...document.images].every((image) => image.complete))).toBe(true);
	// No XHR or live refresh runs and no pending fragment is still loading (aria-busy).
	await pageSettled(page);
	await expect(page.locator('[aria-busy="true"]')).toHaveCount(0);
	await animationsSettled(page);
}
/** The scrolling box differs by width (main.page-content on desktop, .app-shell on a phone); this ends the nearest one that overflows. */
async function scrollContentToEnd(page) {
	const handle = await page.evaluateHandle(() => {
		for (let element = document.querySelector("main.page-content"); element; element = element.parentElement) {
			if (element.scrollHeight > element.clientHeight && /auto|scroll/.test(getComputedStyle(element).overflowY)) return element;
		}
		return document.scrollingElement;
	});
	await handle.evaluate((element) => { element.scrollTop = element.scrollHeight; });
	await expect.poll(() => handle.evaluate((element) => element.scrollTop > 0 && element.scrollTop + element.clientHeight >= element.scrollHeight - 1)).toBe(true);
}
async function expectView(page, step, theme, width) {
	await settled(page);
	await expect(page).toHaveScreenshot([`wizard-${step}-${theme}-${width}.png`], { mask: VOLATILE(page) });
}

for (const viewport of VIEWPORTS) {
	for (const theme of THEMES) {
		test.describe(`${theme} ${viewport.width}px`, () => {
			test.use({ viewport, colorScheme: theme });

			test("every step", async ({ page }) => {
				const view = (step) => expectView(page, step, theme, viewport.width);
				await signInAsNewAdministrator(page);
				await visit(page, "/ui/setup");
				await expectStep(page, "identity");
				await view("identity");
				await fillIdentity(page);
				await wizard(page).locator('form[aria-label="Mail server identity"] button[type="submit"]').click();
				await expectStep(page, "tls");
				await view("tls");
				await wizard(page).locator('form[aria-label="TLS certificate"] button[type="submit"]').click();
				await expectStep(page, "profile");
				await view("profile");
				await passProfile(page);
				await view("recovery");
				await passRecovery(page);
				await view("summary");
			});

			test("identity step scrolled to the end", async ({ page }) => {
				await signInAsNewAdministrator(page);
				await visit(page, "/ui/setup");
				await expectStep(page, "identity");
				await settled(page);
				await scrollContentToEnd(page);
				await expectView(page, "identity-end", theme, viewport.width);
			});
			test("activation view", async ({ page }) => {
				await reachSummary(page);
				// Unscripted, the test server shows no running mail server and the activation ends in "not reachable" (see onboarding_server.py).
				writeFileSync(path.join(flow.root, "probe.json"), JSON.stringify({ mode: "healthy" }));
				await page.getByRole("button", { name: "Set up and start the mail server" }).click();
				await expect(page.locator("[data-activation-panel]")).toBeVisible();
				await expect(page.locator("[data-activation-done]")).toBeVisible({ timeout: 15_000 });
				await expect(wizard(page)).toBeVisible();
				await expectView(page, "activation", theme, viewport.width);
			});
		});
	}
}
