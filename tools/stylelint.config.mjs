//
// tools/stylelint.config.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Stylelint config for the project's own stylesheets; vendored libraries are not linted.
// The design-contract rules below enforce DESIGN.md DMS-TOK-002, DMS-TOK-007, DMS-TYPE-001,
// DMS-SPACE-001, DMS-SIZE-003, DMS-ELEV-001/002, DMS-RESP-002, DMS-THEME-002, DMS-FOCUS-001.
const LENGTH_LITERAL = "/(^|\\s)-?(?!0(px|rem|em))\\d*\\.?\\d+(px|rem|em)/";

export default {
	extends: ["stylelint-config-standard"],
	ignoreFiles: ["app/static/vendor/**"],
	rules: {
		"color-no-hex": true,
		"color-named": "never",
		"function-disallowed-list": ["rgb", "rgba", "hsl", "hsla", "hwb", "lab", "lch", "oklab", "oklch"],
		"declaration-property-value-disallowed-list": {
			"font-family": ["/['\"]/", "/(^|[\\s,])(sans-serif|serif|monospace|system-ui)\\b/"],
			"font-size": ["/^-?[\\d.]+(px|rem|em|pt)$/"],
			"z-index": ["/^-?\\d+$/"],
			"box-shadow": ["/\\d/"],
			"/^border(-[a-z]+)*-radius$/": [LENGTH_LITERAL],
			"/^(margin|padding|gap|row-gap|column-gap)(-[a-z]+)*$/": [LENGTH_LITERAL],
		},
		"declaration-no-important": true,
		"selector-disallowed-list": ["/data-bs-theme/"],
		"media-feature-name-value-allowed-list": {
			"/^(min-|max-)?(width|height)$/": ["/^[\\d.]+rem$/"],
		},
	},
	overrides: [
		{
			// The token sheet is the one place that holds raw values.
			files: ["tokens.css"],
			rules: {
				"color-no-hex": null,
				"color-named": null,
				"function-disallowed-list": null,
				"declaration-property-value-disallowed-list": null,
			},
		},
		{
			// GridStack inline geometry needs !important (DMS-EX-001); the static gate checks it against the exception row.
			files: ["tiles.css"],
			rules: { "declaration-no-important": null },
		},
		{
			// A page stylesheet defines no :focus style (DMS-FOCUS-001, DMS-PAGE-002).
			files: ["{tiles,queue,onboarding,login,change-password,mailbox-create}.css"],
			rules: { "selector-pseudo-class-disallowed-list": ["focus", "focus-visible"] },
		},
	],
};
