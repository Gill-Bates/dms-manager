//
// tests/layout/browser/a11y-measure.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Browser-side measurements for contrast, focus perceivability and theme values. Every exported function is
// passed to page.evaluate, so each one is self-contained. They supplement axe-core and are no WCAG proof alone.

/**
 * The lowest contrast per tier of the visible text and icons below `root`.
 * Tiers (WCAG 2.2 1.4.3 and 1.4.11): normal text 4.5:1, large text 3:1, icon glyphs 3:1.
 * Disabled controls are exempt; DESIGN.md states no stricter standard for them.
 * The application shell's radial tint is sampled at the text box; other gradients and images are unmeasured.
 */
export function measureContrast({ root }) {
	const scope = document.querySelector(root) ?? document.body;
	const probe = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
	const parse = (value) => {
		probe.clearRect(0, 0, 1, 1);
		probe.fillStyle = "#000";
		probe.fillStyle = value;
		probe.fillRect(0, 0, 1, 1);
		const [r, g, b, a] = probe.getImageData(0, 0, 1, 1).data;
		return { r, g, b, a: a / 255 };
	};
	const over = (top, bottom) => {
		const a = top.a + bottom.a * (1 - top.a);
		const mix = (t, b) => (a === 0 ? 0 : (t * top.a + b * bottom.a * (1 - top.a)) / a);
		return { r: mix(top.r, bottom.r), g: mix(top.g, bottom.g), b: mix(top.b, bottom.b), a };
	};
	const luminance = ({ r, g, b }) => {
		const [red, green, blue] = [r, g, b].map((channel) => {
			const unit = channel / 255;
			return unit <= 0.03928 ? unit / 12.92 : ((unit + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
	};
	const ratioOf = (one, two) => {
		const [high, low] = [luminance(one), luminance(two)].sort((x, y) => y - x);
		return (high + 0.05) / (low + 0.05);
	};
	const gradientAt = (node, target) => {
		const image = getComputedStyle(node).backgroundImage;
		const prefix = "radial-gradient(";
		if (!node.matches(".app-main") || !image.startsWith(prefix) || !image.endsWith(")")) return null;
		const parts = [];
		let depth = 0;
		let start = prefix.length;
		for (let index = start; index < image.length - 1; index += 1) {
			if (image[index] === "(") depth += 1;
			else if (image[index] === ")") depth -= 1;
			else if (image[index] === "," && depth === 0) {
				parts.push(image.slice(start, index).trim());
				start = index + 1;
			}
		}
		parts.push(image.slice(start, -1).trim());
		if (parts.length !== 3) return null;
		const shape = parts[0].match(/^(?:ellipse\s+)?([\d.]+)%\s+([\d.]+)%(?:\s+at\s+([\d.]+)%\s+([\d.]+)%)?$/);
		if (!shape) return null;
		const parseStop = (stop) => {
			const open = stop.indexOf("(");
			let end = stop.search(/\s/);
			if (open >= 0) {
				depth = 0;
				for (let index = open; index < stop.length; index += 1) {
					if (stop[index] === "(") depth += 1;
					else if (stop[index] === ")") {
						depth -= 1;
						if (depth === 0) {
							end = index + 1;
							break;
						}
					}
				}
			}
			if (end < 0) end = stop.length;
			const value = stop.slice(0, end).trim();
			const position = stop.slice(end).trim();
			if (!CSS.supports("color", value) || (position && !/^\d*\.?\d+%$/.test(position))) return null;
			return { color: parse(value), position: position ? Number.parseFloat(position) / 100 : null };
		};
		const first = parseStop(parts[1]);
		const last = parseStop(parts[2]);
		if (!first || !last || (first.position !== null && first.position !== 0) || (last.position !== null && last.position !== 1) || last.color.a !== 0) return null;
		const bounds = node.getBoundingClientRect();
		const targetBounds = target.getBoundingClientRect();
		const rx = bounds.width * Number(shape[1]) / 100;
		const ry = bounds.height * Number(shape[2]) / 100;
		if (rx <= 0 || ry <= 0) return null;
		const cx = bounds.left + bounds.width * Number(shape[3] ?? 50) / 100;
		const cy = bounds.top + bounds.height * Number(shape[4] ?? 50) / 100;
		const x = Math.min(Math.max(cx, targetBounds.left), targetBounds.right);
		const y = Math.min(Math.max(cy, targetBounds.top), targetBounds.bottom);
		const progress = Math.min(1, Math.hypot((x - cx) / rx, (y - cy) / ry));
		const alpha = first.color.a * (1 - progress) + last.color.a * progress;
		const channel = (name) => alpha === 0 ? 0 : (first.color[name] * first.color.a * (1 - progress) + last.color[name] * last.color.a * progress) / alpha;
		return { r: channel("r"), g: channel("g"), b: channel("b"), a: alpha };
	};
	const canvasColor = () => {
		const sample = document.createElement("span");
		sample.style.backgroundColor = "Canvas";
		document.body.append(sample);
		const color = parse(getComputedStyle(sample).backgroundColor);
		sample.remove();
		return color;
	};
	// Composites the stacked ancestor backgrounds (semi-transparent layers included) from the first opaque one down.
	const backdrop = (start, target = start) => {
		const layers = [];
		for (let node = start; node; node = node.parentElement) {
			const style = getComputedStyle(node);
			const color = parse(style.backgroundColor);
			const gradient = style.backgroundImage === "none" ? null : gradientAt(node, target);
			if (style.backgroundImage !== "none" && !gradient) return null;
			const layer = gradient ? over(gradient, color) : color;
			if (layer.a > 0) layers.push(layer);
			if (layer.a >= 1) break;
		}
		return layers.reduceRight((below, layer) => over(layer, below), canvasColor());
	};
	const opacityOf = (element) => {
		let value = 1;
		for (let node = element; node; node = node.parentElement) value *= Number(getComputedStyle(node).opacity);
		return value;
	};
	const describe = (element) => element.tagName.toLowerCase() + (element.className && typeof element.className === "string" ? `.${element.className.trim().split(/\s+/).join(".")}` : "");
	const result = { worst: null, measured: 0, unmeasured: [] };
	const walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT);
	const seen = new Set();
	for (let node = walker.nextNode(); node; node = walker.nextNode()) {
		const element = node.parentElement;
		if (!node.textContent.trim() || !element || seen.has(element) || ["SCRIPT", "STYLE", "OPTION"].includes(element.tagName)) continue;
		seen.add(element);
		const style = getComputedStyle(element);
		const box = element.getBoundingClientRect();
		if (!element.checkVisibility({ checkVisibilityCSS: true }) || box.width <= 1 || box.height <= 1 || style.clipPath !== "none") continue;
		if (element.closest(":disabled, [aria-disabled='true']")) continue;
		const below = backdrop(element, element);
		if (!below) {
			result.unmeasured.push(describe(element));
			continue;
		}
		const icon = Boolean(element.closest(".material-icons"));
		const size = Number.parseFloat(style.fontSize);
		const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
		const required = icon || large ? 3 : 4.5;
		const textColor = parse(style.color);
		const effective = over({ ...textColor, a: textColor.a * opacityOf(element) }, below);
		const ratio = ratioOf(effective, below);
		result.measured += 1;
		const margin = ratio / required;
		if (!result.worst || margin < result.worst.margin) {
			result.worst = { ratio, required, margin, tier: icon ? "icon" : large ? "large text" : "normal text", selector: describe(element), text: node.textContent.trim().slice(0, 40), colors: `${style.color} on ${Math.round(below.r)},${Math.round(below.g)},${Math.round(below.b)}` };
		}
	}
	return result;
}

/** Functional control boundaries (inputs, selects, comboboxes, segmented options) against their surroundings, 3:1. */
export function measureControlBoundaries() {
	const probe = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
	const parse = (value) => {
		probe.clearRect(0, 0, 1, 1);
		probe.fillStyle = "#000";
		probe.fillStyle = value;
		probe.fillRect(0, 0, 1, 1);
		const [r, g, b, a] = probe.getImageData(0, 0, 1, 1).data;
		return { r, g, b, a: a / 255 };
	};
	const over = (top, bottom) => {
		const a = top.a + bottom.a * (1 - top.a);
		const mix = (t, b) => (a === 0 ? 0 : (t * top.a + b * bottom.a * (1 - top.a)) / a);
		return { r: mix(top.r, bottom.r), g: mix(top.g, bottom.g), b: mix(top.b, bottom.b), a };
	};
	const luminance = ({ r, g, b }) => {
		const [red, green, blue] = [r, g, b].map((channel) => {
			const unit = channel / 255;
			return unit <= 0.03928 ? unit / 12.92 : ((unit + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
	};
	const ratioOf = (one, two) => {
		const [high, low] = [luminance(one), luminance(two)].sort((x, y) => y - x);
		return (high + 0.05) / (low + 0.05);
	};
	const gradientAt = (node, target) => {
		const image = getComputedStyle(node).backgroundImage;
		const prefix = "radial-gradient(";
		if (!node.matches(".app-main") || !image.startsWith(prefix) || !image.endsWith(")")) return null;
		const parts = [];
		let depth = 0;
		let start = prefix.length;
		for (let index = start; index < image.length - 1; index += 1) {
			if (image[index] === "(") depth += 1;
			else if (image[index] === ")") depth -= 1;
			else if (image[index] === "," && depth === 0) {
				parts.push(image.slice(start, index).trim());
				start = index + 1;
			}
		}
		parts.push(image.slice(start, -1).trim());
		if (parts.length !== 3) return null;
		const shape = parts[0].match(/^(?:ellipse\s+)?([\d.]+)%\s+([\d.]+)%(?:\s+at\s+([\d.]+)%\s+([\d.]+)%)?$/);
		if (!shape) return null;
		const parseStop = (stop) => {
			const open = stop.indexOf("(");
			let end = stop.search(/\s/);
			if (open >= 0) {
				depth = 0;
				for (let index = open; index < stop.length; index += 1) {
					if (stop[index] === "(") depth += 1;
					else if (stop[index] === ")") {
						depth -= 1;
						if (depth === 0) {
							end = index + 1;
							break;
						}
					}
				}
			}
			if (end < 0) end = stop.length;
			const value = stop.slice(0, end).trim();
			const position = stop.slice(end).trim();
			if (!CSS.supports("color", value) || (position && !/^\d*\.?\d+%$/.test(position))) return null;
			return { color: parse(value), position: position ? Number.parseFloat(position) / 100 : null };
		};
		const first = parseStop(parts[1]);
		const last = parseStop(parts[2]);
		if (!first || !last || (first.position !== null && first.position !== 0) || (last.position !== null && last.position !== 1) || last.color.a !== 0) return null;
		const bounds = node.getBoundingClientRect();
		const targetBounds = target.getBoundingClientRect();
		const rx = bounds.width * Number(shape[1]) / 100;
		const ry = bounds.height * Number(shape[2]) / 100;
		if (rx <= 0 || ry <= 0) return null;
		const cx = bounds.left + bounds.width * Number(shape[3] ?? 50) / 100;
		const cy = bounds.top + bounds.height * Number(shape[4] ?? 50) / 100;
		const x = Math.min(Math.max(cx, targetBounds.left), targetBounds.right);
		const y = Math.min(Math.max(cy, targetBounds.top), targetBounds.bottom);
		const progress = Math.min(1, Math.hypot((x - cx) / rx, (y - cy) / ry));
		const alpha = first.color.a * (1 - progress) + last.color.a * progress;
		const channel = (name) => alpha === 0 ? 0 : (first.color[name] * first.color.a * (1 - progress) + last.color[name] * last.color.a * progress) / alpha;
		return { r: channel("r"), g: channel("g"), b: channel("b"), a: alpha };
	};
	const backdrop = (start, target = start) => {
		const layers = [];
		for (let node = start; node; node = node.parentElement) {
			const style = getComputedStyle(node);
			const color = parse(style.backgroundColor);
			const gradient = style.backgroundImage === "none" ? null : gradientAt(node, target);
			if (style.backgroundImage !== "none" && !gradient) return null;
			const layer = gradient ? over(gradient, color) : color;
			if (layer.a > 0) layers.push(layer);
			if (layer.a >= 1) break;
		}
		return layers.reduceRight((below, layer) => over(layer, below), { r: 255, g: 255, b: 255, a: 1 });
	};
	const selector = [
		"input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button])",
		"select", "textarea", "[role=combobox]", ".ui-segmented-option",
	].join(", ");
	const findings = [];
	let measured = 0;
	for (const control of document.querySelectorAll(selector)) {
		if (!control.checkVisibility({ checkVisibilityCSS: true }) || control.matches(":disabled")) continue;
		const style = getComputedStyle(control);
		const around = backdrop(control.parentElement, control.parentElement);
		if (!around) continue;
		measured += 1;
		// A control is identified by its border or, alternatively, by a fill that contrasts with its surroundings.
		const edge = Number.parseFloat(style.borderTopWidth) > 0 && style.borderTopStyle !== "none" ? parse(style.borderTopColor) : { r: 0, g: 0, b: 0, a: 0 };
		const fill = parse(style.backgroundColor);
		const edgeRatio = edge.a > 0 ? ratioOf(over(edge, around), around) : 1;
		const fillRatio = fill.a > 0 ? ratioOf(over(fill, around), around) : 1;
		const best = Math.max(edgeRatio, fillRatio);
		if (best < 3) findings.push(`${control.tagName.toLowerCase()}${control.id ? `#${control.id}` : ""}: ${best.toFixed(2)}:1`);
	}
	return { measured, findings };
}

/**
 * What the focused element offers as a focus indicator and whether it is reachable; sticky and fixed parts must
 * not cover it. The indicator is an outline or a box-shadow ring, so the check does not freeze the technique.
 */
export function measureFocus() {
	const element = document.activeElement;
	const probe = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
	const parse = (value) => {
		probe.clearRect(0, 0, 1, 1);
		probe.fillStyle = "#000";
		probe.fillStyle = value;
		probe.fillRect(0, 0, 1, 1);
		const [r, g, b, a] = probe.getImageData(0, 0, 1, 1).data;
		return { r, g, b, a: a / 255 };
	};
	const over = (top, bottom) => {
		const a = top.a + bottom.a * (1 - top.a);
		const mix = (t, b) => (a === 0 ? 0 : (t * top.a + b * bottom.a * (1 - top.a)) / a);
		return { r: mix(top.r, bottom.r), g: mix(top.g, bottom.g), b: mix(top.b, bottom.b), a };
	};
	const luminance = ({ r, g, b }) => {
		const [red, green, blue] = [r, g, b].map((channel) => {
			const unit = channel / 255;
			return unit <= 0.03928 ? unit / 12.92 : ((unit + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
	};
	const ratioOf = (one, two) => {
		const [high, low] = [luminance(one), luminance(two)].sort((x, y) => y - x);
		return (high + 0.05) / (low + 0.05);
	};
	const gradientAt = (node, target) => {
		const image = getComputedStyle(node).backgroundImage;
		const prefix = "radial-gradient(";
		if (!node.matches(".app-main") || !image.startsWith(prefix) || !image.endsWith(")")) return null;
		const parts = [];
		let depth = 0;
		let start = prefix.length;
		for (let index = start; index < image.length - 1; index += 1) {
			if (image[index] === "(") depth += 1;
			else if (image[index] === ")") depth -= 1;
			else if (image[index] === "," && depth === 0) {
				parts.push(image.slice(start, index).trim());
				start = index + 1;
			}
		}
		parts.push(image.slice(start, -1).trim());
		if (parts.length !== 3) return null;
		const shape = parts[0].match(/^(?:ellipse\s+)?([\d.]+)%\s+([\d.]+)%(?:\s+at\s+([\d.]+)%\s+([\d.]+)%)?$/);
		if (!shape) return null;
		const parseStop = (stop) => {
			const open = stop.indexOf("(");
			let end = stop.search(/\s/);
			if (open >= 0) {
				depth = 0;
				for (let index = open; index < stop.length; index += 1) {
					if (stop[index] === "(") depth += 1;
					else if (stop[index] === ")") {
						depth -= 1;
						if (depth === 0) {
							end = index + 1;
							break;
						}
					}
				}
			}
			if (end < 0) end = stop.length;
			const value = stop.slice(0, end).trim();
			const position = stop.slice(end).trim();
			if (!CSS.supports("color", value) || (position && !/^\d*\.?\d+%$/.test(position))) return null;
			return { color: parse(value), position: position ? Number.parseFloat(position) / 100 : null };
		};
		const first = parseStop(parts[1]);
		const last = parseStop(parts[2]);
		if (!first || !last || (first.position !== null && first.position !== 0) || (last.position !== null && last.position !== 1) || last.color.a !== 0) return null;
		const bounds = node.getBoundingClientRect();
		const targetBounds = target.getBoundingClientRect();
		const rx = bounds.width * Number(shape[1]) / 100;
		const ry = bounds.height * Number(shape[2]) / 100;
		if (rx <= 0 || ry <= 0) return null;
		const cx = bounds.left + bounds.width * Number(shape[3] ?? 50) / 100;
		const cy = bounds.top + bounds.height * Number(shape[4] ?? 50) / 100;
		const x = Math.min(Math.max(cx, targetBounds.left), targetBounds.right);
		const y = Math.min(Math.max(cy, targetBounds.top), targetBounds.bottom);
		const progress = Math.min(1, Math.hypot((x - cx) / rx, (y - cy) / ry));
		const alpha = first.color.a * (1 - progress) + last.color.a * progress;
		const channel = (name) => alpha === 0 ? 0 : (first.color[name] * first.color.a * (1 - progress) + last.color[name] * last.color.a * progress) / alpha;
		return { r: channel("r"), g: channel("g"), b: channel("b"), a: alpha };
	};
	const backdrop = (start, target = start) => {
		const layers = [];
		for (let node = start; node; node = node.parentElement) {
			const style = getComputedStyle(node);
			const color = parse(style.backgroundColor);
			const gradient = style.backgroundImage === "none" ? null : gradientAt(node, target);
			if (style.backgroundImage !== "none" && !gradient) return null;
			const layer = gradient ? over(gradient, color) : color;
			if (layer.a > 0) layers.push(layer);
			if (layer.a >= 1) break;
		}
		return layers.reduceRight((below, layer) => over(layer, below), { r: 255, g: 255, b: 255, a: 1 });
	};
	const style = getComputedStyle(element);
	const box = element.getBoundingClientRect();
	const around = backdrop(element.parentElement, element);
	const indicators = [];
	const outlineWidth = Number.parseFloat(style.outlineWidth);
	if (style.outlineStyle !== "none" && outlineWidth > 0) {
		indicators.push({ kind: "outline", width: outlineWidth, color: parse(style.outlineColor) });
	}
	// Computed box-shadow values are "color offset-x offset-y blur spread [inset]" comma separated outside of rgb().
	for (const shadow of style.boxShadow === "none" ? [] : style.boxShadow.split(/,(?![^(]*\))/)) {
		const color = shadow.match(/(rgba?|color)\([^)]*\)/)?.[0];
		const numbers = shadow.replace(color ?? "", "").match(/-?[\d.]+px/g)?.map(Number.parseFloat) ?? [];
		const [, , blur = 0, spread = 0] = numbers;
		if (color && !shadow.includes("inset") && spread + blur > 0 && spread > 0) {
			indicators.push({ kind: "box-shadow", width: spread, color: parse(color) });
		}
	}
	const visible = indicators
		.filter((indicator) => indicator.color.a > 0)
		.map((indicator) => ({ ...indicator, ratio: around ? ratioOf(over(indicator.color, around), around) : null }));
	const best = visible.sort((one, two) => (two.width >= 2) - (one.width >= 2) || (two.ratio ?? 0) - (one.ratio ?? 0))[0] ?? null;
	// The point must be inside the viewport part of the element, and the topmost element there must belong to it.
	const left = Math.max(box.left, 0);
	const right = Math.min(box.right, window.innerWidth);
	const top = Math.max(box.top, 0);
	const bottom = Math.min(box.bottom, window.innerHeight);
	const hit = right > left && bottom > top ? document.elementFromPoint((left + right) / 2, (top + bottom) / 2) : null;
	const covered = !hit || !(hit === element || element.contains(hit) || hit.contains(element));
	return {
		tag: element.tagName.toLowerCase(),
		label: (element.getAttribute("aria-label") || element.textContent || element.id).trim().slice(0, 40),
		rendered: box.width > 0 && box.height > 0,
		best: best && { kind: best.kind, width: best.width, ratio: best.ratio },
		covered,
		coveredBy: covered && hit ? hit.tagName.toLowerCase() + (hit.className ? `.${String(hit.className).split(/\s+/)[0]}` : "") : "",
	};
}

/** The resolved semantic colour values and the effective colour scheme of the current theme state. */
export function themeSnapshot() {
	const root = document.documentElement;
	const names = new Set();
	const visit = (rules) => {
		for (const rule of rules) {
			if (rule.style) for (const property of rule.style) if (property.startsWith("--color-")) names.add(property);
			if (rule.cssRules) visit(rule.cssRules);
		}
	};
	for (const sheet of document.styleSheets) {
		try {
			visit(sheet.cssRules);
		} catch {
			// A cross-origin sheet cannot be read; the DMS sheets are same-origin.
		}
	}
	const sample = document.createElement("span");
	document.body.append(sample);
	const tokens = {};
	for (const name of [...names].sort()) {
		sample.style.color = "";
		sample.style.color = `var(${name})`;
		tokens[name] = getComputedStyle(sample).color;
	}
	sample.remove();
	const declared = getComputedStyle(root).colorScheme.split(/\s+/).filter((word) => word === "light" || word === "dark");
	// "light dark" lets the user agent follow the operating system, which is the resolved scheme of the system choice.
	const scheme = declared.length === 1 ? declared[0] : window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
	const body = getComputedStyle(document.body);
	return {
		choice: root.getAttribute("data-theme"),
		derived: root.getAttribute("data-bs-theme"),
		scheme,
		tokens,
		canvas: body.backgroundColor,
		text: body.color,
	};
}

/** Every ARIA or label reference of the page that points to a missing id. */
export function brokenReferences() {
	const broken = [];
	const attributes = ["aria-labelledby", "aria-describedby", "aria-controls", "aria-owns", "aria-activedescendant", "aria-details", "aria-errormessage", "aria-flowto"];
	for (const element of document.querySelectorAll(attributes.map((name) => `[${name}]`).join(", "))) {
		for (const name of attributes) {
			for (const id of (element.getAttribute(name) ?? "").split(/\s+/).filter(Boolean)) {
				if (!document.getElementById(id)) broken.push(`${element.tagName.toLowerCase()}[${name}="${id}"]`);
			}
		}
	}
	for (const label of document.querySelectorAll("label[for]")) {
		if (!document.getElementById(label.getAttribute("for"))) broken.push(`label[for="${label.getAttribute("for")}"]`);
	}
	return broken;
}
