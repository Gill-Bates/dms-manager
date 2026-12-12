//
// tests/layout/browser/accessibility.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Automated WCAG 2.2 A/AA findings of axe-core for every view in both themes (DMS-A11Y-001). axe finds a subset of the
// problems: keyboard, responsive and screen-reader behaviour stay with their own specs and the manual acceptance.
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "./fixtures.mjs";
import { VIEWS, resetTheme, setTheme, viewReady } from "./support.mjs";

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

test.use({ viewport: { width: 1280, height: 900 } });
test.afterEach(async ({ page }) => {
	await resetTheme(page);
});

for (const theme of ["light", "dark"]) {
	// One test per view keeps each audit well inside the test budget; one audit over all views grows with the number of views.
	for (const [title, href] of VIEWS) {
		test(`${title} has no axe WCAG A/AA violation in the ${theme} theme`, async ({ page }) => {
			await page.goto("/ui/dashboard");
			await setTheme(page, theme);
			await page.goto(href);
			await viewReady(page);
			const result = await new AxeBuilder({ page }).withTags(TAGS).analyze();
			// Incomplete checks need a manual look (gradients, overlaps, unknown backgrounds); they are attached, not failed.
			const incomplete = result.incomplete.map((rule) => ({ view: title, theme, rule: rule.id, impact: rule.impact, targets: rule.nodes.slice(0, 3).map((node) => node.target.join(" ")) }));
			await test.info().attach("axe-incomplete.json", { body: JSON.stringify(incomplete, null, 2), contentType: "application/json" });
			expect(result.violations.map((violation) => `${violation.id} (${violation.impact}) ${violation.nodes.map((node) => node.target.join(" ")).slice(0, 3).join(" | ")}`)).toEqual([]);
		});
	}
}
