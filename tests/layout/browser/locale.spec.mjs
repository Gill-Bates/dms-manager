//
// tests/layout/browser/locale.spec.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Timestamps and numbers follow the browser locale and time zone: the same UTC value renders differently per context,
// also after an HTMX swap, and the chart axis, ticks and tooltip use the same locale.
import { expect, test } from "./fixtures.mjs";
import { resetDashboardLayout, showOptionalTiles } from "./support.mjs";
const STAMP = "2026-01-02T13:04:05Z";
const CONTEXTS = [
	{ locale: "de-DE", timezoneId: "Europe/Berlin", time: /14:04:05/, number: "1.234.567,5", hour: /^\d{1,2}:\d{2}$/ },
	{ locale: "en-US", timezoneId: "America/New_York", time: /8:04:05\s?AM/, number: "1,234,567.5", hour: /(AM|PM)$/ },
];
const CHART = "#chart-traffic-24h";
const MARKUP = `<time class="local-time" datetime="${STAMP}" data-ts>fallback</time> <span data-number="1234567.5">1234567.5</span>`;
function chartReady(page) {
	return expect
		.poll(() => page.evaluate((selector) => window.Chart?.getChart(document.querySelector(selector))?.data.labels.length ?? 0, CHART))
		.toBe(24);
}
for (const spec of CONTEXTS) {
	test.describe(`browser locale ${spec.locale} / ${spec.timezoneId}`, () => {
		test.use({ locale: spec.locale, timezoneId: spec.timezoneId });
		test.afterEach(async ({ page }) => {
			await resetDashboardLayout(page);
		});
		test("a UTC stamp and a number render per locale, also after an HTMX swap", async ({ page }) => {
			await page.goto("/ui/dashboard");
			await page.waitForFunction(() => Boolean(window.DmsLocale && window.htmx));
			await page.evaluate((html) => {
				const host = document.createElement("div");
				host.id = "locale-host";
				document.body.append(host);
				window.htmx.swap(host, html, { swapStyle: "innerHTML" });
			}, MARKUP);
			const time = page.locator("#locale-host time");
			await expect(time).toHaveAttribute("data-init", "1");
			await expect(time).toHaveText(spec.time);
			await expect(page.locator("#locale-host [data-number]")).toHaveText(spec.number);
			await expect(time).toHaveAttribute("datetime", STAMP);
			await expect(page.locator("#locale-host [data-number]")).toHaveAttribute("data-number", "1234567.5");
		});
		test("chart axis labels follow the locale", async ({ page }) => {
			await showOptionalTiles(page, ["traffic-24h", "spam-rate"]);
			await page.goto("/ui/dashboard");
			await chartReady(page);
			const labels = await page.evaluate((selector) => window.Chart.getChart(document.querySelector(selector)).data.labels, CHART);
			for (const label of labels) {
				expect(label).toMatch(spec.hour);
			}
			const evidence = await page.evaluate((selector) => {
				const chart = window.Chart.getChart(document.querySelector(selector));
				const stamp = chart.$stamps[0];
				const callbacks = chart.options.plugins.tooltip.callbacks;
				return {
					locale: navigator.language,
					stamp,
					title: callbacks.title([{ chart, dataIndex: 0 }]),
					expectedTitle: window.DmsLocale.formatDateTime(stamp),
					decimalTick: chart.options.scales.y.ticks.callback(1234.5),
					expectedDecimal: new Intl.NumberFormat().format(1234.5),
					url: document.querySelector(selector).closest("[data-chart-url]").dataset.chartUrl,
				};
			}, CHART);
			expect(evidence.stamp).toMatch(/Z$/);
			expect(evidence.title).toBe(evidence.expectedTitle);
			expect(evidence.decimalTick).toBe(evidence.expectedDecimal);
			const rate = page.locator('[data-number-style="percent"][data-fraction="1"]').first();
			await expect(rate).toHaveAttribute("data-init", "1");
			const rateEvidence = await rate.evaluate((node) => ({
				raw: node.dataset.number,
				text: node.textContent,
				expected: new Intl.NumberFormat(undefined, {
					style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1,
				}).format(Number(node.dataset.number)),
			}));
			expect(rateEvidence.text).toBe(rateEvidence.expected);
			const response = await page.request.get(`${evidence.url}?metric=mail.inbound&range=24h`);
			expect(response.ok()).toBe(true);
			const transport = await response.json();
			expect(transport.points.length).toBe(24);
			for (const point of transport.points) {
				expect(point.ts).toMatch(/Z$/);
				expect(point.value === null || Number.isInteger(point.value)).toBe(true);
			}
			await test.info().attach("locale-transport", {
				body: JSON.stringify({ ...evidence, rate: rateEvidence, transport: transport.points[0] }),
				contentType: "application/json",
			});
		});
	});
}
