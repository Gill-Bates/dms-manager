//
// app/static/js/api-docs.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Initializes the interactive API documentation. It is an external file, so the enforced
// Content-Security-Policy needs no inline script.
"use strict";

(function initializeApiDocs() {
	const host = document.getElementById("swagger-ui");
	const bundle = window.SwaggerUIBundle;
	if (!host || typeof bundle !== "function") {
		return;
	}

	const SAFE_METHODS = /^(GET|HEAD|OPTIONS)$/i;

	function csrfToken() {
		const match = document.cookie.match(/(?:^|;\s*)dms_csrf=([^;]+)/);
		try {
			return match ? decodeURIComponent(match[1]) : "";
		} catch {
			return "";
		}
	}

	bundle({
		url: host.dataset.specUrl,
		dom_id: "#swagger-ui",
		deepLinking: false,
		// "Try it out" runs with the session of the page, so state-changing calls carry the CSRF token.
		requestInterceptor(request) {
			request.credentials = "same-origin";
			const target = new URL(request.url, window.location.href);
			if (target.origin === window.location.origin && !SAFE_METHODS.test(request.method)) {
				request.headers["X-CSRF-Token"] = csrfToken();
			}
			return request;
		},
	});
})();
