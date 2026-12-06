//
// app/static/js/password-field.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Copy, show/hide and generate buttons of the password_field macro (components/ui.html) for every new-password field.
"use strict";
(function initializePasswordField(root) {
	const doc = root.document;
	// Without look-alike characters, because the password may have to be typed by hand.
	const ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789-_.!#%+=";
	const LENGTH = 16;
	const CHARACTER_CLASSES = [/[A-Z]/, /[a-z]/, /[0-9]/, /[^A-Za-z0-9]/];
	const REQUIRED_CLASSES = 3;
	const COPIED_ICON_MS = 1500;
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

	function enhance() {
		for (const button of doc.querySelectorAll("[data-password-copy][hidden], [data-password-generate][hidden], [data-password-toggle][hidden]")) {
			button.hidden = false;
		}
	}

	doc.addEventListener("click", (event) => {
		const generate = event.target.closest("[data-password-generate]");
		if (generate) {
			const input = doc.getElementById(generate.dataset.passwordGenerate);
			input.value = generatePassword();
			input.dispatchEvent(new Event("input", { bubbles: true }));
			input.dispatchEvent(new Event("change", { bubbles: true }));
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
	// Mask again before the request, so password managers see a password field.
	doc.addEventListener("submit", (event) => mask(event.target, false), true);
	doc.addEventListener("reset", (event) => mask(event.target, false));
	// A revealed value is a text field that the dialog's secret clearing does not reach.
	doc.addEventListener("close", (event) => {
		if (event.target.tagName === "DIALOG") {
			mask(event.target, true);
		}
	}, true);
	doc.addEventListener("htmx:load", enhance);
	enhance();
})(window);
