//
// tests/layout/browser/layout-measure.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Proof that the geometry measurement of layout-measure.mjs detects what the responsive checks rely on it for, and spares what
// is legitimate: each defect class has a known-bad page, a scroll region has a named and an unnamed form, and a clean page is clean.
import { expect, isolatedTest as test } from "./fixtures.mjs";
import { layoutIssues } from "./support.mjs";
test.use({ viewport: { width: 400, height: 500 } });
const BUTTON = '<button type="button">Save</button>';
const WIDE_TABLE = '<table style="width: 900px"><caption>Rows</caption><tr><td>cell</td><td>cell</td></tr></table>';
// Each page is built to show exactly one defect class, so the whole set of detected rules is the expectation.
const CASES = [
	["content wider than its overflow hidden card", `<div style="width: 200px; overflow: hidden; border: 1px solid">${BUTTON.replace("<button", '<button style="width: 320px"')}</div>`, ["clipped-content"]],
	["text cut off by a fixed height", `<p style="width: 120px; height: 20px; overflow: hidden">A label that needs several lines to be read completely</p>${BUTTON}`, ["clipped-content"]],
	["text truncated with an ellipsis", `<p style="width: 80px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis">A long value that does not fit</p>${BUTTON}`, ["truncated-text"]],
	["two controls drawn on top of each other", `<div style="position: relative; height: 60px"><button type="button" style="position: absolute; left: 0; top: 0">One</button><button type="button" style="position: absolute; left: 10px; top: 5px">Two</button></div>`, ["control-covered", "controls-overlap"]],
	["a control covered by an overlay", `${BUTTON}<div style="position: fixed; inset: 0; background: rgb(255 255 255 / 0.5)"></div>`, ["control-covered"]],
	["a control outside the viewport with nothing to scroll it into view", `<div style="width: 900px"><button type="button" style="margin-left: 600px">Far</button></div>`, ["outside-viewport", "page-overflow"]],
	["a wide table in an unnamed region without a tab stop", `<div style="overflow-x: auto; width: 300px">${WIDE_TABLE}</div>${BUTTON}`, ["scroll-region-unreachable"]],
	["a wide table in an unnamed region that has only a tab stop", `<div tabindex="0" style="overflow-x: auto; width: 300px">${WIDE_TABLE}</div>${BUTTON}`, ["scroll-region-unreachable"]],
	["a wide table in a named region without a tab stop", `<div role="region" aria-label="Rows" style="overflow-x: auto; width: 300px">${WIDE_TABLE}</div>${BUTTON}`, ["scroll-region-unreachable"]],
	["a wide table whose only button is disabled", `<div role="region" aria-label="Rows" style="overflow-x: auto; width: 300px"><table style="width: 900px"><caption>Rows</caption><tr><td><button type="button" disabled>Off</button></td></tr></table></div>${BUTTON}`, ["scroll-region-unreachable"]],
	["a wide table whose only button has tabindex -1", `<div role="region" aria-label="Rows" style="overflow-x: auto; width: 300px"><table style="width: 900px"><caption>Rows</caption><tr><td><button type="button" tabindex="-1">Off</button></td></tr></table></div>${BUTTON}`, ["scroll-region-unreachable"]],
	["a button that ignores pointer input", `<div style="padding: 10px"><button type="button" style="pointer-events: none">Save</button></div>`, ["control-covered"]],
	["a description drawn over its heading", `<h1 style="margin: 0">Mail server settings</h1><p style="margin: -12px 0 0">A description that was pulled up into the heading</p>${BUTTON}`, ["text-overlap"]],
	["a status message drawn over table content", `<table style="border-spacing: 0"><tr><td style="padding: 0">first cell</td><td style="padding: 0">second cell</td></tr></table><div role="status" style="position: absolute; left: 0; top: 0">Saved</div>${BUTTON}`, ["text-overlap"]],
	["two labels drawn on top of each other", `<div style="position: relative; height: 40px"><label style="position: absolute; left: 0; top: 0">Hostname</label><label style="position: absolute; left: 20px; top: 4px">Domain</label></div>${BUTTON}`, ["text-overlap"]],
	["absolutely positioned text over other text", `<p>Plain paragraph text in the normal flow</p><p style="position: absolute; left: 0; top: 20px; margin: 0">Floating note</p>${BUTTON}`, ["text-overlap"]],
	["text in a wrapper inside a paragraph drawn over", `<p style="margin: 0"><span style="display: inline-block">Plain paragraph text in a wrapper</span></p><p style="position: absolute; left: 0; top: 4px; margin: 0">Floating note</p>${BUTTON}`, ["text-overlap"]],
	["a heading nested in a status message drawn over", `<div role="status"><h2 style="margin: 0">Nested heading</h2></div><p style="position: absolute; left: 0; top: 4px; margin: 0">Floating note</p>${BUTTON}`, ["text-overlap"]],
	["a hidden button inside a paragraph adds no text", `<p style="margin: 0">Plain paragraph text<button type="button" hidden style="position: absolute; left: 0; top: 0">Hidden label</button></p>${BUTTON}`, []],
];
for (const [name, markup, rules] of CASES) {
	test(`reports ${name} as ${rules.join(", ")}`, async ({ page }) => {
		await page.setContent(`<!doctype html><html><body style="margin: 0">${markup}</body></html>`);
		const label = "case";
		const { lines } = await layoutIssues(page, { label });
		const found = [...new Set(lines.map((line) => line.slice(label.length + 2).split(" ")[0]))].sort();
		expect(found, lines.join("\n") || "no finding").toEqual(rules);
	});
}
test("accepts a wide table in a named, keyboard reachable scroll region and lists the region", async ({ page }) => {
	await page.setContent(`<!doctype html><html><body style="margin: 0"><div role="region" aria-label="Rows" tabindex="0" style="overflow-x: auto; width: 300px">${WIDE_TABLE}</div>${BUTTON}</body></html>`);
	const { lines, regions } = await layoutIssues(page, { label: "scroll region" });
	expect(lines, lines.join("\n")).toEqual([]);
	expect(regions).toHaveLength(1);
	expect(regions[0]).toMatchObject({ named: true, tabbable: true, reachable: true, inViewport: true });
});
test("accepts a wide table in an unnamed region that holds an enabled button", async ({ page }) => {
	await page.setContent(`<!doctype html><html><body style="margin: 0"><div style="overflow-x: auto; width: 300px"><table style="width: 900px"><caption>Rows</caption><tr><td><button type="button">Edit</button></td></tr></table></div>${BUTTON}</body></html>`);
	const { lines } = await layoutIssues(page, { label: "enabled button" });
	expect(lines, lines.join("\n")).toEqual([]);
});
test("accepts a clean page", async ({ page }) => {
	await page.setContent(`<!doctype html><html><body style="margin: 0"><h1 style="margin: 0; line-height: 1.2">Settings</h1><p style="margin: 0; line-height: 1.2">Text that wraps inside its box without any clipping at all, over a few lines of the narrow viewport.</p><label>Name</label><div role="status">Saved</div><table><caption>Rows</caption><tr><th>Head</th><td>cell</td></tr></table>${BUTTON}<button type="button">Cancel</button></body></html>`);
	const { lines } = await layoutIssues(page, { label: "clean page" });
	expect(lines, lines.join("\n")).toEqual([]);
});
