//
// tests/layout/browser/support.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Constants and helpers shared by the Playwright config and the specs. Waiting is done on state signals only.
import { expect } from "@playwright/test";

export const PORT = Number(process.env.DMS_MANAGER_E2E_PORT ?? 8765);
export const CONTROL_PORT = PORT + 1;
export const BASE_URL = `http://127.0.0.1:${PORT}`;
export const CONTROL_URL = `http://127.0.0.1:${CONTROL_PORT}`;
export const DEMO_LOGIN = "browser-test-login-1";
export const SESSION_KEY = "browser-test-session-key-0123456789abcdef";
// Results and the stored session are kept per port, so two runs on different ports never delete each other's files.
export const RESULTS_DIR = `test-results/e2e-${PORT}`;
export const ADMIN_STATE = `${RESULTS_DIR}/admin-session.json`;
export const WIDTHS = [360, 768, 1024, 1280, 1920];
export const VIEWS = [
	["Dashboard", "/ui/dashboard"],
	["Domains", "/ui/domains"],
	["Postfächer", "/ui/mailboxes"],
	["Aliase", "/ui/aliases"],
	["Antispam", "/ui/antispam"],
	["Mail-Queue", "/ui/queue"],
	["Logs", "/ui/logs"],
	["Configuration Review", "/ui/changes"],
	["Configuration Drift", "/ui/drift"],
	["System", "/ui/system"],
	["System → Services", "/ui/system/services"],
	["Administration", "/ui/administration"],
];

// The specs address the page through ids, classes, data attributes and roles; words appear only here,
// in both languages the interface has used, so a change of wording is one edit.
export const TEXT = {
	simulationMark: /Simuliert|Simulated/i,
	offline: "DMS offline",
	unavailable: /Nicht verfügbar|Not available|Unavailable/i,
	conceptPreview: /Konzeptvorschau|Concept preview|Preview/i,
	unsupported: /nicht unterstützt|nicht verfügbar|not supported|not available|unavailable/i,
	pending: /warten auf Prüfung und Apply|awaiting review and apply|waiting for review and apply/i,
	required: /Pflichtfeld|required/i,
	refused: /Abgelehnt|Ungültig|Rejected|Refused|Invalid/i,
	unknown: /Unbekannt|Unknown/i,
	layoutSaved: /Layout gespeichert|Layout saved/i,
	defaultLayout: /Standard_Layout|default layout/i,
};

/** Signs in through the login form; the session cookie stays in the browser context. */
export async function signIn(page, name = "admin") {
	await page.goto("/ui/login");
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

/** Header values of a state-changing request of the signed-in browser (session cookie, Origin and CSRF token). */
export async function unsafeHeaders(context) {
	const cookies = await context.cookies();
	const token = cookies.find((cookie) => cookie.name === "dms_csrf");
	return { Origin: BASE_URL, "X-CSRF-Token": token ? token.value : "" };
}

/** True when the page scrolls sideways. */
export function overflowsHorizontally(page) {
	return page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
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
