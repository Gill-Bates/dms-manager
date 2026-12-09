//
// tests/layout/browser/mail-server-settings.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The "Mail server settings" page against the simulated adapter (dms-parameter 18.2; Requirements 2.10, 3.5, 3.10,
// 5.1 to 5.6, 14.10): staging through the shared use cases, the Changes review with its interruption and its one
// confirmation, the operator's recreate step, 64-bit size limits as decimal text, and refusals that carry the REST code.
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "./fixtures.mjs";
import { CONTROL_URL, layoutIssues, overflowsHorizontally, resetTheme, settled, unsafeHeaders, visit } from "./support.mjs";

test.use({ viewport: { width: 1280, height: 900 } });
test.use({ pristine: true });

const SCENARIO_TIMEOUT_MS = 90_000;
const PAGE = "/ui/system/mail-server";
const MESSAGE_LIMIT = "mail.message_size_limit";
const MAILBOX_LIMIT = "mail.mailbox_size_limit";
const MESSAGE_DEFAULT = "10240000";
const INT64_MAX = "9223372036854775807";
const INT64_OVER = "9223372036854775808";
const RECREATE_COMMAND = "docker compose up -d --force-recreate mailserver";
const BADGE = "#pending-changes .notification-badge";
const STAGED_TEXT = "change staged.";
const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
// An environment variable name of the mail server is an upper-case word with an underscore; the page never shows one.
const ENV_NAME = /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/;
const DMS_REPRESENTATION = /__FILE|file:start|managed\/start|write-start-settings/;

const domOf = (key) => key.replaceAll(".", "-");
const section = (page, key) => page.locator(`#setting-${domOf(key)}`);
const stateOf = (page, key, state) => section(page, key).locator(`dd[data-state-of="${state}"]`);
/** The option area (one form per topic group) that holds the control of a setting. */
const areaOf = (page, key) => page.locator("form.settings-area").filter({ has: page.locator(`[name="${key}"]`) });
const successToast = (page) => page.locator("[data-toast-status] .ui-notification-success");

test.afterEach(async ({ request }) => {
	await request.post(`${CONTROL_URL}/external/start-write?mode=release`);
});

const isPost = (suffix) => (response) => response.url().endsWith(`${PAGE}/${suffix}`) && response.request().method() === "POST";
const isAreaPost = (response) => response.url().includes(`${PAGE}/groups/`) && response.request().method() === "POST";
const isAreaRequest = (request) => request.url().includes(`${PAGE}/groups/`) && request.method() === "POST";

/** Submits the area form that holds one setting; `raw` turns the browser's own validation off to reach the server's refusal. */
async function stage(page, key, value, { raw = false } = {}) {
	const form = areaOf(page, key);
	if (raw) await form.evaluate((element) => { element.noValidate = true; });
	await form.locator(`input[name="${key}"]`).fill(value);
	const answered = page.waitForResponse(isAreaPost);
	await form.getByRole("button", { name: "Stage changes" }).click();
	return answered;
}

async function expectStaged(page, key, text) {
	await expect(successToast(page).filter({ hasText: STAGED_TEXT }).last()).toBeVisible();
	await expect(stateOf(page, key, "staged")).toContainText(text);
	await expect(section(page, key).locator("[data-already-staged]")).toBeVisible();
}

/** Review in the Changes view; a start setting is no plain plan, so the plan and its one confirmation are shown first. */
async function reviewPlan(page) {
	await visit(page, "/ui/changes");
	await page.getByRole("button", { name: "Review and apply" }).first().click();
	const review = page.locator("#changes-review");
	await expect(review.locator("#review-title")).toHaveText("Ready to apply");
	return review;
}

/** A written start setting is no verified change: the toast says it is saved, and the result box stays with the operator step. */
async function expectApplied(page) {
	await expect(successToast(page).filter({ hasText: /not effective until you recreate/ }).last()).toBeVisible();
	const result = page.locator("#changes-results section[id^='changes-result-']").first();
	await expect(result.locator(".ui-notification-title", { hasText: "Saved, not effective until the recreate" })).toBeVisible();
	await expect(result.locator("code")).toHaveText(RECREATE_COMMAND);
	await expect(page.locator("#changes-results")).not.toContainText(/applied and (checked|verified)|Every change was applied/);
	await expect(page.locator("#changes-cart")).toContainText("Nothing staged");
	await settled(page);
}

/** The plan of a start setting also asks for the explicit risk confirmation while no verified backup exists. */
async function confirmAndApply(page, review) {
	await review.getByRole("checkbox", { name: /I accept the risk/ }).check();
	await review.getByRole("button", { name: /^Apply \d+ change/ }).click();
	await expectApplied(page);
}

async function applyStaged(page) {
	await confirmAndApply(page, await reviewPlan(page));
}

/** The shared contract of a refusal over REST: the code of the error body. */
async function restRefusalCode(page, change) {
	const headers = await unsafeHeaders(page.context());
	const created = await page.request.post("/api/v1/change-sets", { headers });
	expect(created.ok(), `opening a change set: ${created.status()}`).toBe(true);
	const { id } = await created.json();
	// The body is sent as text: a JavaScript number would round a 64-bit value before it leaves the test.
	const answered = await page.request.post(`/api/v1/change-sets/${id}/changes`, {
		headers: { ...headers, "Content-Type": "application/json" },
		data: change,
	});
	expect(answered.status()).toBe(422);
	return (await answered.json()).code;
}

test("a staged size limit goes through the Changes plan with its interruption and one confirmation", async ({ page, allow }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	// Applying without the confirmation is refused by design; the refusal is part of the check.
	allow.status(422, "/confirm");
	await visit(page, PAGE);
	await expect(stateOf(page, MESSAGE_LIMIT, "source")).toContainText("Never set");
	await expect(stateOf(page, MESSAGE_LIMIT, "default")).toHaveText(MESSAGE_DEFAULT);
	const answered = await stage(page, MESSAGE_LIMIT, "20480000");
	expect(answered.status()).toBe(200);
	await expectStaged(page, MESSAGE_LIMIT, "20480000");
	await expect(page.locator(BADGE)).toHaveText("1");
	// Staging changes nothing in the mail server: the written state is still what it was.
	await expect(stateOf(page, MESSAGE_LIMIT, "written")).not.toContainText("20480000");

	const review = await reviewPlan(page);
	await expect(review.locator("dt", { hasText: "Interruption" }).locator("xpath=following-sibling::dd[1]")).toHaveText("Expected");
	await expect(review.locator("form#apply-confirm")).toBeVisible();
	// Nothing is applied before the confirmation.
	await expect(page.locator("#changes-results section[id^='changes-result-']")).toHaveCount(0);
	await expect(page.locator(BADGE)).toHaveText("1");
	const refused = page.waitForResponse((response) => response.url().endsWith("/confirm") && response.request().method() === "POST");
	await review.getByRole("button", { name: "Apply 1 change" }).click();
	expect((await refused).status()).toBe(422);
	await expect(page.locator("[data-toast-alert] .ui-notification-error")).toBeVisible();
	await expect(page.locator("#changes-results section[id^='changes-result-']")).toHaveCount(0);
	await expect(page.locator(BADGE)).toHaveText("1");
	await confirmAndApply(page, review);
	await expect(page.locator(BADGE)).toHaveCount(0);
});

test("a written value waits for the operator's recreate; the page says so and never offers a restart", async ({ page }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await visit(page, PAGE);
	await stage(page, MESSAGE_LIMIT, "20480000");
	await expectStaged(page, MESSAGE_LIMIT, "20480000");
	await applyStaged(page);
	await visit(page, PAGE);
	await expect(stateOf(page, MESSAGE_LIMIT, "saved")).toContainText("20480000");
	await expect(stateOf(page, MESSAGE_LIMIT, "written")).toContainText("20480000");
	// What the mail server runs with is a separate statement: it still shows the old value.
	await expect(stateOf(page, MESSAGE_LIMIT, "running")).not.toContainText("20480000");
	await expect(stateOf(page, MESSAGE_LIMIT, "source")).toContainText("Changed from the default");
	await expect(stateOf(page, MESSAGE_LIMIT, "adoption")).toHaveAttribute("data-adoption", "recreate_pending");
	await expect(stateOf(page, MESSAGE_LIMIT, "adoption")).toContainText("Recreate pending");

	const step = page.locator("#operator-step");
	await expect(step.locator("[data-recreate-command]")).toHaveText(RECREATE_COMMAND);
	await expect(step.locator("[data-working-directory]")).toHaveText("docker/");
	await expect(step).toContainText("A restart is not enough");
	// A restart is named only as what does not apply a start setting; the one command shown is the recreate.
	await expect(step.locator("code")).toHaveText(["docker/", RECREATE_COMMAND]);
	await expect(step.locator("[data-operator-note]")).toContainText("A restart (docker compose restart) does not apply start settings consistently");
	const restartMentions = await page.locator("#view-body").evaluate((element) => element.textContent.match(/[^.]*docker compose restart[^.]*\./gi) ?? []);
	for (const sentence of restartMentions) expect(sentence).toMatch(/does not apply/);
	await expect(page.locator('[data-state-of="adoption"][data-adoption="effective"]')).toHaveCount(0);
	await expect(page.locator('dd[data-state-of="adoption"]', { hasText: "Effective" })).toHaveCount(0);

	const reported = page.waitForResponse(isPost("report-recreated"));
	await page.getByRole("button", { name: "I recreated the mail server" }).click();
	expect((await reported).status()).toBe(200);
	await expect(successToast(page).filter({ hasText: "not proven" }).last()).toBeVisible();
	await expect(page.locator("#reported-recreate")).toContainText("not proven");
	// A report is a statement of the operator: it changes no state and shows nothing as effective.
	await expect(stateOf(page, MESSAGE_LIMIT, "adoption")).toHaveAttribute("data-adoption", "recreate_pending");
	await expect(stateOf(page, MESSAGE_LIMIT, "running")).not.toContainText("20480000");
	await expect(page.locator('[data-state-of="adoption"][data-adoption="effective"]')).toHaveCount(0);
	await expect(page.locator('dd[data-state-of="adoption"]', { hasText: "Effective" })).toHaveCount(0);
});

test("while a start write runs the page offers no recreate command and no report", async ({ page, context }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await visit(page, PAGE);
	await stage(page, MESSAGE_LIMIT, "20480000");
	await expectStaged(page, MESSAGE_LIMIT, "20480000");
	const review = await reviewPlan(page);
	expect((await page.request.post(`${CONTROL_URL}/external/start-write?mode=hold`)).ok()).toBe(true);
	const confirmed = page.waitForRequest((request) => request.url().includes("/confirm") && request.method() === "POST");
	await review.getByRole("checkbox", { name: /I accept the risk/ }).check();
	await review.getByRole("button", { name: "Apply 1 change" }).click();
	await confirmed;

	const watcher = await context.newPage();
	await visit(watcher, PAGE);
	// The write is registered once the apply holds its lock; the page shows it as soon as it is.
	await expect.poll(async () => {
		await visit(watcher, PAGE);
		return watcher.locator("#write-running[data-writing='true']").count();
	}).toBe(1);
	await expect(watcher.locator("#operator-step")).toHaveCount(0);
	await expect(watcher.locator("[data-recreate-command]")).toHaveCount(0);
	await expect(watcher.getByRole("button", { name: "I recreated the mail server" })).toHaveCount(0);
	await expect(watcher.locator("#view-body")).not.toContainText("docker compose");

	expect((await page.request.post(`${CONTROL_URL}/external/start-write?mode=release`)).ok()).toBe(true);
	await expectApplied(page);
	await visit(watcher, PAGE);
	await expect(watcher.locator("#write-running")).toHaveCount(0);
	await expect(watcher.locator("[data-recreate-command]")).toHaveText(RECREATE_COMMAND);
	await settled(watcher);
	await watcher.close();
});

test("the rows come from the registry and the page shows no mail server representation", async ({ page }) => {
	const answer = await page.request.get("/api/v1/mail-server/settings");
	expect(answer.ok()).toBe(true);
	const groups = (await answer.json()).groups;
	const expected = groups.flatMap((group) => group.settings.map((setting) => setting.key)).sort();
	expect(expected).toContain(MESSAGE_LIMIT);
	await visit(page, PAGE);
	const shown = await page.locator("[data-setting-key]").evaluateAll((nodes) => nodes.map((node) => node.dataset.settingKey).sort());
	expect(shown).toEqual(expected);
	// Every attribute and every text of the page: no variable name, file format or operation of the mail server.
	const html = await page.locator("html").evaluate((element) => element.outerHTML);
	expect(html).not.toMatch(ENV_NAME);
	expect(html).not.toMatch(DMS_REPRESENTATION);
});

const REFUSALS = [
	{ label: "above the maximum", value: INT64_OVER, json: INT64_OVER },
	{ label: "negative", value: "-1", json: "-1" },
	{ label: "hexadecimal", value: "0x10", json: '"0x10"' },
	{ label: "empty", value: "", json: '""' },
];

for (const { label, value, json } of REFUSALS) {
	test(`a size limit ${label} is refused with the code the REST API answers`, async ({ page, allow }) => {
		allow.status(422, `${PAGE}/groups/`);
		allow.status(422, "/api/v1/change-sets/");
		await visit(page, PAGE);
		const answered = await stage(page, MESSAGE_LIMIT, value, { raw: true });
		expect(answered.status()).toBe(422);
		const code = answered.headers()["x-error-code"];
		expect(code).toBeTruthy();
		const toast = page.locator("[data-toast-alert] .ui-notification-error");
		await expect(toast).toBeVisible();
		await expect(stateOf(page, MESSAGE_LIMIT, "staged")).toHaveCount(0);
		await expect(page.locator(BADGE)).toHaveCount(0);
		expect(await restRefusalCode(page, `{"key":"${MESSAGE_LIMIT}","value":${json}}`)).toBe(code);
	});
}

test("a reset of a setting that already uses the default is refused with the REST code", async ({ page, allow }) => {
	allow.status(422, `${PAGE}/reset`);
	allow.status(422, "/api/v1/change-sets/");
	await visit(page, PAGE);
	// The page offers no reset where it can change nothing; the request is sent directly.
	await expect(page.locator(`#reset-${domOf(MESSAGE_LIMIT)}`)).toHaveCount(0);
	const headers = await unsafeHeaders(page.context());
	const answered = await page.request.post(`${PAGE}/reset`, { headers, form: { key: MESSAGE_LIMIT } });
	expect(answered.status()).toBe(422);
	const code = answered.headers()["x-error-code"];
	expect(code).toBe("unchanged");
	expect(await restRefusalCode(page, `{"key":"${MESSAGE_LIMIT}","reset_to_default":true}`)).toBe(code);
});

test("size limits travel as decimal text: the maximum is kept exactly and nothing above it is accepted", async ({ page, allow }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	allow.status(422, `${PAGE}/groups/`);
	await visit(page, PAGE);
	await test.step("the browser blocks what is not a whole number before any request", async () => {
		const input = areaOf(page, MESSAGE_LIMIT).locator(`input[name="${MESSAGE_LIMIT}"]`);
		await expect(input).toHaveAttribute("inputmode", "numeric");
		for (const text of ["-1", "0x10", "1e3", "12.5", " "]) {
			await input.fill(text);
			expect(await input.evaluate((element) => element.validity.valid), `"${text}" is accepted by the form`).toBe(false);
		}
		await input.fill("");
		expect(await input.evaluate((element) => element.validity.valueMissing)).toBe(true);
	});
	await test.step("a number longer than the setting allows is refused by the application", async () => {
		const answered = await stage(page, MESSAGE_LIMIT, "9".repeat(65), { raw: true });
		expect(answered.status()).toBe(422);
		expect(await answered.headerValue("x-error-code")).toBe("invalid_value");
		await expect(page.locator("[data-toast-alert] .ui-notification-error")).toBeVisible();
		// The refused text stays in the field; a fresh page keeps it out of the next submit of the same area.
		await visit(page, PAGE);
	});
	await test.step("the maximum is staged and shown digit for digit", async () => {
		const sent = page.waitForRequest(isAreaRequest);
		const answered = await stage(page, MAILBOX_LIMIT, INT64_MAX);
		// The request carries the decimal text; a JavaScript number would read ...5808.
		expect(new URLSearchParams((await sent).postData() ?? "").get(MAILBOX_LIMIT)).toBe(INT64_MAX);
		expect(answered.status()).toBe(200);
		await expectStaged(page, MAILBOX_LIMIT, INT64_MAX);
	});
	await test.step("leading zeros are the same number", async () => {
		const answered = await stage(page, MESSAGE_LIMIT, "0007", { raw: true });
		expect(answered.status()).toBe(200);
		await expectStaged(page, MESSAGE_LIMIT, "7");
		await expect(stateOf(page, MESSAGE_LIMIT, "staged")).not.toContainText("0007");
	});
});

test("a staged reset to the DMS default goes through review and leaves the setting at its default", async ({ page }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS * 2);
	await visit(page, PAGE);
	await stage(page, MESSAGE_LIMIT, "20480000");
	await expectStaged(page, MESSAGE_LIMIT, "20480000");
	await applyStaged(page);
	await visit(page, PAGE);
	const reset = page.locator(`#reset-${domOf(MESSAGE_LIMIT)}`);
	await expect(reset).toHaveAccessibleName("Reset to DMS default");
	const answered = page.waitForResponse(isPost("reset"));
	await reset.click();
	expect((await answered).status()).toBe(200);
	await expect(successToast(page).filter({ hasText: /Reset of .* to the DMS default/ }).last()).toBeVisible();
	await expect(stateOf(page, MESSAGE_LIMIT, "staged")).toContainText("Reset to the DMS default");
	// A second change of the same setting waits until this one is applied or discarded.
	await expect(page.locator(`input[name="${MESSAGE_LIMIT}"]`)).toHaveCount(0);
	await expect(reset).toHaveCount(0);
	const review = await reviewPlan(page);
	await expect(review.locator("dt", { hasText: "Interruption" }).locator("xpath=following-sibling::dd[1]")).toHaveText("Expected");
	await confirmAndApply(page, review);
	await visit(page, PAGE);
	await expect(stateOf(page, MESSAGE_LIMIT, "written")).not.toContainText("20480000");
	await expect(stateOf(page, MESSAGE_LIMIT, "source")).not.toContainText("Changed from the default");
	await expect(stateOf(page, MESSAGE_LIMIT, "adoption")).toHaveAttribute("data-adoption", /^(recreate_pending|applied_unverified|effective)$/);
	await expect(page.locator(`#reset-${domOf(MESSAGE_LIMIT)}`)).toHaveCount(0);
});

test("a boolean start setting is a switch whose staged value is exact text", async ({ page }) => {
	await visit(page, PAGE);
	const toggle = section(page, "spam.greylisting.enabled").getByRole("switch");
	await expect(toggle).toBeVisible();
	const checked = await toggle.isChecked();
	await toggle.focus();
	await page.keyboard.press("Space");
	await expect(toggle).toBeChecked({ checked: !checked });
	const sent = page.waitForRequest(isAreaRequest);
	await areaOf(page, "spam.greylisting.enabled").getByRole("button", { name: "Stage changes" }).click();
	const values = new URLSearchParams((await sent).postData() ?? "").getAll("spam.greylisting.enabled");
	expect(values.at(-1)).toBe(checked ? "false" : "true");
	await expectStaged(page, "spam.greylisting.enabled", checked ? "Disabled" : "Enabled");
});

test("the page has no axe violation and stays readable at 320 px in both themes", async ({ page }) => {
	await visit(page, PAGE);
	const results = await new AxeBuilder({ page }).withTags(AXE_TAGS).analyze();
	expect(results.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`)).toEqual([]);
	await page.setViewportSize({ width: 320, height: 800 });
	try {
		for (const theme of ["light", "dark"]) {
			const saved = await page.request.put("/api/v1/me/theme", { headers: await unsafeHeaders(page.context()), data: { theme } });
			expect(saved.ok()).toBe(true);
			await visit(page, PAGE);
			await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
			const issues = await layoutIssues(page, { label: `Mail server settings (320 px, ${theme})` });
			expect(issues.lines, issues.lines.join("\n")).toEqual([]);
		}
	} finally {
		await resetTheme(page);
	}
});

const TOLERANCE = 1;
/** Per option area (one per topic group): its tiles, its Stage changes buttons and its tile grid. */
const areaBoxes = (page) => page.locator(".mail-server-group").evaluateAll((groups) => groups.map((group) => {
	const measure = (node) => {
		const { left, top, width, height, right } = node.getBoundingClientRect();
		return { left, top, width, height, right };
	};
	const grid = group.querySelector(".tile-grid");
	return {
		forms: group.querySelectorAll("form.settings-area").length,
		buttons: [...group.querySelectorAll("button")].filter((button) => button.textContent.trim().endsWith("Stage changes")).map(measure),
		tiles: grid ? [...grid.children].map(measure) : [],
		grid: grid ? measure(grid) : null,
	};
}));
/** Rows of tiles: boxes whose tops differ by less than the tolerance share a row. */
function rowsOf(boxes) {
	const rows = [];
	for (const item of boxes) {
		const row = rows.find((candidate) => Math.abs(candidate[0].top - item.top) < TOLERANCE);
		if (row) row.push(item);
		else rows.push([item]);
	}
	return rows;
}
test("each topic group is one option area: two tiles per row of equal height and one Stage changes button at the right end", async ({ page }) => {
	await visit(page, PAGE);
	await expect(page.locator(".mail-server-group h2").first()).toBeVisible();
	const areas = await areaBoxes(page);
	expect(areas.length).toBeGreaterThanOrEqual(3);
	for (const area of areas) {
		expect(area.forms).toBe(1);
		expect(area.buttons).toHaveLength(1);
		const rows = rowsOf(area.tiles);
		for (const row of rows) {
			expect(row.length).toBeLessThanOrEqual(2);
			for (const tile of row) expect(Math.abs(tile.height - row[0].height), "tiles of one row differ in height").toBeLessThan(TOLERANCE);
			if (row.length === 2) {
				expect(row[1].left).toBeGreaterThan(row[0].right - TOLERANCE);
				expect(Math.abs(row[0].width - row[1].width)).toBeLessThan(TOLERANCE);
			}
		}
		if (area.tiles.length >= 2) expect(rows[0], "the first row holds two tiles").toHaveLength(2);
		expect(Math.abs(area.buttons[0].right - area.grid.right)).toBeLessThan(TOLERANCE);
		expect(area.buttons[0].top).toBeGreaterThan(Math.max(...area.tiles.map((tile) => tile.top)));
	}
	// Every setting is a tile of its topic's area.
	const outside = await page.locator(".mail-server-setting").evaluateAll((nodes) => nodes.filter((node) => !node.closest(".mail-server-group .tile-grid")).length);
	expect(outside).toBe(0);
});
test("an area stages only the changed settings in one submit and an unchanged form stages nothing", async ({ page }) => {
	test.setTimeout(SCENARIO_TIMEOUT_MS);
	await visit(page, PAGE);
	const area = areaOf(page, MESSAGE_LIMIT);
	await expect(areaOf(page, MAILBOX_LIMIT)).toHaveCount(1);
	await test.step("an unchanged form answers that there is nothing to stage", async () => {
		const answered = page.waitForResponse(isAreaPost);
		await area.getByRole("button", { name: "Stage changes" }).click();
		expect((await answered).status()).toBe(200);
		await expect(page.locator("[data-toast-status]").filter({ hasText: "No changes to stage." }).last()).toBeVisible();
		await expect(page.locator(BADGE)).toHaveCount(0);
	});
	await test.step("two changed settings go in one request and one notice", async () => {
		await area.locator(`input[name="${MESSAGE_LIMIT}"]`).fill("20480000");
		await area.locator(`input[name="${MAILBOX_LIMIT}"]`).fill("1048576");
		const answered = page.waitForResponse(isAreaPost);
		await area.getByRole("button", { name: "Stage changes" }).click();
		expect((await answered).status()).toBe(200);
		await expect(successToast(page).filter({ hasText: "2 changes staged." }).last()).toBeVisible();
		await expect(stateOf(page, MESSAGE_LIMIT, "staged")).toContainText("20480000");
		await expect(stateOf(page, MAILBOX_LIMIT, "staged")).toContainText("1048576");
		await expect(page.locator(BADGE)).toHaveText("2");
	});
});
for (const width of [375, 320]) {
	test(`the tiles stack in one column at ${width} px, the Stage changes button spans the area and nothing runs out of the page`, async ({ page }) => {
		await page.setViewportSize({ width, height: 800 });
		await visit(page, PAGE);
		await expect(page.locator(".mail-server-group h2").first()).toBeVisible();
		// The longest value a size limit can hold is part of the tile.
		await stage(page, MAILBOX_LIMIT, INT64_MAX);
		await expectStaged(page, MAILBOX_LIMIT, INT64_MAX);
		const areas = await areaBoxes(page);
		for (const area of areas) {
			expect(area.buttons).toHaveLength(1);
			for (const row of rowsOf(area.tiles)) expect(row).toHaveLength(1);
			for (const tile of area.tiles) {
				expect(tile.left).toBeGreaterThanOrEqual(0);
				expect(tile.right).toBeLessThanOrEqual(width + TOLERANCE);
			}
			expect(Math.abs(area.buttons[0].left - area.grid.left)).toBeLessThan(TOLERANCE);
			expect(Math.abs(area.buttons[0].right - area.grid.right)).toBeLessThan(TOLERANCE);
		}
		expect(await overflowsHorizontally(page)).toBe(false);
		const clipped = await page.locator(".mail-server-group").evaluateAll((cards) => cards.flatMap((card) => {
			const frame = card.getBoundingClientRect();
			return [...card.querySelectorAll("dd, code, label, button, input, p, h2, h3")]
				.filter((node) => node.getClientRects().length > 0 && node.getBoundingClientRect().right > frame.right + 1)
				.map((node) => `${node.tagName.toLowerCase()} ${node.textContent.trim().slice(0, 40)}`);
		}));
		expect(clipped).toEqual([]);
	});
}
