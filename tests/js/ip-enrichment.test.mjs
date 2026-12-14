//
// tests/js/ip-enrichment.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../../app/static/js/ip-enrichment.js", import.meta.url), "utf8");

function loadScript(text, respond) {
	const requests = [];
	const listeners = {};
	const timers = [];
	const element = { dataset: {}, textContent: text, parentElement: { querySelectorAll: () => [] }, after() {} };
	const root = {
		querySelectorAll: (selector) => (selector === "[data-ip-enrichment]" ? [element] : []),
		addEventListener: (name, handler) => { listeners[name] = handler; },
	};
	const document = { getElementById: () => root, body: root, cookie: "csrf_token=t", createElement: () => ({ dataset: {} }) };
	vm.runInNewContext(source, {
		URL,
		document,
		window: { setTimeout: (...args) => timers.push(args), setInterval: (...args) => timers.push(args) },
		MutationObserver: class { observe() {} },
		fetch: async (url, options) => {
			requests.push({ url, ips: JSON.parse(options.body).ips });
			return respond();
		},
	});
	return { requests, listeners, timers };
}
async function lookupRequests(text) {
	const { requests } = loadScript(text, async () => ({ ok: true, json: async () => ({ data: {} }) }));
	await new Promise(setImmediate);
	return requests;
}

test("IP display lookups preserve IPv6 literals and separate ports, networks and punctuation", async () => {
	const requests = await lookupRequests(
		"peer [8.8.8.8]:25, SPF ip4:8.8.4.4/32 ip6:2606:4700:4700::1111/128; "
		+ "expanded 2001:4860:4860:0:0:0:0:8888, mapped [::ffff:1.0.0.1]:587, resolver 9.9.9.9.",
	);
	assert.equal(requests.length, 1);
	assert.equal(requests[0].url, "/ui/ip-enrichment");
	assert.deepEqual(requests[0].ips.sort(), [
		"8.8.8.8", "8.8.4.4", "2606:4700:4700::1111", "2001:4860:4860:0:0:0:0:8888", "::ffff:1.0.0.1", "9.9.9.9",
	].sort());
});

test("clock values and IP-shaped parts of hostnames do not trigger geolocation", async () => {
	assert.deepEqual(await lookupRequests("12:34:56 mx192.0.2.1 192.0.2.1.example.org v1.2.3.4"), []);
});

test("a page with more than 100 IPs stays within the lookup endpoint batch limit", async () => {
	const ips = Array.from({ length: 101 }, (_, index) => `8.8.0.${index + 1}`);
	const requests = await lookupRequests(ips.join(" "));
	assert.deepEqual(requests.map((request) => request.ips.length), [100, 1]);
	assert.deepEqual(requests.flatMap((request) => request.ips), ips);
});
test("the script arms no timer; a live event retries only after the retry-after deadline", async () => {
	const { requests, listeners, timers } = loadScript("8.8.8.8", async () => ({ ok: false, status: 503 }));
	await new Promise(setImmediate);
	assert.equal(requests.length, 1);
	listeners["dms-live-sync"]();
	await new Promise(setImmediate);
	assert.equal(requests.length, 1);
	assert.deepEqual(timers, []);
});

class FakeNode {
	constructor(tag = "span", text = "") {
		this.tag = tag;
		this.dataset = {};
		this.children = [];
		this.parentElement = null;
		this.ownText = text;
		this.className = "";
		this.attributes = {};
	}
	get html() {
		const attributes = Object.entries(this.attributes).map(([name, value]) => ` ${name}="${value}"`).join("");
		return `<${this.tag} class="${this.className}"${attributes}>${this.ownText}${this.children.map((child) => child.html).join("")}</${this.tag}>`;
	}
	get textContent() {
		return this.ownText + this.children.map((child) => child.textContent).join("");
	}
	set textContent(value) {
		this.ownText = value;
		this.children = [];
	}
	appendChild(child) {
		child.parentElement = this;
		this.children.push(child);
		return child;
	}
	append(...nodes) {
		nodes.forEach((node) => this.appendChild(node));
	}
	setAttribute(name, value) {
		this.attributes[name] = value;
	}
	after(node) {
		const siblings = this.parentElement.children;
		node.parentElement = this.parentElement;
		siblings.splice(siblings.indexOf(this) + 1, 0, node);
	}
	replaceWith(node) {
		const siblings = this.parentElement.children;
		node.parentElement = this.parentElement;
		siblings[siblings.indexOf(this)] = node;
	}
	descendants() {
		return this.children.flatMap((child) => [child, ...child.descendants()]);
	}
	querySelectorAll(selector) {
		if (selector === "[data-ip-enrichment]") {
			return this.descendants().filter((node) => node.dataset.ipEnrichment !== undefined);
		}
		if (selector === ":scope > [data-ip-for]") {
			return this.children.filter((node) => node.dataset.ipFor !== undefined);
		}
		return [];
	}
}

function hydrate(respond, extra = {}) {
	const page = new FakeNode("main");
	const listeners = {};
	const requests = [];
	const document = {
		getElementById: () => page,
		body: { addEventListener: (name, handler) => { listeners[name] = handler; } },
		cookie: "",
		documentElement: { lang: "en" },
		createElement: (tag) => new FakeNode(tag),
		createTextNode: (text) => new FakeNode("#text", text),
	};
	vm.runInNewContext(source, {
		URL,
		Intl,
		document,
		Node: { ELEMENT_NODE: 1 },
		MutationObserver: class { observe() {} },
		...extra,
		fetch: async (url, options) => {
			const { ips } = JSON.parse(options.body);
			requests.push(ips);
			return respond(ips);
		},
	});
	return { page, listeners, requests };
}

function cell(page, text, mode) {
	const td = page.appendChild(new FakeNode("td"));
	const span = td.appendChild(new FakeNode("span", text));
	span.dataset.ipEnrichment = mode;
	return td;
}

const occurrences = (text, ip) => text.split(ip).length - 1;
const settle = () => new Promise(setImmediate);
const local = (ips) => ({ ok: true, json: async () => ({ data: Object.fromEntries(ips.map((ip) => [ip, { global: false }])) }) });

test("a metadata cell shows its IP once after hydration; raw text keeps each address with its metadata", async () => {
	const ipv6 = "2001:db8::7";
	const { page, listeners } = hydrate(async (ips) => ({
		ok: true,
		json: async () => ({ data: Object.fromEntries(ips.map((ip) => [ip, ip === "127.0.0.1" ? { global: false } : { country: "de", asn: 3320, provider: "DTAG" }])) }),
	}));
	const audit = cell(page, "203.0.113.7", "metadata");
	const audit6 = cell(page, ipv6, "metadata");
	const loopback = cell(page, "127.0.0.1", "metadata");
	const log = cell(page, "client 198.51.100.4 relayed via 127.0.0.1", "");
	assert.equal(occurrences(audit.textContent, "203.0.113.7"), 1);
	listeners["dms-live-sync"]();
	await settle();
	assert.equal(occurrences(audit.textContent, "203.0.113.7"), 1);
	assert.match(audit.textContent, /AS3320 · DTAG/);
	assert.equal(occurrences(audit6.textContent, ipv6), 1);
	assert.equal(occurrences(loopback.textContent, "127.0.0.1"), 1);
	assert.match(loopback.textContent, /Local or non-public IP/);
	const details = log.children.filter((node) => node.dataset.ipFor);
	assert.deepEqual(details.map((node) => node.dataset.ipFor).sort(), ["127.0.0.1", "198.51.100.4"]);
	for (const detail of details) {
		assert.ok(detail.textContent.startsWith(`${detail.dataset.ipFor} · `));
	}
	assert.match(details.find((node) => node.dataset.ipFor === "127.0.0.1").textContent, /Local or non-public IP/);
});

test("a metadata cell holding several IPs falls back to address-preserving output", async () => {
	const { page, listeners } = hydrate(async (ips) => local(ips));
	const mixed = cell(page, "198.51.100.4 and 198.51.100.5", "metadata");
	listeners["dms-live-sync"]();
	await settle();
	assert.equal(mixed.children.filter((node) => node.dataset.ipFor).length, 2);
	for (const detail of mixed.children.filter((node) => node.dataset.ipFor)) {
		assert.ok(detail.textContent.startsWith(`${detail.dataset.ipFor} · `));
	}
});

test("failures, cache re-renders, repeated scans and replaced rows never repeat the IP", async () => {
	let fail = true;
	const { page, listeners, requests } = hydrate(async (ips) => (fail ? { ok: false, status: 503 } : local(ips)));
	const audit = cell(page, "203.0.113.7", "metadata");
	listeners["dms-live-sync"]();
	await settle();
	assert.equal(occurrences(audit.textContent, "203.0.113.7"), 1);
	assert.match(audit.textContent, /IP lookup unavailable/);
	fail = false;
	listeners["dms-live-sync"]();
	await settle();
	assert.equal(requests.length, 1, "the retry-after deadline still gates the next lookup");
	assert.equal(occurrences(audit.textContent, "203.0.113.7"), 1);

	const { page: page2, listeners: listeners2, requests: requests2 } = hydrate(async (ips) => local(ips));
	const first = cell(page2, "203.0.113.7", "metadata");
	listeners2["dms-live-sync"]();
	await settle();
	listeners2["dms-live-sync"]();
	listeners2["dms-live-sync"]();
	await settle();
	assert.equal(occurrences(first.textContent, "203.0.113.7"), 1);
	assert.equal(first.children.filter((node) => node.dataset.ipFor).length, 1);
	page2.children = [];
	const swapped = cell(page2, "203.0.113.7", "metadata");
	listeners2["dms-live-sync"]();
	await settle();
	assert.equal(requests2.length, 1, "a resolved local IP is served from the cache");
	assert.equal(occurrences(swapped.textContent, "203.0.113.7"), 1);
	assert.match(swapped.textContent, /Local or non-public IP/);
});

test("a pending lookup shows a neutral state and resolves by itself once the databases are ready", async () => {
	let ready = false;
	let clock = 0;
	const timers = [];
	const { page, listeners, requests } = hydrate(async (ips) => ({
		ok: true,
		json: async () => ({
			data: Object.fromEntries(ips.map((ip) => [ip, ready
				? { country: "fr", asn: 51167, provider: "Contabo GmbH", global: true, pending: false }
				: { country: null, asn: null, provider: null, global: true, pending: true }])),
		}),
	}), { Date: { now: () => clock }, setTimeout: (callback, delay) => timers.push({ callback, delay }) });
	const row = cell(page, "2a02:c207:3018:6304:d0c0::200", "metadata");
	listeners["dms-live-sync"]();
	await settle();
	assert.equal(row.children.filter((node) => node.dataset.ipFor).length, 1);
	assert.equal(row.children.find((node) => node.dataset.ipFor).textContent, "hourglass_emptyAnalyzing");
	assert.doesNotMatch(row.textContent, /unknown|Looking up/i);
	assert.equal(timers.length, 1);

	listeners["dms-live-sync"]();
	await settle();
	assert.equal(requests.length, 1, "a live event inside the backoff does not repeat the lookup");

	ready = true;
	clock += timers[0].delay;
	timers[0].callback();
	await settle();
	assert.match(row.textContent, /AS51167 · Contabo GmbH/);
	assert.doesNotMatch(row.textContent, /Analyzing/);
	assert.equal(requests.length, 2);
	assert.equal(timers.length, 1, "a resolved answer arms no further timer");
});
test("the pending badge has the markup of the Analyzing status_badge macro", async () => {
	const ui = readFileSync(new URL("../../app/templates/components/ui.html", import.meta.url), "utf8");
	const icon = ui.match(/set PENDING_ICON = "([^"]+)"/)[1];
	const label = ui.match(/"analyzing": \("(\w+)", "([^"]+)"\)/);
	const line = ui.match(/\{% if status == "analyzing" %\}\s*(<span[^\n]*)\n/)[1];
	const expected = line
		.replace("{{ entry[0] }}", label[1])
		.replace("{{ PENDING_ICON }}", icon)
		.replace("{{ entry[1]|e }}", label[2]);
	const { page, listeners } = hydrate(async (ips) => ({
		ok: true,
		json: async () => ({ data: Object.fromEntries(ips.map((ip) => [ip, { pending: true }])) }),
	}), { setTimeout: () => 0 });
	const row = cell(page, "203.0.113.7", "metadata");
	listeners["dms-live-sync"]();
	await settle();
	const detail = row.children.find((node) => node.dataset.ipFor);
	assert.equal(detail.children[0].html.replace(' class=""', ""), expected);
});
test("a lookup still pending after the last delay settles to the unavailable text and never duplicates", async () => {
	let clock = 0;
	const timers = [];
	const { page, listeners, requests } = hydrate(async (ips) => ({
		ok: true,
		json: async () => ({ data: Object.fromEntries(ips.map((ip) => [ip, { pending: true }])) }),
	}), { Date: { now: () => clock }, setTimeout: (callback, delay) => timers.push({ callback, delay }) });
	const row = cell(page, "203.0.113.7", "metadata");
	listeners["dms-live-sync"]();
	await settle();
	for (let step = 0; step < 4; step += 1) {
		assert.match(row.textContent, /Analyzing/);
		const timer = timers.shift();
		clock += timer.delay;
		timer.callback();
		await settle();
	}
	assert.equal(row.children.find((node) => node.dataset.ipFor).textContent, "IP lookup unavailable");
	assert.equal(timers.length, 0);
	assert.equal(row.children.filter((node) => node.dataset.ipFor).length, 1);
	clock += 60000;
	listeners["dms-live-sync"]();
	await settle();
	assert.equal(row.children.find((node) => node.dataset.ipFor).textContent, "IP lookup unavailable");
	assert.equal(row.children.filter((node) => node.dataset.ipFor).length, 1);
	assert.equal(requests.length, 6);
});
function logRow(page, { client, raw }) {
	const item = page.appendChild(new FakeNode("li"));
	const summary = item.appendChild(new FakeNode("summary"));
	summary.appendChild(new FakeNode("span", "Login successful"));
	const summaryClient = summary.appendChild(new FakeNode("span", client || ""));
	const fact = item.appendChild(new FakeNode("dd"));
	const clientFact = fact.appendChild(new FakeNode("span", client || ""));
	if (client) {
		clientFact.dataset.ipEnrichment = "metadata";
	}
	const pre = item.appendChild(new FakeNode("pre", raw));
	if (!client) {
		pre.dataset.ipEnrichment = "";
	}
	return { item, summary, summaryClient, fact, pre };
}
const geoNodes = (node) => node.descendants().filter((child) => child.dataset.ipFor !== undefined);
test("a log row with a client IP shows its location once, in the open part only; the raw line is untouched", async () => {
	const { page, listeners } = hydrate(async (ips) => ({
		ok: true,
		json: async () => ({ data: Object.fromEntries(ips.map((ip) => [ip, { country: "de", asn: 3320, provider: "DTAG" }])) }),
	}));
	const row = logRow(page, { client: "203.0.113.7", raw: "imap-login: Login: rip=203.0.113.7" });
	for (let round = 0; round < 3; round += 1) {
		listeners["dms-live-sync"]();
		await settle();
	}
	assert.deepEqual(geoNodes(row.summary), []);
	assert.equal(geoNodes(row.fact).length, 1);
	assert.equal(occurrences(row.fact.textContent, "203.0.113.7"), 1);
	assert.match(row.fact.textContent, /AS3320 · DTAG/);
	assert.deepEqual(geoNodes(row.pre), []);
	assert.equal(row.pre.textContent, "imap-login: Login: rip=203.0.113.7");
	assert.equal(geoNodes(row.item).length, 1);
});
test("a log row without a client IP keeps the raw-line enrichment as the fallback", async () => {
	const { page, listeners } = hydrate(async (ips) => local(ips));
	const row = logRow(page, { client: "", raw: "relay via 192.0.2.77 failed" });
	listeners["dms-live-sync"]();
	await settle();
	listeners["dms-live-sync"]();
	await settle();
	const details = geoNodes(row.item);
	assert.equal(details.length, 1);
	assert.equal(details[0].parentElement, row.item);
	assert.ok(details[0].textContent.startsWith("192.0.2.77 · "));
	assert.deepEqual(geoNodes(row.summary), []);
});
test("a swap that replaces the rows enriches the new client fact once and serves it from the cache", async () => {
	const { page, listeners, requests } = hydrate(async (ips) => local(ips));
	logRow(page, { client: "203.0.113.7", raw: "x" });
	listeners["dms-live-sync"]();
	await settle();
	page.children = [];
	const swapped = logRow(page, { client: "203.0.113.7", raw: "x" });
	listeners["dms-live-sync"]();
	await settle();
	assert.equal(requests.length, 1);
	assert.equal(geoNodes(swapped.item).length, 1);
	assert.deepEqual(geoNodes(swapped.summary), []);
});
