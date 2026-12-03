//
// app/static/js/theme.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

(function initializeTheme() {
	"use strict";
	const STORAGE_KEY = "dms-manager-theme";
	const CHOICES = ["system", "light", "dark"];
	const MODES = {
		system: { icon: "brightness_auto", label: "System" },
		light: { icon: "light_mode", label: "Light" },
		dark: { icon: "dark_mode", label: "Dark" },
	};
	const doc = document;
	const media = window.matchMedia("(prefers-color-scheme: dark)");
	const root = doc.documentElement;
	const serverManaged = root.getAttribute("data-theme-user") === "true";
	let choice = CHOICES.includes(root.getAttribute("data-theme")) ? root.getAttribute("data-theme") : "system";
	if (!serverManaged) {
		try {
			const value = window.localStorage.getItem(STORAGE_KEY);
			if (CHOICES.includes(value)) {
				choice = value;
			}
		} catch {
			// Private browsing can make storage unavailable; the selection still works for this page.
		}
	}

	function apply() {
		const resolved = choice === "system" ? (media.matches ? "dark" : "light") : choice;
		root.setAttribute("data-theme", choice);
		root.setAttribute("data-bs-theme", resolved);
		// Canvas consumers cannot follow CSS, so they redraw on this event for explicit and OS-driven changes alike.
		doc.dispatchEvent(new window.CustomEvent("dms:theme-change", { detail: { choice, resolved } }));
		const mode = MODES[choice];
		const next = MODES[CHOICES[(CHOICES.indexOf(choice) + 1) % CHOICES.length]];
		for (const button of doc.querySelectorAll("[data-theme-toggle]")) {
			button.setAttribute("aria-label", `Theme: ${mode.label}. Switch to ${next.label}`);
			button.setAttribute("title", `Theme: ${mode.label}`);
			button.querySelector("[data-theme-icon]").textContent = mode.icon;
		}
	}

	apply();
	media.addEventListener("change", apply);
	doc.addEventListener("DOMContentLoaded", () => {
		for (const button of doc.querySelectorAll("[data-theme-toggle]")) {
			button.addEventListener("click", async () => {
				const previous = choice;
				choice = CHOICES[(CHOICES.indexOf(choice) + 1) % CHOICES.length];
				apply();
				if (serverManaged) {
					button.disabled = true;
					try {
						const response = await window.fetch("/api/v1/me/theme", {
							method: "PUT",
							credentials: "same-origin",
							headers: {
								"Content-Type": "application/json",
								"X-CSRF-Token": csrfToken(),
							},
							body: JSON.stringify({ theme: choice }),
						});
						if (!response.ok) {
							throw new Error("Theme preference was not saved");
						}
					} catch {
						choice = previous;
						apply();
						button.setAttribute("title", "Theme preference could not be saved. Try again.");
						button.setAttribute("aria-label", "Theme preference could not be saved. Try again.");
					} finally {
						button.disabled = false;
					}
					return;
				}
				try {
					window.localStorage.setItem(STORAGE_KEY, choice);
				} catch {
					// Keep the in-memory selection when persistence is unavailable.
				}
			});
		}
		apply();
	});

	// theme.js loads first on every page, so ui.js and dashboard-layout.js read the token through this helper.
	function csrfToken() {
		const prefix = "dms_csrf=";
		const value = doc.cookie.split(";").map((item) => item.trim()).find((item) => item.startsWith(prefix));
		try {
			return value ? decodeURIComponent(value.slice(prefix.length)) : "";
		} catch {
			return "";
		}
	}
	window.dmsCsrfToken = csrfToken;
})();
