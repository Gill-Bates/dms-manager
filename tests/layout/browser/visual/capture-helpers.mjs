//
// tests/layout/browser/visual/capture-helpers.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// The two steps both reference-image specs take before a capture: wait for the final render, then scroll the content to its end.
import { expect } from "@playwright/test";
import { animationsSettled, settled as pageSettled } from "../support.mjs";

/** Waits until fonts, images and finite animations are settled, so the first capture already shows the final render. */
export async function settled(page) {
	await page.evaluate(() => document.fonts.ready);
	await expect.poll(() => page.evaluate(() => [...document.images].every((image) => image.complete))).toBe(true);
	// Charts finished their series (data-chart-ready or -empty) and no XHR or live refresh runs; pending fragments clear aria-busy.
	await pageSettled(page);
	await expect(page.locator('[aria-busy="true"]')).toHaveCount(0);
	await animationsSettled(page);
}
/** The scrolling box differs by width (main.page-content on desktop, .app-shell on a phone); this ends the nearest one that overflows. */
export async function scrollContentToEnd(page) {
	const handle = await page.evaluateHandle(() => {
		for (let element = document.querySelector("main.page-content"); element; element = element.parentElement) {
			if (element.scrollHeight > element.clientHeight && /auto|scroll/.test(getComputedStyle(element).overflowY)) return element;
		}
		return document.scrollingElement;
	});
	await handle.evaluate((element) => { element.scrollTop = element.scrollHeight; });
	await expect.poll(() => handle.evaluate((element) => element.scrollTop > 0 && element.scrollTop + element.clientHeight >= element.scrollHeight - 1)).toBe(true);
}
