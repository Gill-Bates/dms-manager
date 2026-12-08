//
// app/static/js/toast.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Central toast for transient action results. The server raises it through HX-Trigger "dms-toast";
// scripts call window.dmsToast. Errors and warnings stay until closed, others close themselves.
"use strict";
(function initializeToast(root) {
	const doc = root.document;
	const KINDS = new Set(["success", "info", "warning", "error"]);
	const PERSISTENT = new Set(["warning", "error"]);
	const DISMISS_MS = 6000;
	// Safety net for an exit animation that never reports its end; well above --motion-toast-out.
	const EXIT_FALLBACK_MS = 600;

	let live = 0;
	// Reserves the fixed region's height at the end of the scrolling content, so a focused or triggering control can scroll out from under it (WCAG 2.4.11).
	const updateClearance = (host) => {
		const style = doc.documentElement?.style;
		if (!style) return;
		const height = live > 0 && root.getComputedStyle(host).position === "fixed" ? Math.ceil(host.getBoundingClientRect?.().height ?? 0) : 0;
		if (height > 0) style.setProperty("--toast-clearance", `${height}px`);
		else style.removeProperty("--toast-clearance");
	};
	const regionFor = (kind) => doc?.querySelector(kind === "error" ? "[data-toast-alert]" : "[data-toast-status]");

	const show = (options) => {
		const kind = KINDS.has(options?.kind) ? options.kind : null;
		const text = typeof options?.text === "string" ? options.text : "";
		const title = typeof options?.title === "string" ? options.title : "";
		const region = kind ? regionFor(kind) : null;
		if (!region || !(title || text)) {
			return null;
		}
		const regionHost = region.parentElement;
		const toast = doc.createElement("div");
		toast.className = `ui-toast ui-notification ui-notification-${kind}`;
		toast.dataset.toast = kind;
		const body = doc.createElement("div");
		body.className = "ui-toast-body";
		if (title) {
			const heading = doc.createElement("strong");
			heading.className = "ui-notification-title";
			heading.textContent = title;
			body.append(heading);
		}
		if (text) {
			const message = doc.createElement("span");
			message.className = "ui-notification-text";
			message.textContent = text;
			body.append(message);
		}
		const close = doc.createElement("button");
		close.type = "button";
		close.className = "ui-button ui-button-ghost ui-button-icon ui-button-compact ui-toast-close";
		close.setAttribute("aria-label", "Dismiss notification");
		const icon = doc.createElement("span");
		icon.className = "material-icons";
		icon.setAttribute("aria-hidden", "true");
		icon.textContent = "close";
		close.append(icon);
		toast.append(body, close);

		let timer = null;
		let remaining = DISMISS_MS;
		let startedAt = null;
		let pointerPaused = false;
		let focusPaused = false;
		let dismissed = false;
		let exitTimer = null;
		const finish = () => {
			if (toast.parentElement === null) return;
			root.clearTimeout(exitTimer);
			toast.remove();
			live -= 1;
			updateClearance(regionHost);
		};
		const remove = () => {
			if (dismissed) return;
			dismissed = true;
			if (timer !== null) root.clearTimeout(timer);
			timer = null;
			toast.dataset.leaving = "";
			// Inert drops focus from the leaving toast and refuses further clicks on it.
			toast.inert = true;
			const animation = root.getComputedStyle(toast).animationName;
			if (!animation || animation === "none") {
				finish();
				return;
			}
			toast.addEventListener("animationend", (event) => {
				if (event.target === toast) finish();
			});
			exitTimer = root.setTimeout(finish, EXIT_FALLBACK_MS);
		};
		const arm = () => {
			if (dismissed || pointerPaused || focusPaused || timer !== null) return;
			if (remaining <= 0) {
				remove();
				return;
			}
			startedAt = root.Date.now();
			timer = root.setTimeout(() => {
				timer = null;
				startedAt = null;
				remaining = 0;
				remove();
			}, remaining);
		};
		const pause = (source) => {
			if (dismissed) return;
			if (source === "pointer") pointerPaused = true;
			else focusPaused = true;
			if (timer !== null) {
				root.clearTimeout(timer);
				timer = null;
				remaining = Math.max(0, remaining - (root.Date.now() - startedAt));
				startedAt = null;
			}
		};
		close.addEventListener("click", remove);
		if (!PERSISTENT.has(kind)) {
			// WCAG 2.2.2: the countdown pauses while either the pointer or keyboard focus is on the toast.
			toast.addEventListener("pointerenter", () => pause("pointer"));
			toast.addEventListener("pointerleave", () => {
				pointerPaused = false;
				arm();
			});
			toast.addEventListener("focusin", () => pause("focus"));
			toast.addEventListener("focusout", () => {
				focusPaused = false;
				arm();
			});
			arm();
		}
		region.append(toast);
		live += 1;
		updateClearance(regionHost);
		// The clearance is scroll padding, so "nearest" moves a control only when the fixed region would cover it.
		const focused = doc.activeElement;
		if (focused && focused !== doc.body) {
			focused.scrollIntoView({ block: "nearest" });
		}
		return toast;
	};

	root.dmsToast = {
		show,
		success: (title, text) => show({ kind: "success", title, text }),
		info: (title, text) => show({ kind: "info", title, text }),
		warning: (title, text) => show({ kind: "warning", title, text }),
		error: (title, text) => show({ kind: "error", title, text }),
	};

	doc?.body?.addEventListener("dms-toast", (event) => show(event.detail));
})(window);
