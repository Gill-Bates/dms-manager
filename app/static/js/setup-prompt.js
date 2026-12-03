//
// app/static/js/setup-prompt.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

(function initializeSetupPrompt() {
	"use strict";
	const KEY = "dms-manager-setup-prompt";
	const doc = document;
	// The server marks the sign-in, so a dismissal never outlives the session that made it.
	const session = doc.currentScript?.dataset.session ?? "";
	const dialog = doc.getElementById("setup-prompt");
	if (!dialog || typeof dialog.showModal !== "function") {
		return;
	}
	const read = (storage) => {
		try {
			return storage.getItem(KEY);
		} catch {
			return null;
		}
	};
	const write = (storage, value) => {
		try {
			storage.setItem(KEY, value);
		} catch {
			// Storage can be blocked; the dialog then comes back on the next page view.
		}
	};
	// "Don't ask me again" is kept per browser; "No" only for the sign-in that dismissed it.
	if (read(window.localStorage) === "never" || (session !== "" && read(window.sessionStorage) === `later:${session}`)) {
		return;
	}
	dialog.addEventListener("close", () => {
		write(dialog.returnValue === "never" ? window.localStorage : window.sessionStorage, dialog.returnValue === "never" ? "never" : `later:${session}`);
	});
	doc.querySelector("[data-logout]")?.addEventListener("click", () => {
		try {
			window.sessionStorage.removeItem(KEY);
		} catch {
			// Nothing to clear when storage is blocked.
		}
	});
	if (!doc.querySelector("dialog:modal")) {
		dialog.showModal();
		dialog.querySelector("[data-setup-prompt-yes]").focus();
	}
})();
