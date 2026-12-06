//
// app/static/js/dashboard-layout.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Per-user dashboard editing: GridStack pointer layout, a widget dialog for show and hide, and explicit save or cancel.
"use strict";
(function initializeDashboardLayout(root) {
	const GRID_COLUMNS = 12;
	// Fallbacks only; the geometry comes from the CSS custom properties on the grid (see readGeometry).
	const FALLBACK_CELL_HEIGHT = 224;
	const FALLBACK_GRID_MARGIN = 8;
	const PARK_ROW = 10000;
	const MAX_LAYOUT_ROW = 1000;
	const FALLBACK_MIN_POINTER_GRID_WIDTH = 768;

	function flow(entries) {
		let x = 0;
		let y = 0;
		let rowHeight = 0;
		return entries.map((entry) => {
			if (x + entry.w > GRID_COLUMNS) {
				x = 0;
				y += rowHeight;
				rowHeight = 0;
			}
			const placement = { id: entry.id, x, y, w: entry.w, h: entry.h, hidden: Boolean(entry.hidden) };
			if (!entry.hidden) {
				x += entry.w;
				rowHeight = Math.max(rowHeight, entry.h);
			}
			return placement;
		});
	}

	function flowGroups(heroEntries, tileEntries) {
		return [...flow(heroEntries), ...flow(tileEntries)];
	}

	root.DmsDashboardLayout = { flow, flowGroups, GRID_COLUMNS };
	const doc = root.document;
	if (!doc || !doc.body) {
		return;
	}

	const gridElement = doc.getElementById("dashboard-grid");
	const editor = doc.getElementById("arrange-form");
	const editButton = doc.querySelector("[data-dashboard-edit]");
	const widgetButton = doc.querySelector("[data-dashboard-widgets]");
	const resetButton = doc.querySelector("[data-dashboard-reset]");
	const cancelButton = doc.querySelector("[data-dashboard-cancel]");
	const doneButton = doc.querySelector("[data-dashboard-done]");
	const widgetDialog = doc.getElementById("dashboard-widgets");
	const status = doc.querySelector("[data-dashboard-status]");
	const editingLabel = doc.querySelector("[data-dashboard-editing]");
	if (!gridElement || !editor) {
		return;
	}
	const MAX_TILE_ROWS = Number(gridElement.dataset.maxTileRows);

	const slots = [...gridElement.querySelectorAll(":scope > .grid-stack-item")];
	const byId = new Map(slots.map((slot) => [slot.dataset.tileSlot, slot]));
	const tileOrder = slots.map((slot) => slot.dataset.tileSlot);
	const defaults = new Map(slots.map((slot) => [slot.dataset.tileSlot, {
		id: slot.dataset.tileSlot,
		x: Number(slot.dataset.defaultX),
		y: Number(slot.dataset.defaultY),
		w: Number(slot.dataset.defaultW),
		h: Number(slot.dataset.defaultH),
		hidden: slot.dataset.defaultHidden === "true",
	}]));
	// The hero cards sit in their own row above the grid; they are shown, hidden and ordered, never resized.
	const heroRows = [...editor.querySelectorAll("[data-arrange-hero]")];
	const heroOrder = heroRows.map((row) => row.dataset.arrangeRow);
	const heroDefaults = new Map(heroRows.map((row) => [row.dataset.arrangeRow, {
		id: row.dataset.arrangeRow,
		x: Number(row.dataset.defaultX),
		y: Number(row.dataset.defaultY),
		w: Number(row.dataset.w),
		h: Number(row.dataset.h),
		hidden: false,
	}]));
	let heroDraft = new Map();
	let grid;
	let savedLayout = [];
	let draft = new Map();
	let editing = false;
	let applyingLayout = false;
	let saving = false;
	let resetRequested = false;
	let fitting = false;
	let pointerActive = false;
	let stacked = false;
	let fitFrame = 0;
	const fitRows = new Map();
	let cellHeight = FALLBACK_CELL_HEIGHT;
	let gridMargin = FALLBACK_GRID_MARGIN;
	let minPointerGridWidth = FALLBACK_MIN_POINTER_GRID_WIDTH;

	// A custom property holds unresolved text such as "14rem"; a probe lets the browser turn it into pixels.
	function measureLength(property, fallback) {
		const probe = doc.createElement("div");
		probe.style.setProperty("position", "absolute");
		probe.style.setProperty("visibility", "hidden");
		probe.style.setProperty("pointer-events", "none");
		probe.style.setProperty("border", "0");
		probe.style.setProperty("padding", "0");
		probe.style.setProperty("width", `var(${property}, 0px)`);
		gridElement.append(probe);
		const pixels = probe.getBoundingClientRect().width;
		probe.remove();
		return Number.isFinite(pixels) && pixels > 0 ? pixels : fallback;
	}

	// Returns true when the geometry differs from the one GridStack was configured with.
	function readGeometry() {
		const next = [
			measureLength("--dashboard-cell-height", FALLBACK_CELL_HEIGHT),
			measureLength("--dashboard-grid-margin", FALLBACK_GRID_MARGIN),
			measureLength("--dashboard-pointer-min-width", FALLBACK_MIN_POINTER_GRID_WIDTH),
		];
		const changed = next[0] !== cellHeight || next[1] !== gridMargin;
		[cellHeight, gridMargin, minPointerGridWidth] = next;
		return changed;
	}

	function announce(message) {
		if (status) {
			status.textContent = message;
		}
	}

	function compare(a, b) {
		return a.y - b.y || a.x - b.x || Number(a.hidden) - Number(b.hidden) || tileOrder.indexOf(a.id) - tileOrder.indexOf(b.id);
	}

	function orderedLayout() {
		return [...draft.values()].sort(compare).map((entry) => ({ ...entry }));
	}

	function heroList() {
		const byHeroOrder = (a, b) => a.y - b.y || a.x - b.x || heroOrder.indexOf(a.id) - heroOrder.indexOf(b.id);
		return [...heroDraft.values()].sort(byHeroOrder).map((entry) => ({ ...entry }));
	}

	function fullLayout() {
		return [...heroList(), ...orderedLayout()];
	}

	function normalizeHeroes(entries) {
		const normalized = new Map(heroOrder.map((id) => [id, { ...heroDefaults.get(id) }]));
		for (const candidate of entries) {
			const base = normalized.get(candidate.id);
			if (base && [candidate.x, candidate.y].every(Number.isInteger) && candidate.x >= 0 && candidate.y >= 0) {
				base.x = candidate.x;
				base.y = candidate.y;
				base.hidden = Boolean(candidate.hidden);
			}
		}
		return normalized;
	}

	// The overview fragment is swapped by HTMX, so the cards are looked up again on every call.
	function renderHeroes() {
		const row = doc.getElementById("overview-cards");
		if (!row || heroDraft.size === 0) {
			return;
		}
		const list = heroList();
		for (const entry of list) {
			const card = row.querySelector(`[data-card="${entry.id}"]`);
			if (card) {
				card.hidden = entry.hidden;
				row.append(card);
			}
		}
		row.hidden = list.every((entry) => entry.hidden);
	}

	function visualPosition(entry) {
		return { x: entry.x, y: entry.y, w: entry.w, h: entry.h };
	}

	// Pushes a tile below every tile it overlaps, in reading order, so the result does not depend on GridStack's collision handling.
	function resolvePlacement(entries) {
		const placed = [];
		const result = new Map();
		for (const entry of entries.slice().sort(compare)) {
			let y = entry.y;
			let hit = placed.find((other) => other.x < entry.x + entry.w && entry.x < other.x + other.w && other.y < y + entry.h && y < other.y + other.h);
			while (hit) {
				y = hit.y + hit.h;
				hit = placed.find((other) => other.x < entry.x + entry.w && entry.x < other.x + other.w && other.y < y + entry.h && y < other.y + other.h);
			}
			const position = { id: entry.id, x: entry.x, y, w: entry.w, h: entry.h };
			placed.push(position);
			result.set(entry.id, position);
		}
		return result;
	}

	function applyLayout(entries) {
		const normalized = new Map(tileOrder.map((id) => [id, { ...defaults.get(id) }]));
		for (const candidate of entries) {
			const base = normalized.get(candidate.id);
			if (!base) {
				continue;
			}
			const values = [candidate.x, candidate.y, candidate.w, candidate.h];
			if (!values.every(Number.isInteger) || candidate.x < 0 || candidate.y < 0 || candidate.w < 1 || candidate.w > GRID_COLUMNS || candidate.h < 1 || candidate.h > MAX_TILE_ROWS) {
				continue;
			}
			base.x = candidate.x;
			base.y = candidate.y;
			base.w = candidate.w;
			base.h = candidate.h;
			base.hidden = Boolean(candidate.hidden);
		}
		draft = normalized;
		heroDraft = normalizeHeroes(entries);
		renderHeroes();
		const placement = resolvePlacement([...draft.values()].filter((entry) => !entry.hidden));
		applyingLayout = true;
		grid.batchUpdate();
		try {
			for (let index = 0; index < tileOrder.length; index += 1) {
				const entry = draft.get(tileOrder[index]);
				const slot = byId.get(entry.id);
				if (slot.gridstackNode) {
					grid.update(slot, { x: 0, y: PARK_ROW + index * MAX_TILE_ROWS, w: 1, h: 1 });
				} else if (!entry.hidden) {
					slot.hidden = false;
					grid.makeWidget(slot, { x: 0, y: PARK_ROW + index * MAX_TILE_ROWS, w: 1, h: 1, id: entry.id });
				}
			}
			for (const entry of orderedLayout()) {
				const slot = byId.get(entry.id);
				if (entry.hidden) {
					if (slot.gridstackNode) {
						grid.removeWidget(slot, false, false);
					}
					slot.hidden = true;
					continue;
				}
				slot.hidden = false;
				grid.update(slot, visualPosition(placement.get(entry.id)));
			}
		} finally {
			grid.batchUpdate(false);
			applyingLayout = false;
		}
		if (stacked) {
			orderedLayout().forEach((entry, index) => {
				const slot = byId.get(entry.id);
				const position = gridElement.children[index];
				if (position !== slot) {
					gridElement.insertBefore(slot, position || null);
				}
			});
		}
		refreshEditor();
		scheduleFit();
	}

	function syncDraftFromGrid() {
		if (!grid || stacked) {
			return;
		}
		for (const slot of grid.getGridItems()) {
			const id = slot.dataset.tileSlot;
			const node = slot.gridstackNode;
			const previous = draft.get(id);
			if (previous && node) {
				const h = fitRows.get(id) === node.h ? previous.h : node.h;
			draft.set(id, {
				...previous,
				x: node.x,
				y: editing ? node.y : previous.y,
				w: node.w,
				h: editing ? h : previous.h,
				hidden: false,
			});
			}
		}
	}

	function requiredRows(slot) {
		const tile = slot.querySelector(".tile");
		const content = slot.querySelector(".grid-stack-item-content");
		if (!tile || !content) {
			return 1;
		}
		const save = (element, names) =>
			names.map((name) => [element, name, element.style.getPropertyValue(name), element.style.getPropertyPriority(name)]);
		const saved = [
			...save(content, ["position", "width", "height", "flex", "transition"]),
			...save(tile, ["height", "min-height", "flex-shrink"]),
		];
		const width = content.getBoundingClientRect().width;
		try {
			content.style.setProperty("transition", "none", "important");
			content.style.setProperty("position", "absolute", "important");
			content.style.setProperty("width", `${width}px`, "important");
			content.style.setProperty("height", "auto", "important");
			content.style.setProperty("flex", "0 0 auto", "important");
			tile.style.height = "auto";
			tile.style.minHeight = "0";
			tile.style.flexShrink = "0";
			const height = Math.ceil(tile.getBoundingClientRect().height);
			return Math.min(MAX_TILE_ROWS, Math.max(1, Math.ceil((height + gridMargin * 2) / cellHeight)));
		} finally {
			for (const [element, name, value, priority] of saved) {
				if (value) element.style.setProperty(name, value, priority);
				else element.style.removeProperty(name);
			}
			for (const element of [content, tile]) {
				if (!element.getAttribute("style")) {
					element.removeAttribute("style");
				}
			}
		}
	}

	function fitLayout() {
		if (!grid || fitting || stacked || pointerActive || doc.fonts?.status === "loading") {
			return;
		}
		fitting = true;
		grid.batchUpdate();
		try {
			const slotsInGrid = grid.getGridItems().filter((slot) => draft.get(slot.dataset.tileSlot) && slot.gridstackNode);
			const fitted = slotsInGrid.map((slot) => {
				const entry = draft.get(slot.dataset.tileSlot);
				const h = Math.max(entry.h, requiredRows(slot));
				fitRows.set(entry.id, h);
				return { ...entry, h };
			});
			const target = resolvePlacement(fitted);
			const changed = slotsInGrid.filter((slot) => {
				const node = slot.gridstackNode;
				const goal = target.get(slot.dataset.tileSlot);
				return node.x !== goal.x || node.y !== goal.y || node.w !== goal.w || node.h !== goal.h;
			});
			// Park first: the final positions never overlap, so no intermediate collision is left to GridStack.
			changed.forEach((slot, index) => grid.update(slot, { x: 0, y: PARK_ROW + index * MAX_TILE_ROWS, w: 1, h: 1 }));
			for (const slot of changed) {
				grid.update(slot, visualPosition(target.get(slot.dataset.tileSlot)));
			}
		} finally {
			grid.batchUpdate(false);
			fitting = false;
		}
		syncDraftFromGrid();
		if (editing) {
			refreshEditor();
		}
	}

	function scheduleFit() {
		if (fitFrame) {
			return;
		}
		fitFrame = root.requestAnimationFrame(() => {
			fitFrame = 0;
			if (grid && readGeometry()) {
				grid.cellHeight(cellHeight);
				grid.margin(gridMargin);
			}
			updatePointerMode();
			fitLayout();
		});
	}

	function updatePointerMode() {
		if (!grid) {
			return;
		}
		stacked = gridElement.clientWidth < minPointerGridWidth;
		gridElement.classList.toggle("dashboard-grid-stacked", stacked);
		const pointerEditing = editing && !stacked;
		grid.enableMove(pointerEditing);
		grid.enableResize(pointerEditing);
		for (const handle of gridElement.querySelectorAll("[data-dashboard-drag-handle]")) {
			handle.hidden = !pointerEditing;
		}
		widgetDialog.querySelector("[data-dashboard-pointer-hint]").hidden = !pointerEditing;
		if (editing) {
			announce(pointerEditing ? "Drag a tile by its grip to move it and drag its lower right corner to resize it. Edit widgets offers the same with buttons." : "Use Edit widgets to move, resize, add or remove tiles.");
		}
	}

	function refreshEditor() {
		const rowById = new Map([...editor.querySelectorAll("[data-arrange-row]")].map((row) => [row.dataset.arrangeRow, row]));
		let position = editor.firstElementChild;
		for (const entry of [...heroList(), ...orderedLayout()]) {
			const row = rowById.get(entry.id);
			if (!row) {
				continue;
			}
			setVisibleControl(row.querySelector("[data-arrange-visible]"), !entry.hidden);
			if (position !== row) {
				editor.insertBefore(row, position);
			}
			position = row.nextElementSibling;
		}
		syncArrangeControls();
	}

	// Position and width bounds of the keyboard controls; a hidden widget is not part of the flow.
	function syncArrangeControls() {
		const groups = [heroList(), orderedLayout()].map((list) => list.filter((entry) => !entry.hidden));
		for (const row of editor.querySelectorAll("[data-arrange-row]")) {
			const id = row.dataset.arrangeRow;
			const entry = heroDraft.get(id) ?? draft.get(id);
			const group = groups[heroDraft.has(id) ? 0 : 1];
			const index = group.findIndex((candidate) => candidate.id === id);
			const shown = index >= 0;
			const limit = (name, delta, disabled) => {
				const button = row.querySelector(`[data-arrange-${name}="${delta}"]`);
				if (button) {
					button.disabled = disabled;
				}
			};
			limit("move", -1, !shown || index === 0);
			limit("move", 1, !shown || index === group.length - 1);
			limit("width", -1, !shown || entry.w <= 1);
			limit("width", 1, !shown || entry.w >= GRID_COLUMNS);
		}
	}

	function arrangeStatus(id) {
		const heroes = heroDraft.has(id);
		const group = (heroes ? heroList() : orderedLayout()).filter((entry) => !entry.hidden);
		const entry = group.find((candidate) => candidate.id === id);
		const title = editor.querySelector(`[data-arrange-row="${id}"] .arrange-title`).textContent.trim();
		const place = `position ${group.indexOf(entry) + 1} of ${group.length}`;
		return `${title}: ${place}${heroes ? "" : `, width ${entry.w} of ${GRID_COLUMNS}`}. Select Done to save the layout.`;
	}

	// Moving a row or disabling its button at a bound must not drop keyboard focus.
	function applyArrangement(id, entries, button) {
		resetRequested = false;
		applyLayout(entries);
		let target = button;
		if (button.disabled) {
			const name = button.hasAttribute("data-arrange-move") ? "move" : "width";
			target = button.closest("[data-arrange-row]").querySelector(`[data-arrange-${name}]:not(:disabled)`) ?? button.closest("[data-arrange-row]").querySelector("[data-arrange-visible]");
		}
		target.focus();
		const live = widgetDialog.querySelector("[data-arrange-status]");
		live.textContent = arrangeStatus(id);
	}

	function moveTile(button, delta) {
		syncDraftFromGrid();
		const id = button.closest("[data-arrange-row]").dataset.arrangeRow;
		if (heroDraft.has(id)) {
			const list = heroList().filter((entry) => !entry.hidden);
			const index = list.findIndex((entry) => entry.id === id);
			const other = list[index + delta];
			if (!other) {
				return;
			}
			const mine = heroDraft.get(id);
			const theirs = heroDraft.get(other.id);
			heroDraft.set(id, { ...mine, x: theirs.x, y: theirs.y });
			heroDraft.set(other.id, { ...theirs, x: mine.x, y: mine.y });
			applyArrangement(id, fullLayout(), button);
			return;
		}
		const all = orderedLayout();
		const visible = all.filter((entry) => !entry.hidden);
		const index = visible.findIndex((entry) => entry.id === id);
		if (index < 0 || !visible[index + delta]) {
			return;
		}
		[visible[index], visible[index + delta]] = [visible[index + delta], visible[index]];
		applyArrangement(id, [...heroList(), ...flow(visible), ...all.filter((entry) => entry.hidden)], button);
	}

	function resizeTile(button, delta) {
		syncDraftFromGrid();
		const id = button.closest("[data-arrange-row]").dataset.arrangeRow;
		const entry = draft.get(id);
		const w = entry ? Math.min(GRID_COLUMNS, Math.max(1, entry.w + delta)) : 0;
		if (!entry || entry.hidden || w === entry.w) {
			return;
		}
		draft.set(id, { ...entry, w, x: Math.min(entry.x, GRID_COLUMNS - w) });
		applyArrangement(id, fullLayout(), button);
	}

	function setVisibleControl(button, visible) {
		button.checked = visible;
		button.dataset.visible = String(visible);
		button.classList.toggle("ui-button-primary", !visible);
		button.textContent = visible ? "Remove" : "Add";
		const title = button.closest("[data-arrange-row]").querySelector(".arrange-title").textContent.trim();
		button.setAttribute("aria-label", `${visible ? "Remove" : "Add"} widget: ${title}`);
	}

	function setEditing(value) {
		if (value) {
			applyLayout(savedLayout);
		}
		editing = value;
		if (value) {
			resetRequested = false;
		}
		gridElement.classList.toggle("dashboard-grid-editing", value);
		updatePointerMode();
		editButton.hidden = value;
		editingLabel.hidden = !value;
		widgetButton.hidden = !value;
		resetButton.hidden = !value;
		cancelButton.hidden = !value;
		doneButton.hidden = !value;
		if (value) {
			doneButton.focus();
		} else {
			editButton.focus();
		}
	}

	function defaultLayout() {
		return [...heroOrder, ...tileOrder].map((id) => ({ ...(heroDefaults.get(id) ?? defaults.get(id)) }));
	}

	function resetDraft() {
		applyLayout(defaultLayout());
		resetRequested = true;
		announce("The default layout is restored in this editing session. Select Done to save it.");
	}

	function currentLayout() {
		syncDraftFromGrid();
		return [...heroList(), ...tileOrder.map((id) => ({ ...draft.get(id) }))];
	}

	async function saveLayout() {
		const layout = currentLayout();
		const resetting = resetRequested;
		const invalid = layout.find((entry) => entry.y + entry.h > MAX_LAYOUT_ROW);
		if (invalid) {
			announce(`Could not save the layout: ${invalid.id} extends beyond the supported dashboard area.`);
			return;
		}
		saving = true;
		doneButton.disabled = true;
		announce("Saving dashboard layout.");
		const csrf = { "X-CSRF-Token": root.dmsCsrfToken?.() ?? "" };
		try {
			const response = await root.fetch(editor.dataset.layoutUrl, {
				method: resetting ? "DELETE" : "PUT",
				credentials: "same-origin",
				headers: resetting ? csrf : { "Content-Type": "application/json", ...csrf },
				...(resetting ? {} : { body: JSON.stringify({ version: Number(editor.dataset.layoutVersion), layout }) }),
			});
			if (!response.ok) {
				let detail = `Request failed with status ${response.status}.`;
				try {
					const payload = await response.json();
					detail = typeof payload.message === "string" ? payload.message : detail;
				} catch {
					// Keep the status code when the server returned a non-JSON error.
				}
				throw new Error(detail);
			}
			savedLayout = resetting ? defaultLayout() : (await response.json()).layout.map((entry) => ({ ...entry }));
			applyLayout(savedLayout);
			resetRequested = false;
			setEditing(false);
			announce(resetting ? "Default layout restored." : "Dashboard layout saved.");
		} catch (error) {
			announce(`The layout could not be saved. ${error.message} Correct the layout and retry.`);
		} finally {
			saving = false;
			doneButton.disabled = false;
		}
	}

	function cancelEditing() {
		if (saving) {
			return;
		}
		if (widgetDialog?.open) {
			widgetDialog.close();
		}
		applyLayout(savedLayout);
		resetRequested = false;
		setEditing(false);
		announce("Unsaved dashboard changes discarded.");
	}

	function visibilityChanged(checkbox) {
		const row = checkbox.closest("[data-arrange-row]");
		const id = row.dataset.arrangeRow;
		const old = heroDraft.get(id) ?? draft.get(id);
		if (!old) {
			return;
		}
		(heroDraft.has(id) ? heroDraft : draft).set(id, { ...old, hidden: !checkbox.checked });
		applyLayout(fullLayout());
		announce(`${row.querySelector(".arrange-title").textContent.trim()} updated. Select Done to save the layout.`);
	}

	function initialize() {
		savedLayout = [...heroRows.map((row) => ({
			id: row.dataset.arrangeRow,
			x: Number(row.dataset.x),
			y: Number(row.dataset.y),
			w: Number(row.dataset.w),
			h: Number(row.dataset.h),
			hidden: row.hasAttribute("data-hidden"),
		})), ...slots.map((slot) => ({
			id: slot.dataset.tileSlot,
			x: Number(slot.getAttribute("gs-x")),
			y: Number(slot.getAttribute("gs-y")),
			w: Number(slot.getAttribute("gs-w")),
			h: Number(slot.getAttribute("gs-h")),
			hidden: slot.hasAttribute("hidden"),
		}))];
		for (const slot of slots) {
			slot.hidden = false;
		}
		// Bootstrap gutters distort GridStack's temporary 1px probe used to calculate pointer coordinates.
		gridElement.classList.remove("row", "g-3");
		gridElement.classList.add("grid-stack");
		readGeometry();
		grid = root.GridStack.init({
			column: GRID_COLUMNS,
			cellHeight,
			margin: gridMargin,
			mode: "float",
			animate: false,
			disableDrag: true,
			disableResize: true,
			alwaysShowResizeHandle: true,
			handle: "[data-dashboard-drag-handle]",
		}, gridElement);
		grid.on("change", () => {
			if (editing && !applyingLayout && !fitting && !stacked) {
				resetRequested = false;
				syncDraftFromGrid();
				refreshEditor();
			}
		});
		// A fit during a pointer gesture would put the dragged tile back to its draft position.
		grid.on("dragstart resizestart", () => {
			pointerActive = true;
		});
		grid.on("dragstop", () => {
			pointerActive = false;
			resetRequested = false;
			syncDraftFromGrid();
			scheduleFit();
		});
		grid.on("resizestop", (event, slot) => {
			pointerActive = false;
			resetRequested = false;
			const target = slot?.dataset?.tileSlot ? slot : event.target?.closest?.(".grid-stack-item");
			const entry = target && draft.get(target.dataset.tileSlot);
			if (entry?.hidden === false && target.gridstackNode) {
				draft.set(entry.id, { ...entry, h: target.gridstackNode.h });
				fitRows.delete(entry.id);
			}
			syncDraftFromGrid();
			scheduleFit();
		});
		applyLayout(savedLayout);
		editButton.hidden = false;
		if (root.ResizeObserver) {
			new root.ResizeObserver(scheduleFit).observe(gridElement);
		}
		// Webfont and stylesheet loading change tile heights without resizing the grid.
		if (doc.fonts) {
			// Text wraps differently until the fonts are in, so a fit waits for them and runs again afterwards.
			doc.fonts.addEventListener("loadingdone", scheduleFit);
			doc.fonts.addEventListener("loadingerror", scheduleFit);
			void doc.fonts.ready.then(scheduleFit);
		}
		root.addEventListener("load", scheduleFit);
		// Text zoom changes rem based geometry without resizing the grid element.
		root.addEventListener("resize", scheduleFit);
		const contentObserver = new root.MutationObserver((mutations) => {
			const tileContentChanged = mutations.some((mutation) => {
				if (mutation.type === "characterData") {
					return Boolean(mutation.target.parentElement?.closest(".tile"));
				}
				return Boolean(mutation.target.closest(".tile"));
			});
			if (tileContentChanged) {
				scheduleFit();
			}
		});
		for (const slot of slots) {
			contentObserver.observe(slot, { subtree: true, childList: true, characterData: true });
		}
		editButton.addEventListener("click", () => setEditing(true));
		resetButton.addEventListener("click", resetDraft);
		cancelButton.addEventListener("click", cancelEditing);
		doneButton.addEventListener("click", saveLayout);
		editor.addEventListener("click", (event) => {
			const visible = event.target.closest("[data-arrange-visible]");
			if (visible) {
				visible.checked = !visible.checked;
				visibilityChanged(visible);
			}
			const move = event.target.closest("[data-arrange-move]");
			if (move && editing) {
				moveTile(move, Number(move.dataset.arrangeMove));
			}
			const width = event.target.closest("[data-arrange-width]");
			if (width && editing) {
				resizeTile(width, Number(width.dataset.arrangeWidth));
			}
		});
		for (const controls of editor.querySelectorAll("[data-arrange-controls]")) {
			controls.hidden = false;
		}
		widgetDialog.querySelector("[data-arrange-help]").hidden = false;
		doc.addEventListener("htmx:afterSwap", renderHeroes);
		doc.addEventListener("keydown", (event) => {
			if (!editing || event.key !== "Escape" || event.isComposing || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || widgetDialog.open || event.target.closest?.("input, select, textarea, [contenteditable]")) {
				return;
			}
			event.preventDefault();
			cancelEditing();
		});
	}

	// Without GridStack the widget dialog is the only editor and every change is saved at once.
	function initializeWithoutGrid() {
		widgetButton.hidden = false;
		heroDraft = normalizeHeroes(heroRows.map((row) => ({
			id: row.dataset.arrangeRow,
			x: Number(row.dataset.x),
			y: Number(row.dataset.y),
			hidden: row.hasAttribute("data-hidden"),
		})));
		for (const button of editor.querySelectorAll("[data-arrange-visible]")) {
			setVisibleControl(button, button.dataset.visible === "true");
		}
		let saveInFlight = false;
		let saveQueued = false;
		const unsavedNotice = doc.querySelector("[data-dashboard-unsaved]");
		function collectRows() {
			const entries = [...editor.querySelectorAll("[data-arrange-row]")].map((row) => ({
				id: row.dataset.arrangeRow,
				w: Number(row.dataset.w ?? byId.get(row.dataset.arrangeRow).getAttribute("gs-w")),
				h: Number(row.dataset.h ?? byId.get(row.dataset.arrangeRow).getAttribute("gs-h")),
				hidden: !row.querySelector("[data-arrange-visible]").checked,
			}));
			const heroes = entries.filter((entry) => heroOrder.includes(entry.id));
			const tiles = entries.filter((entry) => !heroOrder.includes(entry.id));
			return flowGroups(heroes, tiles);
		}
		function markUnsaved(unsaved) {
			editor.dataset.saveState = unsaved ? "unsaved" : "saved";
			if (unsavedNotice) {
				unsavedNotice.hidden = !unsaved;
			}
		}
		async function putRows(layout) {
			try {
				const response = await root.fetch(editor.dataset.layoutUrl, {
					method: "PUT",
					credentials: "same-origin",
					headers: { "Content-Type": "application/json", "X-CSRF-Token": root.dmsCsrfToken?.() ?? "" },
					body: JSON.stringify({ version: Number(editor.dataset.layoutVersion), layout }),
				});
				return response.ok ? "" : "The layout could not be saved. Correct the layout and retry.";
			} catch {
				return "The layout could not be saved because the server cannot be reached. Retry the change.";
			}
		}
		// One PUT at a time; changes made meanwhile collapse into a single follow-up with the latest state.
		async function saveRows() {
			if (saveInFlight) {
				saveQueued = true;
				return;
			}
			saveInFlight = true;
			try {
				do {
					saveQueued = false;
					const layout = collectRows();
					const failure = await putRows(layout);
					if (saveQueued) {
						continue;
					}
					if (failure) {
						markUnsaved(true);
						announce(failure);
						return;
					}
					for (const entry of layout) {
						if (heroDraft.has(entry.id)) {
							heroDraft.set(entry.id, { ...heroDraft.get(entry.id), x: entry.x, y: entry.y, hidden: entry.hidden });
						} else {
							byId.get(entry.id).hidden = entry.hidden;
						}
					}
					renderHeroes();
					markUnsaved(false);
					announce("Dashboard layout saved.");
				} while (saveQueued);
			} finally {
				saveInFlight = false;
			}
		}
		const rowWidth = (row) => Number(row.dataset.w ?? byId.get(row.dataset.arrangeRow).getAttribute("gs-w"));
		const shownRows = (row) => [...editor.querySelectorAll("[data-arrange-row]")]
			.filter((candidate) => candidate.hasAttribute("data-arrange-hero") === row.hasAttribute("data-arrange-hero") && candidate.querySelector("[data-arrange-visible]").checked);
		function syncRowControls() {
			for (const row of editor.querySelectorAll("[data-arrange-row]")) {
				const group = shownRows(row);
				const index = group.indexOf(row);
				const limit = (name, delta, disabled) => {
					const button = row.querySelector(`[data-arrange-${name}="${delta}"]`);
					if (button) {
						button.disabled = disabled;
					}
				};
				limit("move", -1, index <= 0);
				limit("move", 1, index < 0 || index === group.length - 1);
				limit("width", -1, index < 0 || rowWidth(row) <= 1);
				limit("width", 1, index < 0 || rowWidth(row) >= GRID_COLUMNS);
			}
		}
		function arrangeRow(button, name, delta) {
			const row = button.closest("[data-arrange-row]");
			const group = shownRows(row);
			const index = group.indexOf(row);
			if (name === "move") {
				const other = group[index + delta];
				if (!other) {
					return;
				}
				if (delta < 0) {
					other.before(row);
				} else {
					other.after(row);
				}
			} else {
				const w = Math.min(GRID_COLUMNS, Math.max(1, rowWidth(row) + delta));
				if (w === rowWidth(row)) {
					return;
				}
				row.dataset.w = String(w);
			}
			syncRowControls();
			const place = shownRows(row);
			const title = row.querySelector(".arrange-title").textContent.trim();
			const width = row.hasAttribute("data-arrange-hero") ? "" : `, width ${rowWidth(row)} of ${GRID_COLUMNS}`;
			widgetDialog.querySelector("[data-arrange-status]").textContent = `${title}: position ${place.indexOf(row) + 1} of ${place.length}${width}.`;
			(button.disabled ? row.querySelector(`[data-arrange-${name}]:not(:disabled)`) ?? row.querySelector("[data-arrange-visible]") : button).focus();
			void saveRows();
		}
		editor.addEventListener("click", (event) => {
			const visible = event.target.closest("[data-arrange-visible]");
			if (visible) {
				setVisibleControl(visible, !visible.checked);
				syncRowControls();
				void saveRows();
			}
			const move = event.target.closest("[data-arrange-move]");
			if (move) {
				arrangeRow(move, "move", Number(move.dataset.arrangeMove));
			}
			const width = event.target.closest("[data-arrange-width]");
			if (width) {
				arrangeRow(width, "width", Number(width.dataset.arrangeWidth));
			}
		});
		for (const controls of editor.querySelectorAll("[data-arrange-controls]")) {
			controls.hidden = false;
		}
		syncRowControls();
		doc.addEventListener("htmx:afterSwap", renderHeroes);
	}

	if (root.GridStack) {
		initialize();
	} else {
		initializeWithoutGrid();
	}
})(typeof window === "undefined" ? globalThis : window);
