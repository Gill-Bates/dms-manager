//
// tests/layout/browser/layout-measure.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Browser-side geometry measurement of clipping, overlap and reachability (DMS-RESP-001, DMS-RESP-003, DMS-RESP-004,
// DMS-SHELL-003, DMS-SCROLL-003, DMS-MEAS-002). Each function is serialised into the page, so it has no outside references.

/** Sub-pixel layout rounding, not a design allowance (DMS-NORM-004). */
export const GEOMETRY_TOLERANCE = 1;
/** Controls touching edge to edge are not overlapping; two CSS px of shared box is a real collision. */
export const OVERLAP_MIN = 2;

/**
 * Measures the rendered geometry of the visible elements below `root`, then probes every control for reachability.
 * Returns plain data: `issues` (rule, selector, detail), the deliberate horizontal scroll `regions` with their checks,
 * and counts so a vacuous run is detectable. Scrolls the page while probing, so call it last on a page state.
 */
export function measureLayout({ root: rootSelector, tolerance, overlapMin }) {
	const root = rootSelector ? document.querySelector(rootSelector) : document.body;
	const issues = [];
	const note = (rule, element, detail) => issues.push({ rule, selector: describe(element), detail });
	const viewportWidth = document.documentElement.clientWidth;
	const FOCUSABLE = 'a[href], button, input:not([type="hidden"]), select, textarea, summary, [tabindex]:not([tabindex="-1"])';
	// A tab stop on a panel or a scroll region only makes the container reachable; the controls inside are judged on their own.
	const CONTROLS = `a[href], button, input:not([type="hidden"]), select, textarea, summary, [role="button"], [role="tab"], [tabindex]:not([tabindex="-1"]):not([role="tabpanel"]):not([role="region"])`;

	// A disabled, inert, hidden or tabindex="-1" control gives the keyboard no way into a scroll region.
	function tabbableControl(element) {
		return element.tabIndex >= 0 && !element.matches(":disabled") && !element.closest("[inert]") && rendered(element);
	}
	function describe(element) {
		const id = element.id ? `#${element.id}` : "";
		const classes = [...element.classList].slice(0, 2).map((name) => `.${name}`).join("");
		const text = (element.getAttribute("aria-label") || element.textContent || "").trim().replace(/\s+/g, " ").slice(0, 28);
		return `${element.tagName.toLowerCase()}${id}${classes}${text ? ` "${text}"` : ""}`;
	}
	const styleOf = (element) => getComputedStyle(element);
	function rendered(element) {
		if (element.ownerSVGElement || element.tagName === "CANVAS") return false;
		// The browser keeps a box for the body of a closed disclosure, but the user sees none of it.
		for (let node = element.parentElement; node; node = node.parentElement) {
			if (node.matches("details:not([open])") && !node.querySelector(":scope > summary")?.contains(element)) return false;
		}
		const style = styleOf(element);
		if (style.display === "none" || style.visibility !== "visible") return false;
		const box = element.getBoundingClientRect();
		if (box.width <= 0 || box.height <= 0) return false;
		// The standard visually hidden pattern is a 1 px box by design.
		return !(style.position === "absolute" && (box.width <= 1 || box.height <= 1));
	}
	/** The box inside the border of a clipping container, where its content is visible. */
	function innerBox(container) {
		const box = container.getBoundingClientRect();
		return { left: box.left + container.clientLeft, top: box.top + container.clientTop, right: box.left + container.clientLeft + container.clientWidth, bottom: box.top + container.clientTop + container.clientHeight };
	}
	/** Whether `container` clips `element`: a fixed box ignores it, an absolute box only if the container lies inside its containing block. */
	function clips(container, element, position) {
		if (position === "fixed") return false;
		if (position === "absolute" && element.offsetParent && !element.offsetParent.contains(container) && element.offsetParent !== container) return false;
		const style = styleOf(container);
		return style.overflowX !== "visible" || style.overflowY !== "visible";
	}
	const ancestorsOf = (element) => {
		const list = [];
		// A modal dialog is painted in the top layer: the clipping of its DOM ancestors does not reach it.
		if (element.matches("dialog:modal")) return list;
		for (let node = element.parentElement; node && node !== document.documentElement; node = node.parentElement) {
			list.push(node);
			if (node.matches("dialog:modal")) break;
		}
		return list;
	};
	const SCROLLS = new Set(["auto", "scroll"]);

	const regions = new Map();
	const clipped = new Map();
	function noteClipped(container, element, axis) {
		const key = `${axis}:${describe(container)}`;
		const entry = clipped.get(key) ?? { container, axis, count: 0, first: element };
		entry.count += 1;
		clipped.set(key, entry);
	}

	const everything = [root, ...root.querySelectorAll("*")].filter(rendered);
	for (const element of everything) {
		if (element === document.body || element === document.documentElement) continue;
		const box = element.getBoundingClientRect();
		const position = styleOf(element).position;
		let handled = false;
		for (const container of ancestorsOf(element)) {
			if (!clips(container, element, position)) continue;
			const style = styleOf(container);
			const inner = innerBox(container);
			const beyondX = box.right > inner.right + tolerance || box.left < inner.left - tolerance;
			const beyondY = box.bottom > inner.bottom + tolerance || box.top < inner.top - tolerance;
			if (beyondX) {
				if (SCROLLS.has(style.overflowX)) regions.set(container, true);
				else noteClipped(container, element, "x");
				handled = true;
				break;
			}
			if (beyondY && !SCROLLS.has(style.overflowY)) {
				noteClipped(container, element, "y");
				handled = true;
				break;
			}
			if (beyondY) {
				handled = true;
				break;
			}
		}
		// A box outside the viewport with no scroll or clip responsible for it is page-level overflow.
		if (!handled && position !== "fixed" && (box.right > viewportWidth + tolerance || box.left < -tolerance)) note("outside-viewport", element, `spans ${Math.round(box.left)} to ${Math.round(box.right)} px of a ${viewportWidth} px viewport`);
		// Content that overflows its own clipping box: text without a wrapper, a fixed height, an ellipsis.
		const style = styleOf(element);
		const clipsX = style.overflowX === "hidden" || style.overflowX === "clip";
		const clipsY = style.overflowY === "hidden" || style.overflowY === "clip";
		if (clipsX && element.scrollWidth > element.clientWidth + tolerance) note(style.textOverflow === "ellipsis" ? "truncated-text" : "clipped-content", element, `content ${element.scrollWidth} px in a ${element.clientWidth} px box (x)`);
		else if (clipsY && element.scrollHeight > element.clientHeight + tolerance) note("clipped-content", element, `content ${element.scrollHeight} px in a ${element.clientHeight} px box (y)`);
		// A horizontally scrolling element with overflowing content is a region to validate.
		if (SCROLLS.has(style.overflowX) && element.scrollWidth > element.clientWidth + tolerance) regions.set(element, true);
	}
	for (const { container, axis, count, first } of clipped.values()) {
		note("clipped-content", container, `${count} element(s) beyond its overflow-hidden box (${axis}); first: ${describe(first)}`);
	}

	// The page itself must not scroll sideways, and no page owner may do so on its behalf.
	for (const element of [document.documentElement, document.body]) {
		if (element.scrollWidth > element.clientWidth + tolerance) note("page-overflow", element, `scrollWidth ${element.scrollWidth} px over clientWidth ${element.clientWidth} px`);
	}
	const main = document.querySelector("main");
	const regionReport = [];
	for (const element of regions.keys()) {
		if (element.contains(main)) {
			note("page-overflow", element, "a page owner scrolls sideways");
			continue;
		}
		const named = Boolean(element.getAttribute("aria-label") || element.getAttribute("aria-labelledby"));
		const focusable = [...element.querySelectorAll(FOCUSABLE)].some(tabbableControl);
		const tabbable = element.tabIndex >= 0 && element.hasAttribute("tabindex");
		// DMS-SCROLL-003: a scroll region is keyboard reachable through its own tab stop and a name, or through the controls it holds.
		if (!focusable && !(tabbable && named)) note("scroll-region-unreachable", element, "no focusable content and no named tab stop");
		element.scrollLeft = element.scrollWidth;
		let rightmost = 0;
		const inner = innerBox(element);
		for (const child of element.querySelectorAll("*")) {
			if (!rendered(child)) continue;
			rightmost = Math.max(rightmost, child.getBoundingClientRect().right);
		}
		const reachable = rightmost <= inner.right + tolerance;
		const own = element.getBoundingClientRect();
		const inViewport = own.left >= -tolerance && own.right <= viewportWidth + tolerance;
		if (!reachable) note("scroll-region-content", element, `content ends ${Math.round(rightmost - inner.right)} px beyond the region at the end of its scroll`);
		if (!inViewport) note("scroll-region-content", element, `region spans ${Math.round(own.left)} to ${Math.round(own.right)} px of a ${viewportWidth} px viewport`);
		element.scrollLeft = 0;
		regionReport.push({ selector: describe(element), named, focusable, tabbable, reachable, inViewport });
	}

	// Controls: visible part, pairwise overlap, then reachability by scrolling and a hit test at the centre.
	const controls = everything.filter((element) => element.matches(CONTROLS));
	function visibleBox(element) {
		const box = element.getBoundingClientRect();
		let { left, top, right, bottom } = box;
		for (const container of ancestorsOf(element)) {
			if (!clips(container, element, styleOf(element).position)) continue;
			const inner = innerBox(container);
			left = Math.max(left, inner.left);
			top = Math.max(top, inner.top);
			right = Math.min(right, inner.right);
			bottom = Math.min(bottom, inner.bottom);
		}
		return { left, top, right, bottom };
	}
	// An inline control that wraps over several lines (a link in a sentence) is drawn in one box per line; its union box would overlap its neighbours.
	function fragmentsOf(element, box) {
		if (styleOf(element).display !== "inline") return [box];
		const lines = [...element.getClientRects()].filter((rect) => rect.width > 0 && rect.height > 0);
		if (lines.length < 2) return [box];
		return lines.map((rect) => ({ left: Math.max(rect.left, box.left), top: Math.max(rect.top, box.top), right: Math.min(rect.right, box.right), bottom: Math.min(rect.bottom, box.bottom) }));
	}
	const boxes = controls.map((element) => ({ element, box: visibleBox(element) })).filter(({ box }) => box.right > box.left && box.bottom > box.top)
		.map((entry) => ({ ...entry, fragments: fragmentsOf(entry.element, entry.box) }));
	for (let first = 0; first < boxes.length; first += 1) {
		for (let second = first + 1; second < boxes.length; second += 1) {
			const a = boxes[first];
			const b = boxes[second];
			if (a.element.contains(b.element) || b.element.contains(a.element)) continue;
			for (const left of a.fragments) {
				for (const right of b.fragments) {
					const width = Math.min(left.right, right.right) - Math.max(left.left, right.left);
					const height = Math.min(left.bottom, right.bottom) - Math.max(left.top, right.top);
					if (width > overlapMin && height > overlapMin) note("controls-overlap", a.element, `overlaps ${describe(b.element)} by ${Math.round(width)} x ${Math.round(height)} px`);
				}
			}
		}
	}
	// Important text roles: a heading, description, label, status or table cell must not be drawn over another one.
	const TEXT_ROLES = 'h1, h2, h3, h4, h5, h6, p, label, legend, caption, figcaption, th, td, dt, dd, li, [role="status"], [role="alert"], [role="heading"]';
	const INSIDE_CONTROL = 'button, a[href], summary, [role="button"], [role="tab"]';
	// The text of the element and of its plain descendants is measured, one box per line, clipped to what is visible; a descendant with a role of its own
	// (heading, control) has its own entry, and a hidden descendant draws nothing.
	function textLines(element) {
		const visible = visibleBox(element);
		const found = [];
		const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
		for (let node = walker.nextNode(); node; node = walker.nextNode()) {
			if (!node.textContent.trim()) continue;
			const owner = node.parentElement;
			if (!owner.checkVisibility() || owner.closest(`${TEXT_ROLES}, ${INSIDE_CONTROL}`) !== element) continue;
			const range = document.createRange();
			range.selectNodeContents(node);
			for (const rect of range.getClientRects()) {
				const line = { left: Math.max(rect.left, visible.left), top: Math.max(rect.top, visible.top), right: Math.min(rect.right, visible.right), bottom: Math.min(rect.bottom, visible.bottom) };
				if (line.right > line.left && line.bottom > line.top) found.push(line);
			}
		}
		return found;
	}
	const texts = everything.filter((element) => element.matches(TEXT_ROLES) && !element.closest(INSIDE_CONTROL))
		.map((element) => ({ element, lines: textLines(element) })).filter(({ lines }) => lines.length);
	for (let first = 0; first < texts.length; first += 1) {
		for (let second = first + 1; second < texts.length; second += 1) {
			const a = texts[first];
			const b = texts[second];
			const hit = a.lines.some((left) => b.lines.some((right) => Math.min(left.right, right.right) - Math.max(left.left, right.left) > overlapMin
				&& Math.min(left.bottom, right.bottom) - Math.max(left.top, right.top) > overlapMin));
			if (hit) note("text-overlap", a.element, `its text overlaps the text of ${describe(b.element)}`);
		}
	}
	for (const element of controls) {
		element.scrollIntoView({ block: "center", inline: "center" });
		const box = element.getBoundingClientRect();
		const x = Math.min(Math.max(box.left + box.width / 2, 0), window.innerWidth - 1);
		const y = Math.min(Math.max(box.top + box.height / 2, 0), window.innerHeight - 1);
		const inside = box.left < window.innerWidth && box.right > 0 && box.top < window.innerHeight && box.bottom > 0;
		if (!inside) {
			note("control-unreachable", element, `stays outside the viewport after scrolling it into view (${Math.round(box.left)}, ${Math.round(box.top)})`);
			continue;
		}
		// pointer-events: none lets the hit test fall through to an ancestor, which the containment check below would accept.
		if (styleOf(element).pointerEvents === "none" && !element.matches(":disabled, [aria-disabled='true'], .disabled")) {
			note("control-covered", element, "pointer-events: none keeps pointer input from reaching it");
			continue;
		}
		const top = document.elementFromPoint(x, y);
		const related = top && (top === element || element.contains(top) || top.contains(element) || (top.closest("label") && top.closest("label") === element.closest("label")));
		if (!related) note("control-covered", element, `its centre is covered by ${top ? describe(top) : "nothing"}`);
	}
	return { issues, regions: regionReport, counts: { elements: everything.length, controls: controls.length } };
}

/** Root font size and the size of the first heading, to prove that a text scale actually reached the layout. */
export function measureTextScale() {
	const heading = document.querySelector("h1, h2");
	return { root: parseFloat(getComputedStyle(document.documentElement).fontSize), heading: heading ? parseFloat(getComputedStyle(heading).fontSize) : 0 };
}
