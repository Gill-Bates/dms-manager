//
// app/static/js/ip-enrichment.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

"use strict";
(() => {
	const IPV4 = /(?<![a-z\d_.])((?:\d{1,3}\.){3}\d{1,3})(?![a-z\d_]|\.[a-z\d_])/gi;
	const IPV6 = /(?<![a-z\d])((?:[\da-f]{0,4}:){2,7}(?:(?:\d{1,3}\.){3}\d{1,3}|[\da-f]{0,4}))(?![a-z\d])/gi;
	const LOOKUP_LIMIT = 100;
	const CACHE_LIMIT = 1000;
	const RETRY_MS = 30000;
	// Pending lookups (databases still downloading) rescan on their own; later attempts wait for a live event.
	const PENDING_DELAYS_MS = [2000, 5000, 10000, RETRY_MS];
	let pendingStep = 0;
	let pendingTimer = null;
	const retryAfter = new Map();
	const known = new Map();

	function remember(cache, ip, value) {
		cache.delete(ip);
		cache.set(ip, value);
		if (cache.size > CACHE_LIMIT) {
			cache.delete(cache.keys().next().value);
		}
	}

	function countryName(code) {
		try {
			return new Intl.DisplayNames([document.documentElement.lang || "en"], { type: "region" }).of(code.toUpperCase()) || code.toUpperCase();
		} catch {
			return code.toUpperCase();
		}
	}

	// Same structure as the Analyzing branch of status_badge in components/ui.html; a test compares both.
	function analyzingBadge() {
		const badge = document.createElement("span");
		badge.className = "ui-status ui-status-info ui-status-analyzing";
		const icon = document.createElement("span");
		icon.className = "material-icons ui-status-icon";
		icon.setAttribute("aria-hidden", "true");
		icon.textContent = "hourglass_empty";
		const label = document.createElement("span");
		label.textContent = "Analyzing";
		badge.append(icon, label);
		return badge;
	}

	// "metadata" marks an element whose single IP the page already shows; the address is not repeated.
	function renderInfo(ip, info, metadataOnly) {
		const country = typeof info?.country === "string" && /^[a-z]{2}$/i.test(info.country) ? info.country.toLowerCase() : "";
		const hasAsn = Number.isInteger(info?.asn) && info.asn > 0;

		const detail = document.createElement("span");
		detail.className = "ip-enrichment-meta";
		detail.dataset.ipFor = ip;
		const mode = metadataOnly ? "metadata" : "address";
		if (info?.failed === true) {
			detail.dataset.signature = `${mode}:failed:${ip}`;
			detail.textContent = metadataOnly ? "IP lookup unavailable" : `${ip} · IP lookup unavailable`;
			return detail;
		}
		if (info?.pending === true) {
			detail.dataset.signature = `${mode}:pending:${ip}`;
			if (!metadataOnly) {
				detail.append(document.createTextNode(`${ip} · `));
			}
			detail.appendChild(analyzingBadge());
			return detail;
		}
		if (!metadataOnly) {
			const literal = document.createElement("span");
			literal.className = "ip-enrichment-address";
			literal.textContent = ip;
			detail.appendChild(literal);
			detail.append(document.createTextNode(" · "));
		}
		if (info?.global === false) {
			const scope = document.createElement("span");
			scope.textContent = "Local or non-public IP";
			detail.appendChild(scope);
			detail.dataset.signature = `${mode}:local:${ip}`;
			return detail;
		}
		const countryInfo = document.createElement("span");
		if (country) {
			const flag = document.createElement("img");
			flag.className = "ip-enrichment-flag";
			flag.src = `/static/country-flags/${country}.svg`;
			flag.alt = "";
			flag.setAttribute("aria-hidden", "true");
			countryInfo.appendChild(flag);
			countryInfo.append(document.createTextNode(countryName(country)));
		} else {
			countryInfo.textContent = "Country unknown";
		}
		detail.appendChild(countryInfo);
		detail.append(document.createTextNode(" · "));
		const asnInfo = document.createElement("span");
		if (hasAsn) {
			asnInfo.textContent = `AS${info.asn}${info.provider ? ` · ${info.provider}` : ""}`;
		} else {
			asnInfo.textContent = "ASN unknown";
		}
		detail.appendChild(asnInfo);
		detail.dataset.signature = `${mode}:${country}:${info?.asn || ""}:${info?.provider || ""}:${info?.global}`;
		return detail;
	}

	function findLiterals(text) {
		const found = new Set();
		const ipv6 = [...text.matchAll(IPV6)].filter((match) => {
			try {
				new URL(`http://[${match[1]}]/`);
				return true;
			} catch {
				return false;
			}
		});
		for (const match of ipv6) {
			found.add(match[1]);
		}
		for (const match of text.matchAll(IPV4)) {
			if (!ipv6.some((other) => match.index >= other.index && match.index < other.index + other[1].length)) {
				found.add(match[1]);
			}
		}
		return [...found];
	}

	async function lookupBatch(ips) {
		const token = document.cookie.split(";").map((part) => part.trim()).find((part) => part.startsWith("dms_csrf="))?.slice("dms_csrf=".length) || "";
		const response = await fetch("/ui/ip-enrichment", {
			method: "POST",
			credentials: "same-origin",
			headers: { "Content-Type": "application/json", "X-CSRF-Token": decodeURIComponent(token) },
			body: JSON.stringify({ ips }),
		});
		if (!response.ok) {
			throw new Error(`IP enrichment request failed (${response.status})`);
		}
		const payload = await response.json();
		return payload?.data && typeof payload.data === "object" ? payload.data : {};
	}

	function display(root, results) {
		for (const element of root.querySelectorAll("[data-ip-enrichment]")) {
			if (element.dataset.ipEnrichmentDone === "true") {
				continue;
			}
			const literals = findLiterals(element.textContent || "");
			// Any other shape keeps the address next to its metadata, so nothing attaches to the wrong IP.
			const metadataOnly = element.dataset.ipEnrichment === "metadata" && literals.length === 1;
			for (const ip of literals) {
				if (!Object.hasOwn(results, ip)) {
					continue;
				}
				const detail = renderInfo(ip, results[ip], metadataOnly);
				const previous = [...element.parentElement.querySelectorAll(":scope > [data-ip-for]")]
					.find((node) => node.dataset.ipFor === ip);
				if (previous?.dataset.signature === detail.dataset.signature) {
					continue;
				}
				if (previous) {
					previous.replaceWith(detail);
				} else {
					element.after(detail);
				}
			}
		}
	}

	function showFailure(root, ips) {
		const failed = {};
		for (const ip of ips) {
			failed[ip] = { failed: true };
		}
		display(root, failed);
	}

	function schedulePending(root) {
		if (pendingTimer !== null || pendingStep >= PENDING_DELAYS_MS.length) {
			return;
		}
		pendingTimer = setTimeout(() => {
			pendingTimer = null;
			void scan(root);
		}, PENDING_DELAYS_MS[pendingStep]);
		pendingStep += 1;
	}

	async function scan(root = document) {
		const candidates = new Set();
		const cached = {};
		for (const element of root.querySelectorAll("[data-ip-enrichment]")) {
			if (element.dataset.ipEnrichmentDone !== "true") {
				for (const ip of findLiterals(element.textContent || "")) {
					if (known.has(ip)) {
						cached[ip] = known.get(ip);
					}
					if (Date.now() >= (retryAfter.get(ip) || 0)) {
						candidates.add(ip);
					}
				}
			}
		}
		display(root, cached);
		const ips = [...candidates];
		for (let offset = 0; offset < ips.length; offset += LOOKUP_LIMIT) {
			const batch = ips.slice(offset, offset + LOOKUP_LIMIT);
			for (const ip of batch) {
				remember(retryAfter, ip, Date.now() + RETRY_MS);
			}
			try {
				const results = await lookupBatch(batch);
				let pending = false;
				let gaveUp = false;
				// After the last delay a lookup that is still pending settles to the failed text.
				const exhausted = pendingStep >= PENDING_DELAYS_MS.length && pendingTimer === null;
				for (const [ip, info] of Object.entries(results)) {
					if (info?.pending === true && exhausted) {
						results[ip] = { failed: true };
						gaveUp = true;
						known.delete(ip);
						remember(retryAfter, ip, Date.now() + RETRY_MS);
					} else if (info?.pending === true) {
						pending = true;
						known.delete(ip);
						remember(retryAfter, ip, Date.now() + PENDING_DELAYS_MS[Math.min(pendingStep, PENDING_DELAYS_MS.length - 1)]);
					} else if (info) {
						remember(known, ip, info);
						if (info.global === false || (info.country && info.asn)) {
							remember(retryAfter, ip, Number.POSITIVE_INFINITY);
						} else {
							remember(retryAfter, ip, Date.now() + RETRY_MS);
						}
					}
				}
				display(root, results);
				if (pending) {
					schedulePending(root);
				} else if (pendingTimer === null && !gaveUp) {
					pendingStep = 0;
				}
			} catch {
				showFailure(root, batch);
				break;
			}
		}
	}

	const page = document.getElementById("main-content") || document.body;
	const observer = new MutationObserver((mutations) => {
		if (mutations.some((mutation) => [...mutation.addedNodes].some((node) => node.nodeType === Node.ELEMENT_NODE))) {
			void scan(page);
		}
	});
	observer.observe(page, { childList: true, subtree: true });
	void scan(page);
	// A retry-after deadline only gates the next attempt; the next live event or swap makes it.
	document.body.addEventListener("dms-live-sync", () => void scan(page));
})();
