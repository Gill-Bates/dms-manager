//
// tests/layout/browser/fixtures.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The specs' `test`: every page of the context records uncaught page errors, console errors, CSP violations, crashes, HTTP 4xx/5xx responses and failed requests, and the test fails at teardown when any occurred;
// a deliberate negative case declares what it provokes through `allow`. `newContext` gives a manual context the same diagnostics; `isolatedTest` gives each worker its own server and session.
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { createServer } from "node:net";
import { test as base } from "@playwright/test";
import { expect } from "@playwright/test";
import { resetRateLimits, resetServerState, serverEnv, signIn, useOwnServer } from "./support.mjs";
export { expect };

const REPORT = "__dmsReportCsp";
// Resource and htmx status logs repeat what the response and requestfailed events already record per URL.
const RESOURCE_LOG = /^(Failed to load resource:|Response Status Error Code \d{3}\b)/;

// Firefox reports this exact abort when the live-update stream is closed.
// DMS-EX-003: a live-tail fetch, the live stream or the favicon that is still in flight when the page navigates is aborted by the browser.
const NAVIGATION_ABORTABLE_PATHS = new Set(["/ui/logs/tail", "/ui/events", "/static/img/favicon.svg"]);
// DMS-EX-004: Firefox's own console error for a refused EventSource connection to the live stream.
export const REFUSED_STREAM_CONSOLE = /^\[JavaScript Error: "Firefox can[’']t establish a connection to the server at https?:\/\/[^\s/"]+\/ui\/events\." \{file: "https?:\/\/[^\s/"]+\/static\/js\/live\.js" line: \d+\}\]$/;
// DMS-EX-002: engines report a stream that live.js closes on persisted pagehide as a failed request.
const PAGEHIDE_BINDING = "__dmsPagehide";
const pagehideListeners = new WeakMap();
const ABORT_TEXTS = new Set(["net::ERR_ABORTED", "NS_BINDING_ABORTED", "Load request cancelled"]);

function requireUrlPart(urlPart) {
	if (typeof urlPart !== "string" || !urlPart) throw new Error("allow: a non-empty URL part is required");
	return urlPart;
}

function attachPage(page, state, scope, browserName) {
	const guard = (handler) => (...args) => {
		if (scope.closing) return;
		try {
			handler(...args);
		} catch (error) {
			state.problems.push(`diagnostics: handler failed: ${error?.message ?? error}`);
		}
	};
	const navigation = { count: 0 };
	const startedAt = new WeakMap();
	const streamObservedAt = new WeakMap();
	const pagehideTimes = [];
	// Only a stream request in flight at the page's persisted pagehide is tolerated; a later request is not released by it.
	const streams = new Set();
	const closedByPagehide = new WeakSet();
	pagehideListeners.set(page, (pagehideTime) => {
		if (!Number.isFinite(pagehideTime)) return;
		pagehideTimes.push(pagehideTime);
		for (const stream of streams) {
			const observedAt = streamObservedAt.get(stream);
			if (Number.isFinite(observedAt) && observedAt <= pagehideTime) closedByPagehide.add(stream);
		}
	});
	// Firefox and WebKit may report the abort before the navigation request, so such an abort waits for a navigation that follows it with no other page event between.
	// Chromium reports the navigation first: an abort it reports without a prior navigation is a real failure.
	let activity = 0;
	// A request issued while the main frame's navigation is under way is cancelled by its commit, whichever event comes first.
	let navigating = false;
	const navigated = () => {
		navigation.count += 1;
		state.pending = state.pending.filter((entry) => !(entry.navigation === navigation && navigation.count > entry.startedAt && entry.activity === activity));
	};
	page.on("request", guard((request) => {
		if (request.isNavigationRequest() && request.frame() === page.mainFrame()) {
			navigated();
			navigating = true;
		} else {
			activity += 1;
			if (request.method() === "GET" && new URL(request.url()).pathname === "/ui/events") {
				const observedAt = Date.now();
				streams.add(request);
				streamObservedAt.set(request, observedAt);
				if (pagehideTimes.some((pagehideTime) => observedAt <= pagehideTime)) closedByPagehide.add(request);
			}
			if (request.method() === "GET" && NAVIGATION_ABORTABLE_PATHS.has(new URL(request.url()).pathname)) startedAt.set(request, navigating ? navigation.count - 1 : navigation.count);
		}
	}));
	page.on("framenavigated", guard((frame) => {
		if (frame !== page.mainFrame()) return;
		navigated();
		navigating = false;
	}));
	page.on("pageerror", guard((error) => {
		activity += 1;
		state.problems.push(`pageerror: ${error.message}`);
	}));
	page.on("crash", guard(() => state.problems.push(`crash: ${page.url()}`)));
	page.on("console", guard((message) => {
		activity += 1;
		const text = message.text();
		if (message.type() !== "error" || RESOURCE_LOG.test(text)) return;
		if (state.consoles.some((rule) => rule.active && rule.pattern.test(text) && text.includes(rule.urlPart))) return;
		state.problems.push(`console: ${text}`);
	}));
	page.on("response", guard((response) => {
		activity += 1;
		const status = response.status();
		const url = response.url();
		if (status < 400) return;
		const method = response.request().method();
		const rule = state.statuses.find((candidate) => candidate.status === status && url.includes(candidate.urlPart) && (!candidate.method || candidate.method === method) && (candidate.count === undefined || candidate.hits < candidate.count));
		if (rule) {
			rule.hits += 1;
			return;
		}
		state.problems.push(`http ${status}: ${method} ${url}`);
	}));
	page.on("requestfinished", guard((request) => {
		activity += 1;
		if (request.isNavigationRequest() && request.frame() === page.mainFrame()) navigating = false;
		streams.delete(request);
	}));
	page.on("requestfailed", guard((request) => {
		const url = request.url();
		const errorText = request.failure()?.errorText ?? "unknown";
		if (request.isNavigationRequest() && request.frame() === page.mainFrame()) navigating = false;
		streams.delete(request);
		const path = new URL(url).pathname;
		if (browserName === "chromium" && errorText === "net::ERR_ABORTED" && closedByPagehide.has(request)) return;
		if (
			browserName === "webkit" &&
			errorText === "Load request cancelled" &&
			request.method() === "GET" &&
			path === "/ui/events" &&
			closedByPagehide.has(request)
		) return;
		if (browserName === "firefox" && errorText === "NS_ERROR_ABORT" && request.method() === "GET" && path === "/ui/events") return;
		// Only an abort caused by a main-frame navigation is tolerated (DMS-EX-003); every other failure at this path is reported.
		if (ABORT_TEXTS.has(errorText) && startedAt.has(request)) {
			if (navigation.count <= startedAt.get(request)) {
				// A test that names the URL with allow.requestFailure expects this abort, for example a deliberate server restart.
				if (state.failures.some((urlPart) => url.includes(urlPart))) return;
				const problem = `request failed: ${request.method()} ${url} (${errorText})`;
				if (browserName === "chromium") state.problems.push(problem);
				else state.pending.push({ navigation, startedAt: startedAt.get(request), activity, problem });
			}
			return;
		}
		activity += 1;
		if (state.failures.some((urlPart) => url.includes(urlPart))) return;
		state.problems.push(`request failed: ${request.method()} ${url} (${errorText})`);
	}));
}

/** Reports CSP violations and page problems of every page of a context to the test's diagnostics. */
async function instrument(context, diagnostics, browserName) {
	// Playwright captures a temporary screenshot when a context closes; WebKit injects an inline stylesheet for it that the page CSP refuses.
	const scope = { closing: false };
	const close = context.close.bind(context);
	context.close = (options) => {
		scope.closing = true;
		return close(options);
	};
	// A binding reaches Node at once, so a violation survives the navigation that follows it.
	await context.exposeFunction(REPORT, (text) => {
		if (!scope.closing) diagnostics.problems.push(`csp: ${text}`);
	});
	await context.addInitScript((name) => {
		document.addEventListener("securitypolicyviolation", (event) => {
			window[name](`${event.effectiveDirective} ${event.blockedURI}`);
		});
	}, REPORT);
	await context.exposeBinding(PAGEHIDE_BINDING, ({ page }, persisted, pagehideTime) => {
		if (persisted) pagehideListeners.get(page)?.(pagehideTime);
	});
	await context.addInitScript((name) => window.addEventListener("pagehide", (event) => {
		const pagehideTime = event.timeStamp >= performance.timeOrigin ? event.timeStamp : performance.timeOrigin + event.timeStamp;
		window.__dmsPagehideHandled = window[name](event.persisted, pagehideTime);
	}), PAGEHIDE_BINDING);
	context.on("page", (page) => attachPage(page, diagnostics, scope, browserName));
	for (const page of context.pages()) attachPage(page, diagnostics, scope, browserName);
}
// The diagnostics alone, for the sign-in setup that runs in the shared worker pool and must not need the single-worker rule.
export const diagnosticsTest = base.extend({
	// `problems` is readable so the fixture's own negative specs can assert the reason, then call `drain()`.
	diagnostics: async ({ browserName }, use) => {
		const state = {
			problems: [],
			pending: [],
			statuses: [],
			failures: [],
			consoles: [],
			drain() {
				return this.problems.splice(0);
			},
		};
		await use(state);
		state.problems.push(...state.pending.splice(0).map((entry) => entry.problem));
		for (const rule of state.statuses) {
			const label = `allow.status(${rule.status}, ${rule.urlPart}${rule.method ? `, ${rule.method}` : ""})`;
			// A rule with an expected count is exact; a rule without one only has to be used once, and an unused one is reported, not failed.
			if (rule.count !== undefined && rule.hits !== rule.count) state.problems.push(`${label} expected ${rule.count} response(s), saw ${rule.hits}`);
			else if (rule.count === undefined && rule.hits === 0) base.info().annotations.push({ type: "allow unused", description: label });
		}
		if (state.problems.length) throw new Error(`Unexpected browser diagnostics (${browserName}):\n${state.problems.join("\n")}`);
	},
	allow: async ({ diagnostics }, use) => {
		await use({
			// `method` narrows the rule to one HTTP method; `count` makes it exact: more responses than that are unexpected, fewer fail the teardown.
			status: (status, urlPart, { method, count } = {}) => diagnostics.statuses.push({ status, urlPart: requireUrlPart(urlPart), method, count, hits: 0 }),
			requestFailure: (urlPart) => diagnostics.failures.push(requireUrlPart(urlPart)),
			// DMS-EX-004: one exact console error that names `urlPart`, tolerated only until the returned window is ended.
			console: (pattern, urlPart) => {
				if (!(pattern instanceof RegExp)) throw new Error("allow: a console pattern must be a RegExp");
				const rule = { pattern, urlPart: requireUrlPart(urlPart), active: true };
				diagnostics.consoles.push(rule);
				return { end: () => { rule.active = false; } };
			},
		});
	},
	context: async ({ context, diagnostics, browserName }, use) => {
		await instrument(context, diagnostics, browserName);
		await use(context);
	},
	// The one way to create an extra context: it carries the same diagnostics as `context`, the test's server and its stored session.
	newContext: async ({ browser, browserName, baseURL, storageState, diagnostics }, use) => {
		const created = [];
		await use(async (options = {}) => {
			const context = await browser.newContext({ baseURL, storageState, ...options });
			created.push(context);
			await instrument(context, diagnostics, browserName);
			return context;
		});
		await Promise.all(created.map((context) => context.close()));
	},
});
export const test = diagnosticsTest.extend({
	// A spec that changes server state declares `test.use({ pristine: true })`: every test then starts from the baseline of the server.
	pristine: [false, { option: true }],
	resetState: [async ({ pristine, request }, use) => {
		if (pristine) await resetServerState(request);
		await use();
	}, { auto: true }],
	// Every test starts with fresh request budgets; the budgets are per client, so a count left by an earlier test would otherwise show up as a 429.
	resetLimits: [async ({ request }, use) => {
		await resetRateLimits(request);
		await use();
	}, { auto: true }],
	// The specs share one in-memory server per engine and change its state (queue, quota, services, accounts), so they run one after another.
	serialRun: [async ({ browserName }, use, testInfo) => {
		if (testInfo.config.workers !== 1) throw new Error(`The browser specs change shared server state and need --workers=1 (got ${testInfo.config.workers}, ${browserName})`);
		await use();
	}, { auto: true }],
});
/** Reserves `count` distinct free ports: every probe stays open until all are known, so no two calls can return the same port. */
const freePorts = async (count) => {
	const probes = [];
	try {
		for (let index = 0; index < count; index += 1) {
			probes.push(await new Promise((resolve, reject) => {
				const probe = createServer();
				probe.once("error", reject);
				probe.listen(0, "127.0.0.1", () => resolve(probe));
			}));
		}
		return probes.map((probe) => probe.address().port);
	} finally {
		await Promise.all(probes.map((probe) => new Promise((resolve) => probe.close(resolve))));
	}
};
const READY_TIMEOUT_MS = 60_000;
const STOP_TIMEOUT_MS = 5_000;
/** Starts a test server on free ports with its own in-memory state; the log tail explains a failed start. */
export async function startOwnServer() {
	const [port, controlPort] = await freePorts(2);
	const server = { port, controlPort, baseUrl: `http://127.0.0.1:${port}`, controlUrl: `http://127.0.0.1:${controlPort}` };
	let log = "";
	// The freed ports may be taken by another process before the server binds them; the token proves the answering server is this one.
	const token = randomUUID();
	const child = spawn("uv", ["run", "--no-sync", "python", "tests/layout/browser/server.py"], {
		env: { ...process.env, ...serverEnv(server), DMS_MANAGER_E2E_SERVER_TOKEN: token },
		detached: true,
		stdio: ["ignore", "pipe", "pipe"],
	});
	for (const stream of [child.stdout, child.stderr]) stream.on("data", (chunk) => { log = (log + chunk).slice(-4000); });
	const exited = new Promise((resolve) => child.once("exit", resolve));
	const stop = async () => {
		if (child.pid === undefined || child.exitCode !== null || child.signalCode !== null) return;
		for (const signal of ["SIGTERM", "SIGKILL"]) {
			try {
				process.kill(-child.pid, signal);
			} catch (error) {
				if (error.code !== "ESRCH") throw error;
			}
			if (await Promise.race([exited.then(() => true), new Promise((resolve) => setTimeout(resolve, STOP_TIMEOUT_MS, false))])) return;
		}
	};
	const spawnFailed = new Promise((_, reject) => child.once("error", (error) => reject(new Error(`The worker's test server could not start (${error.message}):\n${log}`, { cause: error }))));
	const killGroup = () => { try { process.kill(-child.pid, "SIGKILL"); } catch { /* group already gone */ } };
	process.once("exit", killGroup);
	for (const signal of ["SIGINT", "SIGTERM"]) process.once(signal, () => { killGroup(); process.exit(signal === "SIGINT" ? 130 : 143); });
	const gone = exited.then(() => {
		throw new Error(`The worker's test server ended before it served /health:\n${log}`);
	});
	const identity = async () => (await (await fetch(`${server.controlUrl}/external/identity`).catch(() => null))?.json().catch(() => null))?.token;
	const serving = expect.poll(async () => ((await fetch(`${server.baseUrl}/health`).catch(() => null))?.status === 200 && (await identity()) === token ? 200 : 0), { timeout: READY_TIMEOUT_MS }).toBe(200);
	try {
		await Promise.race([serving, gone, spawnFailed]);
	} catch (error) {
		await stop();
		throw new Error(`${error.message}\nserver log:\n${log}`, { cause: error });
	}
	return { ...server, stop };
}
/**
 * The `test` for specs whose only server state is the signed-in user's own (theme): every worker starts its own server
 * and signs in on it, so workers share no server, backend state, session or stored theme and may run in parallel.
 */
export const isolatedTest = test.extend({
	// Overrides the guard of `test`: isolation per worker replaces the single-worker rule.
	serialRun: [async ({ browserName }, use, testInfo) => {
		testInfo.annotations.push({ type: "isolation", description: `own server per worker (${browserName})` });
		await use();
	}, { auto: true }],
	ownServer: [async ({ browser }, use) => {
		const server = await startOwnServer();
		try {
			const context = await browser.newContext({ baseURL: server.baseUrl });
			const page = await context.newPage();
			await signIn(page);
			const session = await context.storageState();
			await context.close();
			const baseline = await fetch(`${server.controlUrl}/external/baseline`, { method: "POST" });
			if (!baseline.ok) throw new Error(`baseline of the worker's server failed: ${baseline.status}`);
			await use({ ...server, session });
		} finally {
			await server.stop();
		}
	}, { scope: "worker", timeout: READY_TIMEOUT_MS + 60_000 }],
	baseURL: async ({ ownServer }, use) => use(ownServer.baseUrl),
	storageState: async ({ ownServer }, use) => use(ownServer.session),
	// Resolves the control port and the CSRF origin of the helpers in support.mjs to this worker's server.
	boundServer: [async ({ ownServer, request }, use, testInfo) => {
		testInfo.annotations.push({ type: "worker server", description: `worker ${testInfo.parallelIndex} on ${ownServer.baseUrl}` });
		useOwnServer(ownServer);
		// The reset of `test` may run before the binding and reach the engine server, so this worker's server gets its own.
		await resetRateLimits(request);
		await use();
		useOwnServer(null);
	}, { auto: true }],
});
