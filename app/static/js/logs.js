//
// app/static/js/logs.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Live tail of the Logs page. The SSE hint "logs.changed" only says that something new exists; the rows come from a
// cursor-based fragment fetch that the server has already masked, parsed and filtered. No timer runs here: every
// request starts from a hint, a recovered stream, the first load or the Resume control.
"use strict";
(function initializeLogs(root) {
	const ROW_CAP = 500;
	const ANNOUNCE_GAP_MS = 15000;
	const REQUEST_TIMEOUT_MS = 10000;
	const STATE_TEXT = {
		Live: "Live updates on.",
		Paused: "Live updates paused.",
		Reconnecting: "Live updates interrupted. Reconnecting.",
		Disconnected: "Live updates disconnected.",
		"Update failed": "Live updates could not be loaded. Retrying with the next update.",
	};

	function plural(count) {
		return `${count} ${count === 1 ? "event" : "events"}`;
	}

	/**
	 * Live tail logic without DOM or network knowledge.
	 * @param {object} deps cursor, tailState, connection(), onState(listener), subscribe(onHint, onResync), load(after, peek),
	 *   now(), view {has, prepend, trim, setState, setUnseen, announce, reload, scrollToTop, interacting}
	 */
	function createLogTail(deps) {
		const view = deps.view;
		let cursor = deps.cursor;
		let tailState = deps.tailState;
		let connection = deps.connection();
		let paused = false;
		let inFlight = false;
		let pending = false;
		let disposed = false;
		let reloading = false;
		let held = false;
		let unseen = 0;
		let queuedCount = 0;
		let lastAnnounce = -Infinity;
		let lastLabel = null;
		let resuming = false;
		let failed = false;

		function label() {
			if (connection === "reconnecting") {
				return "Reconnecting";
			}
			if (connection === "fallback" || connection === "authentication-lost") {
				return "Disconnected";
			}
			if (paused) {
				return "Paused";
			}
			if (failed) {
				return "Update failed";
			}
			return connection === "connecting" ? "Connecting" : "Live";
		}
		function render() {
			const current = label();
			view.setState(current, paused);
			view.setUnseen(paused ? unseen : 0);
			if (current !== lastLabel) {
				const first = lastLabel === null;
				lastLabel = current;
				if (!first && STATE_TEXT[current]) {
					lastAnnounce = deps.now();
					view.announce(STATE_TEXT[current]);
				}
			}
		}
		// Counts inside the throttle window wait for the next batch, so a busy log never becomes a stream of announcements.
		function noteArrival(count) {
			queuedCount += count;
			if (queuedCount > 0 && deps.now() - lastAnnounce >= ANNOUNCE_GAP_MS) {
				lastAnnounce = deps.now();
				view.announce(`${plural(queuedCount)} added.`);
				queuedCount = 0;
			}
		}
		function reload(notice) {
			if (!reloading) {
				reloading = true;
				view.reload(notice);
			}
		}
		function apply(batch, peeking) {
			if (peeking) {
				unseen = batch.count;
				render();
				return;
			}
			if (batch.state !== tailState) {
				reload("");
				return;
			}
			if (batch.reset) {
				reload("Some events could not be caught up; the list was reloaded.");
				return;
			}
			if (paused || (!resuming && view.interacting())) {
				// The admin started to inspect while the request ran: keep the rows on the server for Resume.
				if (paused) {
					pending = true;
				} else {
					pause();
				}
				return;
			}
			const fresh = batch.rows.filter((row) => !view.has(row.key));
			cursor = batch.cursor;
			unseen = 0;
			if (fresh.length > 0) {
				view.prepend(fresh);
				view.trim(ROW_CAP);
			}
			if (resuming) {
				resuming = false;
				lastAnnounce = deps.now();
				queuedCount = 0;
				view.announce(`${plural(fresh.length)} shown.`);
				view.scrollToTop();
			} else {
				noteArrival(fresh.length);
			}
		}
		function finish(batch, peeking) {
			inFlight = false;
			if (disposed) {
				return;
			}
			const failedBefore = failed;
			failed = !batch;
			if (batch) {
				apply(batch, peeking);
			}
			if (failed !== failedBefore) {
				render();
			}
			if (disposed || reloading) {
				return;
			}
			if (batch && batch.more && !peeking && !paused) {
				run();
			} else if (pending) {
				run();
			}
		}
		function run() {
			if (disposed || reloading) {
				return;
			}
			if (held) {
				pending = true;
				return;
			}
			if (inFlight) {
				pending = true;
				return;
			}
			inFlight = true;
			pending = false;
			const peeking = paused;
			deps.load(cursor, peeking).then((batch) => finish(batch, peeking), () => finish(null, peeking));
		}
		function pause() {
			if (!paused) {
				paused = true;
				render();
				run();
			}
		}
		function resume() {
			if (paused) {
				paused = false;
				resuming = true;
				render();
				run();
			}
		}
		const unsubscribe = deps.subscribe(run, run);
		const unwatch = deps.onState((next) => {
			connection = next;
			render();
		});
		render();
		run();
		return {
			pause,
			resume,
			toggle() {
				if (paused) {
					resume();
				} else {
					pause();
				}
			},
			isPaused: () => paused,
			isResuming: () => resuming,
			// While a request replaces the view, a fetch started now would only be cancelled when the view is disposed.
			hold() {
				held = true;
			},
			release() {
				if (held) {
					held = false;
					if (pending) {
						run();
					}
				}
			},
			dispose() {
				disposed = true;
				unsubscribe();
				unwatch();
			},
		};
	}

	root.DmsLogs = { createLogTail, ROW_CAP, ANNOUNCE_GAP_MS };

	const doc = root.document;
	if (!doc || !doc.body) {
		return;
	}
	let active = null;

	// The scroll owner changes with the layout (page content on wide screens, the app shell on phones), so it is resolved on every use.
	function ownerOf(list) {
		for (let node = list.parentElement; node && node !== doc.body && node !== doc.documentElement; node = node.parentElement) {
			const overflow = root.getComputedStyle(node).overflowY;
			if (overflow === "auto" || overflow === "scroll") {
				return node;
			}
		}
		return doc.scrollingElement ?? doc.documentElement;
	}
	// The answer is the server-rendered, escaped fragment; DOMParser builds inert nodes and never runs script.
	function readBatch(text) {
		const batch = new root.DOMParser().parseFromString(text, "text/html").querySelector("[data-logs-batch]");
		if (!batch) {
			return null;
		}
		const rows = [...batch.children]
			.filter((node) => node.dataset && node.dataset.logKey)
			.map((node) => ({ key: node.dataset.logKey, node: doc.importNode(node, true) }));
		return {
			cursor: batch.dataset.cursor,
			reset: batch.dataset.reset === "true",
			more: batch.dataset.more === "true",
			state: batch.dataset.state,
			count: Number(batch.dataset.count) || 0,
			rows,
		};
	}

	function bind(section) {
		const list = section.querySelector("[data-logs-list]");
		const bar = section.querySelector("[data-logs-live]");
		if (!list || !bar) {
			return null;
		}
		const toggle = bar.querySelector("[data-logs-toggle]");
		const show = bar.querySelector("[data-logs-show]");
		const stateText = bar.querySelector("[data-logs-state]");
		const capped = bar.querySelector("[data-logs-capped]");
		const announcer = bar.querySelector("[data-logs-announce]");
		const empty = section.querySelector("[data-logs-empty]");
		const live = root.DmsLive && root.DmsLive.client;
		const keys = new Set([...list.children].map((node) => node.dataset.logKey));
		const listeners = [];
		function listen(target, type, handler, options) {
			target.addEventListener(type, handler, options);
			listeners.push(() => target.removeEventListener(type, handler, options));
		}
		function query(after, peek) {
			const params = new URLSearchParams({
				category: section.dataset.category,
				after,
				q: section.dataset.q,
				event: section.dataset.event,
				range: section.dataset.range,
			});
			if (peek) {
				params.set("peek", "true");
			}
			return `${section.dataset.tailUrl}?${params}`;
		}
		const view = {
			has: (key) => keys.has(key),
			prepend(rows) {
				list.prepend(...rows.map((row) => row.node));
				if (root.DmsLocale) {
					root.DmsLocale.init(list);
				}
				for (const row of rows) {
					keys.add(row.key);
				}
				if (empty) {
					empty.hidden = true;
				}
			},
			trim(max) {
				let dropped = false;
				while (list.children.length > max) {
					const last = list.lastElementChild;
					keys.delete(last.dataset.logKey);
					last.remove();
					dropped = true;
				}
				if (dropped) {
					capped.hidden = false;
				}
			},
			setState(text, paused) {
				stateText.textContent = text;
				toggle.dataset.liveState = text.toLowerCase();
				toggle.setAttribute("aria-pressed", String(!paused));
			},
			setUnseen(count) {
				// Hiding the focused Show button would drop the keyboard focus to the page.
				if (count === 0 && doc.activeElement === show) {
					toggle.focus();
				}
				show.hidden = count === 0;
				show.textContent = `${count} new ${count === 1 ? "event" : "events"} · Show`;
			},
			announce(text) {
				// An emptied region makes an identical text announce again.
				announcer.textContent = "";
				root.requestAnimationFrame(() => {
					announcer.textContent = text;
				});
			},
			reload(notice) {
				const url = `/ui/logs?${new URLSearchParams({
					category: section.dataset.category,
					q: section.dataset.q,
					event: section.dataset.event,
					range: section.dataset.range,
				})}`;
				const settle = () => {
					const announcerNode = doc.getElementById("swap-announcer");
					if (notice && announcerNode) {
						announcerNode.textContent = notice;
					}
				};
				if (!root.htmx) {
					root.location.assign(url);
					return;
				}
				Promise.resolve(root.htmx.ajax("GET", url, { target: "#log-results", swap: "outerHTML" })).then(settle, settle);
			},
			scrollToTop() {
				// scrollIntoView would align a list taller than the viewport by its end and leave the follow position.
				const owner = ownerOf(list);
				owner.scrollTop = 0;
				// A tall header (phones) can leave the newest row below the fold at the top of the page: align the list with the follow position then.
				const first = list.firstElementChild;
				const isDocument = owner === doc.scrollingElement || owner === doc.documentElement;
				const visibleBottom = isDocument ? root.innerHeight : owner.getBoundingClientRect().bottom;
				if (first && first.getBoundingClientRect().bottom > visibleBottom) {
					const ownerTop = isDocument ? 0 : owner.getBoundingClientRect().top;
					const topbarNode = doc.querySelector(".app-topbar");
					const topbarPinned = topbarNode && ["sticky", "fixed"].includes(root.getComputedStyle(topbarNode).position);
					// Where the bar sticks: under a pinned topbar, otherwise at the top of the scroll owner.
					const pinnedTop = topbarPinned ? topbarNode.getBoundingClientRect().bottom : ownerTop;
					const target = bar.dataset.pinned === "false" ? ownerTop : pinnedTop + bar.offsetHeight;
					owner.scrollTop += first.getBoundingClientRect().top - target;
				}
			},
			interacting() {
				const selection = root.getSelection && root.getSelection();
				const selected = selection && !selection.isCollapsed && selection.anchorNode && list.contains(selection.anchorNode);
				return Boolean(selected || list.contains(doc.activeElement));
			},
		};
		const tail = createLogTail({
			cursor: section.dataset.cursor,
			tailState: section.dataset.tailState,
			connection: () => (live ? live.state() : "fallback"),
			onState: (listener) => (live ? live.onState(listener) : () => {}),
			subscribe: (onHint, onResync) =>
				live ? live.subscribe(["logs.changed"], onHint, { resync: onResync }) : () => {},
			load(after, peek) {
				// Not htmx.ajax: its settle events would consume the focus key that a user request left for the page.
				// A disposed tail lets its last fetch finish; only the request timeout aborts.
				const controller = new root.AbortController();
				const timeout = root.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
				return root.fetch(query(after, peek), { credentials: "same-origin", cache: "no-store", headers: { Accept: "text/html" }, signal: controller.signal })
					.then((response) => (response.ok ? response.text() : null))
					.then((text) => (text === null ? null : readBatch(text)))
					.finally(() => {
						root.clearTimeout(timeout);
					});
			},
			now: () => Date.now(),
			view,
		});
		// An unpinned bar scrolls with the list, so the visible top of the scroll owner is the reference then.
		function followEdge() {
			if (bar.dataset.pinned !== "false") {
				return bar.getBoundingClientRect().bottom;
			}
			const owner = ownerOf(list);
			return owner === doc.scrollingElement || owner === doc.documentElement ? 0 : owner.getBoundingClientRect().top;
		}
		function atFollow() {
			return list.getBoundingClientRect().top >= followEdge() - 2;
		}
		toggle.addEventListener("click", () => tail.toggle());
		show.addEventListener("click", () => tail.resume());
		listen(list, "toggle", (event) => event.target.open && tail.pause(), true);
		listen(list, "focusin", () => tail.pause());
		// A request that targets the view starts before the history push and ends with the sync of the new view.
		listen(doc, "htmx:beforeRequest", (event) => {
			const target = event.detail && event.detail.target;
			if (target && (section.contains(target) || target.contains(section))) {
				tail.hold();
			}
		});
		listen(doc, "htmx:afterRequest", (event) => event.detail && !event.detail.successful && tail.release());
		listen(doc, "selectionchange", () => view.interacting() && tail.pause());
		// Scroll events do not bubble; one capturing listener sees whichever element or the document owns scrolling.
		listen(doc, "scroll", (event) => {
			const owner = ownerOf(list);
			// Until the resumed batch has moved the list to the follow position, the old scroll position must not pause it again.
			if ((event.target === doc || event.target === owner) && !tail.isResuming() && !atFollow()) {
				tail.pause();
			}
		}, true);
		// The wrapped topbar is taller than any fixed token at 320 px or 200 % text; CSS uses this height as the sticky inset where both share one scroll owner.
		const topbar = doc.querySelector(".app-topbar");
		// A bar pinned under a pinned topbar may cover at most this share of the viewport height, otherwise it scrolls with the content.
		const maxPinnedShare = 0.4;
		const syncPin = () => {
			const topbarPinned = topbar && ["sticky", "fixed"].includes(root.getComputedStyle(topbar).position);
			const pinnedHeight = (topbarPinned ? topbar.offsetHeight : 0) + bar.offsetHeight;
			bar.dataset.pinned = pinnedHeight <= root.innerHeight * maxPinnedShare ? "true" : "false";
		};
		const topbarObserver = topbar && root.ResizeObserver
			? new root.ResizeObserver(() => {
				bar.style.setProperty("--topbar-clearance", `${topbar.offsetHeight}px`);
				syncPin();
			})
			: null;
		if (topbarObserver) {
			topbarObserver.observe(topbar);
			topbarObserver.observe(bar);
		}
		listen(root, "resize", syncPin);
		bar.hidden = false;
		return {
			section,
			release: () => tail.release(),
			dispose() {
				tail.dispose();
				if (topbarObserver) {
					topbarObserver.disconnect();
				}
				for (const remove of listeners) {
					remove();
				}
			},
		};
	}

	function sync() {
		const section = doc.querySelector("[data-logs-view][data-live='true']");
		if (active && active.section === section && section.isConnected) {
			active.release();
			return;
		}
		if (active) {
			active.dispose();
			active = null;
		}
		if (section) {
			active = bind(section);
		}
	}

	doc.addEventListener("htmx:afterSettle", sync);
	// A page kept in the back/forward cache keeps its subscription: live.js suspends the stream and resyncs on return.
	root.addEventListener("pagehide", (event) => {
		if (!event.persisted && active) {
			active.dispose();
		}
	});
	sync();
})(typeof window === "undefined" ? globalThis : window);
