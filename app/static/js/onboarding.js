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
			return;
		}
		showAnswer(await response.text());
	});

	const POLL_MS = 2500;
	const POLL_TIMEOUT_MS = 10_000;
	// The server contract names six item states; the page shows five (a waiting check is a running check).
	const ITEM_STATES = {
		pending: { label: "Pending", icon: "radio_button_unchecked" },
		waiting: { label: "Checking", icon: "more_horiz" },
		checking: { label: "Checking", icon: "more_horiz" },
		passed: { label: "Passed", icon: "check_circle" },
		action_required: { label: "Action required", icon: "priority_high" },
		failed: { label: "Failed", icon: "close" },
	};
	const PHASE_TEXT = {
		checking: ["Checks in progress...", "Setting up your mail server. Checks run automatically."],
		succeeded: ["The mail server is set up", "All checks passed."],
		action_required: ["Action required", "The setup needs your attention."],
	};
	let pollTimer = null;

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

	// Screen readers hear one sentence per real change of the server's state marker, never the poll itself.
	function announce(panel, progress) {
		const passed = progress.items.filter((item) => item.state === "passed").length;
		let text;
		if (progress.phase === "succeeded") {
			text = "Setup complete. All checks passed.";
		} else if (progress.login_needed) {
			text = progress.message;
		} else if (progress.phase === "action_required") {
			text = "The setup stopped. Action required.";
		} else {
			text = `Checks in progress. ${passed} of ${progress.items.length} checks passed.`;
		}
		const live = panel.querySelector("[data-activation-live]");
		if (live.textContent !== text) {
			live.textContent = text;
		}
	}

	function setConnection(panel, text) {
		const box = panel.querySelector("[data-activation-connection]");
		box.hidden = text === null;
		if (text !== null) {
			setText(box, "[data-connection-text]", text);
		}
		panel.querySelector("[data-activation-spinner]").hidden = text !== null || panel.dataset.phase !== "checking";
	}

	// The login prompt is server-rendered (htmx form); reload the step once per state marker when the page and the contract disagree.
	async function syncPrompt(panel, progress) {
		const shown = panel.querySelector("[data-login-prompt]") !== null;
		if (progress.login_needed === shown || panel.dataset.promptSyncedFor === progress.version) {
			return false;
		}
		panel.dataset.promptSyncedFor = progress.version;
		try {
			const step = await fetch("/ui/setup/step", { credentials: "same-origin", headers: { "HX-Request": "true" } });
			if (step.ok) {
				const html = await step.text();
				const next = new DOMParser().parseFromString(html, "text/html").querySelector("[data-login-prompt]") !== null;
				if (next === progress.login_needed) {
					showAnswer(html);
					return true;
				}
			}
		} catch {
			// The next poll tries again; the version guard above only stops a loop on a stable disagreement.
			delete panel.dataset.promptSyncedFor;
		}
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
		announce(panel, progress);
	}

	// Only a changed state marker re-renders; an unchanged poll leaves the DOM, the focus and the live region alone.
	async function apply(panel, progress) {
		setConnection(panel, null);
		if (panel.dataset.version !== progress.version) {
			panel.dataset.version = progress.version;
			render(panel, progress);
		}
		panel.querySelector("[data-activation-spinner]").hidden = progress.phase !== "checking";
		if (await syncPrompt(panel, progress)) {
			return true;
		}
		// A failed activation is final until its retry; only a pending password prompt keeps the page polling.
		return progress.phase === "succeeded" || (progress.phase === "action_required" && !progress.login_needed);
	}

	async function pollOnce(panel) {
		const controller = new AbortController();
		const timer = window.setTimeout(() => controller.abort(), POLL_TIMEOUT_MS);
		try {
			const response = await fetch("/ui/setup/activation/progress", {
				credentials: "same-origin",
				headers: { Accept: "application/json" },
				signal: controller.signal,
			});
			const body = await response.json();
			if (!response.ok || !Array.isArray(body.items)) {
				const reason = body?.error?.cause ?? "The manager refused the status request.";
				setConnection(panel, `${reason} The last known state stays on screen and the page keeps trying.`);
				return false;
			}
			return await apply(panel, body);
		} catch {
			setConnection(panel, "The manager did not answer. The last known state stays on screen and the page keeps trying.");
			return false;
		} finally {
			window.clearTimeout(timer);
		}
	}
	function schedule(panel) {
		window.clearTimeout(pollTimer);
		pollTimer = window.setTimeout(async () => {
			if (!doc.contains(panel)) {
				return;
			}
			if (!(await pollOnce(panel))) {
				schedule(panel);
			}
		}, POLL_MS);
	}
	async function follow(panel) {
		panel.dataset.polling = "true";
		if (!(await pollOnce(panel))) {
			schedule(panel);
		}
	}
	function mount(root) {
		const panel = root?.querySelector("[data-activation-panel][data-activation-started]");
		if (panel && panel.dataset.polling !== "true") {
			follow(panel);
		}
	}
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
			const step = await fetch("/ui/setup/step", { credentials: "same-origin", headers: { "HX-Request": "true" } });
			showAnswer(await step.text());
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
