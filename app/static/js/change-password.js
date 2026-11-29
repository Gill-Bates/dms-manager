//
// app/static/js/change-password.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

(function initializeChangePassword() {
	"use strict";
	const doc = document;
	const SPECIAL = /[!@#$%^&*()\-_=+[\]{};:'",.<>/?|`~]/;
	const ICONS = { valid: "check_circle", invalid: "cancel", idle: "radio_button_unchecked" };
	const STATE_TEXT = { valid: "met", invalid: "not met", idle: "" };
	const MISMATCH = "The passwords do not match.";

	// Mirrors check_password_policy in app/auth/passwords.py; the server stays authoritative.
	function evaluate(value) {
		const checks = {
			length: value.length >= 8,
			upper: /[A-Z]/.test(value),
			lower: /[a-z]/.test(value),
			digit: /[0-9]/.test(value),
			special: SPECIAL.test(value),
		};
		checks.strength = [checks.upper, checks.lower, checks.digit, checks.special].filter(Boolean).length >= 3;
		return checks;
	}

	function parts(form) {
		return {
			next: form.querySelector("#new_password"),
			confirm: form.querySelector("#confirm_password"),
			confirmError: form.querySelector("#confirm_password-error"),
			strength: form.querySelector("#new_password-strength"),
			list: form.querySelector("#new_password-requirements"),
		};
	}

	function paintRequirements(form) {
		const { next, strength, list } = parts(form);
		const checks = evaluate(next.value);
		for (const item of list.querySelectorAll(".pw-req")) {
			const key = item.dataset.req;
			const state = !next.value ? "idle" : checks[key] ? "valid" : "invalid";
			item.dataset.state = state;
			item.querySelector(".material-icons").textContent = ICONS[state];
			item.querySelector("[data-req-state]").textContent = STATE_TEXT[state];
		}
		strength.dataset.level = String(Object.values(checks).filter(Boolean).length * (next.value ? 1 : 0));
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
			paintRequirements(form);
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
