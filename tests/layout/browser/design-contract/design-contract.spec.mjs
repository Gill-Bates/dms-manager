//
// tests/layout/browser/design-contract/design-contract.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The component design contract of DESIGN.md (design-contract-v1) in the browser: DMS-DESIGN-001 and DMS-GATE-002. The same shared
// component and variant has to render with the same computed values on every page that uses it and with the values the contract names;
// where the contract names a token, the value also has to follow that custom property (equal values alone do not prove the right
// token). The theme cases run through the public toggle only. Contrast, focus and the loaded font files are in other specs;
// static CSS analysis is in tests/layout. Rule IDs are in the test titles; a failing test names the page, component and value.
// State: read-only pages plus the signed-in user's stored theme and dashboard layout, which reset after each test on the worker's own server.
import { addProbes, auditScales, collectComponents, followsToken, probeElement, removeProbes, resolveTokens } from "./design-measure.mjs";
import { expect, isolatedTest as test } from "../fixtures.mjs";
import { VIEWS, animationsSettled, resetDashboardLayout, resetTheme, setTheme, settled, showOptionalTiles, visit } from "../support.mjs";

test.use({ viewport: { width: 1440, height: 900 } });
// A survey visits 14 pages and opens every dialog; the scenario budget follows that work instead of raising the global timeout.
test.describe.configure({ timeout: 120_000 });
test.afterEach(async ({ page }) => {
	await resetTheme(page);
	await resetDashboardLayout(page);
});

const SANS = "IBM Plex Sans";
const MONO = "JetBrains Mono";
// Sub-pixel layout rounding; the contract values are whole pixels or ratios of whole pixels.
const TOLERANCE_PX = 0.06;
// Component heights are compared on a phone and a desktop width (DMS-GATE-002).
const SIZE_WIDTHS = [320, 1280];
const PAGES = [...VIEWS.map(([, href]) => href), "/ui/mailboxes/new"];

// The literal values of DESIGN.md sections 3.2 to 3.4 (px, unitless ratios, weights); the resolved tokens have to equal them.
const CONTRACT = {
	"--font-size-page-title": 28, "--font-size-section-title": 20, "--font-size-card-title": 16, "--font-size-body": 16,
	"--font-size-label": 14, "--font-size-meta": 14, "--font-size-caption": 13, "--font-size-badge": 11.2, "--font-size-kpi": 32,
	"--space-1": 4, "--space-2": 8, "--space-3": 12, "--space-4": 16, "--space-5": 24, "--space-6": 32, "--space-7": 48,
	"--control-height-compact": 36, "--control-height": 44, "--control-height-large": 48, "--target-min": 44,
};
const RADII = { "--radius-sm": "6px", "--radius-md": "8px", "--radius-lg": "12px", "--radius-pill": "999px" };
const RAW = {
	"--font-weight-regular": "400", "--font-weight-medium": "500", "--font-weight-semibold": "600", "--font-weight-bold": "700",
	"--line-height-body": "1.5", "--line-height-heading": "1.25", "--line-height-tight": "1.4",
};
const TOKEN_KINDS = {
	...Object.fromEntries(Object.keys(CONTRACT).map((name) => [name, "length"])),
	...Object.fromEntries(Object.keys(RADII).map((name) => [name, "radius"])),
	...Object.fromEntries(Object.keys(RAW).map((name) => [name, "raw"])),
	"--card-padding": "length", "--card-padding-compact": "length", "--grid-gap": "length",
	"--shadow-panel": "shadow", "--shadow-overlay": "shadow", "--shadow-control": "shadow", "--shadow-badge": "shadow",
};
// Typography roles of DESIGN.md 3.2: size px, weight, line-height ratio. KPI line height 1.1 is the table value.
const ROLES = [
	{ name: "page title", selector: "main#main-content h1", size: 28, weight: "600", ratio: 1.25 },
	{ name: "section title", selector: "main#main-content h2:not(.ui-metric-label)", size: 20, weight: "600", ratio: 1.25 },
	{ name: "card title", selector: ".ui-card-title", size: 16, weight: "600", ratio: 1.25 },
	{ name: "body (table cell)", selector: ".ui-table td:not(.u-mono)", size: 16, weight: "400", ratio: 1.5 },
	{ name: "label (table header)", selector: ".ui-table th[scope=col]", size: 14, weight: "600", ratio: 1.4 },
	{ name: "label (field)", selector: ".ui-field label", size: 14, weight: "600", ratio: 1.4 },
	{ name: "label (metric)", selector: ".ui-metric-label", size: 14, weight: "600", ratio: 1.4 },
	// No non-hero metric note is rendered since the queue figures became hero cards; only the hero role below applies.
	{ name: "meta (hero note, whole-pixel line)", selector: ".ui-card-hero .ui-metric-note", size: 14, weight: "400", ratio: 1.5 },
	{ name: "meta (field help)", selector: ".ui-field small.text-muted", size: 14, weight: "400", ratio: 1.4 },
	{ name: "KPI value", selector: ".ui-metric-value:not(.ui-metric-state .ui-metric-value)", size: 32, weight: "600", ratio: 1.1 },
	{ name: "metric state", selector: ".ui-metric-state .ui-metric-value", size: 20, weight: "600", ratio: 1.25 },
];
// `form-panel` is a bare form wrapper without a frame (components.css), so it is not a frame member; see the handoff finding on DESIGN.md 5.2.
const FRAME_MEMBERS = ["overview-card", "tile", "queue-figure", "panel", "table-wrap", "chart-panel"];
const CARD_SELECTOR = [".ui-card", ...FRAME_MEMBERS.map((name) => `.${name}`)].join(", ");
const TONES = ["success", "warning", "danger", "info", "neutral"];
// The notification tone `error` takes the danger tokens (DMS-NOTE-001, tokens.css names no `-error` colour).
const NOTIFICATION_TONES = { info: "info", success: "success", warning: "warning", error: "danger" };

/** Collects findings keyed by rule, page and value so a defect on twelve pages is one line with a page count. */
function findingsLog() {
	const lines = new Map();
	return {
		add(rule, subject, detail, page) {
			const key = `${rule} ${subject}: ${detail}`;
			if (!lines.has(key)) lines.set(key, new Set());
			lines.get(key).add(page);
		},
		list: () => [...lines].map(([line, pages]) => `${line} (${pages.size} ${pages.size === 1 ? "page" : "pages"}: ${[...pages].slice(0, 4).join(", ")})`),
	};
}

/** Visits the pages and returns the measured elements per group as rows tagged with their page; dialogs and optional tiles are opened on request. */
async function survey(page, groups, { dialogs = false, tiles = false, pages = PAGES, onView } = {}) {
	const rows = Object.fromEntries(Object.keys(groups).map((key) => [key, []]));
	const take = async (where) => {
		const measured = await page.evaluate(collectComponents, groups);
		for (const [key, items] of Object.entries(measured)) rows[key].push(...items.map((item) => ({ ...item, page: where })));
	};
	if (tiles) await showOptionalTiles(page);
	for (const href of pages) {
		await visit(page, href);
		await expect(page.locator("main#main-content")).toBeVisible();
		await page.evaluate(() => document.fonts.ready);
		if (href === "/ui/dashboard") await expect(page.locator(".overview-card").first()).toBeVisible();
		if (href === "/ui/dashboard" && tiles) await expect(page.locator("#dashboard-grid .tile").first()).toBeVisible();
		// Charts finished loading (data-chart-ready or -empty) and no live refresh runs before the geometry is measured.
		await settled(page);
		await animationsSettled(page);
		await take(href);
		await onView?.(href);
		if (!dialogs) continue;
		const openers = page.locator("[data-dialog-open]:visible");
		// A list page repeats one opener per row for the same dialog; one opening per dialog id measures every dialog and keeps the run bounded.
		const opened = new Set();
		for (let index = 0; index < (await openers.count()); index += 1) {
			const opener = openers.nth(index);
			const id = await opener.getAttribute("data-dialog-open");
			if (opened.has(id)) continue;
			opened.add(id);
			await opener.click();
			const dialog = page.locator(`dialog[id="${id}"]`);
			await expect(dialog).toBeVisible();
			await animationsSettled(page);
			await take(`${href}#${id}`);
			await onView?.(`${href}#${id}`);
			await page.keyboard.press("Escape");
			await expect(dialog).toBeHidden();
		}
	}
	return rows;
}
const tokensOf = (page, names = TOKEN_KINDS) => page.evaluate(resolveTokens, names);
const near = (actual, expected) => Math.abs(actual - expected) <= TOLERANCE_PX;
const cssClasses = (row) => row.classes.split(/\s+/);
const variantOf = (row, known) => known.filter((name) => cssClasses(row).includes(name)).join("+") || "default";
/** Maps a joined input-group member whose inner corners and start border follow DMS-FORM-004 to the geometry of a stand-alone control; any other deviation stays visible. */
function unjoined(rows) {
	return rows.map((row) => {
		if (!row.joint) return row;
		const full = RADII["--radius-md"];
		const expectedRadius = [row.joint.first ? full : "0px", row.joint.last ? full : "0px", row.joint.last ? full : "0px", row.joint.first ? full : "0px"];
		const expectedBorder = row.borderWidth.map((width, side) => (side === 3 && !row.joint.first ? width + 1 : width));
		const joinedRadius = JSON.stringify(row.radius) === JSON.stringify(expectedRadius);
		const joinedBorder = row.joint.first || row.borderWidth[3] === 0;
		return { ...row, radius: joinedRadius ? Array(4).fill(full) : row.radius, borderWidth: joinedBorder ? expectedBorder : row.borderWidth };
	});
}
const same = (list) => new Set(list.map((value) => JSON.stringify(value))).size <= 1;
// A frame side that carries the accent edge (ui-card-accent) is the inline-start side; every other side keeps the frame width.
const frameSides = (row) => (cssClasses(row).includes("ui-card-accent") ? [0, 1, 2] : [0, 1, 2, 3]);

test("DMS-TOK-001, DMS-TYPE-001, DMS-SPACE-001, DMS-SIZE-003: the tokens resolve to the values of DESIGN.md", async ({ page }) => {
	await page.goto("/ui/dashboard");
	const tokens = await tokensOf(page);
	const wrong = [];
	for (const [name, expected] of Object.entries({ ...CONTRACT, ...RADII, ...RAW })) {
		if (!(tokens[name] === expected || (typeof expected === "number" && near(tokens[name], expected)))) wrong.push(`${name} is ${tokens[name]}, DESIGN.md says ${expected}`);
	}
	// Component tokens alias the shared scale (DMS-TOK-005, 3.3).
	if (tokens["--card-padding"] !== CONTRACT["--space-5"]) wrong.push(`--card-padding is ${tokens["--card-padding"]}, DESIGN.md says --space-5`);
	if (tokens["--card-padding-compact"] !== CONTRACT["--space-4"]) wrong.push(`--card-padding-compact is ${tokens["--card-padding-compact"]}, DESIGN.md says --space-4`);
	if (tokens["--grid-gap"] !== CONTRACT["--space-4"]) wrong.push(`--grid-gap is ${tokens["--grid-gap"]}, DESIGN.md says --space-4`);
	expect(wrong).toEqual([]);
});

test("DMS-TYPE-001, DMS-TYPE-002: every typography role renders its size, weight, line height and family on every page", async ({ page }) => {
	const rows = await survey(page, Object.fromEntries(ROLES.map((role) => [role.name, role.selector])), { tiles: true, dialogs: true });
	const log = findingsLog();
	for (const role of ROLES) {
		await test.step(role.name, () => {
			if (rows[role.name].length === 0) log.add("DMS-TYPE-001", role.name, `no element matches ${role.selector} on any page; the role is not verified`, "all");
			for (const row of rows[role.name]) {
				const subject = `${role.name} (${role.selector})`;
				if (!near(row.size, role.size)) log.add("DMS-TYPE-001", subject, `font-size ${row.size}px, expected ${role.size}px`, row.page);
				if (row.weight !== role.weight) log.add("DMS-TYPE-001", subject, `font-weight ${row.weight}, expected ${role.weight}`, row.page);
				if (row.lineHeight === null || !near(row.lineHeight, role.size * role.ratio)) log.add("DMS-TYPE-001", subject, `line-height ${row.lineHeight}px, expected ${role.size * role.ratio}px (${role.ratio})`, row.page);
				if (row.family !== SANS && !(cssClasses(row).includes("u-mono") && row.family === MONO)) log.add("DMS-TYPE-001", subject, `font family ${row.family}, expected ${SANS}`, row.page);
				if (row.size < 13) log.add("DMS-TYPE-002", subject, `text of ${row.size}px is below the caption size`, row.page);
			}
		});
	}
	expect(log.list()).toEqual([]);
});

for (const width of SIZE_WIDTHS) {
	test(`DMS-BTN-001, DMS-SIZE-001, DMS-DESIGN-001: a button variant has one height, padding, radius and font on every page at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		const surveyed = await survey(page, { button: ".ui-button", icon: ".ui-icon-button" }, { tiles: true, dialogs: true });
		const rows = { button: unjoined(surveyed.button), icon: unjoined(surveyed.icon) };
		const tokens = await tokensOf(page);
		const log = findingsLog();
		const sizeOf = (row) => (cssClasses(row).includes("ui-button-compact") ? "compact" : cssClasses(row).includes("ui-button-large") ? "large" : "default");
		const minimum = { compact: tokens["--control-height-compact"], default: tokens["--control-height"], large: tokens["--control-height-large"] };
		expect(rows.button.length, "no button on any page").toBeGreaterThan(0);
		const bySize = Object.groupBy(rows.button, sizeOf);
		for (const [size, items] of Object.entries(bySize)) {
			for (const row of items) {
				const subject = `button ${size} (${variantOf(row, ["ui-button-primary", "ui-button-secondary", "ui-button-danger", "ui-button-ghost", "ui-button-icon"])})`;
				if (!near(row.minHeight, minimum[size])) log.add("DMS-BTN-001", subject, `min-height ${row.minHeight}px, expected ${minimum[size]}px`, row.page);
				if (row.height < minimum[size] - TOLERANCE_PX) log.add("DMS-BTN-001", subject, `height ${row.height}px below the ${size} height`, row.page);
				if (row.radius.some((corner) => corner !== RADII["--radius-md"])) log.add("DMS-SIZE-003", subject, `radius ${row.radius.join(" ")}, expected ${RADII["--radius-md"]}`, row.page);
				if (!same(row.borderWidth.concat(1))) log.add("DMS-BTN-001", subject, `border width ${row.borderWidth.join(" ")}, expected 1px on every side`, row.page);
			}
			// Padding, font and radius are identical for every emphasis variant of one size (DMS-BTN-001); icon buttons are a size-less shape of their own.
			const shape = items.filter((row) => !cssClasses(row).includes("ui-button-icon"));
			for (const property of ["padding", "size", "weight", "lineHeight", "family"]) {
				const distinct = [...new Set(shape.map((row) => JSON.stringify(row[property])))];
				if (distinct.length > 1) log.add("DMS-BTN-001", `button ${size}`, `${property} differs between emphasis variants or pages: ${distinct.join(" | ")}`, shape[0].page);
			}
		}
		// DMS-BTN-001 (freeze entry 14): one medium weight for every button.
		const weights = new Set(rows.button.map((row) => row.weight));
		if (weights.size !== 1 || !weights.has(tokens["--font-weight-medium"])) log.add("DMS-BTN-001", "button", `font weight ${[...weights].join(", ")}, expected ${tokens["--font-weight-medium"]} (medium)`, "all");
		// Icon buttons: one geometry on every page.
		for (const property of ["height", "radius", "borderWidth"]) {
			const distinct = [...new Set(rows.icon.map((row) => JSON.stringify(row[property])))];
			if (distinct.length > 1) log.add("DMS-BTN-001", "icon button", `${property} differs between pages: ${distinct.join(" | ")}`, rows.icon[0].page);
		}
		expect(log.list()).toEqual([]);
	});
}

for (const width of SIZE_WIDTHS) {
	test(`DMS-FORM-002, DMS-SIZE-001, DMS-SIZE-003: an input or select variant has one height, padding, border and radius on every page at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		const surveyed = await survey(page, { control: ".ui-input:not([type=hidden]), .ui-select, .ui-textarea" }, { dialogs: true });
		const rows = { control: unjoined(surveyed.control) };
		const tokens = await tokensOf(page);
		const log = findingsLog();
		const sizeOf = (row) => (cssClasses(row).some((name) => name.endsWith("-compact")) ? "compact" : cssClasses(row).some((name) => name.endsWith("-large")) ? "large" : "default");
		const minimum = { compact: tokens["--control-height-compact"], default: tokens["--control-height"], large: tokens["--control-height-large"] };
		expect(rows.control.length, "no input or select on any page").toBeGreaterThan(0);
		for (const row of rows.control.filter((item) => item.tag !== "textarea")) {
			const subject = `${row.tag} ${sizeOf(row)}`;
			if (!near(row.minHeight, minimum[sizeOf(row)])) log.add("DMS-FORM-002", subject, `min-height ${row.minHeight}px, expected ${minimum[sizeOf(row)]}px`, row.page);
			if (row.height < minimum[sizeOf(row)] - TOLERANCE_PX) log.add("DMS-FORM-002", subject, `height ${row.height}px below the ${sizeOf(row)} height`, row.page);
		}
		for (const row of rows.control) {
			if (row.radius.some((corner) => corner !== RADII["--radius-md"])) log.add("DMS-SIZE-003", `${row.tag} control`, `radius ${row.radius.join(" ")}, expected ${RADII["--radius-md"]}`, row.page);
			if (!same(row.borderWidth.concat(1))) log.add("DMS-FORM-002", `${row.tag} control`, `border width ${row.borderWidth.join(" ")}, expected 1px`, row.page);
		}
		const bySize = Object.groupBy(rows.control.filter((item) => item.tag !== "textarea"), (row) => `${row.tag} ${sizeOf(row)}`);
		for (const [variant, items] of Object.entries(bySize)) {
			for (const property of ["padding", "size", "weight", "family", "borderWidth", "radius"]) {
				const distinct = [...new Set(items.map((row) => JSON.stringify(row[property])))];
				if (distinct.length > 1) log.add("DMS-SIZE-001", variant, `${property} differs between pages or containers: ${distinct.join(" | ")}`, items[0].page);
			}
		}
		expect(log.list()).toEqual([]);
	});
}

for (const width of SIZE_WIDTHS) {
	test(`DMS-CARD-001, DMS-CARD-002, DMS-ELEV-001: every card family member shares one frame, and each variant has one padding at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		const rows = await survey(page, { card: CARD_SELECTOR }, { tiles: true, dialogs: false });
		// The default and the accent variant occur only on the setup wizard, which the shared test server does not serve; probes carry the shared classes.
		await page.goto("/ui/domains");
		await page.evaluate(addProbes, [{ tag: "div", className: "ui-card" }, { tag: "div", className: "ui-card ui-card-compact" }, { tag: "div", className: "ui-card ui-card-compact ui-card-accent" }]);
		const probed = await page.evaluate(collectComponents, { card: "[data-design-probe]" });
		await page.evaluate(removeProbes);
		rows.card.push(...probed.card.map((row) => ({ ...row, page: "probe" })));
		const tokens = await tokensOf(page);
		const log = findingsLog();
		expect(rows.card.length, "no card on any page").toBeGreaterThan(0);
		const surface = await page.evaluate(resolveTokens, { "--color-surface": "color", "--color-divider": "color" });
		for (const row of rows.card) {
			const subject = `card ${variantOf(row, [...FRAME_MEMBERS, "ui-card", "ui-card-compact", "ui-card-accent"])}`;
			const sides = frameSides(row);
			if (row.background !== surface["--color-surface"]) log.add("DMS-CARD-001", subject, `background ${row.background}, expected --color-surface ${surface["--color-surface"]}`, row.page);
			for (const side of sides) {
				if (row.borderWidth[side] !== 1) log.add("DMS-CARD-001", subject, `border width ${row.borderWidth.join(" ")}, expected 1px`, row.page);
				if (row.borderStyle[side] !== "solid") log.add("DMS-CARD-001", subject, `border style ${row.borderStyle.join(" ")}, expected solid`, row.page);
				if (row.borderColor[side] !== surface["--color-divider"]) log.add("DMS-COLOR-002", subject, `border colour ${row.borderColor[side]}, expected --color-divider ${surface["--color-divider"]}`, row.page);
			}
			if (row.radius.some((corner) => corner !== tokens["--radius-lg"])) log.add("DMS-CARD-001", subject, `radius ${row.radius.join(" ")}, expected --radius-lg ${tokens["--radius-lg"]}`, row.page);
			if (row.shadow !== tokens["--shadow-panel"]) log.add("DMS-ELEV-001", subject, `shadow ${row.shadow}, expected --shadow-panel ${tokens["--shadow-panel"]}`, row.page);
			// The padding of the shared card definition; legacy family members keep component-specific padding (DMS-CARD-001).
			if (cssClasses(row).includes("ui-card")) {
				const expected = cssClasses(row).includes("ui-card-compact") ? tokens["--card-padding-compact"] : tokens["--card-padding"];
				if (!row.padding.every((side) => near(side, expected))) log.add("DMS-CARD-002", subject, `padding ${row.padding.join(" ")}, expected ${expected}px on every side`, row.page);
			}
		}
		// The same family member and variant has one signature on every page (DMS-GATE-002).
		const groups = Object.groupBy(rows.card, (row) => variantOf(row, [...FRAME_MEMBERS, "ui-card", "ui-card-compact", "ui-card-accent"]));
		for (const [variant, items] of Object.entries(groups)) {
			for (const property of ["background", "radius", "shadow", "family", "size", "weight", "lineHeight", "color"]) {
				const distinct = [...new Set(items.map((row) => JSON.stringify(row[property])))];
				if (distinct.length > 1) log.add("DMS-DESIGN-001", `card ${variant}`, `${property} differs between pages: ${distinct.join(" | ")}`, items[0].page);
			}
			if (variant.startsWith("ui-card")) {
				const distinct = [...new Set(items.map((row) => JSON.stringify(row.padding)))];
				if (distinct.length > 1) log.add("DMS-DESIGN-001", `card ${variant}`, `padding differs between pages: ${distinct.join(" | ")}`, items[0].page);
			}
		}
		// The overview cards, tiles and queue figures are one compact family on one card definition (P0 cross-component consistency).
		const compact = rows.card.filter((row) => ["overview-card", "tile", "queue-figure"].some((name) => cssClasses(row).includes(name)));
		for (const name of ["overview-card", "tile", "queue-figure"]) {
			if (!compact.some((row) => cssClasses(row).includes(name))) log.add("DMS-CARD-002", name, "no visible element found on any page; the card variant is not verified", "all");
		}
		for (const property of ["background", "radius", "shadow", "padding", "borderColor"]) {
			const distinct = [...new Set(compact.map((row) => JSON.stringify(property === "borderColor" ? row.borderColor.slice(0, 3) : row[property])))];
			if (distinct.length > 1) log.add("DMS-DESIGN-001", ".overview-card, .tile, .queue-figure", `${property} differs between the compact card members: ${distinct.join(" | ")}`, compact[0].page);
		}
		expect(log.list()).toEqual([]);
	});
}

test("DMS-STATUS-001, DMS-NOTE-001, DMS-DESIGN-001: a status badge and a notification has the same typography, padding and radius on every page", async ({ page }) => {
	const rows = await survey(page, { status: ".ui-status", notification: ".ui-notification" }, { tiles: true, dialogs: true });
	const tokens = await tokensOf(page);
	const log = findingsLog();
	const toneOf = (row) => TONES.find((tone) => cssClasses(row).includes(`ui-status-${tone}`)) ?? "none";
	expect(rows.status.length, "no status badge on any page").toBeGreaterThan(0);
	// Replaces the former "at least two status classes" assertion of forms.spec.mjs: more than one tone has to occur, and all share one definition.
	expect(new Set(rows.status.map(toneOf)).size, `status tones on screen: ${[...new Set(rows.status.map(toneOf))].join(", ")}`).toBeGreaterThanOrEqual(2);
	for (const row of rows.status) {
		const subject = `status badge ${toneOf(row)}`;
		if (toneOf(row) === "none") log.add("DMS-STATUS-001", subject, "a .ui-status without a tone variant", row.page);
		if (!near(row.size, tokens["--font-size-badge"])) log.add("DMS-STATUS-001", subject, `font-size ${row.size}px, expected badge ${tokens["--font-size-badge"]}px`, row.page);
		if (row.weight !== tokens["--font-weight-medium"]) log.add("DMS-STATUS-001", subject, `font-weight ${row.weight}, expected ${tokens["--font-weight-medium"]}`, row.page);
		if (row.radius.some((corner) => corner !== tokens["--radius-sm"])) log.add("DMS-STATUS-001", subject, `radius ${row.radius.join(" ")}, expected ${tokens["--radius-sm"]}`, row.page);
		if (row.lineHeight === null || !near(row.lineHeight, row.size)) log.add("DMS-STATUS-001", subject, `line-height ${row.lineHeight}px, expected 1`, row.page);
	}
	// One signature of all non-colour properties across tones and pages: the colour is the only thing a tone changes.
	for (const property of ["family", "size", "weight", "lineHeight", "padding", "borderWidth", "borderStyle", "radius", "letterSpacing", "textTransform"]) {
		const distinct = [...new Set(rows.status.map((row) => JSON.stringify(row[property])))];
		if (distinct.length > 1) log.add("DMS-DESIGN-001", "status badge", `${property} differs between tones or pages: ${distinct.join(" | ")}`, rows.status[0].page);
	}
	const toneOfNotification = (row) => Object.keys(NOTIFICATION_TONES).find((tone) => cssClasses(row).includes(`ui-notification-${tone}`)) ?? "info";
	for (const row of rows.notification) {
		const subject = `notification ${toneOfNotification(row)}`;
		if (row.radius.some((corner) => corner !== tokens["--radius-md"])) log.add("DMS-NOTE-001", subject, `radius ${row.radius.join(" ")}, expected ${tokens["--radius-md"]}`, row.page);
		if (!near(row.padding[0], tokens["--space-3"]) || !near(row.padding[1], tokens["--space-4"])) log.add("DMS-NOTE-001", subject, `padding ${row.padding.join(" ")}, expected ${tokens["--space-3"]}px ${tokens["--space-4"]}px`, row.page);
		if (row.borderWidth[3] !== tokens["--space-1"]) log.add("DMS-NOTE-001", subject, `inline-start edge ${row.borderWidth[3]}px, expected ${tokens["--space-1"]}px for every tone`, row.page);
	}
	for (const property of ["family", "size", "weight", "lineHeight", "padding", "borderWidth", "radius"]) {
		const distinct = [...new Set(rows.notification.map((row) => JSON.stringify(row[property])))];
		if (distinct.length > 1) log.add("DMS-DESIGN-001", "notification", `${property} differs between tones or pages: ${distinct.join(" | ")}`, rows.notification[0]?.page ?? "none");
	}
	expect(log.list()).toEqual([]);
});

test("DMS-TABLE-001, DMS-SEG-001, DMS-DESIGN-001: table cells and segmented options keep one geometry on every page", async ({ page }) => {
	const rows = await survey(page, { cell: ".ui-table td, .ui-table th", head: ".ui-table th[scope=col]", option: ".ui-segmented-option", table: ".ui-table" }, { tiles: true });
	const tokens = await tokensOf(page);
	const colors = await page.evaluate(resolveTokens, { "--color-surface-muted": "color", "--color-divider": "color" });
	const log = findingsLog();
	expect(rows.cell.length, "no table on any page").toBeGreaterThan(0);
	for (const row of rows.cell) {
		// DMS-TABLE-001: cell padding uses --space-3 (the horizontal padding of data cells); a header uses the same.
		if (!near(row.padding[1], tokens["--space-3"]) || !near(row.padding[3], tokens["--space-3"])) log.add("DMS-TABLE-001", "table cell", `horizontal padding ${row.padding[3]}px ${row.padding[1]}px, expected ${tokens["--space-3"]}px`, row.page);
	}
	for (const row of rows.head) {
		if (row.background !== colors["--color-surface-muted"]) log.add("DMS-TABLE-001", "table header", `background ${row.background}, expected --color-surface-muted ${colors["--color-surface-muted"]}`, row.page);
	}
	for (const property of ["padding"]) {
		const distinct = [...new Set(rows.cell.map((row) => JSON.stringify(row[property])))];
		if (distinct.length > 1) log.add("DMS-DESIGN-001", "table cell", `${property} differs between pages or columns: ${distinct.join(" | ")}`, rows.cell[0].page);
	}
	expect(rows.option.length, "no segmented option on any page").toBeGreaterThan(0);
	for (const row of rows.option) {
		const pressed = row.background !== "rgba(0, 0, 0, 0)";
		const subject = `segmented option ${pressed ? "pressed" : "unpressed"}`;
		if (!near(row.minHeight, tokens["--control-height-compact"])) log.add("DMS-SEG-001", subject, `min-height ${row.minHeight}px, expected ${tokens["--control-height-compact"]}px`, row.page);
		if (row.radius.some((corner) => corner !== tokens["--radius-md"])) log.add("DMS-SEG-001", subject, `radius ${row.radius.join(" ")}, expected ${tokens["--radius-md"]}`, row.page);
	}
	// The pressed option changes colour only, never geometry, font or weight (DMS-STATE-001).
	for (const property of ["padding", "size", "weight", "lineHeight", "borderWidth", "radius", "minHeight", "family"]) {
		const distinct = [...new Set(rows.option.map((row) => JSON.stringify(row[property])))];
		if (distinct.length > 1) log.add("DMS-SEG-001", "segmented option", `${property} differs between pressed and unpressed options: ${distinct.join(" | ")}`, rows.option[0].page);
	}
	expect(log.list()).toEqual([]);
});

test("DMS-SPACE-001, DMS-SIZE-003, DMS-TYPE-001, DMS-ELEV-001: no element uses a padding, gap, radius, font size, weight or shadow outside the token scales", async ({ page }) => {
	await showOptionalTiles(page);
	const log = findingsLog();
	// Every page and every dialog it opens is audited, because a closed dialog draws nothing and would pass unseen.
	await survey(page, {}, { dialogs: true, onView: async (where) => {
		const tokens = await tokensOf(page);
		const scales = {
			spacing: Object.keys(CONTRACT).filter((name) => name.startsWith("--space")).map((name) => tokens[name]),
			radii: Object.keys(RADII).map((name) => tokens[name]),
			fontSizes: Object.keys(CONTRACT).filter((name) => name.startsWith("--font-size")).map((name) => tokens[name]),
			weights: Object.keys(RAW).filter((name) => name.includes("weight")).map((name) => tokens[name]),
			shadows: ["none", tokens["--shadow-panel"], tokens["--shadow-overlay"], tokens["--shadow-control"], tokens["--shadow-badge"]],
		};
		for (const finding of await page.evaluate(auditScales, scales)) log.add("DMS-SPACE-001", `${finding.element} ${finding.property}`, finding.value, where);
	} });
	expect(log.list()).toEqual([]);
});

const BINDINGS = [
	{ rule: "DMS-TYPE-001", selector: "main#main-content h1", property: "fontSize", token: "--font-size-page-title", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-TYPE-001", selector: "main#main-content h1", property: "fontWeight", token: "--font-weight-semibold", sentinel: "333", expected: "333" },
	{ rule: "DMS-TYPE-001", selector: ".ui-card-title", property: "fontSize", token: "--font-size-card-title", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-TYPE-001", selector: ".ui-table td:not(.u-mono)", property: "fontSize", token: "--font-size-body", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-TYPE-001", selector: ".ui-table thead th", property: "fontSize", token: "--font-size-label", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-TABLE-001", selector: ".ui-table th[scope=\"row\"]", property: "fontSize", token: "--font-size-body", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-TYPE-001", selector: ".ui-metric-note", property: "fontSize", token: "--font-size-meta", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-TYPE-001", selector: ".ui-metric-label", property: "fontSize", token: "--font-size-label", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-KPI-001", selector: ".ui-metric-value:not(.ui-metric-state .ui-metric-value)", property: "fontSize", token: "--font-size-kpi", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-KPI-002", selector: ".ui-metric-state .ui-metric-value", property: "fontSize", token: "--font-size-section-title", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-STATUS-001", selector: ".ui-status", property: "fontSize", token: "--font-size-badge", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-STATUS-001", selector: ".ui-status", property: "borderTopLeftRadius", token: "--radius-sm", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-CARD-002", selector: "[data-design-probe].ui-card:not(.ui-card-compact)", probe: { tag: "div", className: "ui-card" }, property: "paddingTop", token: "--card-padding", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-CARD-002", selector: ".ui-card-compact", property: "paddingTop", token: "--card-padding-compact", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-CARD-001", selector: ".ui-card", property: "borderTopLeftRadius", token: "--radius-lg", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-CARD-001", selector: ".ui-card", property: "boxShadow", token: "--shadow-panel", sentinel: "1px 2px 3px 4px rgb(1, 2, 3)", expected: "rgb(1, 2, 3) 1px 2px 3px 4px" },
	{ rule: "DMS-CARD-001", selector: ".ui-card", property: "backgroundColor", token: "--color-surface", sentinel: "rgb(1, 2, 3)", expected: "rgb(1, 2, 3)" },
	{ rule: "DMS-COLOR-002", selector: ".ui-card", property: "borderTopColor", token: "--color-divider", sentinel: "rgb(1, 2, 3)", expected: "rgb(1, 2, 3)" },
	{ rule: "DMS-BTN-001", selector: ".ui-button:not(.ui-button-compact, .ui-button-large, .ui-button-icon)", property: "minHeight", token: "--control-height", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-BTN-001", selector: ".ui-button-compact", property: "minHeight", token: "--control-height-compact", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-BTN-001", selector: ".ui-button:not(.ui-input-group > .ui-button)", property: "borderTopLeftRadius", token: "--radius-md", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-FORM-002", selector: ".ui-input:not(.ui-input-compact, .ui-input-large, [type=hidden])", property: "minHeight", token: "--control-height", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-FORM-002", selector: ".ui-input", property: "borderTopColor", token: "--color-border", sentinel: "rgb(1, 2, 3)", expected: "rgb(1, 2, 3)" },
	{ rule: "DMS-TABLE-001", selector: ".ui-table td", property: "paddingLeft", token: "--space-3", sentinel: "37px", expected: "37px" },
	{ rule: "DMS-STATUS-001", selector: ".ui-status-success", property: "backgroundColor", token: "--color-badge-success-bg", sentinel: "rgb(1, 2, 3)", expected: "rgb(1, 2, 3)" },
	{ rule: "DMS-STATUS-001", selector: ".ui-status-success", property: "color", token: "--color-badge-success-fg", sentinel: "rgb(1, 2, 3)", expected: "rgb(1, 2, 3)" },
];

test("DMS-TOK-003, DMS-DESIGN-001: a component resolves its value from the documented custom property, not from a copied literal", async ({ page }) => {
	await showOptionalTiles(page);
	const failures = [];
	for (const binding of BINDINGS) {
		await test.step(`${binding.selector} ${binding.property} <- ${binding.token}`, async () => {
			const subject = `${binding.rule} ${binding.selector} ${binding.property}`;
			let anyFound = false;
			for (const href of binding.probe ? ["/ui/domains"] : PAGES) {
				await page.goto(href);
				await expect(page.locator("main#main-content")).toBeVisible();
				if (binding.probe) await page.evaluate(addProbes, [binding.probe]);
				const outcome = await page.evaluate(followsToken, binding);
				if (binding.probe) await page.evaluate(removeProbes);
				if (!outcome.found) continue;
				anyFound = true;
				if (outcome.after !== binding.expected) failures.push(`${subject} on ${href}: does not follow ${binding.token} (was ${outcome.before}, stayed ${outcome.after} for the sentinel ${binding.sentinel}; ${outcome.checked} visible match(es) checked)`);
			}
			if (!anyFound) failures.push(`${subject}: no visible element on any page, the binding to ${binding.token} is not verified`);
		});
	}
	expect(failures).toEqual([]);
});

test("DMS-ELEV-001: a dialog uses the overlay elevation and a card the panel elevation, and both follow their tokens", async ({ page }) => {
	await page.goto("/ui/domains");
	const tokens = await tokensOf(page);
	await page.getByRole("button", { name: "Create domain" }).click();
	const dialog = page.locator("dialog.ui-modal[open]");
	await expect(dialog).toBeVisible();
	await animationsSettled(page);
	const [row] = (await page.evaluate(collectComponents, { dialog: "dialog.ui-modal[open]" })).dialog;
	expect(row.shadow, "dialog shadow").toBe(tokens["--shadow-overlay"]);
	expect(row.radius, "dialog radius").toEqual(Array(4).fill(tokens["--radius-lg"]));
	const outcome = await page.evaluate(followsToken, { selector: "dialog.ui-modal[open]", property: "boxShadow", token: "--shadow-overlay", sentinel: "1px 2px 3px 4px rgb(1, 2, 3)" });
	expect(outcome.found).toBe(true);
	expect(outcome.after, "the dialog shadow follows --shadow-overlay").toBe("rgb(1, 2, 3) 1px 2px 3px 4px");
});

const THEME_CASES = [
	{ theme: "light" },
	{ theme: "dark" },
	{ theme: "system", os: "light" },
	{ theme: "system", os: "dark" },
];
const OPPOSITE = { light: "dark", dark: "light" };
const luminance = (rgb) => {
	const channels = rgb.match(/[\d.]+/g).slice(0, 3).map((value) => Number(value) / 255).map((value) => (value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4));
	return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
};

for (const { theme, os } of THEME_CASES) {
	const scheme = os ?? OPPOSITE[theme];
	const resolved = theme === "system" ? scheme : theme;
	const label = os ? `system theme, ${os} OS preference` : `${theme} theme, ${scheme} OS preference`;
	test(`DMS-THEME-003, DMS-THEME-005, DMS-STATE-001, DMS-STATUS-001: shared components render the semantic tokens of the ${label}`, async ({ page }) => {
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.emulateMedia({ colorScheme: scheme });
		await page.goto("/ui/dashboard");
		await setTheme(page, theme);
		const log = findingsLog();
		const names = Object.fromEntries(
			["--color-canvas", "--color-text", "--color-surface", "--color-surface-muted", "--color-surface-pressed", "--color-divider", "--color-border", "--color-action-primary-bg", "--color-action-primary-fg",
				"--color-action-primary-hover-bg", "--color-danger-bg", "--color-danger-fg", "--color-disabled-bg", "--color-disabled-fg", "--color-disabled-border", "--color-text-muted",
				...TONES.flatMap((tone) => [`--color-${tone}-bg`, `--color-${tone}-fg`, `--color-badge-${tone}-bg`, `--color-badge-${tone}-fg`])].map((name) => [name, "color"]));
		for (const href of ["/ui/dashboard", "/ui/domains", "/ui/queue", "/ui/mailboxes/new"]) {
			await test.step(href, async () => {
				if (href === "/ui/dashboard") await showOptionalTiles(page);
				await page.goto(href);
				await expect(page.locator("main#main-content")).toBeVisible();
				await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
				await animationsSettled(page);
				const token = await page.evaluate(resolveTokens, names);
				// Polarity: the resolved theme is the one the choice names (a dark canvas is darker than its text, a light canvas lighter).
				const canvasIsDarker = luminance(token["--color-canvas"]) < luminance(token["--color-text"]);
				if (canvasIsDarker !== (resolved === "dark")) log.add("DMS-THEME-001", `${theme} choice`, `resolved ${canvasIsDarker ? "dark" : "light"} tokens, expected ${resolved}`, href);
				const measured = await page.evaluate(collectComponents, {
					card: CARD_SELECTOR, status: ".ui-status", button: ".ui-button:not(.ui-button-primary, .ui-button-danger, .ui-button-ghost, .ui-button-secondary, .ui-button-icon)",
					primary: ".ui-button-primary", field: ".ui-input:not([type=hidden]), .ui-select", head: ".ui-table th", notification: ".ui-notification",
				});
				for (const row of measured.card) {
					if (row.background !== token["--color-surface"]) log.add("DMS-THEME-003", "card background", `${row.background}, expected --color-surface ${token["--color-surface"]}`, href);
					if (row.borderColor[0] !== token["--color-divider"]) log.add("DMS-THEME-003", "card border", `${row.borderColor[0]}, expected --color-divider ${token["--color-divider"]}`, href);
				}
				for (const row of measured.status) {
					const tone = TONES.find((name) => cssClasses(row).includes(`ui-status-${name}`));
					if (!tone) continue;
					if (row.background !== token[`--color-badge-${tone}-bg`]) log.add("DMS-STATUS-001", `status ${tone} background`, `${row.background}, expected ${token[`--color-badge-${tone}-bg`]}`, href);
					if (row.color !== token[`--color-badge-${tone}-fg`]) log.add("DMS-STATUS-001", `status ${tone} text`, `${row.color}, expected ${token[`--color-badge-${tone}-fg`]}`, href);
				}
				for (const row of measured.button) {
					if (row.background !== "rgba(0, 0, 0, 0)") log.add("DMS-STATE-001", "default button background", `${row.background}, expected transparent (outlined)`, href);
					if (row.color !== token["--color-text"]) log.add("DMS-STATE-001", "default button text", `${row.color}, expected --color-text ${token["--color-text"]}`, href);
					if (row.borderColor[0] !== token["--color-border"]) log.add("DMS-STATE-001", "default button border", `${row.borderColor[0]}, expected --color-border ${token["--color-border"]}`, href);
				}
				for (const row of measured.primary) {
					if (row.background !== token["--color-action-primary-bg"] || row.color !== token["--color-action-primary-fg"]) log.add("DMS-STATE-001", "primary button", `${row.background} on ${row.color}, expected ${token["--color-action-primary-bg"]} on ${token["--color-action-primary-fg"]}`, href);
				}
				for (const row of measured.field) {
					if (row.background !== token["--color-surface"] || row.borderColor[0] !== token["--color-border"]) log.add("DMS-STATE-001", "field", `${row.background} / ${row.borderColor[0]}, expected --color-surface and --color-border`, href);
				}
				for (const row of measured.head) {
					if (row.color !== token["--color-text"] && row.color !== token["--color-text-muted"]) log.add("DMS-THEME-003", "table header text", `${row.color}, expected a text token`, href);
				}
				for (const row of measured.notification) {
					const tone = Object.keys(NOTIFICATION_TONES).find((name) => cssClasses(row).includes(`ui-notification-${name}`)) ?? "info";
					const mapped = NOTIFICATION_TONES[tone];
					if (row.background !== token[`--color-${mapped}-bg`]) log.add("DMS-NOTE-001", `notification ${tone} background`, `${row.background}, expected ${token[`--color-${mapped}-bg`]}`, href);
				}
			});
		}
		await test.step("states of the shared button, field and segmented option", async () => {
			const probe = (spec) => page.evaluate(probeElement, spec);
			const token = await page.evaluate(resolveTokens, names);
			const disabledButton = await probe({ tag: "button", className: "ui-button", attributes: { disabled: "" } });
			const disabledPrimary = await probe({ tag: "button", className: "ui-button ui-button-primary", attributes: { disabled: "" } });
			const disabledInput = await probe({ tag: "input", className: "ui-input", attributes: { disabled: "" } });
			for (const [name, state] of [["button", disabledButton], ["primary button", disabledPrimary], ["input", disabledInput]]) {
				if (state.background !== token["--color-disabled-bg"] || state.color !== token["--color-disabled-fg"] || state.borderColor !== token["--color-disabled-border"]) {
					log.add("DMS-STATE-001", `disabled ${name}`, `${state.background} / ${state.color} / ${state.borderColor}, expected the --color-disabled-* tokens`, "probe");
				}
			}
			const pressed = await probe({ tag: "button", className: "ui-segmented-option", attributes: { "aria-pressed": "true" } });
			if (pressed.background !== token["--color-action-primary-bg"] || pressed.color !== token["--color-action-primary-fg"]) log.add("DMS-SEG-001", "pressed segmented option", `${pressed.background} on ${pressed.color}, expected the primary action tokens`, "probe");
			const unpressed = await probe({ tag: "button", className: "ui-segmented-option", attributes: { "aria-pressed": "false" } });
			if (unpressed.color !== token["--color-text-muted"]) log.add("DMS-SEG-001", "unpressed segmented option", `text ${unpressed.color}, expected --color-text-muted ${token["--color-text-muted"]}`, "probe");
			// Hover on a real default button and on the primary action of the domain dialog (a pointer state cannot be probed).
			await page.goto("/ui/domains");
			await page.getByRole("button", { name: "Create domain" }).click();
			const dialog = page.locator("dialog.ui-modal[open]");
			await expect(dialog).toBeVisible();
			const primary = dialog.locator(".ui-button-primary").first();
			await primary.hover();
			await expect.poll(() => primary.evaluate((element) => getComputedStyle(element).backgroundColor), { message: "primary button hover background" }).toBe(token["--color-action-primary-hover-bg"]);
			const plain = dialog.locator(".ui-button:not(.ui-button-primary, .ui-button-danger, .ui-button-icon)").first();
			await plain.hover();
			await expect.poll(() => plain.evaluate((element) => getComputedStyle(element).backgroundColor), { message: "default button hover background" }).toBe(token["--color-surface-muted"]);
			await page.keyboard.press("Escape");
		});
		expect(log.list()).toEqual([]);
	});
}
