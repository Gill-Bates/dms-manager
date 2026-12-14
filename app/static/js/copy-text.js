//
// app/static/js/copy-text.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Copy buttons for read-only fields; without them the manual-copy hint stays visible and the field text stays selectable.
"use strict";
(function initializeCopyText(root) {
	const doc = root.document;

	const fitted = new WeakSet();

	// A wrapped record shows its whole text at the current width; a closed disclosure has no width and measures nothing.
	function fit(field) {
		if (!field.clientWidth) {
			return;
		}
		field.style.overflowY = "hidden";
		field.style.height = "auto";
		field.style.height = `${field.scrollHeight + field.offsetHeight - field.clientHeight}px`;
	}

	function fitRecords() {
		for (const field of doc.querySelectorAll("textarea[data-fit-text]")) {
			if (fitted.has(field)) {
				continue;
			}
			fitted.add(field);
			let width = 0;
			let pending = false;
			// Only a width change refits, once per frame; the field's own height change must not re-enter the observer (WebKit loop error).
			new root.ResizeObserver(() => {
				if (pending || field.clientWidth === width) {
					return;
				}
				pending = true;
				root.requestAnimationFrame(() => {
					fit(field);
					width = field.clientWidth;
					pending = false;
				});
			}).observe(field);
		}
	}

	function enhance() {
		fitRecords();
		if (!root.navigator.clipboard) {
			return;
		}
		for (const button of doc.querySelectorAll("[data-copy-text][hidden]")) {
			button.hidden = false;
		}
		for (const hint of doc.querySelectorAll("[data-copy-fallback]")) {
			hint.hidden = true;
		}
	}

	function announce(button, text) {
		const status = button.closest("[data-dkim-staged], form, section")?.querySelector("[data-copy-status]");
		if (status) {
			status.textContent = text;
		}
	}

	doc.addEventListener("click", (event) => {
		const button = event.target.closest("[data-copy-text]");
		if (!button) {
			return;
		}
		const field = doc.getElementById(button.dataset.copyText);
		if (!field) {
			return;
		}
		root.navigator.clipboard.writeText(field.value).then(
			() => announce(button, "Copied to the clipboard."),
			() => {
				field.select();
				announce(button, "Copying failed; the text is selected, copy it with the keyboard.");
			},
		);
	});
	doc.addEventListener("htmx:load", enhance);
	enhance();
})(window);
