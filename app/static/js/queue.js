//
// app/static/js/queue.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

(() => {
	const page = document.querySelector("[data-queue-page]");
	const target = page?.querySelector("#queue-live");
	const announcement = page?.querySelector("[data-queue-announcement]");
	if (!target || !announcement) return;

	const state = () => target.querySelector("[data-queue-state]")?.dataset.queueState ?? "unavailable";
	const summary = () =>
		(state() === "zero" ? `${target.querySelector("[data-queue-simulated]") ? "Simulated data: " : ""}Queue empty.` : null) ||
		target.querySelector("[data-queue-badge], .unsupported-panel p")?.textContent.replace(/\s+/g, " ").trim() || "Queue status unavailable.";
	let lastState = state();
	announcement.textContent = summary();

	document.body.addEventListener("htmx:afterSettle", (event) => {
		if (event.detail.target !== target) return;
		const currentState = state();
		if (currentState === lastState) return;
		lastState = currentState;
		announcement.textContent = summary();
	});
})();
