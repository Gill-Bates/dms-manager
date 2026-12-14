//
// app/static/js/password-field.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Show/hide of every password_field (components/ui.html); Generate, Copy and the live requirements panel of the new-password fields.
"use strict";
(function initializePasswordField(root) {
	const doc = root.document;
	// Without look-alike characters, because the password may have to be typed by hand.
	const ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789-_.!#%+=";
	const LENGTH = 16;
	const CHARACTER_CLASSES = [/[A-Z]/, /[a-z]/, /[0-9]/, /[^A-Za-z0-9]/];
	const REQUIRED_CLASSES = 3;
	const COPIED_ICON_MS = 1500;
	const SPECIAL = /[!@#$%^&*()\-_=+[\]{};:'",.<>/?|`~]/;
	const ICONS = { valid: "check_circle", invalid: "cancel", idle: "radio_button_unchecked" };
	const STATE_TEXT = { valid: "met", invalid: "not met", idle: "" };
	const DEFAULT_SUMMARY = "Password requirements";
	const TOP_RULES = ["length", "strength", "common"];
	// Mirrors _COMMON_PASSWORDS in app/auth/passwords.py (a test keeps both lists equal).
	const COMMON = new Set([
		"password", "password123", "password1", "qwerty", "qwerty123", "admin", "admin123", "letmein", "welcome", "welcome123",
		"12345678", "123456789", "1234567890", "abc123", "password!", "password1!", "changeme", "trustno1", "iloveyou",
	]);
	const copyTimers = new WeakMap();
	function randomPassword() {
		// Values above the last full multiple of the alphabet are rejected to avoid modulo bias.
		const limit = 256 - (256 % ALPHABET.length);
		const byte = new Uint8Array(1);
		let password = "";
		while (password.length < LENGTH) {
			root.crypto.getRandomValues(byte);
			if (byte[0] < limit) {
				password += ALPHABET[byte[0] % ALPHABET.length];
			}
		}
		return password;
	}
	// Require a digit, a special character, and the server's minimum three character classes.
	function generatePassword() {
		let password = randomPassword();
		while (
			!/[0-9]/.test(password)
			|| !/[^A-Za-z0-9]/.test(password)
			|| CHARACTER_CLASSES.filter((pattern) => pattern.test(password)).length < REQUIRED_CLASSES
		) {
			password = randomPassword();
		}
		return password;
	}

	function announce(control, text) {
		const status = control.closest(".ui-field")?.querySelector("[data-password-status]");
		if (status) {
			status.textContent = text;
		}
	}

	function setIcon(button, name) {
		const icon = button.querySelector(".material-icons");
		if (icon) {
			icon.textContent = name;
		}
	}

	function setRevealed(toggle, revealed) {
		const input = doc.getElementById(toggle.dataset.passwordToggle);
		if (!input) {
			return;
		}
		const label = revealed ? "Hide password" : "Show password";
		input.type = revealed ? "text" : "password";
		toggle.setAttribute("aria-pressed", String(revealed));
		toggle.setAttribute("aria-label", label);
		toggle.title = label;
		setIcon(toggle, revealed ? "visibility_off" : "visibility");
	}

	function mask(scope, clear) {
		for (const toggle of scope.querySelectorAll("[data-password-toggle]")) {
			setRevealed(toggle, false);
			if (clear) {
				const input = doc.getElementById(toggle.dataset.passwordToggle);
				if (input) {
					input.value = "";
				}
			}
		}
	}

	// The value goes only to writeText: never to a log, an attribute or a request.
	function copyPassword(button) {
		const input = doc.getElementById(button.dataset.passwordCopy);
		if (!input || input.value === "") {
			announce(button, "Nothing to copy.");
			return;
		}
		if (!root.isSecureContext || !root.navigator.clipboard?.writeText) {
			announce(button, "Copying is not possible here.");
			return;
		}
		root.navigator.clipboard.writeText(input.value).then(
			() => {
				announce(button, "Password copied.");
				setIcon(button, "check");
				root.clearTimeout(copyTimers.get(button));
				copyTimers.set(button, root.setTimeout(() => setIcon(button, "content_copy"), COPIED_ICON_MS));
			},
			() => announce(button, "Copy failed."),
		);
	}

	// Mirrors the length, character-class and common-password rules of check_password_policy in app/auth/passwords.py.
	// The account-name and hidden-character rules need the server, which stays authoritative.
	function evaluate(value, minLength, maxLength) {
		const length = Array.from(value).length;
		const checks = {
			length: length >= minLength && length <= maxLength,
			upper: /[A-Z]/.test(value),
			lower: /[a-z]/.test(value),
			digit: /[0-9]/.test(value),
			special: SPECIAL.test(value),
		};
		checks.strength = [checks.upper, checks.lower, checks.digit, checks.special].filter(Boolean).length >= REQUIRED_CLASSES;
		checks.common = !COMMON.has(value.toLowerCase());
		return checks;
	}
	function paintRequirements(field) {
		const panel = field.querySelector("[data-password-requirements]");
		const input = field.querySelector("input");
		if (!panel || !input) {
			return;
		}
		const checks = evaluate(input.value, Number(panel.dataset.minLength), Number(panel.dataset.maxLength));
		const empty = input.value === "";
		const states = {};
		for (const item of panel.querySelectorAll(".pw-req")) {
			const key = item.dataset.req;
			// A character class that the 3-of-4 rule does not need is not a failure.
			const state = empty ? "idle" : checks[key] ? "valid" : TOP_RULES.includes(key) || !checks.strength ? "invalid" : "idle";
			states[key] = state;
			item.dataset.state = state;
			item.querySelector(".material-icons").textContent = ICONS[state];
			item.querySelector("[data-req-state]").textContent = STATE_TEXT[state];
		}
		const met = TOP_RULES.filter((key) => states[key] === "valid").length;
		const summary = empty ? DEFAULT_SUMMARY : met === TOP_RULES.length ? "All requirements met" : `${met} of ${TOP_RULES.length} requirements met`;
		panel.querySelector("[data-req-summary]").textContent = summary;
		panel.querySelector("[data-req-summary-icon]").textContent = empty ? "info" : met === TOP_RULES.length ? "check_circle" : "cancel";
		panel.dataset.state = empty ? "idle" : met === TOP_RULES.length ? "valid" : "invalid";
	}
	function setCopyVisible(field, visible) {
		const copy = field.querySelector("[data-password-copy]");
		const input = field.querySelector("input");
		if (!copy || !input) {
			return;
		}
		if (visible) {
			input.dataset.passwordGenerated = "true";
			copy.hidden = false;
			return;
		}
		delete input.dataset.passwordGenerated;
		if (!copy.hidden) {
			const hadFocus = doc.activeElement === copy;
			copy.hidden = true;
			if (hadFocus) {
				field.querySelector("[data-password-generate]")?.focus();
			}
		}
	}
	function enhance() {
		for (const element of doc.querySelectorAll("[data-password-toggle][hidden], [data-password-generate][hidden]")) {
			element.hidden = false;
		}
		for (const field of doc.querySelectorAll('[data-password-field="new"]')) {
			paintRequirements(field);
		}
	}

	doc.addEventListener("click", (event) => {
		const generate = event.target.closest("[data-password-generate]");
		if (generate) {
			const input = doc.getElementById(generate.dataset.passwordGenerate);
			input.value = generatePassword();
			input.dispatchEvent(new Event("input", { bubbles: true }));
			input.dispatchEvent(new Event("change", { bubbles: true }));
			setCopyVisible(generate.closest(".ui-field"), true);
			// A confirmation field next to it gets the same value, so the pair matches.
			const confirm = generate.dataset.passwordConfirm && doc.getElementById(generate.dataset.passwordConfirm);
			if (confirm) {
				confirm.value = input.value;
				confirm.dispatchEvent(new Event("input", { bubbles: true }));
			}
			announce(generate, "A password was generated.");
			return;
		}
		const copy = event.target.closest("[data-password-copy]");
		if (copy) {
			copyPassword(copy);
			return;
		}
		const toggle = event.target.closest("[data-password-toggle]");
		if (toggle) {
			setRevealed(toggle, toggle.getAttribute("aria-pressed") !== "true");
		}
	});
	doc.addEventListener("input", (event) => {
		const field = event.target.closest?.('[data-password-field="new"]');
		if (!field) {
			return;
		}
		paintRequirements(field);
		// The generator's own synthetic input is not trusted and keeps Copy; real typing drops it.
		if (event.isTrusted) {
			setCopyVisible(field, false);
			// The reset restores the values after this event.
			root.setTimeout(() => paintRequirements(field));
		}
	});
	// Mask again before the request, so password managers see a password field.
	doc.addEventListener("submit", (event) => mask(event.target, false), true);
	doc.addEventListener("reset", (event) => {
		mask(event.target, false);
		for (const field of event.target.querySelectorAll('[data-password-field="new"]')) {
			setCopyVisible(field, false);
		}
	});
	// A revealed value is a text field that the dialog's secret clearing does not reach.
	doc.addEventListener("close", (event) => {
		if (event.target.tagName === "DIALOG") {
			mask(event.target, true);
			for (const field of event.target.querySelectorAll('[data-password-field="new"]')) {
				setCopyVisible(field, false);
				paintRequirements(field);
			}
		}
	}, true);
	doc.addEventListener("htmx:load", enhance);
	enhance();
})(window);
