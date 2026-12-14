//
// app/static/js/ui-tabs.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

"use strict";
(function initializeTabs() {
	const STORAGE_PREFIX = "dms-ui-tab:";
	const invalidForms = new WeakSet();
	const restoringButtons = new WeakSet();
	let restoringTabs = false;

	function buttonsFor(strip) {
		return [...strip.querySelectorAll('[role="tab"][data-bs-target]')];
	}

	function paneIdFor(button) {
		return button.getAttribute("data-bs-target")?.slice(1) ?? "";
	}

	function tabIdFor(button) {
		return button.id.replace(/-tab$/, "");
	}

	function activeButton(strip) {
		return strip.querySelector('[role="tab"].active');
	}

	function buttonForPanel(panel) {
		return document.getElementById(panel.getAttribute("aria-labelledby"));
	}

	// Walks the panel ancestry, not the tablist ancestry: a sub-tablist may sit outside its parent panel.
	function activateParents(element, restoring = false) {
		let panel = element.closest(".ui-tab-panel");
		while (panel) {
			const button = buttonForPanel(panel);
			const strip = button?.closest("[data-ui-tabs]");
			if (!button || !strip) return;
			if (button !== activeButton(strip)) activate(button, restoring);
			panel = panel.parentElement?.closest(".ui-tab-panel");
		}
	}

	function ancestorTabFor(strip, targetButton) {
		let panel = targetButton ? document.getElementById(paneIdFor(targetButton)) : null;
		while (panel) {
			const button = buttonForPanel(panel);
			if (button?.closest("[data-ui-tabs]") === strip) return button;
			panel = panel.parentElement?.closest(".ui-tab-panel");
		}
		return null;
	}

	function syncOwnedGroups(root = document) {
		for (const group of root.querySelectorAll("[data-ui-tab-owner]")) {
			group.hidden = !document.getElementById(group.dataset.uiTabOwner)?.classList.contains("active");
		}
	}

	function storageKey(strip) {
		return `${STORAGE_PREFIX}${window.location.pathname}:${strip.id}`;
	}

	function storedId(strip) {
		try {
			return window.localStorage.getItem(storageKey(strip));
		} catch {
			return null;
		}
	}

	function persist(strip, button) {
		const id = tabIdFor(button);
		try {
			window.localStorage.setItem(storageKey(strip), id);
		} catch {
			// Storage can be unavailable in private browsing.
		}
		if (window.location.hash.slice(1) !== id) {
			window.history.replaceState(window.history.state, "", `${window.location.pathname}${window.location.search}#${id}`);
		}
		button.scrollIntoView({ block: "nearest", inline: "nearest" });
	}

	function activate(button, restoring = false) {
		if (restoring) restoringButtons.add(button);
		window.bootstrap.Tab.getOrCreateInstance(button).show();
		if (restoring && !button.classList.contains("active")) restoringButtons.delete(button);
	}

	function restore(strip) {
		const buttons = buttonsFor(strip);
		if (!buttons.length) return;
		for (const button of buttons) window.bootstrap.Tab.getOrCreateInstance(button);
		const hashId = window.location.hash.slice(1);
		const hashTarget = hashId ? document.getElementById(`${hashId}-tab`) : null;
		const hashButton = buttons.find((button) => button === hashTarget || ancestorTabFor(strip, hashTarget) === button);
		const wanted = hashButton
			?? buttons.find((button) => tabIdFor(button) === storedId(strip))
			?? activeButton(strip)
			?? buttons[0];
		if (wanted !== activeButton(strip)) activate(wanted, true);
		if (hashButton) {
			const pane = document.getElementById(paneIdFor(hashButton));
			if (pane) activateParents(pane, true);
		}
	}

	function initialize(root = document) {
		restoringTabs = true;
		try {
			for (const strip of root.querySelectorAll("[data-ui-tabs]")) restore(strip);
		} finally {
			restoringTabs = false;
		}
		syncOwnedGroups();
		// Reverse order: in a shared scrolling row the owning tablist scrolls last, so its active tab stays in view.
		const reveal = () => {
			for (const strip of [...root.querySelectorAll("[data-ui-tabs]")].reverse()) activeButton(strip)?.scrollIntoView({ block: "nearest", inline: "nearest" });
		};
		// While the page is still loading the strip sits far below its final position, so scrolling then would leave the page scrolled down.
		if (document.readyState === "complete") reveal();
		else window.addEventListener("load", reveal, { once: true });
	}

	document.addEventListener("shown.bs.tab", (event) => {
		syncOwnedGroups();
		const strip = event.target.closest("[data-ui-tabs]");
		if (restoringButtons.has(event.target)) {
			restoringButtons.delete(event.target);
			return;
		}
		if (strip && !restoringTabs) persist(strip, event.target);
	});

	document.addEventListener("invalid", (event) => {
		const form = event.target.form;
		if (form?.closest(".ui-tab-panel") || form?.querySelector("[data-ui-tabs]")) {
			if (invalidForms.has(form)) {
				event.preventDefault();
				return;
			}
			invalidForms.add(form);
			window.setTimeout(() => invalidForms.delete(form), 0);
		}
		const pane = event.target.closest(".ui-tab-panel");
		if (!pane || pane.getClientRects().length) return;
		activateParents(pane);
	}, true);

	document.addEventListener("htmx:afterSettle", (event) => {
		initialize(event.target);
		const alert = event.target.querySelector?.('[role="alert"]');
		// A field the form already focused as invalid keeps the focus; the alert announces itself.
		const keeper = document.activeElement;
		const fieldKept = keeper?.matches?.('[aria-invalid="true"]') && keeper.form === event.target.closest?.("form");
		if (alert && !fieldKept) {
			alert.tabIndex = -1;
			alert.focus();
		}
	});

	// URL tabs are links: the arrow keys, Home and End move the focus, Enter and Space follow the link.
	document.addEventListener("keydown", (event) => {
		const tab = event.target.closest?.('[data-ui-url-tabs] [role="tab"]');
		if (!tab || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
		const tabs = [...tab.closest("[data-ui-url-tabs]").querySelectorAll('[role="tab"]')];
		const index = tabs.indexOf(tab);
		const target = {
			ArrowRight: tabs[(index + 1) % tabs.length],
			ArrowLeft: tabs[(index - 1 + tabs.length) % tabs.length],
			Home: tabs[0],
			End: tabs[tabs.length - 1],
		}[event.key];
		if (target) {
			event.preventDefault();
			target.focus();
		} else if (event.key === " ") {
			event.preventDefault();
			tab.click();
		}
	});
	window.addEventListener("hashchange", () => initialize());
	initialize();
})();
