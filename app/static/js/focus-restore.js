//
// app/static/js/focus-restore.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Keyboard focus and result announcement for views that HTMX replaces as a whole.
//   data-focus-key="<key>"      a control; when it held the focus as the request left, the control with the same key gets it back.
//   data-focus-fallback         the element (tabindex="-1") that takes the focus when that control is gone, for example the last "Next".
//   data-swap-announce="<text>" on the replaced content; its text goes to the live region #swap-announcer.
"use strict";
(function initializeFocusRestore() {
	const ANNOUNCER_ID = "swap-announcer";
	let pendingKey = null;
	function keyedElement(element) {
		return element instanceof Element ? element.closest("[data-focus-key]") : null;
	}
	// Only a control that had the keyboard focus is restored: a mouse click leaves the focus where the browser put it.
	function rememberFocus(event) {
		const active = keyedElement(document.activeElement);
		const trigger = event.detail?.elt;
		const involved = active && trigger instanceof Element && (trigger.contains(active) || active.contains(trigger));
		pendingKey = involved ? active.dataset.focusKey : null;
	}
	function announce(root) {
		const announcer = document.getElementById(ANNOUNCER_ID);
		const message = root?.querySelector?.("[data-swap-announce]") ?? (root?.matches?.("[data-swap-announce]") ? root : null);
		if (!announcer || !message) return;
		// An emptied region makes an identical text announce again.
		announcer.textContent = "";
		window.requestAnimationFrame(() => {
			announcer.textContent = message.dataset.swapAnnounce;
		});
	}
	function restoreFocus(root) {
		const key = pendingKey;
		pendingKey = null;
		if (!key || !root) return;
		const match = [...root.querySelectorAll("[data-focus-key]")].find((element) => element.dataset.focusKey === key);
		(match ?? root.querySelector("[data-focus-fallback]"))?.focus();
	}
	// An outerHTML swap detaches the target; its replacement carries the same id.
	function swappedRoot(event) {
		const target = event.detail?.target;
		if (!(target instanceof Element)) return null;
		return target.isConnected ? target : document.getElementById(target.id);
	}
	document.body.addEventListener("htmx:beforeRequest", rememberFocus);
	document.body.addEventListener("htmx:afterSettle", (event) => {
		const root = swappedRoot(event);
		restoreFocus(root);
		announce(root);
	});
	document.body.addEventListener("htmx:responseError", () => {
		pendingKey = null;
	});
	document.body.addEventListener("htmx:sendError", () => {
		pendingKey = null;
	});
})();
