//
// tests/layout/browser/typography-measure.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Browser-side measurement of the font family that renders a sample of elements and whether its face is loaded.
// The function is passed to page.evaluate, so it is self-contained.

/**
 * For every selector: the first family of the computed font-family, the computed weight and the state of the FontFace the
 * browser picks for that weight in document.fonts ("none" when the family has no web font face, which means fallback).
 * The face is chosen by the CSS font matching order for a missing weight (CSS Fonts 4, 5.2): for 400 to 500 the weights up to 500
 * first, then lighter, then heavier; below 400 lighter first; above 500 heavier first.
 */
export function measureRenderedFonts(selectors) {
	const clean = (name) => name.replace(/^["']|["']$/g, "");
	const faces = [...document.fonts];
	const pick = (family, wanted) => {
		const candidates = faces.filter((face) => clean(face.family) === family && face.style === "normal");
		const weights = [...new Set(candidates.map((face) => Number(face.weight)))].sort((a, b) => a - b);
		const lighter = weights.filter((weight) => weight < wanted).reverse();
		const heavier = weights.filter((weight) => weight > wanted);
		let order;
		if (weights.includes(wanted)) order = [wanted];
		else if (wanted >= 400 && wanted <= 500) order = [...weights.filter((weight) => weight > wanted && weight <= 500), ...lighter, ...heavier];
		else if (wanted < 400) order = [...lighter, ...heavier];
		else order = [...heavier, ...lighter];
		return candidates.find((face) => Number(face.weight) === order[0]);
	};
	return selectors.map((selector) => {
		const element = document.querySelector(selector);
		if (!element) return { selector, found: false };
		const style = getComputedStyle(element);
		const family = clean(style.fontFamily.split(",")[0].trim());
		const weight = style.fontWeight;
		const face = pick(family, Number(weight));
		return { selector, found: true, family, weight, face: face ? face.status : "none" };
	});
}
