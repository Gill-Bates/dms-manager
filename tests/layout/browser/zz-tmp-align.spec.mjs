import { test } from "./fixtures.mjs";
import { VIEWS } from "./support.mjs";
const EXTRA = [["Mailbox new", "/ui/mailboxes/new"], ["Alias new", "/ui/aliases/new"], ["Settings", "/ui/settings"], ["Mail server", "/ui/mail-server"]];
for (const width of [1280, 375]) {
	for (const [name, href] of [...VIEWS, ...EXTRA]) {
		test(`m ${name} ${width}`, async ({ page }) => {
			await page.setViewportSize({ width, height: 900 });
			const response = await page.goto(href);
			const found = await page.evaluate(() => {
				const r = (el) => el.getBoundingClientRect();
				const vis = (el) => { const b = r(el); return b.width > 0 && b.height > 0; };
				const title = document.querySelector(".page-heading h1, .page-heading h2, main h1");
				const titleLeft = title ? r(title).left : null;
				const out = { titleLeft, tabs: [], rows: [] };
				for (const ul of document.querySelectorAll("[data-ui-tabs]")) {
					const first = ul.querySelector(".nav-link");
					if (!first || !vis(first)) continue;
					out.tabs.push({ id: ul.id, first: r(first).left, ul: r(ul).left, offset: titleLeft === null ? null : r(first).left - titleLeft });
				}
				for (const row of document.querySelectorAll(".button-row, .page-actions, .ui-modal-footer, .ui-card-footer, td .button-row")) {
					if (!vis(row)) continue;
					const first = [...row.children].find(vis);
					if (!first) continue;
					const cs = getComputedStyle(row);
					const content = r(row).left + parseFloat(cs.paddingLeft) + parseFloat(cs.borderLeftWidth);
					const fcs = getComputedStyle(first);
					out.rows.push({ row: row.className + (row.closest("dialog") ? " [dialog]" : "") + (row.closest("td") ? " [td]" : "") + (row.closest(".page-heading") ? " [heading]" : "") + (row.closest(".form-panel") ? " [form-panel]" : ""), justify: cs.justifyContent, first: first.className.slice(0, 40), offset: +(r(first).left - content).toFixed(2), ml: fcs.marginLeft });
				}
				return out;
			});
			console.log("MEASURE " + JSON.stringify({ name, width, status: response?.status(), ...found }));
		});
	}
}
