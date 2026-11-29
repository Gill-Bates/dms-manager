//
// playwright.config.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Browser tests of the Web_GUI against the prototype (simulated adapter). Run through tools/run-limited.sh.
// One run per port at a time (DMS_MANAGER_E2E_PORT); results are kept per port.
// All three engines run by default (setup.conf installs them); DMS_MANAGER_BROWSERS=<list> selects a subset, CI sets one per job.
import { defineConfig, devices } from "@playwright/test";
import {
	ADMIN_STATE, BASE_URL, CONTROL_PORT, DEMO_LOGIN, PORT, RESULTS_DIR, SESSION_KEY,
} from "./tests/layout/browser/support.mjs";

const ENGINES = {
	chromium: devices["Desktop Chrome"],
	firefox: devices["Desktop Firefox"],
	webkit: devices["Desktop Safari"],
};
const wanted = (process.env.DMS_MANAGER_BROWSERS || Object.keys(ENGINES).join(",")).split(",").map((name) => name.trim()).filter(Boolean);
const unknown = wanted.filter((name) => !(name in ENGINES));
if (!wanted.length || unknown.length) throw new Error(`Unsupported DMS_MANAGER_BROWSERS: ${unknown.join(", ") || "empty"}`);

export default defineConfig({
	testDir: "tests/layout/browser",
	outputDir: RESULTS_DIR,
	fullyParallel: false,
	workers: 1,
	retries: 0,
	forbidOnly: Boolean(process.env.CI),
	reporter: [["list"], ["html", { open: "never", outputFolder: `playwright-report/e2e-${PORT}` }]],
	use: {
		baseURL: BASE_URL,
		locale: "de-DE",
		timezoneId: "UTC",
		trace: "retain-on-failure",
	},
	projects: [
		{ name: "setup", testMatch: /auth\.setup\.mjs/ },
		...wanted.map((name) => ({
			name,
			testMatch: /.*\.spec\.mjs/,
			dependencies: ["setup"],
			use: { ...ENGINES[name], storageState: ADMIN_STATE },
		})),
	],
	webServer: {
		command: "uv run --no-sync python tests/layout/browser/server.py",
		url: `${BASE_URL}/health`,
		reuseExistingServer: false,
		env: {
			PYTHONPATH: ".",
			DMS_MANAGER_PORT: String(PORT),
			DMS_MANAGER_E2E_CONTROL_PORT: String(CONTROL_PORT),
			DMS_MANAGER_DEMO_PASSWORD: DEMO_LOGIN,
			DMS_MANAGER_SESSION_KEY: SESSION_KEY,
			DMS_MANAGER_RATE_LIMIT_LOGIN: "1000/60",
			DMS_MANAGER_RATE_LIMIT_API: "100000/60",
			DMS_MANAGER_RATE_LIMIT_UI: "100000/60",
			DMS_MANAGER_RATE_LIMIT_STATIC: "100000/60",
		},
	},
});
