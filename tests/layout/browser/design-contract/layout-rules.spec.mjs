//
// tests/layout/browser/design-contract/layout-rules.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Observable layout rules of DESIGN.md that no other spec measures: target size (DMS-SIZE-002, DMS-SIZE-004),
// field font size (DMS-VP-005), nested scroll regions (DMS-SCROLL-002), the scroll lock behind a modal
// (DMS-SCROLL-004, -007, -010), the page heading (DMS-SHELL-005), an overlay that no ancestor clips (DMS-ELEV-005),
// the chart inside its card (DMS-CHART-006) and forced colours (DMS-THEME-007).
import { expect, isolatedTest as test } from "../fixtures.mjs";
import { chartPointsReady, overflowsHorizontally, resetDashboardLayout, showOptionalTiles } from "../support.mjs";

const NAV_LINKS = "nav.app-nav a";
const CONTROLS = "a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=tab], summary";

async function pageHrefs(page) {
	await page.goto("/ui/dashboard");
	const hrefs = await page.locator(NAV_LINKS).evaluateAll((links) => links.map((link) => link.getAttribute("href")));
	expect(hrefs.length).toBeGreaterThan(5);
	return hrefs;
}

// A chart or webfont that is still loading would be aborted by the next navigation; DMS-CHART-008 ends "Loading data." once its series settled.
async function visit(page, href) {
	await page.goto(href);
	await page.evaluate(() => document.fonts.ready);
	await page.waitForFunction(() => [...document.querySelectorAll("[data-chart] [data-chart-summary]")]
		.every((summary) => summary.closest("[hidden]") || summary.textContent.trim() !== "Loading data."));
}

/** Interactive controls that are shown and smaller than the minimum; runs in the browser. */
function undersizedControls({ selector, minimum }) {
	const probe = document.createElement("div");
	probe.style.cssText = `position:absolute;visibility:hidden;width:var(--target-min)`;
	document.body.append(probe);
	const targetMin = probe.getBoundingClientRect().width;
	probe.remove();
	const wanted = minimum === "target-min" ? targetMin : minimum;
	const found = [];
	for (const element of document.querySelectorAll(selector)) {
		if (element.closest("[hidden], dialog:not([open])") || element.disabled) continue;
		const style = getComputedStyle(element);
		if (style.visibility === "hidden" || style.display === "none") continue;
		// A checkbox or radio is operated through its label; an inline link in a sentence is exempt (WCAG 2.5.8).
		const target = element.matches("input[type=checkbox], input[type=radio]") ? element.closest("label") ?? element : element;
		const inline = element.matches("a") && element.closest("p, li, dd") && getComputedStyle(element).display === "inline";
		const box = target.getBoundingClientRect();
		const hiddenByClip = box.width <= 1 || box.height <= 1;
		if (inline || hiddenByClip || element.matches(".u-visually-hidden")) continue;
		if (box.width + 0.5 < wanted || box.height + 0.5 < wanted) {
			const label = element.className ? `.${String(element.className).trim().split(/\s+/).join(".")}` : `(in ${element.parentElement?.className || element.parentElement?.tagName.toLowerCase()})`;
			found.push(`${element.tagName.toLowerCase()}${label} ${Math.round(box.width)}x${Math.round(box.height)}`);
		}
	}
	return { wanted, found };
}

test.describe("target size", () => {
	test.use({ viewport: { width: 1280, height: 900 } });
	test("DMS-SIZE-004: every interactive target is at least 24 x 24 CSS px on every page", async ({ page }) => {
		const issues = [];
		for (const href of await pageHrefs(page)) {
			await visit(page, href);
			const { found } = await page.evaluate(undersizedControls, { selector: CONTROLS, minimum: 24 });
			issues.push(...found.map((item) => `${href}: ${item}`));
		}
		expect(issues).toEqual([]);
	});
});

test.describe("target size on a coarse pointer", () => {
	test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
	test("DMS-SIZE-002: every interactive control reaches --target-min under (pointer: coarse)", async ({ page, browserName }) => {
		test.skip(browserName === "firefox", "Firefox cannot emulate (pointer: coarse) through Playwright; DMS-SIZE-002 stays unmeasured there");
		const issues = [];
		for (const href of await pageHrefs(page)) {
			await visit(page, href);
			expect(await page.evaluate(() => matchMedia("(pointer: coarse)").matches)).toBe(true);
			const { found } = await page.evaluate(undersizedControls, { selector: CONTROLS, minimum: "target-min" });
			issues.push(...found.map((item) => `${href}: ${item}`));
		}
		expect(issues).toEqual([]);
	});
});

for (const width of [320, 1280]) {
	test(`DMS-VP-005: text fields render at 16 px or more at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		const issues = [];
		for (const href of [...(await pageHrefs(page)), "/ui/mailboxes/new"]) {
			await visit(page, href);
			const sizes = await page.evaluate(() =>
				[...document.querySelectorAll("input:not([type=hidden], [type=checkbox], [type=radio], [type=range], [type=file]), select, textarea")]
					.filter((field) => getComputedStyle(field).display !== "none" && field.getBoundingClientRect().width > 1)
					.map((field) => ({ id: field.id || field.name || field.tagName, size: Number.parseFloat(getComputedStyle(field).fontSize) })));
			issues.push(...sizes.filter((field) => field.size < 16).map((field) => `${href}: ${field.id} ${field.size}px`));
		}
		expect(issues).toEqual([]);
	});
}

test("DMS-SCROLL-002: vertical scroll regions never nest and a card has no inner vertical scroll", async ({ page }) => {
	await page.setViewportSize({ width: 1280, height: 900 });
	const issues = [];
	for (const href of await pageHrefs(page)) {
		await visit(page, href);
		const found = await page.evaluate(() => {
			const owners = new Set([document.documentElement, document.body, document.querySelector(".app-shell"), document.querySelector("main.page-content")]);
			const scrolls = (element) => ["auto", "scroll"].includes(getComputedStyle(element).overflowY) && element.scrollHeight > element.clientHeight + 1;
			const regions = [...document.querySelectorAll("body *")].filter((element) => !owners.has(element) && scrolls(element));
			const name = (element) => `${element.tagName.toLowerCase()}.${String(element.className).trim().split(/\s+/).join(".")}`;
			const problems = [];
			for (const region of regions) {
				const outer = regions.find((other) => other !== region && other.contains(region));
				if (outer) problems.push(`${name(region)} scrolls inside ${name(outer)}`);
				if (region.closest(".ui-card, .tile, .overview-card") && !region.closest("[role=region], .table-wrap, .ui-modal-body")) {
					problems.push(`${name(region)} is a card body that scrolls without a named region`);
				}
			}
			return problems;
		});
		issues.push(...found.map((item) => `${href}: ${item}`));
	}
	expect(issues).toEqual([]);
});

// Selectors of the DESIGN.md registry of permitted scroll regions (DMS-SCROLL-006).
const SCROLL_REGISTRY = ["main.page-content", ".app-shell", ".app-sidebar", ".table-wrap", ".ju-tabs", ".ui-tab-row", ".ui-modal-body", ".mailbox-domain-list", ".ui-chart", ".ui-toast-region", ".tile-service-scroll"];
for (const width of [1280, 375]) {
	test(`DMS-SCROLL-006: only registered elements compute a scrolling overflow at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		const issues = [];
		for (const href of await pageHrefs(page)) {
			await visit(page, href);
			const found = await page.evaluate((registry) => {
				const native = new Set(["HTML", "BODY", "TEXTAREA", "SELECT", "INPUT"]);
				return [...document.querySelectorAll("body *")]
					.filter((element) => !native.has(element.tagName) && ["overflow", "overflowX", "overflowY"].some((axis) => ["auto", "scroll"].includes(getComputedStyle(element)[axis])) && !registry.some((selector) => element.matches(selector)))
					.map((element) => `${element.tagName.toLowerCase()}.${String(element.className).trim().split(/\s+/).join(".")} (${getComputedStyle(element).overflowX} ${getComputedStyle(element).overflowY})`);
			}, SCROLL_REGISTRY);
			issues.push(...found.map((item) => `${href}: ${item}`));
		}
		expect(issues).toEqual([]);
	});
}

/** Lengthens the domains page, scrolls it a little and returns its scroll owner (the content area on a wide viewport, the shell on a narrow one) with that offset. */
async function scrolledDomainsPage(page, ownerSelector = "main.page-content") {
	await page.goto("/ui/domains");
	const owner = page.locator(ownerSelector);
	await page.evaluate(() => {
		const filler = document.createElement("div");
		filler.id = "scroll-filler";
		filler.style.height = "3000px";
		document.querySelector("main.page-content").append(filler);
	});
	await owner.evaluate((element) => { element.scrollTop = 120; });
	const before = await owner.evaluate((element) => element.scrollTop);
	expect(before).toBeGreaterThan(0);
	return { owner, before };
}
test.describe("modal scroll lock", () => {
	test.use({ viewport: { width: 1280, height: 400 } });
	test("DMS-SCROLL-004, -007, -010: wheel and keyboard do not move the page behind a dialog; closing it releases the lock and returns focus to the opener", async ({ page }) => {
		const { owner, before } = await scrolledDomainsPage(page);
		// The opener sits in the page header and is scrolled out of view here; a script click does not scroll it back.
		await page.locator("#domain-add-open").evaluate((element) => element.click());
		await expect(page.locator("#domain-add-dialog")).toBeVisible();
		const lock = await page.evaluate(() => ({
			html: getComputedStyle(document.documentElement).overflow,
			content: getComputedStyle(document.querySelector("main.page-content")).overflow,
			shell: getComputedStyle(document.querySelector(".app-shell")).overflow,
			bodyPosition: getComputedStyle(document.body).position,
			regions: [document.querySelector("#domain-add-dialog"), document.querySelector("#domain-add-dialog .ui-modal-body")]
				.filter((element) => element && getComputedStyle(element).overflowY !== "visible" && getComputedStyle(element).overflowY !== "hidden").length,
		}));
		expect(lock).toMatchObject({ html: "hidden", content: "hidden", shell: "hidden" });
		expect(lock.bodyPosition).not.toBe("fixed");
		expect(lock.regions).toBeLessThanOrEqual(1);
		await page.mouse.move(640, 200);
		await page.mouse.wheel(0, 600);
		await page.keyboard.press("PageDown");
		await page.keyboard.press("End");
		expect(await owner.evaluate((element) => element.scrollTop)).toBe(before);
		await page.keyboard.press("Escape");
		await expect(page.locator("#domain-add-dialog")).toBeHidden();
		// Focus returns to the opener in the page header, which reveals it; the page scrolls only for that, never because of the lock.
		await expect(page.locator("#domain-add-open")).toBeFocused();
		await expect(page.locator("#domain-add-open")).toBeInViewport();
		expect(await owner.evaluate((element) => element.scrollTop)).toBeLessThan(before);
		expect(await page.evaluate(() => getComputedStyle(document.querySelector("main.page-content")).overflowY)).not.toBe("hidden");
	});
});

test.describe("modal scroll lock under emulated touch", () => {
	test.use({ viewport: { width: 390, height: 600 }, hasTouch: true, isMobile: true });
	// Emulated touch through the Chromium DevTools protocol, not real iOS Safari (which needs a device). Chromium also chains a swipe over a modal away from the page,
	// so this pins the observable result rather than the CSS lock alone.
	test("DMS-SCROLL-004, -007: an emulated touch swipe does not move the page behind a dialog (Chromium only, not real iOS Safari)", async ({ page, browserName }) => {
		test.skip(browserName !== "chromium", "Touch swipes are emulated through the Chromium DevTools protocol only; real iOS Safari stays unmeasured");
		const { owner, before } = await scrolledDomainsPage(page, ".app-shell");
		const session = await page.context().newCDPSession(page);
		const touch = (type, y) => session.send("Input.dispatchTouchEvent", { type, touchPoints: type === "touchEnd" ? [] : [{ x: 195, y }] });
		const swipe = async () => {
			await touch("touchStart", 500);
			for (const y of [450, 400, 350, 300, 250, 200]) await touch("touchMove", y);
			await touch("touchEnd", 200);
		};
		// Without a dialog the same swipe moves the page, so an unchanged offset behind the dialog is not a swipe that did nothing.
		await swipe();
		await expect.poll(() => owner.evaluate((element) => element.scrollTop)).toBeGreaterThan(before);
		// The swipe's momentum ends once the offset stays the same for ten frames.
		const rest = await owner.evaluate((element) => new Promise((resolve) => {
			let last = -1;
			let still = 0;
			const frame = () => {
				still = element.scrollTop === last ? still + 1 : 0;
				last = element.scrollTop;
				if (still >= 10) resolve(last);
				else requestAnimationFrame(frame);
			};
			frame();
		}));
		await page.locator("#domain-add-open").evaluate((element) => element.click());
		await expect(page.locator("#domain-add-dialog")).toBeVisible();
		await swipe();
		expect(await owner.evaluate((element) => element.scrollTop)).toBe(rest);
	});
});
test("DMS-SHELL-005: one h1 per page and the page actions never overlap the heading at 320 px", async ({ page }) => {
	await page.setViewportSize({ width: 320, height: 700 });
	const issues = [];
	for (const href of await pageHrefs(page)) {
		await visit(page, href);
		const found = await page.evaluate(() => {
			const problems = [];
			const headings = [...document.querySelectorAll("main h1")].filter((heading) => heading.getBoundingClientRect().width > 0);
			if (headings.length !== 1) problems.push(`${headings.length} visible h1 elements`);
			const heading = document.querySelector(".page-heading h1");
			const actions = document.querySelector(".page-actions");
			if (heading && actions) {
				const a = heading.getBoundingClientRect();
				const b = actions.getBoundingClientRect();
				const overlap = a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
				if (overlap) problems.push("the page actions overlap the heading");
			}
			return problems;
		});
		issues.push(...found.map((item) => `${href}: ${item}`));
	}
	expect(issues).toEqual([]);
});

for (const width of [320, 1280]) {
	test(`DMS-ELEV-005: the domain listbox of the new-mailbox form is fully visible and operable at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 800 });
		await page.goto("/ui/mailboxes/new");
		await page.locator("#create-domain-trigger").click();
		const list = page.locator(".mailbox-domain-list");
		await expect(list).toBeVisible();
		const box = await list.boundingBox();
		const viewport = page.viewportSize();
		expect(box.x).toBeGreaterThanOrEqual(-1);
		expect(box.x + box.width).toBeLessThanOrEqual(viewport.width + 1);
		expect(box.y + box.height).toBeLessThanOrEqual(viewport.height + 1);
		const option = page.getByRole("option").first();
		const hit = await option.evaluate((element) => {
			const rect = element.getBoundingClientRect();
			const top = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
			return element === top || element.contains(top);
		});
		expect(hit).toBe(true);
		await option.click();
		await expect(page.locator("#create-domain-trigger")).toBeFocused();
	});
}

test.afterEach(async ({ page }, info) => {
	if (info.title.startsWith("DMS-CHART-006")) await resetDashboardLayout(page);
});

for (const width of [320, 1280]) {
	test(`DMS-CHART-006: the traffic chart stays inside its card at ${width} px`, async ({ page }) => {
		await page.setViewportSize({ width, height: 900 });
		await showOptionalTiles(page, ["traffic-24h"]);
		await page.goto("/ui/dashboard");
		await chartPointsReady(page, "#chart-traffic-24h", 24);
		const geometry = await page.evaluate(() => {
			const canvas = document.querySelector("#chart-traffic-24h");
			const card = canvas.closest(".tile, .ui-card");
			const c = canvas.getBoundingClientRect();
			const k = card.getBoundingClientRect();
			return { left: c.left - k.left, right: k.right - c.right, top: c.top - k.top, bottom: k.bottom - c.bottom, height: c.height };
		});
		expect(geometry.left).toBeGreaterThanOrEqual(-1);
		expect(geometry.right).toBeGreaterThanOrEqual(-1);
		expect(geometry.top).toBeGreaterThanOrEqual(-1);
		expect(geometry.bottom).toBeGreaterThanOrEqual(-1);
		expect(geometry.height).toBeGreaterThan(80);
		expect(await overflowsHorizontally(page)).toBe(false);
	});
}

test.describe("forced colours", () => {
	test.use({ viewport: { width: 1280, height: 900 } });
	test("DMS-THEME-007: buttons, fields and cards keep a border and focus stays visible with forced-colors active", async ({ page, browserName }) => {
		test.skip(browserName === "webkit", "Playwright cannot emulate forced-colors in WebKit; DMS-THEME-007 stays unmeasured there");
		await page.emulateMedia({ forcedColors: "active" });
		await page.goto("/ui/mailboxes/new");
		expect(await page.evaluate(() => matchMedia("(forced-colors: active)").matches)).toBe(true);
		const missing = await page.evaluate(() => {
			const problems = [];
			for (const selector of [".ui-button", ".ui-input", ".ui-select", ".ui-card"]) {
				for (const element of document.querySelectorAll(selector)) {
					if (element.getBoundingClientRect().width < 2) continue;
					const style = getComputedStyle(element);
					const bordered = ["Top", "Right", "Bottom", "Left"].some((side) => Number.parseFloat(style[`border${side}Width`]) > 0 && style[`border${side}Style`] !== "none")
						|| style.outlineStyle !== "none";
					if (!bordered) problems.push(`${selector} has no border in forced colours`);
				}
			}
			return [...new Set(problems)];
		});
		expect(missing).toEqual([]);
		await page.locator("#create-local-part").focus();
		const outline = await page.locator("#create-local-part").evaluate((element) => {
			const style = getComputedStyle(element);
			return { style: style.outlineStyle, width: Number.parseFloat(style.outlineWidth), boxShadow: style.boxShadow };
		});
		expect(outline.style !== "none" && outline.width > 0).toBe(true);
	});
});
