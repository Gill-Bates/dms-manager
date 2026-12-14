//
// tests/layout/browser/audit-activity.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The Activity table of the Administration view with seeded audit rows: columns, hydrated source IPs, time, outcomes and geometry.
import AxeBuilder from "@axe-core/playwright";
import { expect, isolatedTest as test } from "./fixtures.mjs";
import { CONTROL_URL, layoutIssues, overflowsHorizontally } from "./support.mjs";

const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const RECORDED = "2026-11-30T08:15:42.123456";
// Synthetic rows only (documentation domains and address ranges); each target identifies its row.
const ROWS = [
	{ actor: "admin", action: "login", result: "success", target: "login.example.org", ip: "203.0.113.7", at: `${RECORDED}+00:00` },
	{ actor: "admin", action: "domain.delete", result: "rejected: domain_has_dependents", target: "example.org", ip: "2001:db8::7334", at: "2026-11-30T08:16:00.000001+00:00" },
	{ actor: "operator-with-a-rather-long-identifier", action: "x.custom.unknown", result: "rejected: some_unknown_reason", target: "a-very-long-target-name.subdomain.example.com", ip: "198.51.100.23", at: "2026-11-30T08:17:00.5+00:00" },
	{ actor: "admin", action: "changeset.stage", result: "failed", target: "stage.example.com", ip: "192.0.2.10", at: "2026-11-30T08:18:00.25+00:00" },
	{ actor: "admin", action: "login", result: "odd-outcome", target: "no-ip.example.org", at: "2026-11-30T08:19:00.75+00:00" },
];

const activity = (page) => page.locator("#admin-activity-pane");
const rowOf = (page, target) => activity(page).locator("tr.audit-row").filter({ has: page.locator("td.audit-target", { hasText: new RegExp(`^${target.replaceAll(".", "\\.")}$`) }) });

async function openActivity(page, request) {
	const reset = await request.post(`${CONTROL_URL}/external/reset`);
	expect(reset.ok()).toBe(true);
	for (const row of ROWS) {
		const answer = await request.post(`${CONTROL_URL}/external/audit?${new URLSearchParams(row)}`);
		expect(answer.ok(), `seeding ${row.target}`).toBe(true);
	}
	await page.goto("/ui/administration");
	await page.getByRole("tab", { name: "Activity" }).click();
	await expect(activity(page)).toBeVisible();
	const sources = activity(page).locator('[data-ip-enrichment="metadata"]');
	await expect(sources.first()).toBeVisible();
	await expect.poll(() => sources.evaluateAll((nodes) => nodes.every((node) => node.nextElementSibling?.classList.contains("ip-enrichment-meta")))).toBe(true);
}

test.use({ viewport: { width: 1440, height: 900 } });

test("a hydrated source IP spaces the flag, the country and the separators by exactly one space token", async ({ page, request }) => {
	for (const row of ROWS) expect((await request.post(`${CONTROL_URL}/external/audit?${new URLSearchParams(row)}`)).ok()).toBe(true);
	await page.route("**/ui/ip-enrichment", (route) => route.fulfill({ json: { data: { "203.0.113.7": { global: true, country: "DE", asn: 3320, provider: "Example Net" } } } }));
	await page.goto("/ui/administration");
	await page.getByRole("tab", { name: "Activity" }).click();
	const meta = activity(page).locator('.ip-enrichment-meta[data-ip-for="203.0.113.7"]');
	await expect(meta.locator("img.ip-enrichment-flag")).toBeVisible();
	const gaps = await meta.evaluate((node) => {
		const token = parseFloat(getComputedStyle(node).getPropertyValue("--space-1")) * parseFloat(getComputedStyle(document.documentElement).fontSize);
		const range = document.createRange();
		const edges = (target) => { range.selectNode(target); const box = range.getBoundingClientRect(); return { left: box.left, right: box.right }; };
		const flag = edges(node.querySelector("img"));
		const country = edges(node.querySelector("img").nextSibling);
		const separator = edges(node.childNodes[1]);
		return { token, flagToCountry: country.left - flag.right, countryToSeparator: separator.left - country.right };
	});
	expect(gaps.flagToCountry).toBeCloseTo(gaps.token, 0);
	expect(gaps.countryToSeparator).toBeCloseTo(gaps.token, 0);
});

test("the Activity table has six labelled columns and each hydrated row shows its source IP exactly once", async ({ page, request }) => {
	await openActivity(page, request);
	const table = activity(page).locator("table");
	await expect(table.locator("caption")).toHaveText("Audit log");
	await expect(table.locator("thead th")).toHaveText(["Time", "Actor", "Source IP", "Action", "Target", "Result"]);
	for (const row of ROWS) {
		const cells = rowOf(page, row.target).locator("td");
		await expect(cells).toHaveCount(6);
		if (!row.ip) {
			await expect(cells.nth(2)).toHaveText("–");
			continue;
		}
		const text = await cells.nth(2).innerText();
		expect(text.split(row.ip).length - 1, `${row.ip} in its source cell`).toBe(1);
		expect((await rowOf(page, row.target).innerText()).split(row.ip).length - 1, `${row.ip} in its row`).toBe(1);
	}
});

test("the time cell keeps the recorded microseconds and shows a localized date and clock", async ({ page, request }) => {
	await openActivity(page, request);
	const time = rowOf(page, ROWS[0].target).locator("td.audit-time time.local-time");
	await expect(time).toHaveAttribute("datetime", `${RECORDED}Z`);
	// The suite runs as de-DE in UTC, so the localized text replaces the ISO fallback.
	await expect(time).toContainText("30.11.2026");
	await expect(time).toContainText("08:15");
	await expect(time).not.toContainText("2026-11-30");
});

test("actors stay on one line and action names sit beside their raw code", async ({ page, request }) => {
	await openActivity(page, request);
	const actor = rowOf(page, ROWS[0].target).locator("td.audit-actor");
	await expect(actor).toHaveText("admin");
	const lines = await actor.evaluate((cell) => {
		const range = document.createRange();
		range.selectNodeContents(cell);
		return new Set([...range.getClientRects()].filter((rect) => rect.width > 0).map((rect) => Math.round(rect.top))).size;
	});
	expect(lines).toBe(1);
	const known = rowOf(page, ROWS[0].target).locator("td.audit-action");
	await expect(known).toContainText("Sign in");
	await expect(known.locator("code.audit-code")).toHaveText("login");
	const unknown = rowOf(page, ROWS[2].target).locator("td.audit-action");
	await expect(unknown).toHaveText("x.custom.unknown");
	await expect(unknown.locator("code.audit-code")).toHaveText("x.custom.unknown");
});

test("result badges carry their tone and a known refusal reason is explained", async ({ page, request }) => {
	await openActivity(page, request);
	const badge = (index) => rowOf(page, ROWS[index].target).locator("td.audit-result span.ui-status");
	await expect(badge(0)).toHaveClass(/\bui-status-success\b/);
	await expect(badge(1)).toHaveClass(/\bui-status-danger\b/);
	await expect(badge(3)).toHaveClass(/\bui-status-danger\b/);
	await expect(badge(4)).toHaveClass(/\bui-status-neutral\b/);
	await expect(badge(4)).toHaveText("Unknown");
	await expect(rowOf(page, ROWS[4].target).locator("td.audit-result code.audit-code")).toHaveText("odd-outcome");
	const refused = rowOf(page, ROWS[1].target).locator("td.audit-result");
	await expect(refused.locator(".audit-reason")).toHaveText("A domain can only be removed together with all of its mailboxes and aliases in the same change set.");
	await expect(refused.locator("code.audit-code")).toHaveText("domain_has_dependents");
	const unexplained = rowOf(page, ROWS[2].target).locator("td.audit-result");
	await expect(unexplained.locator(".audit-reason")).toHaveCount(0);
	await expect(unexplained.locator("code.audit-code")).toHaveText("some_unknown_reason");
});

for (const width of [1440, 320]) {
	test(`at ${width} px the page does not scroll sideways, the table region does and no cell is clipped`, async ({ page, request }) => {
		await page.setViewportSize({ width, height: 900 });
		await openActivity(page, request);
		expect(await overflowsHorizontally(page)).toBe(false);
		const wrap = activity(page).locator(".table-wrap");
		expect(await wrap.evaluate((node) => getComputedStyle(node).overflowX)).toMatch(/^(auto|scroll)$/);
		await wrap.evaluate((node) => { node.scrollLeft = node.scrollWidth; });
		await expect(activity(page).locator("thead th").last()).toBeInViewport();
		const clipped = await activity(page).locator("tr.audit-row td").evaluateAll((cells) => cells
			.filter((cell) => cell.scrollWidth > cell.clientWidth + 1 || cell.scrollHeight > cell.clientHeight + 1)
			.map((cell) => `${cell.className}: ${cell.textContent.trim().slice(0, 40)}`));
		expect(clipped).toEqual([]);
		const { lines } = await layoutIssues(page, { root: "main", label: `Activity ${width}px` });
		expect(lines).toEqual([]);
	});
}

test("the table region is reachable by keyboard and the panel passes axe", async ({ page, request }) => {
	await openActivity(page, request);
	const wrap = activity(page).locator(".table-wrap");
	await page.getByRole("tab", { name: "Activity" }).focus();
	let reached = false;
	for (let step = 0; step < 40 && !reached; step += 1) {
		await page.keyboard.press("Tab");
		reached = await wrap.evaluate((node) => node === document.activeElement);
	}
	expect(reached, "Tab reaches the Activity table region").toBe(true);
	const results = await new AxeBuilder({ page }).include("#admin-activity-pane").withTags(AXE_TAGS).analyze();
	expect(results.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`)).toEqual([]);
});
