//
// tests/layout/browser/onboarding.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// First start and the guided setup page (flow). Each test starts the real application on a data directory of its own, empty
// unless the scenario names another start state. Waiting is done on state signals only.
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, test as base } from "./fixtures.mjs";
import { expectContrastTiers, setTheme } from "./support.mjs";
import {
	HEALTH_TIMEOUT_MS, IDENTITY, NEW_PASSWORD, ORIGIN, credential, expectStep, fillIdentity, flow, heading, login, passIdentityAndTls, passProfile, passVersion, reachSummary, signInAsNewAdministrator, startServer, stopServer, waitUntilServing, wizard,
} from "./onboarding-flow.mjs";

// A refused postmaster login check answers 422 by design; the specs run that real flow.
const test = base.extend({
	loginRefusals: [async ({ allow }, use) => {
		allow.status(422, "/ui/setup/activation/postmaster-login");
		await use();
	}, { auto: true }],
});
test.use({ baseURL: ORIGIN, storageState: { cookies: [], origins: [] } });
// Each test starts its own server in beforeEach, whose time counts toward the test; the scenario keeps the usual 30 s on top of the health wait.
test.setTimeout(HEALTH_TIMEOUT_MS + 30_000);



test.beforeEach(async () => {
	windowSeconds = SHORT_WINDOW;
	flow.root = mkdtempSync(path.join(tmpdir(), "dms-e2e-onboarding-"));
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

/** Clicks submit and returns the answer of this form once it replaced the submitted form in the page. */
async function submitForm(page, form) {
	const endpoint = await form.getAttribute("hx-post");
	expect(endpoint, "the submitted form posts through htmx").toBeTruthy();
	const submitted = await form.elementHandle();
	try {
		const answer = page.waitForResponse((response) => response.request().method() === "POST" && new URL(response.url()).pathname === endpoint);
		await form.locator('button[type="submit"]').click();
		const response = await answer;
		await response.finished();
		await page.waitForFunction((element) => !element.isConnected, submitted);
		return response;
	} finally {
		await submitted.dispose();
	}
}
/** The answer of a submitted form never carries the secret that was typed into it. */
async function expectAnswerWithout(response, secret) {
	expect(await response.text()).not.toContain(secret);
}
/** The server-rendered markup, attributes included, never carries the secret; typed field values are not part of it. */
async function expectNotRendered(page, secret) {
	expect(await page.content()).not.toContain(secret);
}
/** No file of the data directory holds the plaintext secret; only <root>/probe.json, which scripts the mail server of this spec, is exempt. */
function expectNotStored(secret) {
	const holders = [];
	const scripted = path.join(flow.root, "probe.json");
	const walk = (directory) => {
		for (const entry of readdirSync(directory, { withFileTypes: true })) {
			const file = path.join(directory, entry.name);
			if (entry.isDirectory()) walk(file);
			else if (entry.isFile() && file !== scripted && readFileSync(file).includes(secret)) holders.push(path.relative(flow.root, file));
		}
	};
	walk(flow.root);
	expect(holders).toEqual([]);
}

/** Restarts the application on the same data directory and returns to the setup page, signing in again if the session ended. */
async function restartAndResumeSetup(page) {
	// Leave the page first: its live-update reconnect would fetch against the stopped server, which WebKit reports as a page error.
	// A real same-origin navigation explains the stream's abort in every engine (about:blank sends no request); the routed page
	// has no live stream, no CSP to trip WebKit's injected styles, and a data: icon so no favicon request reaches the stopped server.
	const away = "/__left-for-restart";
	await page.route(away, (route) => route.fulfill({ contentType: "text/html", body: '<!doctype html><title>away</title><link rel="icon" href="data:,">' }));
	await page.goto(away);
	await page.unroute(away);
	await stopServer();
	flow.server = startServer(serverEnv());
	await waitUntilServing();
	await page.goto("/ui/setup");
	if (/\/ui\/login/.test(page.url())) {
		await login(page, flow.adminName, NEW_PASSWORD);
		await page.waitForURL((url) => !url.pathname.endsWith("/login"));
		await page.goto("/ui/setup");
	}
}

// --- the guided progress -----------------------------------------------------------------------------------------
const primary = (page) => page.getByRole("button", { name: "Set up and start the mail server" });
const WIZARD_ROOT = "#wizard-step";
const panel = (page) => page.locator("[data-activation-panel]");
const item = (page, name) => page.locator(`[data-item="${name}"]`);
const failure = (page) => page.locator("[data-activation-failure]");
const connection = (page) => page.locator("[data-activation-connection]");
const spinner = (page) => page.locator("[data-activation-spinner]");
const done = (page) => page.locator("[data-activation-done]");
const ITEMS = ["configuration_written", "mail_server_reachable", "tls_configuration", "postmaster_authentication"];
/** Scripts what the running mail server looks like to the measurement (see onboarding_server.py). */
const scriptServer = (mode, password) => writeFileSync(path.join(flow.root, "probe.json"), JSON.stringify({ mode, password }));
/** The server paces its measurements and sends a hint on each state change; the item state is the signal, not elapsed time. */
const POLL = { timeout: 15_000 };
async function startSetup(page) {
	await primary(page).click();
	await expect(panel(page)).toBeVisible();
}
// A scenario that waits for the start window to end keeps the short one; one that must stay in it sets a long one.
const SHORT_WINDOW = "4";
const LONG_WINDOW = "60";
let windowSeconds = SHORT_WINDOW;
const serverEnv = () => ({ DMS_MANAGER_E2E_GRACE_SECONDS: windowSeconds });
/** Restarts the server on the same data directory with another start window; later restarts keep it. */
async function restartWithWindow(seconds) {
	await stopServer();
	windowSeconds = seconds;
	flow.server = startServer(serverEnv());
	await waitUntilServing();
}
/** Counts the answers of the progress reload, so a test waits for "N more reloads happened" instead of for elapsed time. */
function countPolls(page) {
	const counter = { answers: 0, inFlight: 0 };
	const isProgress = (request) => new URL(request.url()).pathname === "/ui/setup/activation/progress";
	page.on("request", (request) => {
		if (isProgress(request)) counter.inFlight += 1;
	});
	page.on("requestfinished", (request) => {
		if (isProgress(request)) counter.inFlight -= 1;
	});
	page.on("requestfailed", (request) => {
		if (isProgress(request)) counter.inFlight -= 1;
	});
	page.on("response", (response) => {
		if (isProgress(response.request())) counter.answers += 1;
	});
	return counter;
}
/** A test that ends while a reload is in flight would have it cancelled by the closing page, which the diagnostics report. */
const reloadsSettled = (counter) => expect.poll(() => counter.inFlight, POLL).toBe(0);
/** A back/forward-cache round trip reconnects the event stream, whose resync reloads the progress once without a state change. */
async function resyncAfterReconnect(page, counter) {
	await reloadsSettled(counter);
	const before = counter.answers;
	let streams = 0;
	const countStream = (request) => {
		if (new URL(request.url()).pathname === "/ui/events") streams += 1;
	};
	page.on("request", countStream);
	try {
		await page.evaluate(() => {
			window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true }));
			window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
		});
		await expect.poll(() => streams, POLL).toBeGreaterThan(0);
		await expect.poll(() => counter.answers, POLL).toBeGreaterThan(before);
	} finally {
		page.off("request", countStream);
	}
}
/**
 * Records inside the page what a calm start must never show (an error box, a connection notice, a failed or
 * action-required item, an item passed before its predecessor), every sentence the live region received and every
 * write to the checklist, so a test can prove that an unchanged poll touches neither.
 */
async function watchActivation(page) {
	await page.evaluate((order) => {
		const record = { violations: [], live: [], checklistWrites: 0 };
		window.__activation = record;
		const scan = (mutations) => {
			const errorBox = document.querySelector("[data-activation-failure]");
			if (errorBox && !errorBox.hidden) record.violations.push("error box shown");
			const notice = document.querySelector("[data-activation-connection]");
			if (notice && !notice.hidden) record.violations.push("connection notice shown");
			let open = false;
			for (const name of order) {
				const state = document.querySelector(`[data-item="${name}"]`)?.dataset.state;
				if (state === "failed" || state === "action_required") record.violations.push(`${name} is ${state}`);
				if (state === "passed" && open) record.violations.push(`${name} passed before its predecessor`);
				if (state !== "passed") open = true;
			}
			const live = document.querySelector("[data-activation-live]")?.textContent ?? "";
			if (live && record.live.at(-1) !== live) record.live.push(live);
			for (const mutation of mutations) {
				const node = mutation.target.nodeType === Node.ELEMENT_NODE ? mutation.target : mutation.target.parentElement;
				if (node?.closest("[data-activation-checklist]")) record.checklistWrites += 1;
			}
		};
		new MutationObserver(scan).observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true });
		scan([]);
	}, ITEMS);
}
const watched = (page) => page.evaluate(() => structuredClone(window.__activation));
const overflows = (page) => page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);

test.describe("first start with an empty data directory", () => {
	test("forces the password change at the first login and then offers the setup", async ({ page }) => {
		const initial = credential();
		await login(page, initial.username, initial.password);
		await page.waitForURL(/\/ui\/change-password/);
		await page.goto("/ui/setup");
		await expect(page).toHaveURL(/\/ui\/change-password/);
		await page.locator('input[name="new_password"]').fill(NEW_PASSWORD);
		await page.locator('input[name="confirm_password"]').fill(NEW_PASSWORD);
		await page.locator('form button[type="submit"]').click();
		await page.waitForURL(/\/ui\/login/);

		// A rejected sign-in is posted outside the page: a page submit would be cut off by the next navigation.
		const rejected = await page.request.post("/ui/login", {
			form: { name: initial.username, password: initial.password },
			headers: { Origin: ORIGIN, "HX-Request": "true" },
		});
		expect(rejected.status()).toBe(401);

		await login(page, initial.username, NEW_PASSWORD);
		await page.waitForURL((url) => !url.pathname.endsWith("/login") && !url.pathname.endsWith("/change-password"));
		await page.goto("/ui/setup");
		await expectStep(page, "version");
		await expect(wizard(page).locator("[data-version-check]")).toContainText("Declared, not measured");
		await expect(wizard(page).getByRole("button", { name: "Continue" })).toBeEnabled();
		await expect(page.locator(".wizard-status")).toHaveCount(0);
		await passVersion(page);
		await expect(page.locator(".wizard-status")).toHaveCount(0);
	});
});

test.describe("first-start dialog", () => {
	const prompt = (page) => page.getByRole("dialog", { name: "New setup detected" });
	const setupEntry = (page) => page.locator('.app-nav a[href="/ui/setup"]');
	test("opens on the first page view with the focus on Yes and Yes leads to the setup page", async ({ page }) => {
		await signInAsNewAdministrator(page, { prompt: true });
		await page.goto("/ui/dashboard");
		await expect(prompt(page)).toBeVisible();
		await expect(prompt(page)).toContainText("Do you want to start the setup wizard now?");
		await expect(prompt(page).getByRole("link", { name: "Yes" })).toBeFocused();
		for (let press = 0; press < 5; press += 1) {
			await page.keyboard.press("Tab");
			// A modal dialog makes the page behind inert; Tab may only reach the dialog or leave the document.
			expect(await page.evaluate(() => document.activeElement === document.body || document.activeElement.closest("dialog")?.id === "setup-prompt")).toBe(true);
		}
		await prompt(page).getByRole("link", { name: "Yes" }).click();
		await expect(page).toHaveURL(/\/ui\/setup$/);
		await passVersion(page);
		await expect(prompt(page)).toHaveCount(0);
		await expect(setupEntry(page)).toHaveAttribute("aria-current", "page");
	});
	test("No and Escape close it for this browser session and the sidebar keeps the way into the setup", async ({ page }) => {
		await signInAsNewAdministrator(page, { prompt: true });
		await page.goto("/ui/mailboxes");
		await prompt(page).getByRole("button", { name: "No" }).click();
		await expect(prompt(page)).toBeHidden();
		await page.reload();
		await expect(page.locator("#setup-prompt")).toBeHidden();
		await page.evaluate(() => window.sessionStorage.clear());
		await page.reload();
		await expect(prompt(page)).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(prompt(page)).toBeHidden();
		await page.reload();
		await expect(page.locator("#setup-prompt")).toBeHidden();
		await setupEntry(page).click();
		await expect(page).toHaveURL(/\/ui\/setup$/);
		await passVersion(page);
	});
	test("Don't ask me again survives a new browser session and never hides the setup", async ({ page }) => {
		await signInAsNewAdministrator(page, { prompt: true });
		await page.goto("/ui/dashboard");
		await prompt(page).getByRole("button", { name: "Don't ask me again" }).click();
		await expect(prompt(page)).toBeHidden();
		await page.evaluate(() => window.sessionStorage.clear());
		await page.reload();
		await expect(page.locator("#setup-prompt")).toBeHidden();
		await expect(setupEntry(page)).toBeVisible();
		await page.goto("/ui/setup");
		await passVersion(page);
	});
});
test.describe("guided setup page", () => {
	test("refreshes passed checklist steps when the activation stays in progress", async ({ page }) => {
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		scriptServer("unreachable");
		const reloads = countPolls(page);
		await startSetup(page);
		await expect(item(page, "mail_server_reachable")).toHaveAttribute("data-state", "checking", POLL);
		await expect(item(page, "tls_configuration")).toHaveAttribute("data-state", "pending");
		const before = reloads.answers;
		scriptServer("ready_waiting_login");
		await expect.poll(() => reloads.answers, POLL).toBeGreaterThan(before);
		await expect(item(page, "mail_server_reachable")).toHaveAttribute("data-state", "passed");
		await expect(item(page, "tls_configuration")).toHaveAttribute("data-state", "passed");
		await expect(item(page, "postmaster_authentication")).toHaveAttribute("data-state", "checking");
		await expect(panel(page)).toHaveAttribute("data-phase", "checking");
		await expect(done(page)).toBeHidden();
	});
	test("a lost event stream is shown, requests no progress meanwhile and reloads once after the real reconnect", async ({ page }) => {
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		scriptServer("unreachable");
		const reloads = countPolls(page);
		const requested = { count: 0 };
		page.on("request", (request) => {
			if (new URL(request.url()).pathname === "/ui/setup/activation/progress") requested.count += 1;
		});
		await startSetup(page);
		await expect(item(page, "mail_server_reachable")).toHaveAttribute("data-state", "checking", POLL);
		const attempts = { count: 0 };
		// An immediately ending event stream simulates a dropped stream; a refused connection would log a console error in Firefox.
		await page.route("**/ui/events", (route) => {
			attempts.count += 1;
			return route.fulfill({ status: 200, contentType: "text/event-stream", body: "" });
		});
		// A persisted pagehide closes the real stream as a cache entry does; the pageshow then meets a stream that ends at once.
		// A served empty stream loses it like an abort would, but Firefox logs no console error for it.
		await page.evaluate(() => {
			window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true }));
			window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
		});
		await expect(page.locator("#live-status")).toHaveAttribute("data-state", "reconnecting", POLL);
		await expect(page.locator("#live-status")).toContainText("Live updates interrupted. Reconnecting.");
		scriptServer("ready_waiting_login");
		await reloadsSettled(reloads);
		const lostAt = requested.count;
		// Three refused attempts span the backoff steps, which is longer than any removed progress poll.
		await expect.poll(() => attempts.count, POLL).toBeGreaterThanOrEqual(3);
		expect(requested.count).toBe(lostAt);
		await page.unroute("**/ui/events");
		await expect(page.locator("#live-status")).toHaveAttribute("data-state", "connected", POLL);
		await expect.poll(() => requested.count, POLL).toBe(lostAt + 1);
		await expect(item(page, "mail_server_reachable")).toHaveAttribute("data-state", "passed", POLL);
		expect(reloads.answers).toBeGreaterThan(0);
	});
	test("ticks the checks off by itself during a normal delayed start and stays calm meanwhile", async ({ page }) => {
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		await expect(page.locator("dialog")).toHaveCount(0);
		await expect(primary(page)).toHaveCount(1);
		await expect(wizard(page).locator('input[type="checkbox"]')).toHaveCount(0);
		scriptServer("unreachable");
		const polls = countPolls(page);
		await startSetup(page);
		await watchActivation(page);
		await expect(heading(page)).toHaveText("Checks in progress...");
		await expect(panel(page)).toContainText("Checks run automatically.");
		await expect(spinner(page)).toBeVisible();
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		const reachable = item(page, "mail_server_reachable");
		await expect(reachable).toHaveAttribute("data-state", "checking");
		await expect(reachable).toContainText("Starting Mail Server! Please wait ...", POLL);
		// The spinner marks the running check only, and the phase line names it.
		await expect(reachable.locator("[data-activation-spinner]")).toBeVisible();
		await expect(page.locator("[data-activation-current]")).toHaveText("Now checking: Mail server reachable (2 of 4).");
		// Several reloads with the server still down: no new sentence for a screen reader, no write to the checklist, no error.
		const settled = await watched(page);
		for (let reload = 0; reload < 3; reload += 1) await resyncAfterReconnect(page, polls);
		const later = await watched(page);
		expect(later.live).toEqual(settled.live);
		expect(later.checklistWrites).toBe(settled.checklistWrites);
		await expect(item(page, "tls_configuration")).toHaveAttribute("data-state", "pending");
		await expect(item(page, "postmaster_authentication")).toHaveAttribute("data-state", "pending");
		await expect(failure(page)).toBeHidden();
		await expect(connection(page)).toBeHidden();
		await expect(done(page)).toBeHidden();
		await expect(page.locator("main")).not.toContainText("docker compose");
		scriptServer("healthy");
		await expect(done(page)).toBeVisible(POLL);
		await expect(heading(page)).toHaveText("The mail server is set up");
		for (const name of ITEMS) await expect(item(page, name)).toHaveAttribute("data-state", "passed");
		await expect(spinner(page)).toBeHidden();
		await expect(page.locator("[data-activation-current]")).toBeHidden();
		const finished = await watched(page);
		expect(finished.violations).toEqual([]);
		expect(finished.live.at(-1)).toBe("Setup complete. Setup checks passed.");
		expect(new Set(finished.live).size).toBe(finished.live.length);
		// Passed setup checks never read as proof of production; the dashboard names the open readiness items.
		await expect(page.locator("main")).not.toContainText("All checks passed");
		await page.getByRole("link", { name: "Go to the dashboard" }).click();
		await expect(page).toHaveURL(/\/ui\/dashboard$/);
	});
	test("keeps the summary and names the problem when the step answer after the activation is unusable", async ({ page }) => {
		await reachSummary(page);
		await page.route("**/ui/setup/step", (route) => route.fulfill({ status: 200, contentType: "text/html", body: "<p>maintenance</p>" }));
		await primary(page).click();
		await expect(page.locator("[data-activate-error]")).toBeVisible();
		await expect(page.locator("[data-problem-value]")).toHaveText("/ui/setup/step");
		await expect(primary(page)).toBeEnabled();
		await expect(page.locator(WIZARD_ROOT)).toHaveCount(1);
	});
	test("rebuilds the progress after a reload during the setup without an error", async ({ page }) => {
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		scriptServer("unreachable");
		await startSetup(page);
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		await expect(item(page, "mail_server_reachable")).toContainText("Starting Mail Server! Please wait ...", POLL);
		await page.reload();
		await watchActivation(page);
		await expect(panel(page)).toBeVisible();
		await expect(primary(page)).toHaveCount(0);
		await expect(page.locator("#identity-hostname")).toHaveCount(0);
		await expect(heading(page)).toHaveText("Checks in progress...");
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		await expect(item(page, "mail_server_reachable")).toHaveAttribute("data-state", "checking");
		await expect(failure(page)).toBeHidden();
		scriptServer("healthy");
		await expect(done(page)).toBeVisible(POLL);
		expect((await watched(page)).violations).toEqual([]);
	});
	test("a server that never answers ends in one precise message, collapsed details and a targeted retry", async ({ page }) => {
		await reachSummary(page);
		scriptServer("unreachable");
		await startSetup(page);
		const reachable = item(page, "mail_server_reachable");
		await expect(reachable).toHaveAttribute("data-state", "failed", POLL);
		await expect(heading(page)).toHaveText("The setup stopped");
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed");
		// A check whose prerequisite is missing stays pending; it is not reported as failed.
		await expect(item(page, "tls_configuration")).toHaveAttribute("data-state", "pending");
		await expect(item(page, "postmaster_authentication")).toHaveAttribute("data-state", "pending");
		await expect(spinner(page)).toBeHidden();
		await expect(failure(page)).toBeVisible();
		await expect(panel(page).locator(".ui-notification:not([hidden])")).toHaveCount(1);
		await expect(failure(page).locator("[data-error-cause]")).toContainText("did not become reachable");
		await expect(failure(page).locator("[data-error-item]")).toHaveText("Mail server reachable");
		const mainText = await failure(page).locator("[data-error-cause], [data-error-item], [data-error-value], [data-error-correction]").allTextContents();
		expect(mainText.join(" ")).not.toContain("docker compose");
		const technical = failure(page).locator("[data-error-technical]");
		const lines = failure(page).locator("[data-technical-lines]");
		await expect(technical).toBeVisible();
		expect(await technical.evaluate((element) => element.open)).toBe(false);
		await expect(lines).toBeHidden();
		// Keyboard: the summary opens with Enter, and the details reflow at every width.
		await technical.locator("summary").focus();
		await page.keyboard.press("Enter");
		await expect(lines).toContainText("docker compose ps");
		for (const size of [{ width: 320, height: 640 }, { width: 375, height: 667 }, { width: 768, height: 1024 }, { width: 1280, height: 800 }]) {
			await page.setViewportSize(size);
			expect(await overflows(page), `${size.width}px`).toBe(false);
		}
		const retry = failure(page).getByRole("button", { name: "Try again" });
		await technical.locator("summary").focus();
		for (let presses = 0; presses < 8 && !(await retry.evaluate((element) => element === document.activeElement)); presses += 1) {
			await page.keyboard.press("Tab");
		}
		await expect(retry).toBeFocused();
		scriptServer("healthy");
		await page.keyboard.press("Enter");
		await expect(done(page)).toBeVisible(POLL);
		for (const name of ITEMS) await expect(item(page, name)).toHaveAttribute("data-state", "passed");
		await expect(failure(page)).toBeHidden();
	});
	test("a certificate or configuration mismatch names the check once, keeps diagnostics collapsed and recovers through the retry", async ({ page }) => {
		await reachSummary(page);
		scriptServer("deviating");
		await startSetup(page);
		const failed = item(page, "tls_configuration");
		await expect(failed).toHaveAttribute("data-state", "failed", POLL);
		await expect(heading(page)).toHaveText("The setup stopped");
		await expect(item(page, "mail_server_reachable")).toHaveAttribute("data-state", "passed");
		await expect(item(page, "postmaster_authentication")).toHaveAttribute("data-state", "pending");
		await expect(panel(page).locator(".ui-notification:not([hidden])")).toHaveCount(1);
		await expect(failure(page).locator("[data-error-cause]")).toContainText("does not use the wizard's values");
		await expect(failure(page).locator("[data-error-value]")).toHaveText(IDENTITY.hostname);
		const lines = failure(page).locator("[data-technical-lines]");
		await expect(lines).toBeHidden();
		await failure(page).locator("summary").click();
		await expect(lines).toContainText("mail.other-name.test");
		await expect(lines).toContainText(`the wizard set '${IDENTITY.hostname}'`);
		await expect(done(page)).toBeHidden();
		scriptServer("healthy");
		await page.getByRole("button", { name: "Try again" }).click();
		await expect(done(page)).toBeVisible(POLL);
		await expect(failed).toHaveAttribute("data-state", "passed");
		await expect(failure(page)).toBeHidden();
	});
	test("keeps the last state and says so while the status cannot be read, then recovers", async ({ page, allow }) => {
		allow.status(503, "/ui/setup/activation/progress");
		await page.clock.install();
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		scriptServer("unreachable");
		const reloads = countPolls(page);
		await startSetup(page);
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		// The measurement that words the item as "starting" sends one more hint; only after it is no hint left on its way to the route.
		await expect(item(page, "mail_server_reachable")).toContainText("Starting Mail Server! Please wait ...", POLL);
		const progress = "**/ui/setup/activation/progress";
		const refused = { requests: 0 };
		await page.route(progress, (route) => {
			refused.requests += 1;
			return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { cause: "The manager is busy." } }) });
		});
		const reloadStatus = connection(page).getByRole("button", { name: "Reload status" });
		await resyncAfterReconnect(page, reloads);
		await expect(connection(page)).toBeVisible(POLL);
		await expect(connection(page)).toContainText("The manager is busy. The last known state stays on screen");
		await expect(reloadStatus).toBeVisible();
		await expect(spinner(page)).toBeHidden();
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed");
		// The reconnect resync asked exactly once; the page clock jumps past the former 2.5 s poll, so a timer would have fired.
		await page.clock.fastForward(6_000);
		expect(refused.requests).toBe(1);
		await reloadStatus.click();
		await expect.poll(() => refused.requests, POLL).toBe(2);
		await page.clock.fastForward(6_000); // one click is exactly one request
		expect(refused.requests).toBe(2);
		await expect(reloadStatus).toBeVisible();
		await page.unroute(progress);
		await reloadStatus.click();
		await expect(connection(page)).toBeHidden(POLL);
		await expect(reloadStatus).toBeHidden();
		await expect(spinner(page)).toBeVisible();
	});
	test("honours reduced motion and keeps the contrast in the light and the dark theme", async ({ page }) => {
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		scriptServer("unreachable");
		await startSetup(page);
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		const animation = () => spinner(page).evaluate((element) => getComputedStyle(element).animationName);
		await page.emulateMedia({ reducedMotion: "no-preference" });
		await expect.poll(animation).not.toBe("none");
		await page.emulateMedia({ reducedMotion: "reduce" });
		await expect.poll(animation).toBe("none");
		for (const theme of ["dark", "light"]) {
			await setTheme(page, theme);
			await expectContrastTiers(page, "#wizard-step", `${theme} activation progress`);
		}
	});
	test("refuses invalid input with field errors, keeps the entries and never echoes a password", async ({ page, allow }) => {
		allow.status(422, `${ORIGIN}/ui/setup/identity`);
		allow.status(422, `${ORIGIN}/ui/setup/tls`);
		await signInAsNewAdministrator(page);
		await page.goto("/ui/setup");
		await passVersion(page);
		const identityForm = wizard(page).locator('form[aria-label="Mail server identity"]');
		await submitForm(page, identityForm);
		await expect(page.locator('[aria-invalid="true"]').first()).toBeFocused();
		await fillIdentity(page, { hostname: "mail.example.org", mail_domain: "example.org" });
		const refusedIdentity = await submitForm(page, identityForm);
		await expectAnswerWithout(refusedIdentity, IDENTITY.postmaster_password);
		await expect(wizard(page).locator('[aria-invalid="true"]').first()).toBeVisible();
		await expect(page.locator("#identity-hostname")).toHaveValue("mail.example.org");
		await expect(page.locator("#identity-postmaster_password")).toHaveValue("");
		await expectNotRendered(page, IDENTITY.postmaster_password);
		await expect(page.locator("#identity-postmaster_address")).toHaveCount(0);
		await fillIdentity(page, { mail_domain: "acme-mail.net" });
		await expect(wizard(page).locator("[data-postmaster-address]")).toHaveText("postmaster@acme-mail.net");
		await fillIdentity(page);
		await submitForm(page, identityForm);
		await expectStep(page, "tls");
		const tlsForm = wizard(page).locator('form[aria-label="TLS certificate"]');
		await expect(page.locator("#tls-acknowledge_untrusted")).toHaveCount(0);
		await page.locator("#tls-mode-existing").check();
		await page.locator("#tls-certificate_pem").fill("not a certificate");
		await page.locator("#tls-private_key_pem").fill("not a key");
		await tlsForm.locator('button[type="submit"]').click();
		await expect(page.locator("#tls-certificate_pem")).toHaveAttribute("aria-invalid", "true");
		await expect(wizard(page)).not.toContainText("not a key");
		await expectNotRendered(page, "not a key");
		await page.locator("#tls-mode-self").check();
		await tlsForm.locator('button[type="submit"]').click();
		await expectStep(page, "profile");
		await passProfile(page);
		await expectStep(page, "recovery");
		await expect(wizard(page).locator('form[aria-label="Confirm the recovery package"] button[type="submit"]')).toBeDisabled();
	});
	test("DMS-WIZ-002: every step marker is a glyph and every step names its state in words, so colour never carries it alone", async ({ page }) => {
		await signInAsNewAdministrator(page);
		await page.goto("/ui/setup");
		await passVersion(page);
		await expectStep(page, "identity");
		const steps = await page.locator(".wizard-step").evaluateAll((nodes) => nodes.map((node) => ({
			state: node.dataset.state,
			current: node.getAttribute("aria-current"),
			glyph: node.querySelector(".wizard-step-marker").textContent.trim(),
			word: node.querySelector(".wizard-step-title .u-visually-hidden")?.textContent.trim() ?? "",
		})));
		expect(steps.map((step) => step.state)).toEqual(expect.arrayContaining(["done", "current", "todo"]));
		const words = { done: "Done:", current: "Current step:", todo: "Not available yet:" };
		for (const [index, step] of steps.entries()) {
			expect(step.word, `step ${index + 1} state word`).toBe(words[step.state]);
			expect(step.glyph, `step ${index + 1} marker glyph`).toBe(step.state === "done" ? "check" : String(index));
			expect(step.current).toBe(step.state === "current" ? "step" : null);
		}
	});
	test("DMS-WIZ-004: the wizard controls take the shared focus outline", async ({ page }) => {
		await signInAsNewAdministrator(page);
		await page.goto("/ui/setup");
		await passVersion(page);
		await expectStep(page, "identity");
		const outline = (element) => {
			const style = getComputedStyle(element);
			return [style.outlineStyle, style.outlineWidth, style.outlineColor, style.outlineOffset].join(" ");
		};
		// A key press makes the following programmatic focus match :focus-visible.
		await page.keyboard.press("Tab");
		await page.evaluate(() => document.body.insertAdjacentHTML("beforeend", '<button id="focus-probe" type="button">Probe</button>'));
		await page.locator("#focus-probe").focus();
		const shared = await page.locator("#focus-probe").evaluate(outline);
		expect(shared).toMatch(/^solid 3px /);
		for (const control of [page.locator("#identity-hostname"), wizard(page).locator('button[type="submit"]'), wizard(page).locator("#wizard-heading")]) {
			await control.focus();
			expect(await control.evaluate(outline)).toBe(shared);
		}
	});
	test("the postmaster password has a closed requirements panel, Generate, and opens the panel when refused", async ({ page, allow }) => {
		allow.status(422, `${ORIGIN}/ui/setup/identity`);
		await signInAsNewAdministrator(page);
		await page.goto("/ui/setup");
		await passVersion(page);
		const identityForm = wizard(page).locator('form[aria-label="Mail server identity"]');
		const input = page.locator("#identity-postmaster_password");
		const panel = identityForm.locator("[data-password-requirements]");
		await expect(panel).not.toHaveAttribute("open", "");
		await expect(panel.locator("[data-req-summary]")).toHaveText("Password requirements");
		const copy = identityForm.getByRole("button", { name: "Copy to clipboard", exact: true });
		await expect(copy).toBeHidden();
		await identityForm.getByRole("button", { name: "Generate password", exact: true }).click();
		await expect(input).toHaveValue(/\S{16}/);
		await expect(copy).toBeVisible();
		await expect(panel.locator("[data-req-summary]")).toHaveText("All requirements met");
		await expect(panel).not.toHaveAttribute("open", "");
		await fillIdentity(page, { hostname: "mail.example.org", mail_domain: "example.org", postmaster_password: "" });
		await submitForm(page, identityForm);
		await expect(page.locator("#identity-postmaster_password")).toHaveAttribute("aria-invalid", "true");
		await expect(identityForm.locator("[data-password-requirements]")).toHaveAttribute("open", "");
	});
});

test.describe("cancel and resume", () => {
	test("resumes the entered identity after navigation and clears it only after confirmed cancellation", async ({ page }) => {
		await signInAsNewAdministrator(page);
		await passIdentityAndTls(page);
		await page.goto("/ui/dashboard");
		await page.goto("/ui/setup");
		await expectStep(page, "profile");
		await expect(wizard(page)).toContainText(IDENTITY.hostname);
		page.once("dialog", (dialog) => dialog.dismiss());
		await wizard(page).getByRole("button", { name: "Cancel setup" }).click();
		await expectStep(page, "profile");
		page.once("dialog", (dialog) => dialog.accept());
		await wizard(page).getByRole("button", { name: "Cancel setup" }).click();
		await passVersion(page);
		await expect(page.locator("#identity-hostname")).toHaveValue("");
	});
	test("resumes after the application restarted on the same data directory", async ({ page }) => {
		await signInAsNewAdministrator(page);
		await passIdentityAndTls(page);
		await restartAndResumeSetup(page);
		await expectStep(page, "profile");
		await expect(wizard(page)).toContainText(IDENTITY.hostname);
	});
});

test.describe("interrupted first start", () => {
	const loginPrompt = (page) => page.locator("[data-login-prompt]");
	const PROMPT = "The mail server is ready for its final authentication check. Enter the postmaster password once to continue.";

	/** A manager restart in the middle of the check: the plaintext postmaster password is gone, the data stays. */
	async function restartAfterActivation(page) {
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		scriptServer("unreachable", IDENTITY.postmaster_password);
		const reloads = countPolls(page);
		await startSetup(page);
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		// Leaving the page cancels a reload in flight; the "starting" wording is the last change that sends a hint during the long window.
		await expect(item(page, "mail_server_reachable")).toContainText("Starting Mail Server! Please wait ...", POLL);
		await reloadsSettled(reloads);
		expectNotStored(IDENTITY.postmaster_password);
		await restartAndResumeSetup(page);
		await expect(panel(page)).toBeVisible();
		return reloads;
	}
	/** Runs a submission while progress reloads wait, so the monitor cannot withdraw the prompt between typing and the click. */
	async function withProgressHeld(page, submission) {
		const progress = "**/ui/setup/activation/progress";
		let release;
		const gate = new Promise((resolve) => { release = resolve; });
		const hold = async (route) => {
			await gate;
			await route.continue();
		};
		await page.route(progress, hold);
		try {
			return await submission();
		} finally {
			// The released route stays and passes later reloads through; unrouting would hand its held requests over a second time.
			release();
		}
	}

	/** Types the password and submits it through the given control; returns the answer of the check. */
	async function typePostmasterPassword(page, password, submit = "click") {
		const field = page.locator("#login-check-postmaster_password");
		await field.fill(password);
		const form = loginPrompt(page).locator("form");
		const answer = page.waitForResponse((response) => new URL(response.url()).pathname === "/ui/setup/activation/postmaster-login");
		const submitted = await form.elementHandle();
		if (submit === "enter") await field.press("Enter");
		else await form.locator('button[type="submit"]').click();
		const response = await answer;
		await response.finished();
		await page.waitForFunction((element) => !element.isConnected, submitted);
		await submitted.dispose();
		await expectAnswerWithout(response, password);
		return response;
	}

	test("asks for the postmaster password only once the server is ready, rejects a wrong one and verifies only on a successful login", async ({ page }) => {
		await restartAfterActivation(page);
		// The mail server is still down after the manager restart: no prompt, no error, the checks keep running.
		const polls = countPolls(page);
		for (let reload = 0; reload < 2; reload += 1) await resyncAfterReconnect(page, polls);
		await expect(loginPrompt(page)).toHaveCount(0);
		await expect(failure(page)).toBeHidden();
		await expect(connection(page)).toBeHidden();
		await expect(spinner(page)).toBeVisible();
		scriptServer("healthy", IDENTITY.postmaster_password);
		await expect(loginPrompt(page)).toBeVisible(POLL);
		await expect(loginPrompt(page)).toContainText(PROMPT);
		await expect(page.locator("[data-activation-summary]")).toHaveText(PROMPT);
		await expect(loginPrompt(page)).toContainText("It is not saved");
		for (const name of ["configuration_written", "mail_server_reachable", "tls_configuration"]) {
			await expect(item(page, name)).toHaveAttribute("data-state", "passed");
		}
		// The mail server answers, but nothing counts as verified while the login was never tested.
		await expect(item(page, "postmaster_authentication")).toHaveAttribute("data-state", "action_required");
		await expect(done(page)).toBeHidden();
		await expect(failure(page)).toBeHidden();
		await expect(spinner(page)).toBeHidden();
		await typePostmasterPassword(page, "Not-The-Postmaster-1!");
		// The refusal is a one-time answer: an error toast only, never also inline in the wizard.
		await expect(page.locator("[data-toast-alert] .ui-notification-error")).toContainText("Authentication check failed");
		await expect(panel(page)).not.toContainText("Authentication check failed");
		await expectNotRendered(page, "Not-The-Postmaster-1!");
		await expect(loginPrompt(page)).toBeVisible();
		await expect(loginPrompt(page).locator("#login-check-postmaster_password")).toHaveValue("");
		await expect(done(page)).toBeHidden();
		await typePostmasterPassword(page, IDENTITY.postmaster_password, "enter");
		await expect(done(page)).toBeVisible(POLL);
		await expect(heading(page)).toHaveText("The mail server is set up");
		for (const name of ITEMS) await expect(item(page, name)).toHaveAttribute("data-state", "passed");
		await expect(loginPrompt(page)).toHaveCount(0);
		await expect(page.locator("main")).not.toContainText(IDENTITY.postmaster_password);
		await expectNotRendered(page, IDENTITY.postmaster_password);
		expectNotStored(IDENTITY.postmaster_password);
	});

	test("retries a step answer that contradicts the progress until the password prompt appears", async ({ page }) => {
		await restartAfterActivation(page);
		let mismatches = 0;
		await page.route("**/ui/setup/step", async (route) => {
			const response = await route.fetch();
			if (mismatches++ === 0) {
				await route.fulfill({ response, body: (await response.text()).replaceAll("data-login-prompt", "data-no-prompt") });
			} else {
				await route.fulfill({ response });
			}
		});
		const reloads = countPolls(page);
		scriptServer("healthy", IDENTITY.postmaster_password);
		// The contradicting answer leaves the page as it is; the next reload of the progress retries the step.
		await expect.poll(() => mismatches, POLL).toBeGreaterThan(0);
		if (mismatches === 1) await resyncAfterReconnect(page, reloads);
		await expect(loginPrompt(page)).toBeVisible(POLL);
		expect(mismatches).toBeGreaterThan(1);
		await reloadsSettled(reloads);
	});
	test("shows a failing probe and an unreachable mail server as their own states and never as verified", async ({ page }) => {
		const reloads = await restartAfterActivation(page);
		scriptServer("healthy", IDENTITY.postmaster_password);
		await expect(loginPrompt(page)).toBeVisible(POLL);
		await withProgressHeld(page, async () => {
			scriptServer("unreachable", IDENTITY.postmaster_password);
			await typePostmasterPassword(page, IDENTITY.postmaster_password);
		});
		await expect(page.locator(".ui-toast-stack .ui-notification-warning", { hasText: "Check could not run" })).toBeVisible();
		// The unreachable state withdraws the prompt; waiting for that keeps the next check from using the stale form.
		await expect(loginPrompt(page)).toHaveCount(0, POLL);
		scriptServer("healthy", IDENTITY.postmaster_password);
		await expect(loginPrompt(page)).toBeVisible(POLL);
		await withProgressHeld(page, async () => {
			scriptServer("not_running", IDENTITY.postmaster_password);
			await typePostmasterPassword(page, IDENTITY.postmaster_password);
		});
		await expect(page.locator(".ui-toast-stack .ui-notification-warning", { hasText: "Mail server not reachable" })).toBeVisible();
		await expect(done(page)).toBeHidden();
		// The row label "Verified" of the written configuration stays on the page, so the claim is made on the items that must not pass.
		await expect(item(page, "mail_server_reachable")).not.toHaveAttribute("data-state", "passed");
		await expect(item(page, "postmaster_authentication")).not.toHaveAttribute("data-state", "passed");
		await expect(page.locator("main")).not.toContainText("The mail server is verified");
		await reloadsSettled(reloads);
	});
	test("two tabs follow one activation and a login check in one tab updates the other without a reload", async ({ page, context }) => {
		await restartAfterActivation(page);
		const second = await context.newPage();
		await second.goto("/ui/setup");
		await expect(panel(second)).toBeVisible();
		await second.evaluate(() => { window.__sameDocument = true; });
		scriptServer("healthy", IDENTITY.postmaster_password);
		for (const tab of [page, second]) await expect(tab.locator("[data-login-prompt]")).toBeVisible(POLL);
		const form = page.locator("[data-login-prompt] form");
		await page.locator("#login-check-postmaster_password").fill(IDENTITY.postmaster_password);
		await form.locator('button[type="submit"]').click();
		await expect(done(page)).toBeVisible(POLL);
		await expect(done(second)).toBeVisible(POLL);
		await expect(second.locator("[data-login-prompt]")).toHaveCount(0);
		expect(await second.evaluate(() => window.__sameDocument)).toBe(true);
		await second.close();
	});
});

test("a failed server start reports the captured server output", async () => {
	await stopServer();
	// An unusable PYTHONPATH makes the server fail at its first import, before it binds the port.
	flow.server = startServer({ PYTHONPATH: path.join(flow.root, "missing") });
	const message = await waitUntilServing().then(() => "", (error) => error.message);
	expect(message).toContain("ended before it served /health");
	expect(message).toMatch(/server log:\n[\s\S]*(ModuleNotFoundError|ImportError)/);
});
test.describe("existing installation", () => {
	test.beforeEach(async () => {
		await stopServer();
		rmSync(flow.root, { recursive: true, force: true });
		flow.root = mkdtempSync(path.join(tmpdir(), "dms-e2e-onboarding-"));
		flow.server = startServer({ DMS_MANAGER_E2E_EXISTING: "1" });
		await waitUntilServing();
	});
	test("offers no onboarding and shows no setup requirement", async ({ page }) => {
		await signInAsNewAdministrator(page);
		await page.goto("/ui/setup");
		await expect(page.getByRole("heading", { name: "Setup is not available" })).toBeVisible();
		await expect(page.locator("#identity-hostname")).toHaveCount(0);
		await page.goto("/ui/dashboard");
		await expect(page.getByRole("link", { name: "Start setup" })).toHaveCount(0);
		await expect(page.locator('.app-nav a[href="/ui/setup"]')).toHaveCount(0);
		await expect(page.locator("#setup-prompt")).toHaveCount(0);
	});
});

test.describe("parallel setup sessions", () => {
	test("keeps one active session and hands over only after an explicit take-over", async ({ page, newContext }) => {
		await signInAsNewAdministrator(page);
		await page.goto("/ui/setup");
		await passVersion(page);
		await page.goto("/ui/administration");
		await page.locator("#admin-user-create-tab").click();
		await page.locator("#user-name").fill("second");
		await page.locator("#user-password").fill("Second-Start-42!");
		await page.locator("#user-role").selectOption("administrator");
		await page.locator("#user-reauth_password").fill(NEW_PASSWORD);
		await page.locator('#user-create button[type="submit"]').click();
		await expect(page.getByText("User second was created.")).toBeVisible();
		const other = await newContext({ baseURL: ORIGIN, storageState: { cookies: [], origins: [] } });
		try {
			const second = await other.newPage();
			await login(second, "second", "Second-Start-42!");
			await second.waitForURL((url) => !url.pathname.endsWith("/login"));
			await second.goto("/ui/setup");
			await expect(second.getByRole("heading", { name: "Setup is not available" })).toBeVisible();
			await expect(second.locator("#wizard-step")).toContainText("already in progress");
			await submitForm(second, second.locator("#wizard-takeover"));
			await expectStep(second, "version");
			await page.goto("/ui/setup");
			await expect(page.getByRole("heading", { name: "Setup is not available" })).toBeVisible();
		} finally {
			await other.close();
		}
	});
});

const VIEWPORTS = [
	["small phone", { width: 320, height: 640 }],
	["phone", { width: 375, height: 667 }],
	["tablet", { width: 768, height: 1024 }],
	["desktop", { width: 1280, height: 800 }],
];
test.describe("page layout", () => {
	test("the summary and the running progress fit without horizontal scrolling at every width", async ({ page }) => {
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		for (const [, size] of VIEWPORTS) {
			await page.setViewportSize(size);
			expect(await overflows(page)).toBe(false);
			await primary(page).scrollIntoViewIfNeeded();
			await expect(primary(page)).toBeInViewport();
		}
		scriptServer("unreachable");
		await startSetup(page);
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		await expect(item(page, "mail_server_reachable")).toContainText("Starting Mail Server! Please wait ...", POLL);
		for (const [name, size] of VIEWPORTS) {
			await page.setViewportSize(size);
			expect(await overflows(page), name).toBe(false);
		}
	});
});
