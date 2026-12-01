//
// app/static/js/login.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

(function initializeLogin() {
	"use strict";
	const doc = document;
	const form = doc.querySelector("[data-login-form]");
	if (!form) {
		return;
	}
	const card = form.closest(".auth-card");
	const button = form.querySelector("button[type='submit']");
	const password = form.querySelector("input[name='password']");
	const fields = form.querySelectorAll("input[name='name'], input[name='password']");
	const errors = form.querySelector("[data-form-error]");
	const idleLabel = button.textContent.trim();
	let timer = null;

	function idle() {
		button.disabled = false;
		button.removeAttribute("aria-busy");
		button.textContent = idleLabel;
	}

	function busy() {
		const spinner = doc.createElement("span");
		spinner.className = "spinner-border spinner-border-sm";
		spinner.setAttribute("aria-hidden", "true");
		button.setAttribute("aria-busy", "true");
		button.replaceChildren(spinner, doc.createTextNode("Signing in…"));
	}

	function clearError() {
		errors.replaceChildren();
		card.classList.remove("login-shake");
		for (const field of fields) {
			field.removeAttribute("aria-invalid");
		}
	}

	// For answers without a server-rendered notice: middleware refusals, timeouts and network errors.
	function showError(text) {
		const notice = doc.createElement("div");
		notice.className = "ui-notification ui-notification-error";
		notice.setAttribute("role", "alert");
		const title = doc.createElement("strong");
		title.className = "ui-notification-title";
		title.textContent = "Sign-in failed";
		const detail = doc.createElement("span");
		detail.className = "ui-notification-text";
		detail.textContent = text;
		notice.append(title, detail);
		errors.replaceChildren(notice);
	}

	function countdown(seconds) {
		let left = seconds;
		const tick = () => {
			if (left <= 0) {
				window.clearInterval(timer);
				timer = null;
				idle();
				clearError();
				return;
			}
			button.disabled = true;
			const minutes = Math.floor(left / 60);
			button.textContent = minutes ? `Retry in ${minutes}m ${left % 60}s` : `Retry in ${left}s`;
			left -= 1;
		};
		button.removeAttribute("aria-busy");
		window.clearInterval(timer);
		timer = window.setInterval(tick, 1000);
		tick();
	}

	form.addEventListener("htmx:beforeRequest", (event) => {
		if (timer !== null) {
			event.preventDefault();
			return;
		}
		clearError();
		busy();
	});

	form.addEventListener("htmx:afterRequest", (event) => {
		const xhr = event.detail.xhr;
		const status = xhr.status;
		if (status >= 200 && status < 300) {
			// The browser is about to follow HX-Redirect; keep a second submit impossible.
			button.disabled = true;
			return;
		}
		idle();
		if (status === 0) {
			return;
		}
		if (status === 429) {
			if (!errors.firstElementChild) {
				showError("Too many attempts. Please wait.");
			}
			const wait = Number.parseInt(xhr.getResponseHeader("Retry-After") ?? "", 10);
			countdown(wait > 0 ? wait : 60);
		} else if (status === 401) {
			for (const field of fields) {
				field.setAttribute("aria-invalid", "true");
			}
			password.value = "";
			password.focus();
			card.classList.remove("login-shake");
			// Reading the width restarts the animation on a repeated failure.
			void card.offsetWidth;
			card.classList.add("login-shake");
		} else if (!errors.querySelector(".ui-notification")) {
			showError("Sign-in failed. Please reload the page and try again.");
		}
	});

	form.addEventListener("htmx:timeout", () => showError("The sign-in request timed out. Please try again."));
	form.addEventListener("htmx:sendError", () => showError("The server cannot be reached. Please try again."));

	for (const field of fields) {
		field.addEventListener("input", () => field.removeAttribute("aria-invalid"));
	}

	// A page restored from the back/forward cache must not keep the busy button.
	window.addEventListener("pageshow", (event) => {
		if (event.persisted && timer === null) {
			idle();
		}
	});
})();
