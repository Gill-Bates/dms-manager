//
// tests/layout/browser/accessibility.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Automated WCAG 2.2 A/AA findings of axe-core for every view in both themes (DMS-A11Y-001). axe finds a subset of the
// problems: keyboard, responsive and screen-reader behaviour stay with their own specs and the manual acceptance.
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "./fixtures.mjs";
import { VIEWS, resetTheme, setTheme } from "./support.mjs";

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

test.use({ viewport: { width: 1280, height: 900 } });
test.afterEach(async ({ page }) => {
	await resetTheme(page);
});

for (const theme of ["light", "dark"]) {
	test(`no view has an axe WCAG A/AA violation in the ${theme} theme`, async ({ page }) => {
		await page.goto("/ui/dashboard");
		await setTheme(page, theme);
		const findings = [];
		let incomplete = 0;
		// One audit over all views: the findings are collected and asserted once.
		for (const [title, href] of VIEWS) {
			await page.goto(href);
			await expect(page.locator("main#main-content")).toBeVisible();
			const result = await new AxeBuilder({ page }).withTags(TAGS).analyze();
			incomplete += result.incomplete.length;
			for (const violation of result.violations) {
				findings.push(`${title}: ${violation.id} (${violation.impact}) ${violation.nodes.map((node) => node.target.join(" ")).slice(0, 3).join(" | ")}`);
			}
		}
		test.info().annotations.push({ type: "axe incomplete", description: `${incomplete} checks need a manual look (gradients, overlaps, unknown backgrounds)` });
		expect(findings).toEqual([]);
	});
}
