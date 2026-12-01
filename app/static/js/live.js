//
// app/static/js/live.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Live updates of the Web_GUI (Requirement 22.3 to 22.5, 50.5): one Server-Sent Events stream per tab
// (/ui/events) with a polling fallback of at least 5 seconds. Updates pause while the tab is hidden.
// A lost stream shows a connection status and reconnects with growing delay up to 60 seconds.
// External file, so the enforced Content-Security-Policy needs no inline script.
"use strict";
(function initializeLive(root) {
	const MIN_POLL_MS = 5000;
	const BASE_BACKOFF_MS = 1000;
	const MAX_BACKOFF_MS = 60000;
	const HEARTBEAT_TIMEOUT_MS = 45000;
	const COALESCE_MS = 300;
	const FALLBACK_AFTER_ATTEMPTS = 3;
	const EVENT_TYPES = [
		"dashboard.changed", "changes.pending", "drift.changed", "apply.progress",
		"system.heartbeat", "system.resync", "system.auth-lost",
	];

	/** Delay before reconnect attempt `attempt` (1-based): 1 s, doubling, never above 60 s. */
	function backoffDelay(attempt) {
		const exponent = Math.max(1, Math.floor(attempt)) - 1;
		return Math.min(BASE_BACKOFF_MS * 2 ** exponent, MAX_BACKOFF_MS);
	}

	/** A polling interval is never shorter than 5 seconds. */
	function clampInterval(ms) {
		const value = Number(ms);
		return Number.isFinite(value) ? Math.max(MIN_POLL_MS, value) : MIN_POLL_MS;
	}

	function parsePayload(text) {
		try {
			return text ? JSON.parse(text) : {};
		} catch {
			return {};
		}
	}

	function domName(type) {
		return `dms-${type.replace(/\./g, "-")}`;
	}

	/**
	 * @param {object} deps Injected environment (EventSource, timers, visibility, fetch) so the logic is testable.
	 * States: connecting | connected | reconnecting | fallback | authentication-lost
	 */
	function createLiveClient(deps) {
		let state = "connecting";
		let source = null;
		let closed = false;
		let suspended = false;
		let attempts = 0;
		let hadProblem = false;
		let stopPolling = null;
		let domDirty = false;
		let subscribers = [];
		let tickers = [];
		let listeners = [];
		let pendingNames = new Set();
		const timers = { heartbeat: null, reconnect: null, dom: null };

		function setTimer(name, fn, ms) {
			clearTimer(name);
			timers[name] = deps.setTimer(() => {
				timers[name] = null;
				fn();
			}, ms);
		}

		function clearTimer(name) {
			if (timers[name] !== null) {
				deps.clearTimer(timers[name]);
				timers[name] = null;
			}
		}

		function setState(next) {
			if (next === state) {
				return;
			}
			const previous = state;
			state = next;
			if (next === "fallback") {
				startPolling();
			} else {
				endPolling();
			}
			for (const listener of listeners.slice()) {
				try {
					listener(next, previous);
				} catch {
					// A listener must not break the client.
				}
			}
		}

		// Tickers run only while the tab is visible; a tick missed while hidden runs once on return.
		function arm(ticker) {
			ticker.handle = deps.setTimer(() => {
				ticker.handle = null;
				if (ticker.cancelled) {
					return;
				}
				if (deps.isHidden()) {
					ticker.overdue = true;
					return;
				}
				ticker.run();
				arm(ticker);
			}, ticker.interval);
		}

		function every(intervalMs, run) {
			const ticker = { interval: clampInterval(intervalMs), run, handle: null, overdue: false, cancelled: false };
			tickers.push(ticker);
			arm(ticker);
			return () => {
				ticker.cancelled = true;
				if (ticker.handle !== null) {
					deps.clearTimer(ticker.handle);
					ticker.handle = null;
				}
				tickers = tickers.filter((item) => item !== ticker);
			};
		}

		function startPolling() {
			endPolling();
			stopPolling = every(MIN_POLL_MS, () => deps.dispatchDom("dms-live-sync"));
		}

		function endPolling() {
			if (stopPolling) {
				stopPolling();
				stopPolling = null;
			}
		}

		function resyncAll() {
			if (deps.isHidden()) {
				markDirty();
				return;
			}
			for (const subscriber of subscribers.slice()) {
				if (subscriber.resync) {
					callIsolated(subscriber.resync);
				}
			}
			deps.dispatchDom("dms-live-sync");
		}

		function callIsolated(fn, ...args) {
			try {
				fn(...args);
			} catch {
				// A subscriber failure must not stop the stream.
			}
		}

		function deliver(type, data) {
			if (deps.isHidden()) {
				markDirty();
				return;
			}
			for (const subscriber of subscribers.slice()) {
				if (subscriber.types.includes(type)) {
					callIsolated(subscriber.handler, [{ type, data }]);
				}
			}
			pendingNames.add(domName(type));
			if (timers.dom === null) {
				setTimer("dom", flushDom, COALESCE_MS);
			}
		}

		function markDirty() {
			domDirty = true;
			for (const subscriber of subscribers) {
				subscriber.dirty = true;
			}
		}

		function flushDom() {
			if (deps.isHidden()) {
				pendingNames.clear();
				markDirty();
				return;
			}
			const names = pendingNames;
			pendingNames = new Set();
			for (const name of names) {
				deps.dispatchDom(name);
			}
		}

		function armHeartbeat() {
			setTimer("heartbeat", () => {
				teardown();
				lost();
			}, HEARTBEAT_TIMEOUT_MS);
		}

		function teardown() {
			clearTimer("heartbeat");
			if (source) {
				source.onerror = null;
				source.close();
				source = null;
			}
		}

		function connect() {
			if (closed || source || !deps.EventSource || state === "authentication-lost") {
				return;
			}
			let opened;
			try {
				opened = new deps.EventSource("/ui/events");
			} catch {
				lost();
				return;
			}
			source = opened;
			opened.onerror = () => {
				if (source === opened) {
					teardown();
					lost();
				}
			};
			for (const type of EVENT_TYPES) {
				opened.addEventListener(type, (event) => {
					if (source !== opened) {
						return;
					}
					onMessage(type, parsePayload(event.data));
				});
			}
			armHeartbeat();
		}

		function onMessage(type, data) {
			armHeartbeat();
			if (state !== "connected") {
				onConnected();
			}
			if (type === "system.resync") {
				resyncAll();
			} else if (type === "system.auth-lost") {
				authLost();
			} else if (type !== "system.heartbeat") {
				deliver(type, data);
			}
		}

		function onConnected() {
			attempts = 0;
			clearTimer("reconnect");
			const recovered = hadProblem;
			hadProblem = false;
			setState("connected");
			// Events may have been missed while the stream was down: reload instead of replaying.
			if (recovered) {
				resyncAll();
			}
		}

		function lost() {
			if (closed || state === "authentication-lost") {
				return;
			}
			hadProblem = true;
			attempts += 1;
			setState(attempts >= FALLBACK_AFTER_ATTEMPTS || !deps.EventSource ? "fallback" : "reconnecting");
			setTimer("reconnect", reconnect, backoffDelay(attempts));
		}

		function reconnect() {
			Promise.resolve()
				.then(() => deps.fetchSession())
				.then((status) => {
					if (status === 401 || status === 403) {
						authLost();
					} else {
						connect();
					}
				}, lost);
		}

		function authLost() {
			teardown();
			clearTimer("reconnect");
			setState("authentication-lost");
		}

		return {
			start() {
				if (!deps.EventSource) {
					hadProblem = true;
					attempts = FALLBACK_AFTER_ATTEMPTS;
					setState("fallback");
					return;
				}
				connect();
			},
			state: () => state,
			onState(listener) {
				listeners.push(listener);
				return () => {
					listeners = listeners.filter((item) => item !== listener);
				};
			},
			/** Subscribe to event types; `opts.resync` runs when events may have been missed. */
			subscribe(types, handler, opts) {
				const subscriber = { types, handler, resync: opts && opts.resync, dirty: false };
				subscribers.push(subscriber);
				return () => {
					subscribers = subscribers.filter((item) => item !== subscriber);
				};
			},
			/** Run `run` every `intervalMs` (at least 5 s) while the tab is visible. Returns a cancel function. */
			every,
			notifyVisible() {
				if (deps.isHidden()) {
					return;
				}
				for (const ticker of tickers.slice()) {
					if (ticker.overdue) {
						ticker.overdue = false;
						ticker.run();
						arm(ticker);
					}
				}
				for (const subscriber of subscribers.slice()) {
					if (subscriber.dirty) {
						subscriber.dirty = false;
						if (subscriber.resync) {
							callIsolated(subscriber.resync);
						}
					}
				}
				if (domDirty) {
					domDirty = false;
					deps.dispatchDom("dms-live-sync");
				}
			},
			/** Stop the stream and all timers but keep subscribers, listeners and tickers; `resume()` restarts them (BFCache). */
			suspend() {
				if (closed || suspended) {
					return;
				}
				suspended = true;
				teardown();
				endPolling();
				for (const name of Object.keys(timers)) {
					clearTimer(name);
				}
				pendingNames.clear();
				for (const ticker of tickers) {
					if (ticker.handle !== null) {
						deps.clearTimer(ticker.handle);
						ticker.handle = null;
					}
				}
			},
			/** Restart after `suspend()`: reconnect, re-arm tickers and reload what may have been missed. */
			resume() {
				if (closed || !suspended) {
					return;
				}
				suspended = false;
				if (state === "authentication-lost") {
					return;
				}
				attempts = 0;
				hadProblem = true;
				for (const ticker of tickers) {
					ticker.overdue = false;
					arm(ticker);
				}
				if (state !== "connecting") {
					setState("connecting");
				}
				this.start();
			},
			close() {
				closed = true;
				teardown();
				endPolling();
				for (const name of Object.keys(timers)) {
					clearTimer(name);
				}
				for (const ticker of tickers.slice()) {
					ticker.cancelled = true;
					if (ticker.handle !== null) {
						deps.clearTimer(ticker.handle);
					}
				}
				tickers = [];
				subscribers = [];
				listeners = [];
			},
		};
	}

	root.DmsLive = { createLiveClient, backoffDelay, clampInterval, MIN_POLL_MS, MAX_BACKOFF_MS, client: null };

	const doc = root.document;
	if (!doc || !doc.body) {
		return;
	}

	function timedFetch(url, ms) {
		const controller = new root.AbortController();
		const timer = root.setTimeout(() => controller.abort(), ms);
		return root.fetch(url, { cache: "no-store", credentials: "same-origin", signal: controller.signal })
			.finally(() => root.clearTimeout(timer));
	}

	const client = createLiveClient({
		EventSource: root.EventSource,
		setTimer: (fn, ms) => root.setTimeout(fn, ms),
		clearTimer: (id) => root.clearTimeout(id),
		isHidden: () => doc.hidden,
		dispatchDom: (name) => doc.body.dispatchEvent(new root.CustomEvent(name)),
		fetchSession: () => timedFetch("/ui/events/session", MIN_POLL_MS).then((response) => response.status),
	});
	root.DmsLive.client = client;

	const status = doc.getElementById("live-status");
	const TEXT = {
		reconnecting: "Live updates interrupted. Reconnecting.",
		fallback: "Live updates unavailable. Refreshing every 5 seconds.",
		connected: "Live updates reconnected.",
		"authentication-lost": "Your session expired. Please sign in again.",
	};
	const STATUS_TONE = { connected: "success", reconnecting: "warning", fallback: "warning", "authentication-lost": "danger" };
	let announced = false;
	client.onState((next) => {
		if (!status) {
			return;
		}
		status.dataset.state = next;
		status.classList.remove("ui-status-neutral", "ui-status-success", "ui-status-warning", "ui-status-danger");
		status.classList.add(`ui-status-${STATUS_TONE[next] || "neutral"}`);
		if (TEXT[next] && (next !== "connected" || announced)) {
			status.textContent = TEXT[next];
			status.hidden = false;
			announced = next !== "connected";
		}
	});
	doc.addEventListener("visibilitychange", () => client.notifyVisible());
	// A page kept in the back/forward cache does not run this script again, so it is suspended, not closed.
	root.addEventListener("pagehide", (event) => (event.persisted ? client.suspend() : client.close()));
	root.addEventListener("pageshow", (event) => {
		if (event.persisted) {
			client.resume();
		}
	});
	client.start();
})(typeof window === "undefined" ? globalThis : window);
