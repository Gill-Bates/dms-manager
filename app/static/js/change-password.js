//
// app/static/js/change-password.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

(function initializeChangePassword() {
	"use strict";
	const doc = document;
	const MISMATCH = "The passwords do not match.";
	function parts(form) {
		return {
			next: form.querySelector("#new_password"),
			confirm: form.querySelector("#confirm_password"),
			confirmError: form.querySelector("#confirm_password-error"),
		};
	}
	function setConfirmError(form, text) {
		const { confirm, confirmError } = parts(form);
		confirmError.textContent = text;
		confirmError.hidden = !text;
		if (text) {
			confirm.setAttribute("aria-invalid", "true");
		} else {
			confirm.removeAttribute("aria-invalid");
		}
	}

	// The hint appears as soon as the confirmation is typed; an empty confirmation is not yet a mismatch.
	function checkConfirmation(form) {
		const { next, confirm } = parts(form);
		const mismatch = confirm.value !== "" && confirm.value !== next.value;
		setConfirmError(form, mismatch ? MISMATCH : "");
		return !mismatch;
	}

	doc.addEventListener("input", (event) => {
		const form = event.target.closest?.("[data-password-form]");
		if (!form) {
			return;
		}
		const { next } = parts(form);
		if (event.target === next) {
			next.removeAttribute("aria-invalid");
			form.querySelector("#new_password-error").hidden = true;
		}
		checkConfirmation(form);
	});

	doc.addEventListener("htmx:beforeRequest", (event) => {
		const form = event.target.closest?.("[data-password-form]");
		if (!form) {
			return;
		}
		const { next, confirm } = parts(form);
		if (confirm.value !== next.value) {
			event.preventDefault();
			setConfirmError(form, MISMATCH);
			confirm.focus();
		}
	});

	// A refusal (422) carries the form with its field errors; show it instead of dropping the response.
	doc.addEventListener("htmx:beforeSwap", (event) => {
		const status = event.detail.xhr?.status;
		if (status === 422 && event.detail.elt.closest("[data-password-form]")) {
			event.detail.shouldSwap = true;
			event.detail.isError = false;
		}
	});

	doc.addEventListener("htmx:afterSettle", (event) => {
		const invalid = event.target.querySelector?.("[data-password-form] [aria-invalid='true']");
		if (invalid) {
			invalid.focus();
		}
	});
})();
