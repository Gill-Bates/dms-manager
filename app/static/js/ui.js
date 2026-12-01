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

	function positionPending(menu) {
		const panel = menu.querySelector(".pending-popover");
		panel.style.translate = "0 0";
		const bounds = panel.getBoundingClientRect();
		const margin = Number.parseFloat(root.getComputedStyle(doc.documentElement).fontSize);
		const width = doc.documentElement.clientWidth;
		const shift = bounds.left < margin ? margin - bounds.left : Math.min(0, width - margin - bounds.right);
		panel.style.translate = `${shift}px 0`;
		panel.style.maxHeight = `${Math.max(0, root.innerHeight - bounds.top - margin)}px`;
		panel.style.overflowY = "auto";
	}

	doc.addEventListener("toggle", (event) => {
		if (event.target.matches("[data-pending-menu]") && event.target.open) {
			positionPending(event.target);
		}
	}, true);
	root.addEventListener("resize", () => {
		const menu = doc.querySelector("[data-pending-menu][open]");
		if (menu) {
			positionPending(menu);
		}
	});
	doc.addEventListener("click", (event) => {
		for (const menu of doc.querySelectorAll("[data-pending-menu][open]")) {
			if (!menu.contains(event.target)) {
				menu.open = false;
			}
		}
	});
	doc.addEventListener("keydown", (event) => {
		if (event.key !== "Escape" || event.isComposing || doc.querySelector("dialog:modal")) {
			return;
		}
		const menu = doc.querySelector("[data-pending-menu][open]");
		if (menu) {
			menu.open = false;
			menu.querySelector("summary").focus();
		}
	});

	// A refresh of the Pending-Changes fragment (live sync) replaces the menu; keep it open when the user had it open.
	let pendingWasOpen = false;
	doc.body.addEventListener("htmx:beforeSwap", (event) => {
		if (event.detail.target?.id === "pending-changes") {
			pendingWasOpen = Boolean(event.detail.target.querySelector("[data-pending-menu][open]"));
		}
	});
	doc.body.addEventListener("htmx:afterSwap", (event) => {
		const menu = event.detail.target?.id === "pending-changes" && pendingWasOpen ? event.detail.target.querySelector("[data-pending-menu]") : null;
		if (menu) {
			menu.open = true;
		}
	});
	// The session cookie is HttpOnly; the token cookie is readable on purpose (double submit).
	doc.body.addEventListener("htmx:configRequest", (event) => {
		const token = root.dmsCsrfToken?.() ?? "";
		if (token) {
			event.detail.headers["X-CSRF-Token"] = token;
		}
	});

	// A refused action answers with a 4xx fragment that carries the notice; show it instead of dropping it.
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

	// htmx re-enables the button itself; without this notice a lost request would end silently.
	const reportFailure = (event, text) => {
		const notices = doc.getElementById("view-notices");
		if (!notices || !event.detail.elt?.matches("[data-request-notice]")) {
			return;
		}
		const notice = doc.createElement("div");
		notice.className = "ui-notification ui-notification-error";
		notice.setAttribute("role", "alert");
		const title = doc.createElement("strong");
		title.className = "ui-notification-title";
		title.textContent = "Request failed";
		const message = doc.createElement("span");
		message.className = "ui-notification-text";
		message.textContent = text;
		notice.append(title, message);
		notices.replaceChildren(notice);
		notice.scrollIntoView({ block: "nearest" });
	};
	doc.body.addEventListener("htmx:timeout", (event) => reportFailure(event, "No answer in time. The check may still be running; reload the page before trying again."));
	doc.body.addEventListener("htmx:sendError", (event) => reportFailure(event, "The server cannot be reached. Check the connection and try again."));
	doc.body.addEventListener("htmx:responseError", (event) => reportFailure(event, "The server could not complete the request. See the server log."));

	// Native <dialog>: modal, Escape closes, focus returns to the control that opened it.
	let invoker = null;
	const dialogEntities = new WeakMap();
	// Confirmation passwords never survive a close or a reopen, even when the entity stays the same.
	const clearSecrets = (dialog) => {
		for (const field of dialog.querySelectorAll("input[type=password]")) {
			field.value = "";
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
				for (const form of dialog.querySelectorAll("form")) {
					form.reset();
					form.querySelector("[data-form-error]")?.replaceChildren();
				}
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
	// A dialog form that is swapped out on success leaves its trigger replaced, so focus is looked up again by id.
	let invokerId = "";
	doc.addEventListener("close", (event) => {
		const dialog = event.target;
		if (dialog.tagName !== "DIALOG") {
			return;
		}
		clearSecrets(dialog);
		if (dialog.hasAttribute("data-reset-on-close")) {
			for (const form of dialog.querySelectorAll("form")) {
				form.reset();
				form.querySelector("[data-form-error]")?.replaceChildren();
			}
		}
		const target = invoker && doc.contains(invoker) ? invoker : (invokerId ? doc.getElementById(invokerId) : null);
		target?.focus();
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

	// Disclosure for the navigation: collapsed on narrow screens, always open otherwise, open without script.
	const toggle = doc.querySelector("[data-nav-toggle]");
	const nav = doc.getElementById("main-nav");
	if (toggle && nav) {
		const setOpen = (open) => {
			toggle.setAttribute("aria-expanded", String(open));
			nav.hidden = !open;
		};
		const adapt = () => {
			toggle.hidden = !NARROW.matches;
			setOpen(!NARROW.matches);
		};
		toggle.addEventListener("click", () => setOpen(toggle.getAttribute("aria-expanded") !== "true"));
		NARROW.addEventListener("change", adapt);
		adapt();
	}
})(window);
