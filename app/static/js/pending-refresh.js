//
// app/static/js/pending-refresh.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Containers with [data-pending-refresh] ask the server again while a field is pending (components/pending_refresh.html).
// The server bounds the attempts; this script only pauses the request while the page is hidden and resumes it when visible.
// Elements with [data-pending-page] are pending on a whole page (ui.pending_slot, ui.unsupported): the script asks for
// the page a bounded number of times, swaps the view body once nothing is pending any more, and at the limit shows
// the settled markup instead of the pending markup, so Analyzing never stays on screen after a final state.
"use strict";
(function initializePendingRefresh(root) {
	const doc = root.document;
	if (!doc) {
		return;
	}
	const SELECTOR = "[data-pending-refresh]";
	const PAGE = "[data-pending-page]";
	const RESUME_EVENT = "dms-pending-resume";
	const DEFAULT_INTERVAL = 5000;
	const DEFAULT_LIMIT = 24;
	const REQUEST_TIMEOUT_MS = 10000;

	doc.addEventListener("htmx:beforeRequest", (event) => {
		const element = event.target;
		if (doc.hidden && element && element.matches && element.matches(SELECTOR)) {
			event.preventDefault();
		}
	});

	// A swap would discard what the user is typing or an open dialog; the next attempt tries again.
	function swapIsSafe(body) {
		if (body.querySelector("dialog[open], [aria-modal='true']")) {
			return false;
		}
		const active = doc.activeElement;
		return !(active && body.contains(active) && active.matches("input, textarea, select"));
	}

	function settle(containers) {
		for (const container of containers) {
			for (const element of container.querySelectorAll("[data-pending-only]")) {
				element.hidden = true;
			}
			for (const element of container.querySelectorAll("[data-pending-settled]")) {
				element.hidden = false;
			}
			container.setAttribute("aria-busy", "false");
			if (container.matches("[data-pending-only]")) {
				container.hidden = true;
			}
		}
	}

	function replaceBody(parsed) {
		const next = parsed.querySelector("#view-body");
		const current = doc.querySelector("#view-body");
		if (!next || !current) {
			root.location.reload();
			return true;
		}
		if (!swapIsSafe(current)) {
			return false;
		}
		const imported = doc.importNode(next, true);
		current.replaceWith(imported);
		if (root.htmx) {
			root.htmx.process(imported);
		}
		return true;
	}

	function watchPage() {
		const containers = [...doc.querySelectorAll(PAGE)];
		if (containers.length === 0) {
			return;
		}
		const interval = Number(containers[0].dataset.pendingInterval) || DEFAULT_INTERVAL;
		const limit = Number(containers[0].dataset.pendingLimit) || DEFAULT_LIMIT;
		let attempt = 0;
		let waiting = false;

		function schedule() {
			if (attempt >= limit) {
				settle(containers);
				return;
			}
			waiting = true;
			root.setTimeout(poll, interval);
		}

		async function poll() {
			waiting = false;
			if (doc.hidden) {
				return;
			}
			attempt += 1;
			let done = false;
			const controller = new root.AbortController();
			const timeout = root.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
			try {
				const response = await root.fetch(root.location.href, { credentials: "same-origin", headers: { Accept: "text/html" }, signal: controller.signal });
				if (response.ok) {
					const parsed = new root.DOMParser().parseFromString(await response.text(), "text/html");
					done = !parsed.querySelector(PAGE) && replaceBody(parsed);
				}
			} catch {
				// A failed request counts as an attempt; the limit still ends the wait.
			} finally {
				root.clearTimeout(timeout);
			}
			if (!done) {
				schedule();
			}
		}

		doc.addEventListener("visibilitychange", () => {
			if (!doc.hidden && !waiting && attempt < limit && doc.querySelector(PAGE)) {
				schedule();
			}
		});
		schedule();
	}

	doc.addEventListener("visibilitychange", () => {
		if (doc.hidden || !root.htmx) {
			return;
		}
		for (const element of doc.querySelectorAll(SELECTOR)) {
			root.htmx.trigger(element, RESUME_EVENT);
		}
	});

	// An htmx request still in flight when the page is left would be reported by the browser as an aborted request.
	root.addEventListener("pagehide", () => {
		if (!root.htmx) {
			return;
		}
		for (const element of doc.querySelectorAll(".htmx-request")) {
			root.htmx.trigger(element, "htmx:abort");
		}
	});

	if (doc.readyState === "loading") {
		doc.addEventListener("DOMContentLoaded", watchPage, { once: true });
	} else {
		watchPage();
	}
	root.DmsPendingPage = { settle, watchPage, swapIsSafe };
})(typeof window === "undefined" ? globalThis : window);
