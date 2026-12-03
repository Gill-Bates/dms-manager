//
// app/static/js/focus-restore.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Keyboard focus and result announcement for views that HTMX replaces as a whole.
//   data-focus-key="<key>"      a control; when it held the focus as the request left, the control with the same key gets it back.
//   data-focus-fallback         the element (tabindex="-1") that takes the focus when that control is gone, for example the last "Next".
//   data-focus-result           a form whose own answer moves the focus to its [data-focus-target] (tabindex="-1"), the result or refusal.
//   data-swap-announce="<text>" on the replaced content; its text goes to the live region #swap-announcer.
"use strict";
(function initializeFocusRestore() {
	const ANNOUNCER_ID = "swap-announcer";
	// Keyed by the request's xhr, so overlapping requests never restore or clear each other's focus.
	const pendingKeys = new WeakMap();
	function keyedElement(element) {
		return element instanceof Element ? element.closest("[data-focus-key]") : null;
	}
	// Only a keyed control that held the focus and belongs to the requesting element is restored.
	function rememberFocus(event) {
		const xhr = event.detail?.xhr;
		const active = keyedElement(document.activeElement);
		const trigger = event.detail?.elt;
		const involved = active && trigger instanceof Element && (trigger.contains(active) || active.contains(trigger));
		if (xhr && involved) pendingKeys.set(xhr, active.dataset.focusKey);
	}
	function takeKey(event) {
		const xhr = event.detail?.xhr;
		if (!xhr) return null;
		const key = pendingKeys.get(xhr) ?? null;
		pendingKeys.delete(xhr);
		return key;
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
	function restoreFocus(key, root) {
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
	// Keyed to the requesting element, so a live refresh that settles meanwhile never moves the focus.
	function focusResult(event, root) {
		const elt = event.detail?.requestConfig?.elt;
		if (!(elt instanceof Element) || !elt.closest("[data-focus-result]")) return false;
		const target = root?.querySelector?.("[data-focus-target]") ?? (root?.matches?.("[data-focus-target]") ? root : null);
		target?.focus();
		return Boolean(target);
	}
	document.body.addEventListener("htmx:afterSettle", (event) => {
		const root = swappedRoot(event);
		const key = takeKey(event);
		if (!focusResult(event, root)) {
			restoreFocus(key, root);
		}
		announce(root);
	});
	document.body.addEventListener("htmx:responseError", takeKey);
	document.body.addEventListener("htmx:sendError", takeKey);
})();
