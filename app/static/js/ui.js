//
// app/static/js/ui.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Interactions HTMX does not cover: CSRF header for HTMX requests, swapping of error
// fragments, native modal dialogs with focus return and the navigation disclosure on narrow screens.
"use strict";
(function initializeUi(root) {
	const doc = root.document;
	if (!doc || !doc.body) {
		return;
	}
	const NARROW = root.matchMedia("(width <= 48rem)");

	// The session cookie is HttpOnly; the token cookie is readable on purpose (double submit).
	doc.body.addEventListener("htmx:configRequest", (event) => {
		let target;
		try {
			target = new URL(event.detail.path, root.location.href);
		} catch {
			return;
		}
		if (target.origin !== root.location.origin) {
			return;
		}
		const token = root.dmsCsrfToken?.() ?? "";
		if (token) {
			event.detail.headers["X-CSRF-Token"] = token;
		}
	});

	// A refused action answers with a 4xx fragment; a general refusal arrives as a dms-toast header,
	// so only the field-bound error inside the fragment is swapped into the form.
	doc.body.addEventListener("htmx:beforeSwap", (event) => {
		const xhr = event.detail.xhr;
		if (event.detail.requestConfig?.elt?.closest?.("[data-wizard]")) {
			return; // the wizard answers a refusal with the whole step; onboarding.js swaps it
		}
		if (xhr && xhr.status >= 400 && xhr.status < 500 && xhr.getResponseHeader("X-UI-Fragment") === "1") {
			event.detail.shouldSwap = true;
			event.detail.isError = false;
			const form = event.detail.requestConfig.elt.closest("form");
			if (form) {
				let errors = form.querySelector("[data-form-error]");
				if (!errors) {
					errors = doc.createElement("div");
					errors.dataset.formError = "";
					form.prepend(errors);
				}
				event.detail.target = errors;
				event.detail.selectOverride = ".ui-notification-error";
				event.detail.swapOverride = "innerHTML";
			}
		}
	});

	// A refusal tied to one control names it in data-field; the control then points at the error text.
	// Only attributes set here are tracked (data-field-error), so server-rendered bindings stay untouched.
	let errorSequence = 0;
	const unbindField = (field) => {
		const id = field.getAttribute("data-field-error");
		const rest = (field.getAttribute("aria-describedby") || "").split(/\s+/).filter((token) => token && token !== id);
		if (rest.length) {
			field.setAttribute("aria-describedby", rest.join(" "));
		} else {
			field.removeAttribute("aria-describedby");
		}
		field.removeAttribute("aria-invalid");
		field.removeAttribute("data-field-error");
	};
	const clearFieldErrors = (form) => {
		for (const field of form.querySelectorAll("[data-field-error]")) {
			unbindField(field);
		}
	};
	const bindFieldError = (errors) => {
		const form = errors.closest?.("form");
		if (!form) {
			return;
		}
		clearFieldErrors(form);
		const notice = errors.querySelector(".ui-notification-error[data-field]");
		const name = notice?.getAttribute("data-field");
		const field = name ? [...form.elements].find((control) => control.name === name && control.type !== "hidden") : null;
		if (!field) {
			return;
		}
		errorSequence += 1;
		notice.id ||= `${form.id || "form"}-${name}-error-${errorSequence}`;
		const described = (field.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
		field.setAttribute("aria-invalid", "true");
		field.setAttribute("aria-describedby", [...described, notice.id].join(" "));
		field.setAttribute("data-field-error", notice.id);
		field.addEventListener("input", () => {
			if (field.getAttribute("data-field-error") === notice.id) {
				unbindField(field);
				errors.replaceChildren();
			}
		}, { once: true });
	};
	doc.body.addEventListener("htmx:beforeRequest", (event) => {
		const form = event.detail?.elt?.closest?.("form");
		if (form) {
			clearFieldErrors(form);
		}
	});

	// htmx re-enables the button itself; without this toast a lost request would end silently.
	const reportFailure = (event, text) => {
		if (!event.detail.elt?.matches("[data-request-notice]")) {
			return;
		}
		root.dmsToast?.error("Request failed", text);
	};
	doc.body.addEventListener("htmx:timeout", (event) => reportFailure(event, "No answer in time. The check may still be running; reload the page before trying again."));
	doc.body.addEventListener("htmx:sendError", (event) => reportFailure(event, "The server cannot be reached. Check the connection and try again."));
	doc.body.addEventListener("htmx:responseError", (event) => reportFailure(event, "The server could not complete the request. See the server log."));

	// Native <dialog>: modal, Escape closes, focus returns to the control that opened it.
	let invoker = null;
	// A dialog form swapped out on success replaces its trigger, so focus is looked up again by id.
	let invokerId = "";
	const dialogEntities = new WeakMap();
	// Confirmation passwords never survive a close or a reopen, even when the entity stays the same.
	const clearSecrets = (dialog) => {
		for (const field of dialog.querySelectorAll("input[type=password]")) {
			field.value = "";
		}
	};
	const resetForms = (dialog) => {
		for (const form of dialog.querySelectorAll("form")) {
			form.reset();
			form.querySelector("[data-form-error]")?.replaceChildren();
			clearFieldErrors(form);
		}
	};
	doc.addEventListener("click", (event) => {
		const opener = event.target.closest("[data-dialog-open]");
		if (opener) {
			const dialog = doc.getElementById(opener.dataset.dialogOpen);
			if (!dialog || typeof dialog.showModal !== "function") {
				return;
			}
			const values = Object.entries(opener.dataset).filter(([key]) => key.startsWith("fill") && key.length > 4);
			const entity = JSON.stringify(values);
			if (dialogEntities.get(dialog) !== entity) {
				resetForms(dialog);
			}
			dialogEntities.set(dialog, entity);
			clearSecrets(dialog);
			for (const [key, value] of values) {
				const name = (key.charAt(4).toLowerCase() + key.slice(5)).replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`);
				for (const field of dialog.querySelectorAll(`[name="${name}"]`)) {
					field.value = value;
				}
				for (const target of dialog.querySelectorAll(`[data-fill-text="${name}"]`)) {
					target.textContent = value;
				}
			}
			invoker = opener;
			invokerId = opener.id;
			dialog.showModal();
			const first = dialog.querySelector("input:not([type=hidden]), select, textarea");
			(first || dialog.querySelector("button")).focus();
			return;
		}
		const closer = event.target.closest("[data-dialog-close]");
		if (closer) {
			const dialog = closer.closest("dialog");
			if (dialog) {
				dialog.close();
			}
		}
	});
	doc.addEventListener("close", (event) => {
		const dialog = event.target;
		if (dialog.tagName !== "DIALOG") {
			return;
		}
		clearSecrets(dialog);
		if (dialog.hasAttribute("data-reset-on-close")) {
			resetForms(dialog);
		}
		const target = invoker && doc.contains(invoker) ? invoker : (invokerId ? doc.getElementById(invokerId) : null);
		(target ?? doc.getElementById("main-content"))?.focus();
		invoker = null;
		invokerId = "";
	}, true);
	// The answer to a successful dialog form replaces the view; closing first returns focus and releases the scroll lock.
	doc.body.addEventListener("htmx:beforeSwap", (event) => {
		const dialog = event.detail.requestConfig?.elt?.closest?.("dialog[open]");
		if (dialog && !dialog.hasAttribute("data-keep-open") && event.detail.xhr.status < 400 && event.detail.shouldSwap) {
			dialog.close();
		}
	});
	doc.body.addEventListener("htmx:afterSwap", (event) => {
		if (event.target.matches?.("[data-form-error]")) {
			bindFieldError(event.target);
			event.target.scrollIntoView({ block: "nearest" });
		}
	});
	// A click on the backdrop closes a dialog that opted in, unless the form holds input that would be lost.
	const isDirty = (dialog) => [...dialog.querySelectorAll("input, textarea, select")].some((field) => {
		if (field.matches("[type=hidden]")) {
			return false;
		}
		if (field.matches("[type=checkbox], [type=radio]")) {
			return field.checked !== field.defaultChecked;
		}
		return field.matches("select") ? [...field.options].some((option) => option.selected !== option.defaultSelected) : field.value !== field.defaultValue;
	});
	let pressedOnBackdrop = false;
	doc.addEventListener("pointerdown", (event) => {
		pressedOnBackdrop = event.target.matches?.("dialog[data-backdrop-close]") ?? false;
	}, true);
	doc.addEventListener("click", (event) => {
		const dialog = event.target;
		if (pressedOnBackdrop && dialog.matches?.("dialog[data-backdrop-close]") && !isDirty(dialog)) {
			dialog.close();
		}
		pressedOnBackdrop = false;
	});
	// A dialog rendered by the server opens once, as soon as it is on the page; the marker is consumed so a later swap cannot reopen it.
	const openPending = () => {
		const pending = doc.querySelector("dialog[data-auto-open]");
		if (pending && typeof pending.showModal === "function" && !pending.open) {
			pending.removeAttribute("data-auto-open");
			pending.showModal();
			(pending.querySelector("[data-wizard-focus], input:not([type=hidden]), select, textarea, button") || pending).focus();
		}
	};
	doc.body.addEventListener("htmx:afterSettle", openPending);
	openPending();

	// Row details: one delegated toggle, so rows swapped in by htmx work; rows open before a swap are reopened after it.
	const setRowOpen = (toggle, open) => {
		const detail = doc.getElementById(toggle.getAttribute("aria-controls"));
		if (detail) {
			toggle.setAttribute("aria-expanded", String(open));
			detail.hidden = !open;
		}
	};
	doc.addEventListener("click", (event) => {
		const toggle = event.target.closest?.("[data-row-toggle]");
		if (toggle) {
			setRowOpen(toggle, toggle.getAttribute("aria-expanded") !== "true");
		}
	});
	let openRows = [];
	doc.body.addEventListener("htmx:beforeSwap", (event) => {
		openRows = [...(event.detail.target?.querySelectorAll?.('[data-row-toggle][aria-expanded="true"]') ?? [])].map((toggle) => toggle.getAttribute("aria-controls"));
	});
	doc.body.addEventListener("htmx:afterSettle", () => {
		for (const id of openRows.splice(0)) {
			const toggle = [...doc.querySelectorAll("[data-row-toggle]")].find((candidate) => candidate.getAttribute("aria-controls") === id);
			if (toggle) {
				setRowOpen(toggle, true);
			}
		}
	});
	// Disclosure for the navigation: collapsed on narrow screens, always open otherwise, open without script.
	const toggle = doc.querySelector("[data-nav-toggle]");
	const nav = doc.getElementById("main-nav");
	if (toggle && nav) {
		const setOpen = (open) => {
			toggle.setAttribute("aria-expanded", String(open));
			nav.hidden = !open;
		};
		// On narrow screens the theme and logout controls join the hamburger in the header row; without script they stay in the topbar.
		const actions = doc.querySelector("[data-header-actions]");
		const topbarMeta = doc.querySelector(".app-topbar-meta");
		const moving = actions && topbarMeta ? [...topbarMeta.querySelectorAll("[data-theme-toggle], [data-logout]")] : [];
		const adapt = () => {
			toggle.hidden = !NARROW.matches;
			setOpen(!NARROW.matches);
			for (const control of moving) {
				if (NARROW.matches) {
					actions.insertBefore(control, toggle);
				} else {
					topbarMeta.insertBefore(control, topbarMeta.querySelector("#live-status"));
				}
			}
			doc.body.toggleAttribute("data-header-actions-moved", NARROW.matches && moving.length > 0);
		};
		toggle.addEventListener("click", () => setOpen(toggle.getAttribute("aria-expanded") !== "true"));
		NARROW.addEventListener("change", adapt);
		adapt();
	}
})(window);
