//
// tools/eslint.config.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// ESLint flat config for the hand-written frontend code, the Node tests and the Node tooling.
import js from "@eslint/js";
import globals from "globals";

export default [
	{ ignores: ["app/static/vendor/**", "node_modules/**"] },
	js.configs.recommended,
	{
		files: ["app/static/js/**/*.js"],
		languageOptions: { ecmaVersion: 2023, sourceType: "script", globals: { ...globals.browser } },
	},
	{
		files: ["tests/js/**/*.mjs", "tools/**/*.mjs"],
		languageOptions: { ecmaVersion: 2023, sourceType: "module", globals: { ...globals.node } },
	},
	{
		// The Playwright specs pass functions into the page, so they also see the browser globals.
		files: ["playwright.config.mjs", "tests/layout/browser/**/*.mjs"],
		languageOptions: { ecmaVersion: 2023, sourceType: "module", globals: { ...globals.node, ...globals.browser } },
	},
];
