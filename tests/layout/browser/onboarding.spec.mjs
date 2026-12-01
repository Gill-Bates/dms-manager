//
// tests/layout/browser/onboarding.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// First start and the guided setup page (flow). Each test starts the real application on a data directory of its own, empty
// unless the scenario names another start state. Waiting is done on state signals only.
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, test as base } from "./fixtures.mjs";
import { expectContrastTiers, setTheme } from "./support.mjs";
import {
	HEALTH_TIMEOUT_MS, IDENTITY, NEW_PASSWORD, ORIGIN, credential, expectStep, fillIdentity, flow, heading, login, passIdentityAndTls, passProfile, reachSummary, signInAsNewAdministrator, startServer, stopServer, waitUntilServing, wizard,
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
	await page.goto("about:blank");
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
const panel = (page) => page.locator("[data-activation-panel]");
const item = (page, name) => page.locator(`[data-item="${name}"]`);
const failure = (page) => page.locator("[data-activation-failure]");
const connection = (page) => page.locator("[data-activation-connection]");
const spinner = (page) => page.locator("[data-activation-spinner]");
const done = (page) => page.locator("[data-activation-done]");
const ITEMS = ["configuration_written", "mail_server_reachable", "tls_configuration", "postmaster_authentication"];
/** Scripts what the running mail server looks like to the measurement (see onboarding_server.py). */
const scriptServer = (mode, password) => writeFileSync(path.join(flow.root, "probe.json"), JSON.stringify({ mode, password }));
/** The progress is polled every few seconds and the server paces its measurements; the item state is the signal, not elapsed time. */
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
/** Counts the answers of the progress poll, so a test waits for "N more polls happened" instead of for elapsed time. */
function countPolls(page) {
	const counter = { answers: 0 };
	page.on("response", (response) => {
		if (new URL(response.url()).pathname === "/ui/setup/activation/progress") counter.answers += 1;
	});
	return counter;
}
// The page polls every 2.5 s, so each awaited poll gets one interval plus margin.
const expectPollsAfter = (counter, before, more) => expect.poll(() => counter.answers, { timeout: more * 3_500 }).toBeGreaterThanOrEqual(before + more);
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
		await expectStep(page, "identity");
		await expect(page.locator(".wizard-status")).toContainText("Not production ready");
	});
	test("links the setup requirement on the dashboard to the setup page", async ({ page }) => {
		await signInAsNewAdministrator(page);
		await page.goto("/ui/dashboard");
		await page.getByRole("link", { name: "Open setup" }).click();
		await expect(page).toHaveURL(/\/ui\/setup$/);
		await expectStep(page, "identity");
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
		await expectStep(page, "identity");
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
		await expectStep(page, "identity");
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
		await expectStep(page, "identity");
	});
});
test.describe("guided setup page", () => {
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
		await expect(reachable).toContainText("The mail server is starting. This is expected.", POLL);
		// Several polls with the server still down: no new sentence for a screen reader, no write to the checklist, no error.
		const settled = await watched(page);
		await expectPollsAfter(polls, polls.answers, 3);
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
		const finished = await watched(page);
		expect(finished.violations).toEqual([]);
		expect(finished.live.at(-1)).toBe("Setup complete. All checks passed.");
		expect(new Set(finished.live).size).toBe(finished.live.length);
		// Running and ready for public production are distinct: a self-signed certificate is running but not production.
		await expect(page.locator("[data-state-running]")).toHaveText("Yes, measured");
		await expect(page.locator("[data-state-production]")).toContainText("Not yet");
		await page.getByRole("link", { name: "Go to the dashboard" }).click();
		await expect(page).toHaveURL(/\/ui\/dashboard$/);
	});
	test("rebuilds the progress after a reload during the setup without an error", async ({ page }) => {
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		scriptServer("unreachable");
		await startSetup(page);
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		await expect(item(page, "mail_server_reachable")).toContainText("The mail server is starting", POLL);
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
		await expect(lines).toContainText("docker compose up -d");
		await expect(done(page)).toBeHidden();
		scriptServer("healthy");
		await page.getByRole("button", { name: "Try again" }).click();
		await expect(done(page)).toBeVisible(POLL);
		await expect(failed).toHaveAttribute("data-state", "passed");
		await expect(failure(page)).toBeHidden();
	});
	test("keeps the last state and says so while the status cannot be read, then recovers", async ({ page, allow }) => {
		allow.status(503, "/ui/setup/activation/progress");
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		scriptServer("unreachable");
		await startSetup(page);
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		const progress = "**/ui/setup/activation/progress";
		await page.route(progress, (route) => route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { cause: "The manager is busy." } }) }));
		await expect(connection(page)).toBeVisible(POLL);
		await expect(connection(page)).toContainText("The last known state stays on screen");
		await expect(spinner(page)).toBeHidden();
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed");
		await page.unroute(progress);
		await expect(connection(page)).toBeHidden(POLL);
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
		allow.status(422, `${ORIGIN}/ui/setup/recovery/confirm`);
		await signInAsNewAdministrator(page);
		await page.goto("/ui/setup");
		await expectStep(page, "identity");
		const identityForm = wizard(page).locator('form[aria-label="Mail server identity"]');
		await submitForm(page, identityForm);
		await expect(page.locator('[aria-invalid="true"]').first()).toBeFocused();
		await fillIdentity(page, { hostname: "mail.example.org", mail_domain: "example.org", postmaster_address: "postmaster@example.org" });
		const refusedIdentity = await submitForm(page, identityForm);
		await expectAnswerWithout(refusedIdentity, IDENTITY.postmaster_password);
		await expect(wizard(page).locator('[aria-invalid="true"]').first()).toBeVisible();
		await expect(page.locator("#identity-hostname")).toHaveValue("mail.example.org");
		await expect(page.locator("#identity-postmaster_password")).toHaveValue("");
		await expectNotRendered(page, IDENTITY.postmaster_password);
		await fillIdentity(page, { postmaster_address: "admin@acme-mail.net" });
		await submitForm(page, identityForm);
		await expect(page.locator("#identity-postmaster_address")).toHaveAttribute("aria-invalid", "true");
		await fillIdentity(page);
		await submitForm(page, identityForm);
		await expectStep(page, "tls");
		const tlsForm = wizard(page).locator('form[aria-label="TLS certificate"]');
		await tlsForm.locator('button[type="submit"]').click();
		await expect(page.locator("#tls-acknowledge_untrusted")).toHaveAttribute("aria-invalid", "true");
		await page.locator("#tls-mode-existing").check();
		await page.locator("#tls-certificate_pem").fill("not a certificate");
		await page.locator("#tls-private_key_pem").fill("not a key");
		await tlsForm.locator('button[type="submit"]').click();
		await expect(page.locator("#tls-certificate_pem")).toHaveAttribute("aria-invalid", "true");
		await expect(wizard(page)).not.toContainText("not a key");
		await expectNotRendered(page, "not a key");
		await page.locator("#tls-mode-self").check();
		await page.locator("#tls-acknowledge_untrusted").check();
		await tlsForm.locator('button[type="submit"]').click();
		await expectStep(page, "profile");
		await passProfile(page);
		await page.locator("#recovery-saved").check();
		await wizard(page).locator('form[aria-label="Confirm the recovery package"] button[type="submit"]').click();
		await expect(page.locator("#recovery-saved")).toHaveAttribute("aria-invalid", "true");
		await expectStep(page, "recovery");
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
		await expectStep(page, "identity");
		await expect(page.locator("#identity-hostname")).toHaveValue("");
	});
	test("resumes after the application restarted on the same data directory", async ({ page, allow }) => {
		allow.requestFailure(`${ORIGIN}/ui/events`);
		await signInAsNewAdministrator(page);
		await passIdentityAndTls(page);
		await restartAndResumeSetup(page);
		await expectStep(page, "profile");
		await expect(wizard(page)).toContainText(IDENTITY.hostname);
	});
});

test.describe("interrupted first start", () => {
	const loginPrompt = (page) => page.locator("[data-login-prompt]");
	// The hidden activation-failure panel shares the class; only a rendered notification is the one the admin reads.
	const notice = (page) => page.locator(".ui-notification:not([hidden])");
	const PROMPT = "The mail server is ready for its final authentication check. Enter the postmaster password once to continue.";

	/** A manager restart in the middle of the check: the plaintext postmaster password is gone, the data stays. */
	async function restartAfterActivation(page) {
		await restartWithWindow(LONG_WINDOW);
		await reachSummary(page);
		scriptServer("unreachable", IDENTITY.postmaster_password);
		await startSetup(page);
		await expect(item(page, "configuration_written")).toHaveAttribute("data-state", "passed", POLL);
		expectNotStored(IDENTITY.postmaster_password);
		await restartAndResumeSetup(page);
		await expect(panel(page)).toBeVisible();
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
		await expectPollsAfter(polls, 0, 2);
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
		await expect(notice(page).first()).toContainText("Authentication check failed");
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

	test("shows a failing probe and an unreachable mail server as their own states and never as verified", async ({ page }) => {
		await restartAfterActivation(page);
		scriptServer("healthy", IDENTITY.postmaster_password);
		await expect(loginPrompt(page)).toBeVisible(POLL);
		scriptServer("unreachable", IDENTITY.postmaster_password);
		expect(await (await typePostmasterPassword(page, IDENTITY.postmaster_password)).text()).toContain("Check could not run");
		scriptServer("healthy", IDENTITY.postmaster_password);
		await expect(loginPrompt(page)).toBeVisible(POLL);
		scriptServer("not_running", IDENTITY.postmaster_password);
		expect(await (await typePostmasterPassword(page, IDENTITY.postmaster_password)).text()).toContain("Mail server not reachable");
		await expect(done(page)).toBeHidden();
		await expect(page.locator("main")).not.toContainText("Verified");
	});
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
		await expect(page.getByRole("link", { name: "Open setup" })).toHaveCount(0);
		await expect(page.locator('.app-nav a[href="/ui/setup"]')).toHaveCount(0);
		await expect(page.locator("#setup-prompt")).toHaveCount(0);
	});
});

test.describe("legacy state of the former setup", () => {
	test("names the leftover file and the recovery step next to the setup", async ({ page }) => {
		await stopServer();
		const managed = path.join(flow.root, "managed");
		mkdirSync(managed, { recursive: true });
		writeFileSync(path.join(managed, "dms.env"), "OVERRIDE_HOSTNAME=mail.old.test\n");
		flow.server = startServer({ DMS_MANAGER_DMS_MANAGED_DIR: managed });
		await waitUntilServing();
		await signInAsNewAdministrator(page);
		await page.goto("/ui/setup");
		const legacy = page.locator("[data-legacy-state]");
		await expect(legacy).toBeVisible();
		await expect(legacy).toContainText("dms.env");
		await expect(legacy).toContainText("Recovery");
		await expectStep(page, "identity");
	});
});

test.describe("parallel setup sessions", () => {
	test("keeps one active session and hands over only after an explicit take-over", async ({ page, newContext }) => {
		await signInAsNewAdministrator(page);
		await page.goto("/ui/setup");
		await expectStep(page, "identity");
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
			await expectStep(second, "identity");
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
		await expect(item(page, "mail_server_reachable")).toContainText("The mail server is starting", POLL);
		for (const [name, size] of VIEWPORTS) {
			await page.setViewportSize(size);
			expect(await overflows(page), name).toBe(false);
		}
	});
});
