//
// playwright.config.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Browser tests of the Web_GUI against the prototype (simulated adapter). Run through tools/run-limited.sh.
// One run per port at a time (DMS_MANAGER_E2E_PORT); results are kept per port. Every engine gets its own server (see serverOf in support.mjs).
// All three engines run by default (setup.conf installs them); DMS_MANAGER_BROWSERS=<list> selects a subset, CI sets one per job.
import { defineConfig, devices } from "@playwright/test";
import {
	BROWSERS, PORT, RESULTS_DIR, adminState, serverEnv, serverOf, workerLimit,
} from "./tests/layout/browser/support.mjs";

const ENGINES = {
	chromium: devices["Desktop Chrome"],
	firefox: devices["Desktop Firefox"],
	webkit: devices["Desktop Safari"],
};
const wanted = BROWSERS;
const unknown = wanted.filter((name) => !(name in ENGINES));
if (!wanted.length || unknown.length) throw new Error(`Unsupported DMS_MANAGER_BROWSERS: ${unknown.join(", ") || "empty"}`);

export default defineConfig({
	testDir: "tests/layout/browser",
	outputDir: RESULTS_DIR,
	// Specs on the shared per-engine server run one after another; only the isolated suite of support.mjs gets more workers, and only on CI.
	fullyParallel: false,
	workers: workerLimit(),
	// The slowest legitimate test is bounded here; a scenario that needs more sets its own timeout.
	timeout: 30_000,
	expect: {
		timeout: 5_000,
		// Reference views (DMS-GATE-005): one engine, css pixels, no animation and no caret. The threshold is per-pixel colour distance and absorbs
		// anti-aliasing noise only; no differing pixel is tolerated (maxDiffPixels 0), so a one-pixel shift or a changed colour fails.
		toHaveScreenshot: { animations: "disabled", caret: "hide", scale: "css", threshold: 0.1, maxDiffPixels: 0 },
	},
	// A run never writes a reference image: a missing one fails. Updating is the deliberate command of .agents/reference/visual-baselines.md.
	updateSnapshots: "none",
	// The platform is part of the name because glyph rasterisation differs per operating system; images are reviewed and accepted by a human.
	snapshotPathTemplate: "{testDir}/visual/__screenshots__/{arg}-{projectName}-{platform}{ext}",
	retries: 0,
	forbidOnly: Boolean(process.env.CI),
	// CI stops a hung run before the 20 minute job limit and writes the machine-readable results the browser gate reads.
	globalTimeout: process.env.CI ? 12 * 60 * 1000 : 0,
	reporter: [
		["list"],
		["html", { open: "never", outputFolder: `playwright-report/e2e-${PORT}` }],
		...(process.env.CI
			? [["junit", { outputFile: `playwright-report/junit-${PORT}.xml` }], ["json", { outputFile: `playwright-report/results-${PORT}.json` }]]
			: []),
	],
	use: {
		locale: "de-DE",
		timezoneId: "UTC",
		trace: "retain-on-failure",
		screenshot: "only-on-failure",
	},
	projects: [
		// Each engine signs in with its own browser, so a shard that installs one engine never launches another.
		...wanted.map((name) => ({ name: `setup-${name}`, testMatch: /auth\.setup\.mjs/, use: { ...ENGINES[name], baseURL: serverOf(name).baseUrl } })),
		...wanted.map((name) => ({
			name,
			testMatch: /.*\.spec\.mjs/,
			// The visual layer compares pixels and runs on Chromium only (WebKit also refuses its capture stylesheet under the page CSP).
			testIgnore: name === "chromium" ? [] : /\/visual\//,
			dependencies: [`setup-${name}`],
			use: { ...ENGINES[name], baseURL: serverOf(name).baseUrl, storageState: adminState(name) },
		})),
	],
	webServer: wanted.map((name) => ({
		command: "uv run --no-sync python tests/layout/browser/server.py",
		url: `${serverOf(name).baseUrl}/health`,
		reuseExistingServer: false,
		stdout: "pipe",
		stderr: "pipe",
		env: serverEnv(serverOf(name)),
	})),
});
