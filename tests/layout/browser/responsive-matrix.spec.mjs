//
// tests/layout/browser/responsive-matrix.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The shell and design-contract matrix of DMS-GATE-004: 3 engines (projects) x 8 widths x Light, Dark and System, where System
// runs under both emulated OS preferences (96 cases, 72 base combinations). Every case chooses its theme through the public
// toggle and measures clipping, overlap and reachability of every view (DMS-RESP-001, DMS-SHELL-003); the cases carry the
// annotation and title suffix that tools/browser_coverage.py counts. Touch, landscape, text scale and zoom are in reflow.spec.mjs.
// State: read-only pages plus the signed-in user's stored theme, which resets after each case on the engine's own server.
import { themeSnapshot } from "./a11y-measure.mjs";
import { expect, isolatedTest as test } from "./fixtures.mjs";
import { MATRIX_WIDTHS, VIEWS, layoutIssues, resetTheme, setTheme } from "./support.mjs";
const HEIGHT = 900;
const THEMES = ["light", "dark", "system"];
const OS_SCHEMES = ["light", "dark"];
const THEME_NAMES = { light: "Light", dark: "Dark", system: "System" };
const OPPOSITE = { light: "dark", dark: "light" };
test.afterEach(async ({ page }) => {
	await resetTheme(page);
});
// DMS-RESP-004: a Logs title cut by an ellipsis is accepted exactly when the opened row shows the full title.
async function cutLogTitlesAreReachable(page) {
	const rows = page.locator(".log-row:has(.log-facts)");
	const cut = await rows.evaluateAll((nodes) => nodes.flatMap((node, index) => {
		const title = node.querySelector(".log-summary .log-title");
		return title && title.scrollWidth > title.clientWidth + 1 ? [index] : [];
	}));
	for (const index of cut) {
		const row = rows.nth(index);
		const full = (await row.locator(".log-summary .log-title").textContent()).trim();
		await row.locator("summary").click();
		await expect(row.locator(".log-facts dt:text-is('Event') + dd")).toHaveText(full);
		await row.locator("summary").click();
	}
}
function matrixCase(width, theme, os) {
	// An explicit choice runs under the opposite OS preference, so it proves that the choice and not the system decides.
	const scheme = os ?? OPPOSITE[theme];
	const note = os ? `w=${width};theme=${theme};os=${os}` : `w=${width};theme=${theme}`;
	const suffix = os ? `[w=${width} theme=${theme} os=${os}]` : `[w=${width} theme=${theme}]`;
	const context = os ? `System theme, ${os} OS preference` : `${THEME_NAMES[theme]} theme, ${scheme} OS preference`;
	test(`every view keeps its layout intact at ${width} px in the ${context} ${suffix}`, { tag: "@matrix", annotation: { type: "dms-case", description: note } }, async ({ page }) => {
		const resolved = theme === "system" ? scheme : theme;
		await page.setViewportSize({ width, height: HEIGHT });
		await page.emulateMedia({ colorScheme: scheme });
		await page.goto(VIEWS[0][1]);
		await setTheme(page, theme);
		const findings = [];
		// Audit: the views are judged together so one run lists every finding of the combination.
		for (const [title, href] of VIEWS) {
			await test.step(title, async () => {
				await page.goto(href);
				await expect(page.locator("main#main-content")).toBeVisible();
				await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
				await expect.poll(async () => (await page.evaluate(themeSnapshot)).scheme, { message: `${title}: resolved scheme` }).toBe(resolved);
				const logs = title === "Logs";
				if (logs) await cutLogTitlesAreReachable(page);
				const { lines } = await layoutIssues(page, { label: `${title} at ${width} px, ${theme}${os ? `/${os}` : ""}` });
				findings.push(...(logs ? lines.filter((line) => !/: truncated-text \S*\.log-title /.test(line)) : lines));
			});
		}
		expect(findings, findings.join("\n")).toEqual([]);
	});
}
for (const width of MATRIX_WIDTHS) {
	for (const theme of THEMES) {
		if (theme === "system") for (const os of OS_SCHEMES) matrixCase(width, theme, os);
		else matrixCase(width, theme, null);
	}
}
