import { expect, isolatedTest as test } from "./fixtures.mjs";
const PAGES = ["/ui/dashboard","/ui/domains","/ui/mailboxes","/ui/mailboxes/new","/ui/aliases","/ui/aliases/new","/ui/antispam","/ui/administration","/ui/mail-queue","/ui/logs","/ui/changes","/ui/system","/ui/system/services","/ui/settings","/ui/mail-server"];
for (const width of [375, 1280]) test(`measure ${width}`, async ({ page }) => {
  await page.setViewportSize({ width, height: 900 });
  const out = [];
  for (const href of PAGES) {
    const r = await page.goto(href);
    const m = await page.evaluate(() => {
      const c = document.querySelector(".page-content"); const edge = c.getBoundingClientRect().left + parseFloat(getComputedStyle(c).paddingLeft);
      const vis = (s) => [...document.querySelectorAll(s)].filter((e) => e.getClientRects().length);
      const off = (s, inner) => vis(s).map((e) => { const b = e.querySelector(inner); return b ? Math.round((b.getBoundingClientRect().left - edge) * 10) / 10 : null; });
      return { tabs: off("[data-ui-tabs]", ".nav-link"), rows: off(".button-row", ".btn, button, a"), actions: off(".page-actions", ".btn, button, a") };
    });
    out.push(`${r.status()} ${href} ${JSON.stringify(m)}`);
  }
  console.log("MEASURE " + width + "\n" + out.join("\n"));
});
test("ring and scroll at 375", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 900 });
  for (const scheme of ["light", "dark"]) {
    await page.emulateMedia({ colorScheme: scheme, forcedColors: scheme === "dark" ? "active" : "none" });
    for (const href of ["/ui/domains", "/ui/antispam", "/ui/administration"]) {
      await page.goto(href);
      const r = await page.evaluate(() => {
        const list = document.querySelector("[data-ui-tabs]"); const scroller = [list, list.parentElement].find((e) => e.scrollWidth > e.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(e).overflowX)) || list;
        const first = list.querySelector(".nav-link"); first.focus({ focusVisible: true });
        const ring = parseFloat(getComputedStyle(first).outlineOffset) + parseFloat(getComputedStyle(first).outlineWidth);
        const left = first.getBoundingClientRect().left - ring; const sl = scroller.getBoundingClientRect().left;
        return { scrollable: scroller.scrollWidth > scroller.clientWidth, ring, ringLeftInsideScroller: left >= sl - 0.5, hasOutline: getComputedStyle(first).outlineStyle };
      });
      console.log(`RING ${scheme} ${href} ${JSON.stringify(r)}`);
      expect(r.ringLeftInsideScroller).toBe(true);
    }
  }
});
