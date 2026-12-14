//
// tests/layout/browser/onboarding-flow.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The first-start application of the onboarding specs: its own server on a fresh data directory, the sign-in of the generated
// administrator and the navigation through the setup steps. Shared by onboarding.spec.mjs and the visual reference views.
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import { expect } from "./fixtures.mjs";
import { PORT } from "./support.mjs";

export const HEALTH_TIMEOUT_MS = 60_000;
export const SERVER_PORT = PORT + 2;
export const ORIGIN = `http://127.0.0.1:${SERVER_PORT}`;
export const NEW_PASSWORD = "Sehr-Sicher-42!";
export const PROMPT_KEY = "dms-manager-setup-prompt";
export const IDENTITY = {
	hostname: "mail.acme-mail.net",
	mail_domain: "acme-mail.net",
	postmaster_password: "Postmaster-Pass-77!",
};
export const STEP_HEADINGS = {
	version: "DMS version",
	identity: "Mail server identity",
	tls: "TLS certificate",
	profile: "Mail server baseline",
	recovery: "Recovery package",
	summary: "Summary",
};

// One flow per worker process; the specs share it through this object.
const LOG_TAIL_CHARS = 4000;
export const flow = { root: undefined, server: undefined, adminName: undefined };

export function startServer(extraEnv = {}) {
	const child = spawn("uv", ["run", "--no-sync", "python", "tests/layout/browser/onboarding_server.py"], {
		env: {
			...process.env,
			PYTHONPATH: ".",
			DMS_MANAGER_E2E_ROOT: flow.root,
			DMS_MANAGER_PORT: String(SERVER_PORT),
			DMS_MANAGER_RATE_LIMIT_LOGIN: "1000/60",
			DMS_MANAGER_RATE_LIMIT_API: "100000/60",
			DMS_MANAGER_RATE_LIMIT_UI: "100000/60",
			DMS_MANAGER_RATE_LIMIT_STATIC: "100000/60",
			DMS_MANAGER_RATE_LIMIT_CSP_REPORT: "100000/60",
			DMS_MANAGER_E2E_GRACE_SECONDS: "4",
			...extraEnv,
		},
		stdio: ["ignore", "pipe", "pipe"],
		// A process group of its own, so the stop reaches the Python process behind the uv wrapper.
		detached: true,
	});
	const state = { gone: false, error: null, log: "" };
	// The pipes are consumed so the server never blocks; only a failed start prints the tail.
	for (const stream of [child.stdout, child.stderr]) stream.on("data", (chunk) => { state.log = (state.log + chunk).slice(-LOG_TAIL_CHARS); });
	const exited = new Promise((resolve) => {
		child.once("close", () => {
			state.gone = true;
			resolve();
		});
		child.once("error", (error) => {
			state.gone = true;
			state.error = error;
			resolve();
		});
	});
	return { child, exited, state };
}

const serverLog = (state) => (state.log ? `\nserver log:\n${state.log}` : "");
export async function waitUntilServing() {
	const { exited, state } = flow.server;
	// A server that is already gone never answers: the race ends with that cause at once instead of at the poll timeout.
	const gone = exited.then(() => {
		throw new Error(`The test server ended before it served /health${state.error ? `: ${state.error.message}` : ""}${serverLog(state)}`);
	});
	const serving = expect
		.poll(async () => (await fetch(`${ORIGIN}/health`).catch(() => null))?.status ?? 0, { timeout: HEALTH_TIMEOUT_MS })
		.toBe(200);
	try {
		await Promise.race([serving, gone]);
	} catch (error) {
		// A poll timeout of a server that is still running needs its output too; the exit path already carries it.
		if (state.gone) throw error;
		throw new Error(`${error.message}${serverLog(state)}`, { cause: error });
	}
}

export async function stopServer() {
	const { server } = flow;
	if (!server) return;
	try {
		if (server.child.pid !== undefined) process.kill(-server.child.pid, "SIGKILL");
	} catch (error) {
		// The process group is already gone; any other failure must surface.
		if (error.code !== "ESRCH") throw error;
	}
	await server.exited;
	flow.server = null;
}
export const credential = () => JSON.parse(readFileSync(path.join(flow.root, "data", "sqlite", ".bootstrap-admin-credentials"), "utf8"));

export async function login(page, name, password) {
	await page.goto("/ui/login");
	// WebKit applies autofocus after load and would move the focus away from a field that was filled meanwhile.
	await expect(page.locator('input[name="name"]')).toBeFocused();
	await page.locator('input[name="name"]').fill(name);
	await page.locator('input[name="password"]').fill(password);
	await page.locator('form button[type="submit"]').click();
}

/** First login with the generated password, the forced password change and the login with the new password. */
export async function signInAsNewAdministrator(page, { prompt = false } = {}) {
	const initial = credential();
	flow.adminName = initial.username;
	if (!prompt) {
		// The first-start dialog would cover every page of the flow tests; its own describe block lets it appear.
		await page.goto("/ui/login");
		await page.evaluate((key) => window.localStorage.setItem(key, "never"), PROMPT_KEY);
	}
	await login(page, initial.username, initial.password);
	await page.waitForURL(/\/ui\/change-password/);
	await page.locator('input[name="new_password"]').fill(NEW_PASSWORD);
	await page.locator('input[name="confirm_password"]').fill(NEW_PASSWORD);
	await page.locator('form button[type="submit"]').click();
	await page.waitForURL(/\/ui\/login/);
	await login(page, initial.username, NEW_PASSWORD);
	await page.waitForURL((url) => !url.pathname.endsWith("/login"));
}

export const heading = (page) => page.locator("#wizard-heading");
export const wizard = (page) => page.locator("#wizard-step");

export async function expectStep(page, name) {
	await expect(heading(page)).toHaveText(STEP_HEADINGS[name]);
	await expect(wizard(page).locator('[aria-current="step"]')).toBeVisible();
}
export async function fillIdentity(page, overrides = {}) {
	const values = { ...IDENTITY, ...overrides };
	for (const name of Object.keys(IDENTITY)) await page.locator(`#identity-${name}`).fill(values[name]);
}
/** The first step shows the declared DMS version and takes no input; Continue leads to the identity step. */
export async function passVersion(page) {
	await expectStep(page, "version");
	await wizard(page).locator('form[aria-label="DMS version"] button[type="submit"]').click();
	await expectStep(page, "identity");
}
export async function submitIdentity(page, overrides) {
	await page.goto("/ui/setup");
	await passVersion(page);
	await fillIdentity(page, overrides);
	await wizard(page).locator('form[aria-label="Mail server identity"] button[type="submit"]').click();
}
export async function passIdentityAndTls(page) {
	await submitIdentity(page);
	await expectStep(page, "tls");
	await wizard(page).locator('form[aria-label="TLS certificate"] button[type="submit"]').click();
	await expectStep(page, "profile");
}
export async function passProfile(page) {
	await wizard(page).locator('form[aria-label="Mail server baseline"] button[type="submit"]').click();
	await expectStep(page, "recovery");
}
export async function passRecovery(page) {
	const exportButton = page.locator('[data-recovery-export] button[type="submit"]');
	const proceed = wizard(page).locator('form[aria-label="Confirm the recovery package"] button[type="submit"]');
	await expect(proceed).toBeDisabled();
	const [download] = await Promise.all([
		page.waitForEvent("download"),
		exportButton.click(),
	]);
	expect(download.suggestedFilename()).toMatch(/\.json$/);
	await expect(page.locator("[data-recovery-state]")).toContainText("was exported");
	await proceed.click();
	await expectStep(page, "summary");
}
export async function reachSummary(page) {
	await signInAsNewAdministrator(page);
	await passIdentityAndTls(page);
	await passProfile(page);
	await passRecovery(page);
}

