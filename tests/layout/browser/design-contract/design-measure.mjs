//
// tests/layout/browser/design-contract/design-measure.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Browser-side measurements for the design-contract specs. Every export runs inside the page through `page.evaluate`, so each
// one is self-contained and returns plain data; the spec asserts the values against DESIGN.md.

/**
 * Computed visual properties of every visible element matching a selector, per group. Comparing the same component and
 * variant over several pages is the DMS-GATE-002 check; the values are px numbers or computed strings.
 */
export function collectComponents(groups) {
	const px = (value) => Math.round(Number.parseFloat(value) * 100) / 100;
	const sides = ["Top", "Right", "Bottom", "Left"];
	const corners = ["TopLeft", "TopRight", "BottomRight", "BottomLeft"];
	const visible = (element) => {
		const rect = element.getBoundingClientRect();
		const style = getComputedStyle(element);
		// A clipped 1 px box is the visually-hidden technique, not a rendered component.
		return rect.width > 1 && rect.height > 1 && style.visibility === "visible" && !element.closest("[hidden], [inert]");
	};
	const result = {};
	for (const [key, selector] of Object.entries(groups)) {
		result[key] = [...document.querySelectorAll(selector)].filter(visible).map((element) => {
			const style = getComputedStyle(element);
			const rect = element.getBoundingClientRect();
			return {
				tag: element.localName,
				classes: element.className && typeof element.className === "string" ? element.className : "",
				// A member of a joined input group (DMS-FORM-004) keeps the outer radius and drops the inner start border.
				joint: element.parentElement?.classList.contains("ui-input-group")
					? { first: !element.previousElementSibling, last: !element.nextElementSibling }
					: null,
				text: (element.textContent || "").trim().slice(0, 30),
				family: style.fontFamily.split(",")[0].trim().replaceAll(/["']/g, ""),
				size: px(style.fontSize),
				weight: style.fontWeight,
				lineHeight: style.lineHeight === "normal" ? null : px(style.lineHeight),
				letterSpacing: style.letterSpacing,
				textTransform: style.textTransform,
				fontStyle: style.fontStyle,
				color: style.color,
				background: style.backgroundColor,
				padding: sides.map((side) => px(style[`padding${side}`])),
				borderWidth: sides.map((side) => px(style[`border${side}Width`])),
				borderStyle: sides.map((side) => style[`border${side}Style`]),
				borderColor: sides.map((side) => style[`border${side}Color`]),
				radius: corners.map((corner) => style[`border${corner}Radius`]),
				shadow: style.boxShadow,
				height: px(rect.height),
				minHeight: px(style.minHeight),
				gap: [px(style.rowGap) || 0, px(style.columnGap) || 0],
				outline: `${style.outlineWidth} ${style.outlineStyle}`,
			};
		});
	}
	return result;
}

/**
 * Resolves documented custom properties on the current page and theme to the values the browser would paint. A probe element
 * reads each token through a real property, so the token is resolved exactly like a component resolves it.
 */
export function resolveTokens(tokens) {
	const probe = document.createElement("div");
	probe.style.cssText = "position:absolute;visibility:hidden;pointer-events:none";
	document.body.append(probe);
	const resolved = {};
	for (const [name, kind] of Object.entries(tokens)) {
		probe.removeAttribute("style");
		probe.style.cssText = "position:absolute;visibility:hidden;pointer-events:none";
		// A font size resolves through font-size: a width snaps to layout units, so 0.7rem would read 11.19px.
		if (kind === "length" && name.startsWith("--font-size")) probe.style.fontSize = `var(${name})`;
		else if (kind === "length") probe.style.width = `var(${name})`;
		else if (kind === "color") probe.style.color = `var(${name})`;
		else if (kind === "shadow") probe.style.boxShadow = `var(${name})`;
		else if (kind === "radius") probe.style.borderTopLeftRadius = `var(${name})`;
		const style = getComputedStyle(probe);
		if (kind === "length") resolved[name] = Math.round(Number.parseFloat(name.startsWith("--font-size") ? style.fontSize : style.width) * 100) / 100;
		else if (kind === "color") resolved[name] = style.color;
		else if (kind === "shadow") resolved[name] = style.boxShadow;
		else if (kind === "radius") resolved[name] = style.borderTopLeftRadius;
		else resolved[name] = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
	}
	probe.remove();
	return resolved;
}

/**
 * Overrides one custom property on the root and reports what a component property resolves to before and after. A component
 * that reads the documented token follows the sentinel; an equal value copied into the component does not. The override is
 * removed again before the function returns. Every visible match of the selector is checked, and `expected` makes the first deviating one the reported result.
 */
export function followsToken({ selector, property, token, sentinel, expected }) {
	const elements = [...document.querySelectorAll(selector)].filter((candidate) => {
		const rect = candidate.getBoundingClientRect();
		return rect.width > 1 && rect.height > 1 && !candidate.closest("[hidden]");
	});
	if (!elements.length) return { found: false };
	const root = document.documentElement;
	const previous = root.style.getPropertyValue(token);
	const transitions = elements.map((element) => element.style.transition);
	for (const element of elements) element.style.transition = "none";
	const before = elements.map((element) => getComputedStyle(element)[property]);
	root.style.setProperty(token, sentinel);
	const after = elements.map((element) => getComputedStyle(element)[property]);
	const fontSizes = elements.map((element) => Number.parseFloat(getComputedStyle(element).fontSize));
	if (previous) root.style.setProperty(token, previous);
	else root.style.removeProperty(token);
	elements.forEach((element, index) => { element.style.transition = transitions[index]; });
	// Every visible match has to follow the token; the first one that does not is the one reported.
	const index = expected === undefined ? 0 : Math.max(0, after.findIndex((value) => value !== expected));
	return { found: true, checked: elements.length, before: before[index], after: after[index], fontSize: fontSizes[index] };
}

/**
 * Every visible text-bearing or boxed element whose computed spacing, radius, font size, weight or shadow lies outside the
 * token scale. The scales are passed in (resolved from the tokens), so no value is invented here. Elements whose size is
 * geometry rather than design (icon glyphs, canvases, visually hidden text) are skipped, as DMS-SPACE-001 and DMS-TYPE-001 allow.
 */
export function auditScales({ spacing, radii, fontSizes, weights, shadows }) {
	const px = (value) => Math.round(Number.parseFloat(value) * 100) / 100;
	const describe = (element) => {
		const id = element.id ? `#${element.id}` : "";
		const classes = typeof element.className === "string" ? element.className.trim().split(/\s+/).filter(Boolean).slice(0, 3).join(".") : "";
		return `${element.localName}${id}${classes ? `.${classes}` : ""}`;
	};
	const findings = [];
	const seen = new Set();
	const report = (element, property, value) => {
		const key = `${describe(element)}|${property}|${value}`;
		if (seen.has(key)) return;
		seen.add(key);
		findings.push({ element: describe(element), property, value });
	};
	for (const element of document.body.querySelectorAll("*")) {
		const rect = element.getBoundingClientRect();
		if (rect.width <= 1 || rect.height <= 1) continue;
		if (element.closest("[hidden], .material-icons, svg, canvas, .u-visually-hidden, .visually-hidden, option")) continue;
		const style = getComputedStyle(element);
		if (style.visibility !== "visible" || style.display === "none") continue;
		for (const side of ["Top", "Right", "Bottom", "Left"]) {
			const value = px(style[`padding${side}`]);
			if (value !== 0 && !spacing.includes(value)) report(element, `padding-${side.toLowerCase()}`, `${value}px`);
		}
		for (const property of ["rowGap", "columnGap"]) {
			const value = style[property] === "normal" ? 0 : px(style[property]);
			if (value !== 0 && !spacing.includes(value)) report(element, property === "rowGap" ? "row-gap" : "column-gap", `${value}px`);
		}
		for (const corner of ["TopLeft", "TopRight", "BottomRight", "BottomLeft"]) {
			const value = style[`border${corner}Radius`];
			if (value !== "0px" && !radii.includes(value)) report(element, "border-radius", value);
		}
		const hasOwnText = [...element.childNodes].some((node) => node.nodeType === Node.TEXT_NODE && node.textContent.trim() !== "");
		if (hasOwnText || ["INPUT", "SELECT", "TEXTAREA"].includes(element.tagName)) {
			const size = px(style.fontSize);
			if (!fontSizes.includes(size)) report(element, "font-size", `${size}px`);
			if (!weights.includes(style.fontWeight)) report(element, "font-weight", style.fontWeight);
		}
		if (style.boxShadow !== "none" && !shadows.includes(style.boxShadow)) report(element, "box-shadow", style.boxShadow);
	}
	return findings;
}

/** The first visible element of a selector as a stable handle for a state probe, or null. */
export function firstVisible(selector) {
	return [...document.querySelectorAll(selector)].some((candidate) => {
		const rect = candidate.getBoundingClientRect();
		return rect.width > 1 && rect.height > 1 && !candidate.closest("[hidden]");
	});
}

/**
 * Computed colours of a throw-away element that carries the shared component classes and a state attribute. A state that cannot
 * be reached by a pointer in a stable way (disabled, pressed) is judged on the real shared selectors this way; the element is removed again.
 */
export function probeElement({ tag, className, attributes = {} }) {
	const element = document.createElement(tag);
	element.className = className;
	element.textContent = "probe";
	for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
	(document.querySelector("main#main-content") ?? document.body).append(element);
	element.style.transition = "none";
	const style = getComputedStyle(element);
	const result = {
		background: style.backgroundColor,
		color: style.color,
		borderColor: style.borderTopColor,
		cursor: style.cursor,
		height: Math.round(element.getBoundingClientRect().height * 100) / 100,
	};
	element.remove();
	return result;
}

/** Computed colours of the element a selector first matches, for a state a pointer holds (hover). */
export function colorsOf(element) {
	const style = getComputedStyle(element);
	return { background: style.backgroundColor, color: style.color, borderColor: style.borderTopColor };
}

/** Adds throw-away elements that carry shared component classes, so a variant that no page of the test server renders is still measured. */
export function addProbes(specs) {
	const host = document.querySelector("main#main-content") ?? document.body;
	for (const { tag, className } of specs) {
		const element = document.createElement(tag);
		element.className = className;
		element.setAttribute("data-design-probe", "");
		element.textContent = "probe";
		host.append(element);
	}
}

/** Removes the elements added by `addProbes`. */
export function removeProbes() {
	for (const element of document.querySelectorAll("[data-design-probe]")) element.remove();
}
