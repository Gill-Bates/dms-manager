//
// app/static/js/backup-restore.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//
"use strict";
// The restore button of a backup dialog stays disabled until the password and the confirmation are given
// and, for an upload, a file within the limit is chosen; the server decides again.
(function initializeBackupRestore() {
	function ready(form) {
		const password = form.querySelector('input[name="reauth_password"]');
		const confirmed = form.querySelector('input[name="confirmed"]');
		const file = form.querySelector('input[type="file"]');
		if (!password?.value || !confirmed?.checked) return false;
		if (!file) return true;
		const chosen = file.files?.[0];
		const limit = Number(file.dataset.maxBytes);
		return Boolean(chosen) && !(limit > 0 && chosen.size > limit);
	}
	function update(form) {
		const button = form.querySelector("[data-restore-submit]");
		if (button) button.disabled = !ready(form);
	}
	function formOf(event) {
		return event.target.closest?.("[data-restore-form]") ?? null;
	}
	function showName(input) {
		const label = input.closest("[data-file-picker]")?.querySelector("[data-file-name]");
		if (label) label.textContent = input.files?.[0]?.name ?? "No file chosen";
	}
	function refresh(event) {
		if (event.target.matches?.('input[type="file"]')) showName(event.target);
		const form = formOf(event);
		if (form) update(form);
	}
	document.addEventListener("input", refresh);
	document.addEventListener("change", refresh);
	// A reset or a reopened dialog clears the fields without an input event.
	document.addEventListener("reset", (event) => {
		const form = formOf(event);
		if (!form) return;
		window.setTimeout(() => {
			form.querySelectorAll('input[type="file"]').forEach(showName);
			update(form);
		}, 0);
	}, true);
	document.addEventListener("close", (event) => {
		const form = event.target.querySelector?.("[data-restore-form]");
		if (form) window.setTimeout(() => update(form), 0);
	}, true);
})();
