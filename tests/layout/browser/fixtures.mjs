//
// tests/layout/browser/fixtures.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The specs' `test`: every page of the context records uncaught page errors, console errors, CSP violations,
// crashes, HTTP 4xx/5xx responses and failed requests, and the test fails at teardown when any occurred.
// A deliberate negative case declares exactly what it provokes through the `allow` fixture.
import { test as base } from "@playwright/test";
export { expect } from "@playwright/test";

const REPORT = "__dmsReportCsp";
// Resource and htmx status logs repeat what the response and requestfailed events already record per URL.
const RESOURCE_LOG = /^(Failed to load resource:|Response Status Error Code \d{3}\b)/;

// The live-update stream stays open for the page's life; leaving the page aborts it by design.
const ABORTABLE_STREAM = "/ui/events";

function requireUrlPart(urlPart) {
	if (typeof urlPart !== "string" || !urlPart) throw new Error("allow: a non-empty URL part is required");
	return urlPart;
}

function attachPage(page, state) {
	const guard = (handler) => (...args) => {
		try {
			handler(...args);
		} catch (error) {
			state.problems.push(`diagnostics: handler failed: ${error?.message ?? error}`);
		}
	};
	page.on("pageerror", guard((error) => state.problems.push(`pageerror: ${error.message}`)));
	page.on("crash", guard(() => state.problems.push(`crash: ${page.url()}`)));
	page.on("console", guard((message) => {
		if (message.type() === "error" && !RESOURCE_LOG.test(message.text())) state.problems.push(`console: ${message.text()}`);
	}));
	page.on("response", guard((response) => {
		const status = response.status();
		const url = response.url();
		if (status < 400 || state.statuses.some((rule) => rule.status === status && url.includes(rule.urlPart))) return;
		state.problems.push(`http ${status}: ${response.request().method()} ${url}`);
	}));
	page.on("requestfailed", guard((request) => {
		const url = request.url();
		const errorText = request.failure()?.errorText ?? "unknown";
		if (errorText === "net::ERR_ABORTED" && new URL(url).pathname === ABORTABLE_STREAM) return;
		if (state.failures.some((urlPart) => url.includes(urlPart))) return;
		state.problems.push(`request failed: ${request.method()} ${url} (${errorText})`);
	}));
}

export const test = base.extend({
	// `problems` is readable so the fixture's own negative specs can assert the reason, then call `drain()`.
	diagnostics: async ({}, use) => {
		const state = {
			problems: [],
			statuses: [],
			failures: [],
			drain() {
				return this.problems.splice(0);
			},
		};
		await use(state);
		if (state.problems.length) throw new Error(`Unexpected browser diagnostics:\n${state.problems.join("\n")}`);
	},
	allow: async ({ diagnostics }, use) => {
		await use({
			status: (status, urlPart) => diagnostics.statuses.push({ status, urlPart: requireUrlPart(urlPart) }),
			requestFailure: (urlPart) => diagnostics.failures.push(requireUrlPart(urlPart)),
		});
	},
	context: async ({ context, diagnostics }, use) => {
		// A binding reaches Node at once, so a violation survives the navigation that follows it.
		await context.exposeFunction(REPORT, (text) => diagnostics.problems.push(`csp: ${text}`));
		await context.addInitScript((name) => {
			document.addEventListener("securitypolicyviolation", (event) => {
				window[name](`${event.effectiveDirective} ${event.blockedURI}`);
			});
		}, REPORT);
		context.on("page", (page) => attachPage(page, diagnostics));
		for (const page of context.pages()) attachPage(page, diagnostics);
		await use(context);
	},
});
