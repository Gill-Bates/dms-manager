//
// app/static/js/onboarding.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

(function initializeOnboarding() {
	"use strict";
	// The setup entry on other pages loads this script lazily, so it can run twice; the listeners must register once.
	if (window.__dmsWizardInit) {
		return;
	}
	window.__dmsWizardInit = true;
	const doc = document;
	const WIZARD = "#wizard-step";

	function wizard() {
		return doc.querySelector(WIZARD);
	}

	// An error moves focus to the first invalid field; a new step moves it to the step heading.
	function focusStep(root) {
		const invalid = root?.querySelector("[aria-invalid='true']");
		(invalid ?? root?.querySelector("[data-wizard-focus]"))?.focus();
	}

	function syncTlsFields(root) {
		const checked = root.querySelector("input[name='mode']:checked");
		const existing = root.querySelector("[data-tls-existing]");
		if (existing) {
			existing.hidden = !checked || checked.value !== "existing";
		}
	}

	// A refusal (422) carries the step with its field errors; show it instead of dropping the response.
	doc.addEventListener("htmx:beforeSwap", (event) => {
		const status = event.detail.xhr?.status;
		if (status === 422 && event.detail.elt?.closest?.("[data-wizard]")) {
			event.detail.shouldSwap = true;
			event.detail.isError = false;
		}
	});

	doc.addEventListener("htmx:afterSettle", (event) => {
		const root = wizard();
		if (root && (event.target === root || root.contains(event.target))) {
			syncTlsFields(root);
			focusStep(root);
			mount(root);
		}
	});

	doc.addEventListener("change", (event) => {
		const root = wizard();
		if (root && event.target.matches?.("input[name='mode']")) {
			syncTlsFields(root);
		}
	});

	// Proposals only: fill empty fields from the host name.
	doc.addEventListener("input", (event) => {
		const field = event.target;
		if (!field.matches?.("[data-suggest-domain], [data-suggest-postmaster]")) {
			if (field.matches?.("[data-suggest-source]")) {
				suggest(field);
			}
			return;
		}
		field.dataset.touched = "true";
	});

	function suggest(source) {
		const form = source.form;
		const labels = source.value.trim().toLowerCase().split(".");
		const domain = labels.length >= 3 ? labels.slice(1).join(".") : "";
		const domainField = form.querySelector("[data-suggest-domain]");
		const postmaster = form.querySelector("[data-suggest-postmaster]");
		if (domainField && !domainField.dataset.touched) {
			domainField.value = domain;
		}
		if (postmaster && !postmaster.dataset.touched) {
			postmaster.value = domain ? `postmaster@${domain}` : "";
		}
	}

	function filenameOf(response) {
		const match = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "");
		return match ? match[1] : "dms-manager-recovery.json";
	}

	function download(blob, name) {
		const url = URL.createObjectURL(blob);
		const link = doc.createElement("a");
		link.href = url;
		link.download = name;
		doc.body.append(link);
		link.click();
		link.remove();
		// Revoking in the same task aborts the download in Firefox and Safari.
		setTimeout(() => URL.revokeObjectURL(url), 60_000);
	}

	function showAnswer(html) {
		const root = wizard();
		root.outerHTML = html;
		const next = wizard();
		window.htmx?.process(next);
		syncTlsFields(next);
		focusStep(next);
		mount(next);
	}

	// The package is a file, not a fragment: fetch it with the CSRF header and hand it to the browser as a download.
	doc.addEventListener("submit", async (event) => {
		const form = event.target.closest?.("[data-recovery-export]");
		if (!form) {
			return;
		}
		event.preventDefault();
		const state = form.querySelector("[data-recovery-state]");
		let response;
		try {
			response = await fetch(form.action, {
				method: "POST",
				credentials: "same-origin",
				headers: { "X-CSRF-Token": window.dmsCsrfToken?.() ?? "", "HX-Request": "true" },
			});
		} catch {
			state.textContent = "The manager did not answer. Check that it is running, then export again.";
			return;
		}
		if (response.ok) {
			download(await response.blob(), filenameOf(response));
			state.textContent = "The package was exported. Export it again if the download failed.";
			const proceed = wizard()?.querySelector("#wizard-recovery-confirm button[type='submit']");
			if (proceed) {
				proceed.disabled = false;
			}
			return;
		}
		showAnswer(await response.text());
	});

	const REQUEST_TIMEOUT_MS = 10_000;
	const ACTIVATION_EVENT = "onboarding.activation";
	// The server contract names six item states; the page shows five (a waiting check is a running check).
	const ITEM_STATES = {
		pending: { label: "Pending", icon: "radio_button_unchecked" },
		waiting: { label: "Checking", icon: "more_horiz" },
		checking: { label: "Checking", icon: "more_horiz" },
		passed: { label: "Verified", icon: "check_circle" },
		action_required: { label: "Action required", icon: "priority_high" },
		failed: { label: "Failed", icon: "close" },
	};
	const PHASE_TEXT = {
		checking: ["Checks in progress...", "Setting up your mail server. Checks run automatically."],
		succeeded: ["The mail server is set up", "Setup checks passed."],
		action_required: ["Action required", "The setup needs your attention."],
	};

	function setText(root, selector, text) {
		const node = root.querySelector(selector);
		if (node) {
			node.textContent = text;
		}
	}

	function fillItems(panel, items) {
		for (const item of items) {
			const row = panel.querySelector(`[data-item="${item.name}"]`);
			if (!row) {
				continue;
			}
			const shown = ITEM_STATES[item.state] ?? ITEM_STATES.pending;
			row.dataset.state = ITEM_STATES[item.state] ? (item.state === "waiting" ? "checking" : item.state) : "pending";
			setText(row, "[data-item-state]", shown.label);
			setText(row, "[data-item-icon]", shown.icon);
			// A detail explains a running or open check; a passed or failed one is carried by its state and the error message.
			const detail = row.querySelector("[data-item-detail]");
			const showDetail = Boolean(item.detail) && ["checking", "waiting", "action_required"].includes(item.state);
			detail.textContent = showDetail ? item.detail : "";
			detail.hidden = !showDetail;
		}
	}

	function fillError(panel, progress) {
		const box = panel.querySelector("[data-activation-failure]");
		const error = progress.error;
		box.hidden = !error;
		if (!error) {
			return;
		}
		setText(box, "[data-error-cause]", error.cause);
		setText(box, "[data-error-item]", error.label);
		setText(box, "[data-error-value]", error.value);
		setText(box, "[data-error-correction]", error.correction);
		const lines = progress.technical?.lines ?? [];
		setText(box, "[data-technical-lines]", lines.join("\n"));
		box.querySelector("[data-error-technical]").hidden = lines.length === 0;
		box.querySelector("[data-activation-retry-row]").hidden = !(error.retry_sensible && progress.retryable);
	}

	function fillDone(panel, progress) {
		setText(panel, "[data-state-running]", progress.mail_server_running ? "Yes, measured" : "No");
		setText(
			panel,
			"[data-state-production]",
			progress.production_ready ? "Yes" : `Not yet: ${progress.production_blockers.join(" ") || "not measured"}`,
		);
		const notes = panel.querySelector("[data-activation-notes]");
		notes.replaceChildren(...[...progress.advisories, ...progress.not_measured.map((name) => `Not measured: ${name}`)].map((text) => {
			const item = doc.createElement("li");
			item.textContent = text;
			return item;
		}));
	}

	// Screen readers hear one sentence per real change of the server's state marker, never an unchanged reload.
	function announce(panel, progress, current) {
		const passed = progress.items.filter((item) => item.state === "passed").length;
		let text;
		if (progress.phase === "succeeded") {
			text = "Setup complete. Setup checks passed.";
		} else if (progress.login_needed) {
			text = progress.message;
		} else if (progress.phase === "action_required") {
			text = "The setup stopped. Action required.";
		} else {
			text = `Checks in progress. ${passed} of ${progress.items.length} checks passed. ${current}`.trim();
		}
		const live = panel.querySelector("[data-activation-live]");
		if (live.textContent !== text) {
			live.textContent = text;
		}
	}

	function setConnection(panel, text, reloadable = false) {
		const box = panel.querySelector("[data-activation-connection]");
		box.hidden = text === null;
		const reload = box.querySelector("[data-activation-reload]");
		if (reload) {
			reload.hidden = !reloadable;
		}
		if (text !== null) {
			setText(box, "[data-connection-text]", text);
		}
		panel.querySelector("[data-activation-spinner]").hidden = text !== null || !panel.querySelector("[data-item][data-running]");
	}

	// The spinner marks only the check the server reports as running, so it never stands in for the checklist.
	function showRunning(panel, progress) {
		const running = progress.phase === "checking" ? progress.items.find((item) => ["checking", "waiting"].includes(item.state)) : undefined;
		for (const row of panel.querySelectorAll("[data-item][data-running]")) {
			delete row.dataset.running;
		}
		const row = running && panel.querySelector(`[data-item="${running.name}"]`);
		const spinner = panel.querySelector("[data-activation-spinner]");
		if (row) {
			row.dataset.running = "true";
			row.querySelector(".activation-marker").append(spinner);
		}
		spinner.hidden = !row;
		const current = panel.querySelector("[data-activation-current]");
		const position = running ? progress.items.indexOf(running) + 1 : 0;
		current.textContent = running ? `Now checking: ${running.label} (${position} of ${progress.items.length}).` : "";
		current.hidden = !running;
		return current.textContent;
	}

	// A usable step answer is a 200 whose markup carries the wizard root; anything else must never replace the page.
	async function fetchStep() {
		const response = await fetch("/ui/setup/step", { credentials: "same-origin", headers: { "HX-Request": "true" } });
		if (!response.ok) {
			return null;
		}
		const html = await response.text();
		const parsed = new DOMParser().parseFromString(html, "text/html");
		return parsed.querySelector(WIZARD) === null ? null : { html, parsed };
	}
	// The login prompt is server-rendered (htmx form); reload the step when the page and the contract disagree.
	// Nothing is remembered before the answer matched, so every reload retries until the page agrees with the server.
	async function syncPrompt(panel, progress) {
		const shown = panel.querySelector("[data-login-prompt]") !== null;
		if (progress.login_needed === shown) {
			return false;
		}
		try {
			const step = await fetchStep();
			if (step && (step.parsed.querySelector("[data-login-prompt]") !== null) === progress.login_needed) {
				showAnswer(step.html);
				return true;
			}
		} catch {
			// Reported below like any other failed sync.
		}
		setConnection(panel, "The page could not be matched with the manager's current state. The page keeps trying.");
		return false;
	}
	function render(panel, progress) {
		panel.dataset.phase = progress.phase;
		const [title, summary] = PHASE_TEXT[progress.phase] ?? PHASE_TEXT.checking;
		panel.querySelector("[data-activation-checklist]").hidden = false;
		fillItems(panel, progress.items);
		fillError(panel, progress);
		setText(panel, "[data-activation-title]", progress.timed_out || progress.error ? "The setup stopped" : title);
		setText(panel, "[data-activation-summary]", progress.login_needed ? progress.message : progress.error ? "The setup could not finish." : summary);
		panel.querySelector("[data-activation-done]").hidden = !progress.finished;
		panel.querySelector("[data-activation-footer]").hidden = progress.phase !== "checking";
		if (progress.finished) {
			fillDone(panel, progress);
		}
		announce(panel, progress, showRunning(panel, progress));
	}

	// Only a changed state marker re-renders; an unchanged reload leaves the DOM, the focus and the live region alone.
	async function apply(panel, progress) {
		setConnection(panel, null);
		if (panel.dataset.version !== progress.version) {
			panel.dataset.version = progress.version;
			render(panel, progress);
		}
		await syncPrompt(panel, progress);
	}

	async function loadProgress(panel) {
		const controller = new AbortController();
		const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
		try {
			const response = await fetch("/ui/setup/activation/progress", {
				credentials: "same-origin",
				headers: { Accept: "application/json" },
				signal: controller.signal,
			});
			const body = await response.json();
			if (!response.ok || !Array.isArray(body.items)) {
				const reason = body?.error?.cause ?? "The manager refused the status request.";
				setConnection(panel, `${reason} The last known state stays on screen. Reload the status, or wait for the manager to report a change.`, true);
				return;
			}
			await apply(panel, body);
		} catch {
			setConnection(panel, "The manager did not answer. The last known state stays on screen. Reload the status, or wait for the manager to report a change.", true);
		} finally {
			window.clearTimeout(timer);
		}
	}

	// One reload at a time; hints that arrive meanwhile collapse into one follow-up reload.
	const reloads = new WeakMap();
	async function refresh(panel) {
		const entry = reloads.get(panel) ?? { running: false, again: false };
		reloads.set(panel, entry);
		if (entry.running) {
			entry.again = true;
			return;
		}
		entry.running = true;
		try {
			do {
				entry.again = false;
				await loadProgress(panel);
			} while (entry.again && doc.contains(panel));
		} finally {
			entry.running = false;
		}
	}

	// The server measures and sends a hint on every state change; a reconnect resync covers hints missed meanwhile.
	function follow(panel) {
		if (panel.dataset.following !== "true") {
			panel.dataset.following = "true";
			const client = window.DmsLive?.client;
			if (client) {
				const reload = () => {
					if (doc.contains(panel)) {
						refresh(panel);
					} else {
						unsubscribe();
					}
				};
				const unsubscribe = client.subscribe([ACTIVATION_EVENT], reload, { resync: reload });
				// A first connection runs no resync, so a hint sent between the initial load and the open would be lost.
				if (client.state() === "connecting") {
					const stop = client.onState((state) => {
						if (state === "connected") {
							stop();
							reload();
						}
					});
				}
			}
		}
		return refresh(panel);
	}
	function mount(root) {
		const panel = root?.querySelector("[data-activation-panel][data-activation-started]");
		if (panel && panel.dataset.following !== "true") {
			follow(panel);
		}
	}
	// A failed load is never retried on a timer; the administrator asks for exactly one reload.
	doc.addEventListener("click", (event) => {
		const button = event.target.closest?.("[data-activation-reload]");
		const panel = button?.closest("[data-activation-panel]");
		if (panel) {
			refresh(panel);
		}
	});
	function showProblem(root, problem) {
		const box = root.querySelector("[data-activate-error]");
		if (!box) {
			return;
		}
		box.querySelector("[data-problem-cause]").textContent = problem.cause;
		box.querySelector("[data-problem-value]").textContent = problem.value;
		box.querySelector("[data-problem-correction]").textContent = problem.correction;
		box.hidden = false;
		box.querySelector("[data-problem-cause]").closest("div").scrollIntoView?.({ block: "nearest" });
	}
	async function post(url) {
		return fetch(url, {
			method: "POST",
			credentials: "same-origin",
			headers: { "X-CSRF-Token": window.dmsCsrfToken?.() ?? "", Accept: "application/json", "HX-Request": "true" },
		});
	}
	// The primary action: write the configuration, then reload the step, which now renders the progress panel.
	doc.addEventListener("click", async (event) => {
		const button = event.target.closest?.("[data-activate]");
		if (!button || button.disabled) {
			return;
		}
		button.disabled = true;
		try {
			const response = await post("/ui/setup/activate");
			if (!response.ok) {
				const { error } = await response.json();
				showProblem(wizard(), error);
				return;
			}
			await response.json();
			const step = await fetchStep();
			if (!step) {
				showProblem(wizard(), {
					cause: "The setup started, but the manager's answer could not be shown.",
					value: "/ui/setup/step",
					correction: "Reload the page to see the progress of the setup.",
				});
				return;
			}
			showAnswer(step.html);
		} catch {
			showProblem(wizard(), {
				cause: "The manager did not answer.",
				value: "/ui/setup/activate",
				correction: "Check that the manager container is running, then try again.",
			});
		} finally {
			button.disabled = false;
		}
	});
	doc.addEventListener("click", async (event) => {
		const button = event.target.closest?.("[data-activation-retry]");
		const panel = button?.closest("[data-activation-panel]");
		if (!panel || button.disabled) {
			return;
		}
		button.disabled = true;
		try {
			const response = await post("/ui/setup/activation/retry");
			if (response.ok) {
				await response.json();
				panel.querySelector("[data-activation-failure]").hidden = true;
				await follow(panel);
			} else {
				const { error } = await response.json();
				panel.querySelector("[data-activation-summary]").textContent = `${error.cause} Affected value: ${error.value}. ${error.correction}`;
			}
		} catch {
			setConnection(panel, "The manager did not answer the retry. Check that it is running, then try again.");
		} finally {
			button.disabled = false;
		}
	});
	const initial = wizard();
	if (initial) {
		syncTlsFields(initial);
		mount(initial);
	}
})();
