//
// tools/stylelint.config.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Stylelint config for the project's own stylesheets; vendored libraries are not linted.
export default {
	extends: ["stylelint-config-standard"],
	ignoreFiles: ["app/static/vendor/**"],
};
