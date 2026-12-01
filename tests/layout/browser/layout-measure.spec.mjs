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
const CASES = [
	["content wider than its overflow hidden card", `<div style="width: 200px; overflow: hidden; border: 1px solid">${BUTTON.replace("<button", '<button style="width: 320px"')}</div>`, "clipped-content"],
	["text cut off by a fixed height", `<p style="width: 120px; height: 20px; overflow: hidden">A label that needs several lines to be read completely</p>${BUTTON}`, "clipped-content"],
	["text truncated with an ellipsis", `<p style="width: 80px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis">A long value that does not fit</p>${BUTTON}`, "truncated-text"],
	["two controls drawn on top of each other", `<div style="position: relative; height: 60px"><button type="button" style="position: absolute; left: 0; top: 0">One</button><button type="button" style="position: absolute; left: 10px; top: 5px">Two</button></div>`, "controls-overlap"],
	["a control covered by an overlay", `${BUTTON}<div style="position: fixed; inset: 0; background: rgb(255 255 255 / 0.5)"></div>`, "control-covered"],
	["a control outside the viewport with nothing to scroll it into view", `<div style="width: 900px"><button type="button" style="margin-left: 600px">Far</button></div>`, "page-overflow"],
	["a wide table in an unnamed region without a tab stop", `<div style="overflow-x: auto; width: 300px">${WIDE_TABLE}</div>${BUTTON}`, "scroll-region-unreachable"],
];
for (const [name, markup, rule] of CASES) {
	test(`reports ${name} as ${rule}`, async ({ page }) => {
		await page.setContent(`<!doctype html><html><body style="margin: 0">${markup}</body></html>`);
		const { lines } = await layoutIssues(page, { label: name });
		expect(lines.some((line) => line.includes(`: ${rule} `)), lines.join("\n") || "no finding").toBe(true);
	});
}
test("accepts a wide table in a named, keyboard reachable scroll region and lists the region", async ({ page }) => {
	await page.setContent(`<!doctype html><html><body style="margin: 0"><div role="region" aria-label="Rows" tabindex="0" style="overflow-x: auto; width: 300px">${WIDE_TABLE}</div>${BUTTON}</body></html>`);
	const { lines, regions } = await layoutIssues(page, { label: "scroll region" });
	expect(lines, lines.join("\n")).toEqual([]);
	expect(regions).toHaveLength(1);
	expect(regions[0]).toMatchObject({ named: true, tabbable: true, reachable: true, inViewport: true });
});
test("accepts a clean page", async ({ page }) => {
	await page.setContent(`<!doctype html><html><body style="margin: 0"><p>Text that wraps inside its box without any clipping at all.</p>${BUTTON}<button type="button">Cancel</button></body></html>`);
	const { lines } = await layoutIssues(page, { label: "clean page" });
	expect(lines, lines.join("\n")).toEqual([]);
});
