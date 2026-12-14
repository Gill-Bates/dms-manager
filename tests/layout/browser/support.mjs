//
// tests/layout/browser/support.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Constants and helpers shared by the Playwright config and the specs. Waiting is done on state signals only.
import { availableParallelism, tmpdir, userInfo } from "node:os";
import { basename, isAbsolute, join } from "node:path";
import { expect, test } from "@playwright/test";
import { measureContrast } from "./a11y-measure.mjs";
import { GEOMETRY_TOLERANCE, OVERLAP_MIN, measureLayout } from "./layout-measure.mjs";

const rawPort = Number(process.env.DMS_MANAGER_E2E_PORT ?? 8765);
if (!Number.isInteger(rawPort) || rawPort < 1024 || rawPort > 65000) throw new Error(`DMS_MANAGER_E2E_PORT must be an integer from 1024 to 65000, got: ${process.env.DMS_MANAGER_E2E_PORT}`);
export const PORT = rawPort;
export const BROWSERS = (process.env.DMS_MANAGER_BROWSERS || "chromium,firefox,webkit").split(",").map((name) => name.trim()).filter(Boolean);
export const SUITES = ["functional", "responsive"];
// CI sets DMS_MANAGER_SUITE per job; locally it stays unset and every spec runs with one worker.
export const SUITE = process.env.DMS_MANAGER_SUITE || null;
if (SUITE !== null && !SUITES.includes(SUITE)) throw new Error(`Unsupported DMS_MANAGER_SUITE: ${SUITE}`);
// A suite is listed only while every spec of it runs on `isolatedTest` (own server, session and theme per worker, see fixtures.mjs).
export const ISOLATED_SUITES = new Set(["responsive"]);
const CI_WORKER_CAP = Number(process.env.DMS_MANAGER_CI_WORKERS ?? 4);
if (!Number.isInteger(CI_WORKER_CAP) || CI_WORKER_CAP < 1) throw new Error("DMS_MANAGER_CI_WORKERS must be a positive integer");
/** More than one worker only for an isolated suite: on CI, or locally under tools/run-limited.sh (the worker count it measured from CPU, load and RAM). DMS_MANAGER_WORKERS pins a value. */
export function workerLimit() {
	const pinned = process.env.DMS_MANAGER_WORKERS;
	if (pinned !== undefined) {
		if (!/^[1-9]\d*$/.test(pinned)) throw new Error("DMS_MANAGER_WORKERS must be a positive integer");
		if (Number(pinned) > 1 && !(SUITE !== null && ISOLATED_SUITES.has(SUITE))) throw new Error("DMS_MANAGER_WORKERS above 1 needs DMS_MANAGER_SUITE of an isolated suite");
		return Number(pinned);
	}
	if (SUITE === null || !ISOLATED_SUITES.has(SUITE)) return 1;
	if (process.env.CI) return Math.min(CI_WORKER_CAP, availableParallelism());
	const budgeted = Number(process.env.DMS_MANAGER_TEST_WORKERS);
	return process.env.DMS_MANAGER_RUN_LIMITED === "1" && Number.isInteger(budgeted) && budgeted > 0 ? budgeted : 1;
}
// Every engine gets its own server with in-memory state, so a spec that changes state (a password, a mailbox, the queue) in one
// engine can never leak into the next. The first engine keeps PORT and PORT + 1; PORT + 2 belongs to the onboarding server.
export function serverOf(engine) {
	const index = BROWSERS.indexOf(engine);
	if (index < 0) throw new Error(`No server for engine ${engine}`);
	const port = index === 0 ? PORT : PORT + 10 + 2 * (index - 1);
	return { port, controlPort: port + 1, baseUrl: `http://127.0.0.1:${port}`, controlUrl: `http://127.0.0.1:${port + 1}` };
}
const engineOfTest = () => test.info().project.name.replace(/^setup-/, "");
// The server a test talks to: the engine's shared server, or the worker's own one while `isolatedTest` runs.
let ownServer = null;
export const useOwnServer = (server) => {
	ownServer = server;
};
const currentServer = () => ownServer ?? serverOf(engineOfTest());
// Resolves to the control port of the engine that runs the current test, so the specs interpolate it unchanged.
export const CONTROL_URL = { toString: () => currentServer().controlUrl };
export const DEMO_LOGIN = "browser-test-login-1";
export const SESSION_KEY = "browser-test-session-key-0123456789abcdef";
/** Environment of one test server; the config and the worker servers of `isolatedTest` start it the same way. */
export const serverEnv = (server) => ({
	PYTHONPATH: ".",
	DMS_MANAGER_PORT: String(server.port),
	DMS_MANAGER_E2E_CONTROL_PORT: String(server.controlPort),
	DMS_MANAGER_DEMO_PASSWORD: DEMO_LOGIN,
	DMS_MANAGER_SESSION_KEY: SESSION_KEY,
	DMS_MANAGER_RATE_LIMIT_LOGIN: "1000/60",
	DMS_MANAGER_RATE_LIMIT_API: "100000/60",
	DMS_MANAGER_RATE_LIMIT_UI: "100000/60",
	DMS_MANAGER_RATE_LIMIT_STATIC: "100000/60",
});
// Results and the stored session are kept per port, so two runs on different ports never delete each other's files.
// CI keeps the repository layout its jobs upload; a local run writes below the temporary directory, never into the working tree.
export const RESULTS_ROOT = process.env.DMS_MANAGER_E2E_RESULTS_DIR
	?? (process.env.CI ? "test-results" : join(process.env.TMPDIR || tmpdir(), `dms-manager-e2e-${userInfo().uid}`));
if (process.env.DMS_MANAGER_E2E_RESULTS_DIR !== undefined && !isAbsolute(RESULTS_ROOT)) throw new Error(`DMS_MANAGER_E2E_RESULTS_DIR must be an absolute path, got: ${RESULTS_ROOT}`);
export const RESULTS_DIR = `${RESULTS_ROOT}/e2e-${PORT}`;
// One stored session per engine, so the setup projects of different engines never overwrite each other.
export const adminState = (engine) => `${RESULTS_DIR}/admin-session-${engine}.json`;
export const WIDTHS = [360, 768, 1024, 1280, 1920];
// The shell and design-contract matrix of DESIGN.md (DMS-GATE-004); tools/browser_matrix.py holds the same widths for the coverage gate.
export const MATRIX_WIDTHS = [320, 360, 375, 768, 1024, 1280, 1440, 1920];
export const VIEWS = [
	["Dashboard", "/ui/dashboard"],
	["Domains", "/ui/domains"],
	["Mailboxes", "/ui/mailboxes"],
	["Aliases", "/ui/aliases"],
	["Anti-Spam", "/ui/antispam"],
	["Mail queue", "/ui/queue"],
	["Logs", "/ui/logs"],
	["Changes", "/ui/changes"],
	["System", "/ui/system"],
	["System → Backup", "/ui/system?tab=backup"],
	["System → Services", "/ui/system?tab=services"],
	["Administration", "/ui/administration"],
];

// The specs address the page through ids, classes, data attributes and roles; words appear only here,
// so a change of wording is one edit.
export const TEXT = {
	simulationMark: /Simulated/i,
	offline: "DMS offline",
	unavailable: /Not available|Unavailable/i,
	unsupported: /not supported|not available|unavailable/i,
	pending: /awaiting review and apply|waiting for review and apply/i,
	required: /required/i,
	refused: /Rejected|Refused|Invalid/i,
	unknown: /Unknown/i,
	layoutSaved: /Layout saved/i,
	defaultLayout: /default layout/i,
};

/** Signs in through the login form; the session cookie stays in the browser context. */
export async function signIn(page, name = "admin") {
	await page.goto("/ui/login");
	// WebKit applies autofocus after load and would move the focus away from a field that was filled meanwhile.
	await expect(page.locator('input[name="name"]')).toBeFocused();
	await page.locator('input[name="name"]').fill(name);
	await page.locator('input[name="password"]').fill(DEMO_LOGIN);
	await page.locator('form button[type="submit"]').click();
	await page.waitForURL((url) => !url.pathname.endsWith("/login"));
}

/** Selects a theme with the toggle, which steps through system, light and dark. */
export async function setTheme(page, theme) {
	const toggle = page.locator("[data-theme-toggle]").first();
	const root = page.locator("html");
	let saved = null;
	const watch = (response) => {
		if (response.url().endsWith("/api/v1/me/theme") && response.request().method() === "PUT") saved = response;
	};
	page.on("response", watch);
	try {
		for (let step = 0; step < 3 && (await root.getAttribute("data-theme")) !== theme; step += 1) {
			await toggle.click();
			// The toggle stays disabled while the choice is saved; a following navigation would abort the response body.
			await expect(toggle).toBeEnabled();
			if (saved) await saved.finished();
			saved = null;
		}
	} finally {
		page.off("response", watch);
	}
	await expect(root).toHaveAttribute("data-theme", theme);
}

/**
 * Waits until a view finished loading late content: no pending-refresh container or page placeholder is left, nothing is marked
 * busy, and the log tail left its connecting state. Global audits call it before measuring.
 */
export async function viewReady(page) {
	await expect(page.locator("main#main-content")).toBeVisible();
	await expect(page.locator("[data-pending-refresh], [data-pending-page], [aria-busy='true']")).toHaveCount(0);
	await expect(page.locator("[data-logs-toggle][data-live-state='connecting']")).toHaveCount(0);
}

/** Waits until no finite animation or transition of the page is running, so a measurement never samples a fade or colour transition. */
export async function animationsSettled(page) {
	await expect
		.poll(
			() =>
				page.evaluate(async () => {
					// A finished transition leaves the running state only on a rendering update, which WebKit skips while nothing is invalidated.
					await new Promise((done) => requestAnimationFrame(done));
					return document
						.getAnimations()
						.filter((animation) => animation.playState === "running" && Number.isFinite(animation.effect?.getComputedTiming().endTime))
						.map((animation) => `${animation.animationName ?? animation.transitionProperty ?? "animation"} on ${animation.effect?.target?.tagName?.toLowerCase()}.${animation.effect?.target?.className}`);
				}),
			{ message: "animations still running" },
		)
		.toEqual([]);
	// Two frames let style and layout settle after the last animation ended.
	await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
}

/**
 * Asserts the WCAG tier of every text and icon below `root`. The measurement is polled, because a colour transition
 * that started after the page settled can show a transient value; a permanent shortfall still fails with its values.
 */
export async function expectContrastTiers(page, root, label) {
	let result;
	const measure = async () => {
		result = await page.evaluate(measureContrast, { root });
		return result.measured > 0 && result.worst.margin >= 1;
	};
	await expect.poll(measure, { timeout: 3000 }).toBe(true).catch(() => {});
	await measure();
	expect(result.measured, `${label}: no text measured`).toBeGreaterThan(0);
	if (result.unmeasured.length > 0) {
		test.info().annotations.push({ type: "contrast unmeasured", description: `${label}: ${result.unmeasured.length} elements on gradients or images (axe reports them)` });
	}
	const { worst } = result;
	expect(worst.margin, `${label}: ${worst.tier} ${worst.selector} "${worst.text}" is ${worst.ratio.toFixed(2)}:1 (${worst.colors}), needs ${worst.required}:1`).toBeGreaterThanOrEqual(1);
}

/** Returns the server's database and simulated adapter to the baseline taken after the sign-in (see server.py), so a rerun starts like the first run. */
export async function resetServerState(request) {
	const answer = await request.post(`${CONTROL_URL}/external/reset`);
	expect(answer.ok(), "the test server reset to its baseline failed").toBe(true);
}
/** Gives the test server fresh request budgets (global per-group and per-route), so a test never depends on how many requests earlier tests sent. */
export async function resetRateLimits(request) {
	const answer = await request.post(`${CONTROL_URL}/external/limits`);
	expect(answer.ok(), "resetting the rate limits of the test server failed").toBe(true);
}
/** Puts the signed-in user's stored theme back to the default choice, so a spec that picked a theme leaves no state behind. */
export async function resetTheme(page) {
	const headers = await unsafeHeaders(page.context());
	const answer = await page.request.put("/api/v1/me/theme", { headers, data: { theme: "system" } });
	expect(answer.ok()).toBe(true);
}

/** Header values of a state-changing request of the signed-in browser (session cookie, Origin and CSRF token). */
export async function unsafeHeaders(context) {
	const cookies = await context.cookies();
	const token = cookies.find((cookie) => cookie.name === "dms_csrf");
	return { Origin: currentServer().baseUrl, "X-CSRF-Token": token ? token.value : "" };
}

/** True when the page scrolls sideways. */
export function overflowsHorizontally(page) {
	return page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
}

/**
 * Clipping, overlap and reachability findings of the page in its current state (see layout-measure.mjs), as readable lines.
 * Waits for web fonts and finite animations first, so a measurement never samples a transition; scrolls the page, so it runs last.
 */
export async function layoutIssues(page, { root, label } = {}) {
	await page.evaluate(() => document.fonts.ready);
	await animationsSettled(page);
	const result = await page.evaluate(measureLayout, { root, tolerance: GEOMETRY_TOLERANCE, overlapMin: OVERLAP_MIN });
	// A page with no measured controls would pass vacuously.
	expect(result.counts.controls, `${label}: no controls measured`).toBeGreaterThan(0);
	return { lines: result.issues.map((issue) => `${label}: ${issue.rule} ${issue.selector} - ${issue.detail}`), regions: result.regions };
}
/** Records violations of the Content-Security-Policy (the enforced and the Report-Only one) from page load on. */
export async function watchCsp(page) {
	await page.addInitScript(() => {
		window.__cspViolations = [];
		document.addEventListener("securitypolicyviolation", (event) => {
			window.__cspViolations.push(`${event.effectiveDirective} ${event.blockedURI}`);
		});
	});
}

export function cspViolations(page) {
	return page.evaluate(() => window.__cspViolations ?? []);
}

/** Report screenshot, attached to the test report; skipped in WebKit, whose capture injects an inline stylesheet that the page CSP refuses. */
export async function reportScreenshot(page, options) {
	const info = test.info();
	if (page.context().browser()?.browserType().name() === "webkit") {
		info.annotations.push({ type: "screenshot skipped", description: "WebKit capture is refused by the page CSP" });
		return;
	}
	await page.screenshot({ caret: "initial", ...options });
	if (options?.path) await info.attach(basename(options.path), { path: options.path, contentType: "image/png" });
}
/** The series of the chart are loaded and drawn: dashboard-charts.js marks a container only after its chart.update(), and marks a failed load as empty. */
export async function chartPointsReady(page, chart, expectedPoints, options) {
	await expect
		.poll(() => page.evaluate((selector) => {
			const canvas = document.querySelector(selector);
			const container = canvas?.closest("[data-chart]");
			if (container && (!container.hasAttribute("data-chart-ready") || container.hasAttribute("data-chart-empty"))) return -1;
			return window.Chart?.getChart(canvas)?.data.datasets[0].data.length ?? 0;
		}, chart), options)
		.toBe(expectedPoints);
	await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(resolve)));
}
/** Optional dashboard tiles are hidden by default; the stored layout decides which of them the page renders. */
export const OPTIONAL_TILES = ["spam-rate", "traffic-24h", "quota-usage", "dms-status"];
export const DASHBOARD_LAYOUT_VERSION = 2;
/** Shows exactly the given optional tiles through the layout API, the way a saved "Edit dashboard" session would. */
export async function showOptionalTiles(page, ids = OPTIONAL_TILES) {
	const headers = await unsafeHeaders(page.context());
	const { layout } = await (await page.request.get("/api/v1/me/dashboard-layout")).json();
	const next = layout.map((entry) => (OPTIONAL_TILES.includes(entry.id) ? { ...entry, hidden: !ids.includes(entry.id) } : entry));
	const answer = await page.request.put("/api/v1/me/dashboard-layout", { headers, data: { version: DASHBOARD_LAYOUT_VERSION, layout: next } });
	expect(answer.ok()).toBe(true);
}
/** Back to the standard layout, so a spec that showed optional tiles leaves no stored state behind. */
export async function resetDashboardLayout(page) {
	const headers = await unsafeHeaders(page.context());
	const answer = await page.request.delete("/api/v1/me/dashboard-layout", { headers });
	expect(answer.ok(), `resetting the dashboard layout answered ${answer.status()}`).toBe(true);
}
/** The value cell of one line in a core card of the dashboard overview. */
export function overviewValue(page, card, label) {
	return page.locator(`#card-${card} .overview-line`).filter({ has: page.locator("dt", { hasText: new RegExp(`^${label}$`) }) }).locator("dd");
}

const LIVE_HINTS = ["dashboard.changed", "queue.changed", "changes.pending", "drift.changed", "apply.progress", "logs.changed", "onboarding.activation"];
const watchedLive = new WeakSet();
/** Tracks, from every page load on, the XHRs in flight and the live hints whose coalesced refresh (live.js) has not fired yet. */
async function watchLiveRefresh(page) {
	if (watchedLive.has(page)) return;
	watchedLive.add(page);
	await page.addInitScript((hints) => {
		const state = { inflight: 0, hints: new Set() };
		window.__liveRefresh = state;
		const names = new Map(hints.map((type) => [`dms-${type.replace(/\./g, "-")}`, type]));
		for (const name of names.keys()) document.addEventListener(name, () => state.hints.clear(), true);
		const listen = EventSource.prototype.addEventListener;
		EventSource.prototype.addEventListener = function watched(type, handler, options) {
			if (!hints.includes(type) || typeof handler !== "function") return listen.call(this, type, handler, options);
			return listen.call(this, type, (event) => {
				state.hints.add(type);
				return handler.call(this, event);
			}, options);
		};
		const send = XMLHttpRequest.prototype.send;
		XMLHttpRequest.prototype.send = function counted(...args) {
			state.inflight += 1;
			this.addEventListener("loadend", () => { state.inflight -= 1; });
			return send.apply(this, args);
		};
	}, LIVE_HINTS);
}
/**
 * Waits until the page runs no XHR, no received live hint is still waiting for its coalesced refresh and every shown chart finished
 * loading its series (data-chart-ready or data-chart-empty). A navigation before that aborts the refresh (WebKit reports it as a
 * page error, the timer fires between beforeunload and pagehide) or the chart fetch, which is no XHR.
 */
export async function settled(page) {
	if (page.url() === "about:blank" || !watchedLive.has(page)) return;
	await page.waitForFunction(() => {
		const state = window.__liveRefresh;
		const charting = [...document.querySelectorAll("[data-chart]")].every((container) => (
			!window.Chart || container.closest("[hidden]") || container.getClientRects().length === 0
			|| container.hasAttribute("data-chart-ready") || container.hasAttribute("data-chart-empty")
		));
		return charting && (!state || (state.inflight === 0 && state.hints.size === 0));
	});
}
/** `page.goto` that first lets the running live refreshes of the current page finish. */
export async function visit(page, url, options) {
	await watchLiveRefresh(page);
	await settled(page);
	return page.goto(url, options);
}
