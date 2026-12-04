//
// app/static/js/pending-refresh.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Containers with [data-pending-refresh] ask the server again while a field is pending (components/pending_refresh.html).
// The server bounds the attempts; this script only pauses the request while the page is hidden and resumes it when visible.
"use strict";
(function initializePendingRefresh(root) {
	const doc = root.document;
	if (!doc) {
		return;
	}
	const SELECTOR = "[data-pending-refresh]";
	const RESUME_EVENT = "dms-pending-resume";

	doc.addEventListener("htmx:beforeRequest", (event) => {
		const element = event.target;
		if (doc.hidden && element && element.matches && element.matches(SELECTOR)) {
			event.preventDefault();
		}
	});

	doc.addEventListener("visibilitychange", () => {
		if (doc.hidden || !root.htmx) {
			return;
		}
		for (const element of doc.querySelectorAll(SELECTOR)) {
			root.htmx.trigger(element, RESUME_EVENT);
		}
	});
})(typeof window === "undefined" ? globalThis : window);
