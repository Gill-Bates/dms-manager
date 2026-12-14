# DMS Manager design contract

This contract governs the visual and interaction design of the DMS Manager web GUI: the signed-in shell, the auth pages (login, password change), every page under `/ui`, the shared Jinja macros, the shared JavaScript UI behaviour and every future GUI route. It is binding for every change to `app/templates/`, `app/static/css/` and `app/static/js/`. A change to a shared rule or component updates this document and its owning check in the same change (DMS-CHG-001).

## 1 Scope and design principles

DMS Manager is an administration console for a mail server. Operators scan state, stage changes, review and apply them. The design is modern, light-first, quiet, technical and easy to read.

- **DMS-PRIN-001** The GUI uses one design system: the tokens of section 3, the shell of section 4 and the components of section 5. A page composes them; it does not create its own look.
- **DMS-PRIN-002** Colour MUST NOT be the only carrier of status, selection or state. A visible word, shape, icon or position carries the same meaning.
- **DMS-PRIN-003** Status colours are reserved for status: badges, status words, notifications and narrow accent edges. A whole card, tile or page region MUST NOT take a status colour as its background.
- **DMS-PRIN-004** Decoration does not compete with content: thin, subtle borders, moderate radii, at most the elevation levels of 3.6.
- **DMS-PRIN-005** IBM Plex Sans is the only UI typeface. JetBrains Mono is used only for technical data (3.2).
- **DMS-PRIN-006** Light theme is the primary design reference: every component is designed and reviewed in light first. Dark theme is a complete, equal theme with its own tuned values, not an inversion (6.1).

## 2 Normative rules

### 2.1 Normative language

| Word | Meaning |
| --- | --- |
| MUST, MUST NOT | A binding requirement. It names its check (section 10), or states why it cannot be automated. |
| SHOULD, SHOULD NOT | The default. A deviation states its reason in the change that deviates. |
| MAY | A permitted choice. It needs no exception. |
| Guideline value | A concrete value this contract recommends. The token that carries it is binding (components read the token); the value MAY change in `tokens.css` together with this contract and the contrast check (DMS-A11Y-001). It never becomes an exception. |

- **DMS-NORM-001** Every numbered `DMS-*` rule is binding unless it is marked informative. MUST, MUST NOT, SHOULD, SHOULD NOT and MAY set the strength of a requirement; a declarative rule without one of these words is a MUST. Text outside a numbered rule explains and adds no requirement. A guideline value is marked as changeable where it is given.
- **DMS-NORM-002** Rules carry stable IDs `DMS-<AREA>-<nnn>`. Tests, code comments and later changes reference the ID. An ID is never reused for another rule.
- **DMS-NORM-003** Absolute words (always, every, never, only) hold within the scope the rule names, else within its section. An absolute rule has no exception unless an exception row exists (section 9).
- **DMS-NORM-004** A numeric requirement states its unit and, where it is measured, the measurement condition. Tolerances are named constants in the owning test.

### 2.2 Precedence

- **DMS-PREC-001** When rules conflict, the higher level wins:
  1. Security boundaries, functional safety (DMS-SAFE-001) and the accessibility minimum (7.2).
  2. Global invariants: DMS-DESIGN-001, tokens (section 3), shell (section 4), themes (section 6), CSS ownership (section 8).
  3. Component contracts (section 5). They refine a global invariant and MUST NOT contradict it.
  4. Page composition rules (section 8).
  5. Implementation, tests and code comments. They are evidence, not norms.

  An exception row (section 9) modifies only the rule it names and only within its scope; it does not change the order above. Level 1 rules have no exceptions (DMS-EXC-003).
- **DMS-PREC-002** A conflict is resolved in the same change by correcting the lower item or adding an exception row. Existing code or a passing test is never a reason to keep a contradiction.

### 2.3 Core rules

**DMS-DESIGN-001 – Global Component Consistency**
Every shared UI component MUST derive its visual properties from the central design tokens and its documented component variant.
Page-specific styles MUST NOT override shared typography, spacing, color, border, radius, shadow or control dimensions.
Intentional differences MUST be implemented as reusable, named component variants.

- **DMS-EXT-001** No parallel design system. A new page or fragment uses the existing shell (`layout/page.html` or `layout/auth.html`), the macros of `components/ui.html` and the components of section 5. It MUST NOT introduce its own palette, type scale, spacing scale, control dimensions or a restyled copy of a shared component.
- **DMS-EXT-002** Reuse first. An existing component and variant is used where it fits; a new variant follows DMS-VAR-002.
- **DMS-EXT-003** New presentation goes into the owning stylesheet (section 8), never into an inline `style` attribute or a `<style>` block.
- **DMS-EXT-004** When a component is migrated to the shared definition, the obsolete local rules for it are removed in the same change. Adding a central rule while the old override stays is incomplete.
- **DMS-SAFE-001** Functional safety. A design change MUST preserve the DOM hooks that scripts and tests address (`data-*` attributes, IDs), API contracts, Jinja macro signatures, HTMX attributes and targets, form field names and contracts, dialog behaviour (native `<dialog>`, `data-dialog-open`, `data-dialog-close`, `data-backdrop-close`, `data-reset-on-close`), navigation, dashboard GridStack behaviour and saved layouts, data flows, ARIA semantics (roles, names, labels, live regions, focus order) and all other observable behaviour. Internal markup (wrappers, component classes, the inner structure of a card) MAY change when these contracts hold and the affected tests pass. Accessibility and responsive usability MUST NOT get worse. A functional change is allowed only to fix a demonstrated defect and is documented separately from the design change.
- **DMS-DOD-001** Definition of done at architecture level: a new page can be built from the existing tokens, components, variants and layout primitives without a new visual special rule. Where it cannot, the missing piece is added to the system under DMS-VAR-002 and this contract, not to the page.

## 3 Design tokens

### 3.1 Token rules

- **DMS-TOK-001** `app/static/css/tokens.css` is the only place that defines colour, typography, spacing, radius, elevation, z-index and control-size values. A page stylesheet MAY define a custom property only for its own technical layout geometry (for example `--tile-chart-min-height` in `tiles.css`), never for a design value (DMS-TOK-006).
- **DMS-TOK-002** A raw colour value (hex, `rgb()`, named colour other than `transparent` and `currentColor`) appears only in token definitions and in `forced-colors` rules that use system colours.
- **DMS-TOK-003** Components read semantic tokens named for their role (`--color-action-primary-bg`), never palette tokens named for a hue. Only token definitions read raw values.
- **DMS-TOK-004** A referenced token MUST be defined. A `var()` fallback MUST NOT stand in for a missing token (the undefined `--radius-2` is a defect). Check: style check DMS-GATE-001.
- **DMS-TOK-005** A component token that carries a shared meaning aliases the shared token (`--card-padding: var(--space-5)`), it does not repeat the value.
- **DMS-TOK-006** Adding a token: an agent or developer MAY add a semantic token when the value expresses a role that two or more components share, or a role this contract names. Design values (colour, type, spacing, radius, elevation, control size) always come from tokens. Technical layout geometry that exists only for one element (a chart minimum height, an icon box, a grid track size) MAY stay a local value in the component or page rule. A one-off design value, such as a button padding of its own, is a design deviation and not allowed; a token invented per call site is not allowed either. A new token is listed in this section in the same change.
- **DMS-TOK-007** `!important` MUST NOT be used except under an exception row (section 9).

### 3.2 Typography scale

All sizes are `rem` tokens on a 16 px root. Font families: `--font-sans` (IBM Plex Sans, body and headings), `--font-mono` (JetBrains Mono). `--font-display` is an alias of `--font-sans` and gets no other value.

| Role | Token | Size | Weight | Line height | Use |
| --- | --- | --- | --- | --- | --- |
| Page title | `--font-size-page-title` | 1.75rem (28 px) | 600 | 1.25 | One `h1` per page (`page_heading` macro) |
| Section title | `--font-size-section-title` | 1.25rem (20 px) | 600 | 1.25 | `h2` of a page section or dialog title |
| Card title | `--font-size-card-title` | 1rem (16 px) | 600 | 1.25 | Card, tile and panel headings |
| Body | `--font-size-body` | 1rem (16 px) | 400 | 1.5 | Running text, table cells, form values |
| Label | `--font-size-label` | 0.875rem (14 px) | 600 | 1.4 | Field labels, table headers, KPI labels |
| Meta | `--font-size-meta` | 0.875rem (14 px) | 400 | 1.4 (1.5 for the hero tile note and the page description, whole 21 px lines) | Secondary facts, help text, timestamps |
| Caption | `--font-size-caption` | 0.8125rem (13 px) | 400 | 1.4 | Subordinate detail only: footers, chart axes. Never status words or badge text |
| Badge | `--font-size-badge` | 0.7rem (11.2 px) | 500 | 1 (`--line-height-badge`) | The word inside a status badge or tag chip only (DMS-STATUS-001) |
| KPI value | `--font-size-kpi` | 2rem (32 px) | 600 | 1.1 | Metric values (5.6) |
| Switch size | `--font-size-switch` | 1.5rem (24 px) | n/a | n/a | Height of the binary switch (its width is twice that); never text |

- **DMS-TYPE-001** Every `font-size`, `font-weight` and `line-height` in a component or page rule reads a token of this table (weights: `--font-weight-regular` 400, `--font-weight-medium` 500, `--font-weight-semibold` 600, `--font-weight-bold` 700; line heights: `--line-height-body`, `--line-height-heading`, `--line-height-tight`, `--line-height-display` 1.1 for the KPI value only, `--line-height-badge` 1 for the badge only). `inherit` and `1em` relative to the parent are allowed. The sizes are binding.
- **DMS-TYPE-002** Text smaller than the caption size MUST NOT be used. Caption size is used only for information that is subordinate to a neighbouring element; content a user must read to act (status words, form help, error text, table data) uses meta size or larger. The one exception is the word inside a status badge: it uses the badge size on a solid tone fill that reaches 4.5:1 (DMS-STATUS-001).
- **DMS-TYPE-003** Monospace (`--font-mono`, utility `u-mono`, `.log-lines`) is used only for technical data: log lines, file paths, hashes, identifiers, mail addresses in technical lists, configuration values and code. Labels, headings and prose never use it.
- **DMS-TYPE-004** Numbers that are compared in columns or KPIs use `font-variant-numeric: tabular-nums`.
- **DMS-TYPE-005** Headings use letter spacing only through the heading rule of the Base section; a page MUST NOT set its own heading letter spacing or text transform. Upper-case eyebrow text is a named variant (`ui-eyebrow`), not a page rule.

Formatting contract: the manager keeps internal, stored and API timestamps in UTC; the actual DMS runtime must also use UTC. Every timestamp and decimal separator displayed in the browser follows the browser's locale through the shared `DmsLocale`/`Intl` formatters. Raw timestamp/number attributes and API values stay machine-readable. Formatting does not translate English UI text.

### 3.3 Spacing and density

The spacing scale is `--space-1` 4 px, `--space-2` 8 px, `--space-3` 12 px, `--space-4` 16 px, `--space-5` 24 px, `--space-6` 32 px, `--space-7` 48 px. It is binding; no other spacing value is used for margin, padding or gap.

| Role | Token | Value | Binding |
| --- | --- | --- | --- |
| Inner detail (icon to label, badge padding) | `--space-1`, `--space-2` | 4, 8 px | MUST |
| Component internals (field label to control, control gap, table cell) | `--space-3`, `--space-4` | 12, 16 px | MUST |
| Card padding, default density | `--card-padding` | `--space-5` (24 px) | MUST for the default card variant |
| Card padding, compact density | `--card-padding-compact` | `--space-4` (16 px) | MUST for `ui-card-compact` |
| Gap between cards in a grid | `--grid-gap` | `--space-4` (16 px) | SHOULD |
| Gap between page sections | `--section-gap` | `--space-6` (32 px) | SHOULD |

- **DMS-SPACE-001** Margin, padding and gap read a spacing token or `0`. Literal lengths are allowed only for borders, outlines and geometry that is not spacing (an icon box, a chart minimum height).
- **DMS-SPACE-002** Two densities exist: default (forms, settings, onboarding, detail views) and compact (dashboard tiles, overview cards, queue figures, table row actions). Density is chosen by a variant class, never by a page selector.
- **DMS-SPACE-003** Vertical rhythm: a page is a stack of sections separated by `--section-gap`; inside a section, blocks are separated by `--space-4`; a field and its help or error text by `--space-1` to `--space-2`.

### 3.4 Component sizes and radii

| Token | Value | Use |
| --- | --- | --- |
| `--control-height-compact` | 2.25rem (36 px) | Compact controls (`ui-button-compact`, `ui-input-compact`, segmented options) |
| `--control-height` | 2.75rem (44 px) | Default controls |
| `--control-height-large` | 3rem (48 px) | Large controls (`ui-button-large`, `ui-input-large`), auth forms |
| `--target-min` | 2.75rem (44 px) | Minimum pointer target on coarse pointers |
| `--radius-sm` | 0.375rem (6 px) | Badges, small inline elements |
| `--radius-md` | 0.5rem (8 px) | Controls, notifications, segmented controls |
| `--radius-lg` | 0.75rem (12 px) | Cards, tiles, dialogs, popovers |
| `--radius-pill` | 999px | Pills |

- **DMS-SIZE-001** Control height comes from the component variant only. A container (table, dialog, form, page) MUST NOT change the height, padding or font size of a control inside it.
- **DMS-SIZE-002** Under `(pointer: coarse)` every interactive control has at least `--target-min` in both dimensions, compact variants included. The shared component rule implements this once.
- **DMS-SIZE-003** A radius reads one of the radius tokens. The values are binding.
- **DMS-SIZE-004** On every pointer type an interactive target is at least 24 x 24 CSS px, or has equivalent spacing, unless it is an inline link in a sentence (WCAG 2.5.8); DMS-SIZE-002 sets the larger minimum for coarse pointers. Check: target-size measurement of every interactive control on every navigation page (DMS-MEAS-002) in `tests/layout/browser/design-contract/layout-rules.spec.mjs` at 1280 px; the `hasTouch` case is the coarse-pointer measurement of DMS-SIZE-002 in the same spec. The spacing alternative is not measured: a smaller target fails.

### 3.5 Surface and colour hierarchy

| Role | Token | Light guideline value | Dark guideline value | Rule |
| --- | --- | --- | --- | --- |
| Canvas (page background) | `--color-canvas` | `#F8FAFC` | `#171E2B` | Behind everything |
| Surface (cards, dialogs, popovers, tables) | `--color-surface` | `#FFFFFF` | `#202A3A` | One level above canvas |
| Muted surface (table header, hover, secondary areas) | `--color-surface-muted` | `#F1F5F9` | `#2B374B` | Never for primary content frames |
| Navigation surface | `--color-sidebar` | `#FFFFFF` or a very light slate | `#1A2435` | Same token family as content, no dark rail in light theme |
| Active navigation item | `--color-sidebar-active`, `--color-sidebar-active-text`, `--color-sidebar-accent` | `#DBEAFE`, `#1D4ED8`, `#1D4ED8` | `#304067`, `#EDF3FF`, `#C4D2FF` | Background, label and icon/rail accent; `aria-current` carries the state |
| Ambient shell tint | `--color-shell-ambient` | `transparent` | `color-mix(in srgb, #8278E8 13%, transparent)` | Decorative tint for the static `.app-main` radial gradient only |
| Primary text | `--color-text` | `#0F172A` | `#EDF3FF` | |
| Secondary text | `--color-text-muted` | `#475569` | `#B6C5DC` | |
| Subtle border (cards, dividers, table rules) | `--color-divider` | `#E2E8F0` | `#354259` | Structure only |
| Control boundary (inputs, checkboxes, segmented controls) | `--color-border` | value that meets 3:1 | `#7F8DA6` | Identifies an operable control |
| Primary action, links, focus | `--color-action-primary-bg`, `--color-focus` | `#1D4ED8` | `#A4BFF9` | |
| Status (success, warning, danger, info, neutral, pending, disabled) | `--color-<status>-bg`, `--color-<status>-fg` | per token | Status only (DMS-PRIN-003) |
| Status badge fill (success, warning, danger, info, neutral) | `--color-badge-<tone>-bg`, `--color-badge-<tone>-fg` | `#198754`/`#FFFFFF`, `#FFC107`/`#212529`, `#DC3545`/`#FFFFFF`, `#0DCAF0`/`#000000`, `#6C757D`/`#FFFFFF` | same as light | Solid badge fill and its word only (DMS-STATUS-001) |
| Destructive action | `--color-action-danger-bg`, `-fg`, `-hover-bg`, `-active-bg` | `#DC3545`, `#FFFFFF`, `#BB2D3B`, `#B02A37` | same as light | Filled `ui-button-danger` only |
| Chart series (categorical) | `--color-chart-series-1` … `--color-chart-series-7` | `#1D4ED8`, `#7E22CE`, `#0E7490`, `#A21CAF`, `#B45309`, `#4D7C0F`, `#475569` | `#A4BFF9`, `#D8B4FE`, `#67E8F9`, `#F0ABFC`, `#FDBA74`, `#BEF264`, `#CBD5E1` | Data series only; blue, violet, cyan, fuchsia, orange, olive, slate, no status token, each at least 3:1 on `--color-surface` |

The categorical palette has seven entries; a chart with more series repeats them in order, and marker shape and dash pattern keep the series apart (DMS-CHART-004). A status token is never a series colour; it colours a series only where the value itself is a status level, as the quota chart's ok, warning and critical bars.

- **DMS-COLOR-001** The roles and tokens of this table are binding. The light values are guideline values. Dark theme values are defined per token (6.1).
- **DMS-COLOR-002** Card frames, dividers and table rules use `--color-divider`. `--color-border` is reserved for control boundaries that must reach 3:1 against the adjacent surface (DMS-A11Y-001). `--color-border-strong` exists only while it carries a distinct role; two tokens with one role and one value are merged.
- **DMS-COLOR-003** Bootstrap theme variables (`--bs-*`) that a used Bootstrap component reads are mapped from DMS tokens in the Components section of `components.css` (as `.ju-tabs` maps `--bs-nav-pills-*`). A page MUST NOT map them. `base.css` maps `--bs-secondary-color` to `--color-text-muted`, because Bootstrap's `.text-muted` is `!important` and would otherwise bypass the tokens; `base.css` also resets Bootstrap's floated `legend` to the label type.

### 3.6 Elevation and layering

- **DMS-ELEV-001** Two elevation levels exist: `--shadow-panel` (cards, tiles, tables) and `--shadow-overlay` (dialogs, popovers, menus). Two component shadows sit below them: `--shadow-control` (every `ui-button` except ghost and disabled) and `--shadow-badge` (status badges: drop shadow plus a light inner top edge). A further level needs a change of this rule. A component MUST NOT write its own shadow.
- **DMS-ELEV-002** Stacking uses the z-index tokens `--z-raised` (in-content handles above siblings), `--z-dropdown` (listboxes and popovers anchored in content), `--z-sticky` (sticky topbar), `--z-toast` (the toast region) and `--z-skip-link` (the focused skip link). A literal `z-index` MUST NOT appear outside `tokens.css`. Native modal dialogs use the browser top layer and set no z-index.
- **DMS-ELEV-003** Overlays (`dialog`, popover, listbox) keep within the viewport: `max-inline-size` and `max-block-size` derived from the viewport, internal scrolling of the body, header and actions reachable.
- **DMS-ELEV-004** The z-index tokens form one ordered scale: `--z-raised` < `--z-dropdown` < `--z-sticky` < `--z-toast` < `--z-skip-link`. A new layer is a new token placed in that scale in the same change, never a literal number. The skip link, when focused, is above every other layer. Check: token-order assertion in `tests/layout/test_templates.py` (token checks, DMS-GATE-001).
- **DMS-ELEV-005** An anchored overlay (listbox, popover, tooltip) MUST NOT be clipped by an ancestor: a card, table wrapper or form panel that hosts one does not set `overflow: hidden` or a clipping `contain` on the path to it. Where a scroll container is unavoidable, the overlay renders inside the viewport (top layer or fixed positioning). Check: Playwright case in `tests/layout/browser/design-contract/layout-rules.spec.mjs` that opens the mailbox combobox listbox at 320 px and 1280 px and asserts it is fully inside the viewport, hit-testable and operable.

## 4 Application shell

The shell is defined in `base.html` (head, stylesheet order, sidebar, topbar, main, footer) and `layout/shell.html`, `layout/page.html`, `layout/navigation.html`, `layout/pending.html`; auth pages use `layout/auth.html`.

- **DMS-SHELL-001** Signed-in pages render inside `.app-shell`: sidebar (`.app-sidebar`, navigation `.app-nav`), main column (`.app-main` with `.app-topbar` and `main#main-content.page-content`) and the footer row `.app-footer`. A page MUST NOT add a second navigation pattern, topbar or footer.
- **DMS-SHELL-002** Scroll architecture: on screens wider than 48rem the document does not scroll; the content region (`main.page-content`) scrolls and the footer is an ordinary row of the flex body. At 48rem and narrower the sidebar stacks above the content and the shell owns scrolling with a sticky topbar. Both behaviours are owned by `layout.css`. A page MUST NOT change `overflow`, `height` or `position` of shell elements.
- **DMS-SHELL-007** At 48rem and narrower the header is compact: brand and the icon-only navigation button (accessible name "Navigation") share one row, the theme, pending-changes and logout icon controls form one slim row below; the user name and the logout word stay in the accessibility tree. The footer is exactly one line at every width and never wraps or clips: the copyright part drops out at 48rem and narrower, then the product name and the build drop out by container width (`layout.css`). The build is written `(#<hash>)`. Owner: `base.html`, `layout.css`. Check: `tests/layout/browser/responsive.spec.mjs` (320, 375, 430 px, both themes, 100 % and 200 % text), `tests/layout/test_templates.py`.
- **DMS-SHELL-003** Content width is limited by `--content-max-width`. Wide data (tables, logs) scrolls inside its own container (`.table-wrap`, `.log-lines`), never the page horizontally.
- **DMS-SHELL-004** The sidebar uses navigation tokens of 3.5 in both themes. The active entry is marked with `aria-current="page"`, the active-item tokens and a semibold label (a second cue besides colour). Below 48rem the navigation collapses behind the `[data-nav-toggle]` button, which keeps `aria-expanded` in sync.
- **DMS-SHELL-005** Page header anatomy: `page_heading` macro, one `h1`, optional description (`.page-heading p`, meta size) and an actions group (`.page-actions`). The actions stand at the right end of the title row (DMS-BTN-005) and never overlap the title.
- **DMS-SHELL-006** Auth pages (`.auth-main`, `.auth-card`) keep their standalone, centred layout and use the shared tokens, the large control variant and the theme toggle macro.

### 4.1 Scroll ownership

- **DMS-SCROLL-001** Scroll ownership is an observable guarantee, not a mechanism. With the pointer over page content, wheel, touch and keyboard (Space, PageDown, End) scroll the owner named in DMS-SHELL-002 and no other element; the first and the last content element can be brought fully into view; the footer and the sticky topbar never cover them. The mechanism (flex chain, `min-height: 0`, `overflow`) is free. Check: `tests/layout/browser/shell-layout.spec.mjs`, once per shell mode (above and at 48rem and narrower).
- **DMS-SCROLL-002** Inner vertical scroll regions are limited to bounded content that is meant to scroll (log lines, a listbox, a dialog body, a list with its own maximum height). Wide data scrolls horizontally in its own container (DMS-SHELL-003). Vertical regions MUST NOT nest. An ordinary card has no inner vertical scroll; its content makes it grow. Check: `tests/layout/browser/design-contract/layout-rules.spec.mjs` walks every navigation page at 1280 px and fails on a vertical scroll container inside another one or on a card body that scrolls outside a `role="region"`, `.table-wrap` or `.ui-modal-body`; a region is seen only while its content overflows.
- **DMS-SCROLL-003** An inner vertical region sets `overscroll-behavior: contain` (a horizontal one `overscroll-behavior-x: contain`) so that reaching its end does not scroll the owner behind it. A scroll region without focusable content is reachable by keyboard (`tabindex="0"`) and has an accessible name. Check: static check in `tests/layout/test_templates.py` for the declaration; keyboard reach in `tests/layout/browser/keyboard.spec.mjs` (to add).
- **DMS-SCROLL-004** While a modal dialog is open, the page behind it does not scroll by wheel, touch or keyboard, and closing it restores the scroll position the owner had when it opened. The mechanism (`html:has(dialog:modal)`, DMS-MODAL-003) is not the proof: the check records the owner's scroll position, attempts the three gestures over the dialog, closes it and asserts the position unchanged. A check that asserts a class or a style alone proves nothing. Check: `tests/layout/browser/design-contract/layout-rules.spec.mjs`: wheel, PageDown and End over an open dialog and an emulated touch swipe (Chromium only) leave the owner's position unchanged. After close it asserts the lock is released and the opener is focused, not an unchanged position, because the focus return scrolls the opener into view (exact restoration is to add). iOS Safari is manual acceptance under DMS-EVID-003.
- **DMS-SCROLL-005** A dynamic update (HTMX swap, live refresh, filter) of a region does not change the scroll position of the region the user is reading and does not move focus. Content whose value did not change is not rewritten, because a rewrite repeats a live-region announcement. After a structural swap the visible anchor is kept as far as possible and focus moves to the logically matching element, else to the nearest stable ancestor control. Check: `tests/js/live.test.mjs` (unchanged answer writes nothing) and a Playwright case in `tests/layout/browser/dashboard.spec.mjs` (scroll position and focus across a live refresh, to add).

- **DMS-SCROLL-006** Registry of permitted scroll regions. A region scrolls only when it has a row in this table; a new region adds its row in the same change (DMS-CHG-001) and meets DMS-SCROLL-002 and DMS-SCROLL-003. The table records what the code does today; a state other than "implemented" is a gap, not a covered rule. Owner: the stylesheet named in the row. Check: a static scan of `overflow`, `overflow-x` and `overflow-y` values `auto` or `scroll` in `app/static/css/*.css` against the selectors of this table, in `tests/layout/test_scroll_and_pinned.py` with a deliberately violating fixture (not in the gate); the runtime walk of DMS-SCROLL-002 in `tests/layout/browser/design-contract/layout-rules.spec.mjs`.

| Region | Axis | Selector and owner | Name and keyboard | State |
| --- | --- | --- | --- | --- |
| Content owner, wider than 48rem | y | `main.page-content` inside `body:has(> .app-footer)`, `layout.css` | holds focusable content | implemented |
| Shell owner, 48rem and narrower | y | `.app-shell`, `layout.css` | holds focusable content | implemented |
| Sidebar navigation | y | `.app-sidebar`, `layout.css`; scrolls only when the navigation is taller than the shell | holds links | implemented |
| Table wrapper | x | `.table-wrap`, `components.css` (Tables) | `role="region"`, `aria-label`, `tabindex="0"` from the `table` and `grid` macros | implemented; `overscroll-behavior-x: contain` |
| Tab strip and tab row | x | `.ju-tabs`, `.ui-tab-row`, `components.css` (Tabs) | holds tab buttons | implemented |
| Dialog body | y | `.ui-modal-body`, `components.css` (Dialogs); `.ui-modal` is `overflow: hidden` with `max-height: min(85dvh, 52rem)`, so header and footer stay in view | holds controls | implemented |
| Domain listbox | y | `.mailbox-domain-list` (`max-height: 14rem`), `mailbox-create.css` | combobox with `aria-activedescendant` (`mailbox-create.js`) | implemented |
| Legacy chart frame | x, y | `.ui-chart`, `components.css` (Cards, `chart` macro) | `role="img"` | defined with `overscroll-behavior: contain`, no template uses the macro |
| Notification stack | y | `.ui-toast-region`, `layout.css`; scrolls only past `max-block-size`; its height is reserved as `--toast-clearance` by `.page-content` above 48rem | named Notifications region with focusable close controls | implemented |
| Services tile list | y | `.tile-service-scroll`, `tiles.css`; scrolls only past three dashboard cells | `role="region"`, `aria-label="Affected services"`, `tabindex="0"` in `tile.html` | implemented; `overscroll-behavior: contain` |
| Log and diff lines | y | none: `.log-lines` wraps (`pre-wrap`) and does not scroll | not applicable | permitted by DMS-SCROLL-002, not implemented |

- **DMS-SCROLL-007** One vertical owner per context. On the page the owner is the content region or the shell (DMS-SHELL-002). While a modal dialog is open it is the only vertical owner: the page owners are locked (DMS-SCROLL-010) and the dialog has at most one vertical scroll region, either the dialog element or its body, never both. An anchored overlay (listbox, popover) or the notification region may scroll on its own only when its content exceeds its maximum block-size, and the region is never nested inside the page owner. Owner: `components.css` (Dialogs) and `layout.css`. Check: the runtime walk of DMS-SCROLL-002, `dialog.spec.mjs` and `responsive.spec.mjs` (toast stack).
- **DMS-SCROLL-008** Programmatic scrolling (`scrollIntoView`, scroll after a swap) uses `block: "nearest"` so that only the nearest owner moves and a visible element does not jump; smooth scrolling is off under `prefers-reduced-motion` (DMS-MOTION-001). Owner: `ui.js`, `ui-tabs.js`, `mailbox-create.js`, `onboarding.js`, `logs.js`. Check: a static scan of `app/static/js/*.js` for `scrollIntoView` without `block: "nearest"`, in `tests/layout/test_scroll_and_pinned.py` with a deliberately violating fixture (not in the gate).
- **DMS-SCROLL-009** Overscroll. Both page owners (`main.page-content` and `.app-shell`) set `overscroll-behavior-y: contain`; every other vertical region follows DMS-SCROLL-003. The contract claims no suppression of the iOS Safari rubber band or pull-to-refresh: that is a device claim (DMS-EVID-006). Owner: `layout.css`. Check: declaration test on both owners in `tests/layout/test_scroll_and_pinned.py` with a deliberately violating fixture (not in the gate); behaviour on iOS is E-IOS manual (MP-4) with no record.
- **DMS-SCROLL-010** Scroll lock behind a modal. The lock is declarative: while `dialog:modal` matches, `html`, `.page-content` and `.app-shell` are `overflow: hidden`; no script sets `position: fixed` on the body or stores and restores a scroll offset, and the owner is never removed or re-created while the dialog is open, so its position is kept (DMS-SCROLL-004). The rule is defined once, in `base.css`; the page owners are locked by one rule in `layout.css`. Intended but not proven: that iOS Safari also blocks touch scrolling of the page behind the dialog with this lock; the proof is an E-IOS record (DMS-EVID-006) and none exists. Owner: `base.css` and `layout.css`. Check: `layout-rules.spec.mjs` for the observable behaviour (DMS-SCROLL-004); `test_the_scroll_lock_is_declarative_and_defined_once` in `tests/layout/test_scroll_and_pinned.py` asserts the three declarations and that no script sets the body position; that no other rule repeats the lock and that no script stores a scroll offset is not asserted (to add); iOS manual.

### 4.2 Viewport and mobile browsers

- **DMS-VP-001** Full-height layout uses dynamic viewport units (`dvh`); a bare `100vh` MUST NOT size anything that must fit the visible area, because mobile browser toolbars change it. No layout depends on a fixed pixel offset from the viewport edge. Check: gate rule `check_viewport_units` in `tools/design_contract_extra.py` (a `vh` length is allowed only as the fallback declaration before a `dvh` declaration of the same property); the fixed pixel offset from the viewport edge is not checked (to add).
- **DMS-VP-002** The viewport meta tag keeps the default `viewport-fit`. `env(safe-area-inset-*)` appears only as an additive term inside `max()`, `calc()` or `padding` of a fixed or sticky element. Adopting `viewport-fit=cover` is one planned change in which every fixed or sticky element (topbar, footer, dialog, toast) adds the insets, verified on a real device. Check: static check in `tests/layout/test_templates.py` for the meta tag; insets on a device are manual acceptance (DMS-EVID-003).
- **DMS-VP-003** With the on-screen keyboard open, the focused control stays visible by scrolling its scroll owner (the content region, the shell or the dialog body); the footer MAY be covered. The Visual Viewport API MUST NOT be used unless a failure is reproduced on a device and recorded with device, OS, browser version and result; the script then handles only that case and its comment names the record. Check: manual acceptance on an iPhone (focus a field in the lowest form, in a dialog and at 320 px; DMS-EVID-003); Playwright cannot show it.
- **DMS-VP-004** In landscape on a short viewport (640x360 CSS px) every page and every dialog keeps all content and actions reachable: the dialog body scrolls inside the dialog, the sticky topbar does not hide focused or last content (DMS-FOCUS-002), and nothing is cut off. Check: the separate landscape check of DMS-GATE-004 in `tests/layout/browser/reflow.spec.mjs`: every view at 640x360 and the domain-add dialog inside the viewport with its controls reachable; the other dialogs are not opened there (to add).
- **DMS-VP-005** Text inputs, selects and textareas render at least `--font-size-body` (16 px) on every viewport, so that iOS Safari does not zoom the page on focus. Check: computed font size of every rendered field of the navigation pages and the mailbox create page at 320 px and 1280 px in `tests/layout/browser/design-contract/layout-rules.spec.mjs`; fields inside a closed dialog are not rendered and not measured.

- **DMS-VP-006** Registry of viewport-pinned elements. An element that is `fixed`, `sticky` or placed at a viewport edge has a row here, takes its stacking from the z-index tokens (DMS-ELEV-002) and handles insets under DMS-VP-002. A new pinned element adds its row in the same change. An element at the bottom edge additionally needs an E-IOS record for the on-screen keyboard (DMS-VP-003) before it is added. Native modal dialogs use the top layer and are not listed. Owner: `layout.css`, `base.css`, `utilities.css` and page stylesheets listed in 8.1. Check: a static scan of `position: fixed` and `position: sticky` in `app/static/css/*.css` against this table, in `tests/layout/test_scroll_and_pinned.py` with a deliberately violating fixture (not in the gate); no check for insets on a device (E-IOS, DMS-VP-002).

| Element | Positioning | Z layer | Insets today |
| --- | --- | --- | --- |
| Skip link `.u-visually-hidden:focus` (`utilities.css`) | `fixed` while focused | `--z-skip-link` | none |
| Topbar `.app-topbar` (`layout.css`) | `sticky` in the shell owner; `static` at 48rem and narrower when the viewport is 30rem high or lower; at 48rem and narrower the shell reserves `scroll-padding-top` of 2.25 topbar heights for the wrapped bar | `--z-sticky` | none |
| Sidebar `.app-sidebar` (`layout.css`) | `sticky`, `100dvh` in the base rule; `static` in the signed-in shell | none | none |
| Footer `.app-footer` (`layout.css`) | ordinary row at the bottom of the body flex column | none | adds `env(safe-area-inset-bottom)` to its padding (zero without `viewport-fit=cover`) |
| Setup progress rail `.wizard-progress` | `sticky` at `top: 0` inside the content owner, wider than 48rem | none | none |
| Log live controls `.log-live` (`logs.css`); one `ui-segmented-option` toggle button named "Live updates" with `aria-pressed` (pressed = live) whose text shows the state (Live, Paused, Reconnecting, Disconnected) and is announced by the polite status region | `sticky` within the log events section, wider than 48rem at `inset-block-start: calc(-1 * var(--space-6))` so it meets the top edge of the padded `.page-content` scroller; at 48rem and narrower below the sticky topbar (`--topbar-clearance`, the measured topbar height, set by `logs.js`), again `0` when the topbar is static; not pinned (`position: static`, `data-pinned="false"` set by `logs.js`) when the pinned topbar plus the bar exceed 40 % of the viewport height | `--z-raised` | none |
| Toast region `.ui-toast-region` (`layout.css`) | `fixed` at the bottom end above the footer (`--app-footer-height`) above 48rem, so it never covers the top bar; normal flow before the shell at 48rem and narrower | `--z-toast` when fixed | `max()` with the bottom and right insets when fixed |
| Domain listbox popup | absolute, anchored to their control | `--z-dropdown` | none |
| Dashboard grips | absolute inside a tile, edit mode only | `--z-raised` | none |
| Login layout `.login-page .auth-main` (`login.css`) | full-height block, not pinned | none | `max()` with all four insets |

## 5 Shared components

### 5.1 Variant naming and variant rules

- **DMS-VAR-001** Class naming: `ui-<component>` for the component, `ui-<component>-<variant>` for a variant and `ui-<component>-<part>` for a part, with single hyphens and full lower-case words. Existing examples: `ui-button-primary`, `ui-button-danger`, `ui-button-icon`, `ui-modal-form`, `ui-notification-error`, `ui-status-success`, `ui-modal-header`. Size variants are `-compact` and `-large`; the default size has no class. BEM double-hyphen modifiers (`--compact`) and abbreviations (`-sm`, `-lg`) are not used. The variant and part names of each component are the ones listed in this section; a class not listed is neither.
- **DMS-VAR-002** A new variant is justified only when the difference is intentional, reusable (two or more uses, or one use of a role this contract names) and cannot be expressed by an existing variant or by composing existing variants. A variant that differs from an existing one only by a value the existing one could adopt is not added; the existing one is used or changed. A new variant is listed in this section, implemented in the component's section of `components.css` and covered by its check in the same change. An agent MAY add a variant under this rule; it MUST NOT add one to make a single page look different.
- **DMS-VAR-003** Variants on two axes compose: intent or emphasis (`primary`, `secondary`, `danger`, `ghost`) and size (`compact`, `large`). One class per axis at most.
- Existing classes outside the `ui-` prefix (`panel`, `table-wrap`, `chart-panel`, `form-panel`, `ju-tabs`, `key-value`, `empty-state`, `page-heading`, `tile`) stay where scripts, tests or macros address them (DMS-SAFE-001). They are members of the component family named in this section and get their visual definition only from that component's selector group.

### 5.2 Component catalogue

| Component | Classes (component, parts) | Variants | Macro or template | Owner section in `components.css` |
| --- | --- | --- | --- | --- |
| Button | `ui-button` (a pending label adds `ui-request-button` with parts `ui-request-label`, `ui-request-pending`), `ui-icon-button` | `-primary`, `-secondary`, `-danger`, `-ghost`, `-icon`; `-compact`, `-large` | `button`, `stage_button`, `link_button`, `dialog_open` | Buttons |
| Field | `ui-field`, `ui-input`, `ui-select`, `ui-textarea`, `ui-check`, `ui-checkbox` | `-compact`, `-large` on `ui-input` and `ui-select`; `ui-input-group-top` (copy button aligned to the top of a wrapped value); `ui-textarea-record` (wrapping readonly record value, DMS-RESP-004) | `field`, `select_field`, `textarea_field`, `checkbox`, `form`, `hx_form` | Fields |
| Option area | `tile-grid`, `settings-area`, `settings-area-footer` | none | `settings_area_form` (with `stage_button`) | Cards |
| Card | `ui-card` (family: `panel`, `table-wrap`, `chart-panel`, `form-panel`, `tile`, overview cards, queue figures), parts `-header`, `-title`, `-body`, `-footer`; hero parts `ui-card-hero-link`, `ui-card-hero-head`, `ui-card-hero-icon`, `ui-card-hero-more`, `ui-card-hero-state` | `-compact`, `-accent`, `-form`, `-hero` | `tile.card`, `chart`, `grid`, page templates | Cards |
| Metric (KPI) | `ui-metric`, parts `-label`, `-value`, `-note` | `-unknown`, `-state` | `tile.metric_value`, queue figures | Metrics |
| Table | `ui-table` inside `table-wrap` | none; row actions use `ui-button-compact` | `table`, `grid` | Tables |
| Status badge | `ui-status` | `-success`, `-warning`, `-danger`, `-info`, `-neutral`, `-analyzing`, `-icon`, `-compact` | `status_badge`, `service_state`, `capability` | Status |
| Notification (alert) | `ui-notification`, parts `-title`, `-text` | `-info`, `-success`, `-warning`, `-error` | `notice`, `problem_panel`, `unsupported` | Notifications |
| Toast | `ui-toast-region`, `ui-toast-stack`, `ui-toast` (on a `ui-notification`), parts `-body`, `-close` | the `ui-notification` tones | `base.html` region; `toast.js` builds each toast. Motion: a toast slides in from the inline-end edge (`--motion-toast-in`) and out again (`--motion-toast-out`); `toast.js` sets `data-leaving` on every removal and removes the node on `animationend`, with a timed fallback, and at once when no exit animation runs. The region clips the slide (`overflow-x: clip`). Under `prefers-reduced-motion: reduce` there is no movement: a short fade in, removal without an exit | Toast (`layout.css`) |
| Segmented control | `ui-segmented`, part `-option` | `-compact` | dashboard chart range buttons | Segmented controls |
| Tabs | `ju-tabs` (Bootstrap `nav nav-pills`), `ui-tab-*` parts | none | `tabs`, `tab_panel`; `ui-tabs.js` | Tabs |
| Dialog | `ui-modal` (native `<dialog>`), parts `-header`, `-body`, `-footer` | intent `-form`, `-confirm`, `-critical`, `-info`; size `-compact`, `-wide` | `modal`, `dialog`, `form_dialog` | Dialogs |
| Disclosure | `ui-disclosure` (native `<details>`) | none | page templates | Disclosures |
| Empty state | `empty-state` | none | `grid` | Cards |
| Chart | `chart-panel`, `ui-chart`, `ui-chart-alt`, `tile-chart-frame`, canvas with `role="img"` | none | `chart`, `tile.chart_body` | Cards (frame), `tiles.css` (dashboard tile geometry) |
| Pending changes link | `topbar-pending` | none | `layout/pending.html` | `layout.css` (Shell) |
| Theme toggle | `[data-theme-toggle]` button | none | `theme_toggle`; `theme.js` | `layout.css` (Shell) |

### 5.3 Buttons

- **DMS-BTN-001** Height: default `--control-height`, `ui-button-compact` `--control-height-compact`, `ui-button-large` `--control-height-large`. Padding, radius (`--radius-md`), font (label size, medium weight), `--shadow-control` and icon gap are identical for every emphasis variant of one size.
- **DMS-BTN-002** Emphasis: default (outlined: transparent background, control boundary, muted surface on hover), `-primary` (filled with the primary action tokens), `-secondary` (muted surface), `-danger` (filled with the destructive action tokens, destructive actions only), `-ghost` (transparent, no boundary and no shadow, toolbar and quiet actions). An icon-only button (`ui-button-icon`) is square at its size's height with no inline padding. Background, border and shadow changes transition only under `prefers-reduced-motion: no-preference`. A view SHOULD show at most one primary button per action group.
- **DMS-BTN-003** Buttons in table rows use `ui-button-compact`. The selector `.ui-table td .ui-button` MUST NOT set dimensions.
- **DMS-BTN-004** A request button (`ui-request-button`) keeps its label and pending label pair; the pending state is announced through its `role="status"` part and the button is disabled by HTMX `hx-disabled-elt` during the request.
- **DMS-BTN-005** Primary page-level actions (create, add and similar calls to action above a list) are passed to the `page_heading` macro and stand at the right end of the header row, top-aligned with the title, never on a row of their own. With tabs the macro takes them as `tabs=`: the tabs keep their own row below the title, the action stays in the title row, and the DOM order is title, tabs, actions. At 48rem and narrower the row becomes title, tabs, actions; the actions stay right-aligned and keep the 44 px target. A page MUST NOT place such a button elsewhere. Owner: `page_heading` macro, `layout.css`. Check: `tests/layout/browser/responsive.spec.mjs`.
- **DMS-BTN-006** Every button that adds or creates something (label starting with "Create" or "Add") leads with the decorative plus icon `<span class="material-icons" aria-hidden="true">add</span>`, added by the `button`, `link_button` and `dialog_open` macros through `lead_icon`; a page MUST NOT set it by hand. The accessible name stays the visible label. Remove, delete and stage-removal buttons carry no plus icon. Owner: `ui.html`. Check: `tests/layout/test_macros.py`, `tests/layout/browser/responsive.spec.mjs`.

### 5.4 Fields and forms

- **DMS-FORM-001** Field anatomy: visible `<label for>` (label size), control, optional help text (meta size, linked with `aria-describedby`), optional error text below the control (danger foreground, linked, `aria-invalid="true"` on the control). A placeholder never replaces a label. The `field` family of macros produces this anatomy.
- **DMS-FORM-002** Control heights follow DMS-SIZE-001. The auth forms use `ui-input-large` and `ui-button-large`; a page selector such as `.login-form .ui-input` MUST NOT set control dimensions.
- **DMS-FORM-005** Select chevron. A single-value `ui-select` replaces the native arrow with a chevron of two token-coloured gradient strokes (`--select-chevron-color`), drawn by the shared select rule in `components.css` (Fields): at least 12 px from the inline-end edge (`--select-chevron-inset`), vertically centred, with `padding-inline-end` of at least 32 px so text never runs under it. Listboxes (`select[multiple]`, `select[size]` above 1) keep the native look; under `forced-colors` the native arrow returns. A page MUST NOT draw its own chevron. Check: `tests/layout/browser/forms.spec.mjs` (computed padding, appearance and background position at 1280 and 375 px).
- **DMS-FORM-003** A form's notice region (`#<form-id>-notice`, `[data-form-error]`) uses the notification component.
- **DMS-FORM-004** Password fields. Every field that sets a NEW password (create domain postmaster, create mailbox, change mailbox password, create user, setup wizard postmaster, the required password change) uses the `password_field` macro: one joined `ui-input-group` row of the input followed by icon buttons in this order and keyboard order: Copy (`content_copy`, name "Copy to clipboard"), Show/Hide (`visibility`/`visibility_off`, name "Show password"/"Hide password", `aria-pressed`, `aria-controls`), Generate (`autorenew`, name "Generate password"). The buttons use the `ui-button-icon` size of the input (default 44 px, `size="compact"` 36 px), overlap the neighbour border by 1 px and keep the outer radius only; the group stays one row at 320 px. The field stays `type="password"` until toggled, copying works while hidden and writes only through `navigator.clipboard.writeText`, and the result is announced in the field's `role="status"` ("Password copied.", "Nothing to copy.", "Copy failed."). The required password change offers no Generate and no Copy (`generate=False`): the user sets the password by hand; the page has no Sign out either. Current-password, login, re-authentication and confirmation fields use the same macro (`password_field(purpose="current")` and the confirm variant) as a joined `ui-input-group` row of input and Show/Hide only, with no Copy or Generate button, because a typed secret is not offered for copying. The earlier `pw-input`, `pw-control`, `pw-visibility`, `pw-row` and `pw-actions` overlay rules are gone from `components.css`. Owner: `ui.html`, `components.css` (Fields), `password-field.js`.
- **DMS-AREA-001** Option areas (binding for every page or tab that offers several independent settings). The tiles of one area sit in one `settings_area_form`: a single form whose `.tile-grid` lays the tiles out in two equal columns above the shell breakpoint (48rem) and in one column below it, with equal gaps and equal tile heights per row. Exactly one `stage_button` ("Stage changes") sits in the footer row at the right end of the area (full width at 30rem and below); a tile has no Stage button of its own. The form has an accessible name such as "Filtering settings". Keyboard order is reading order, Stage last. The view posts the area form to one route (`POST /ui/<page>/<area>`) and calls `stage_area` (`app/web/settings_area.py`), which stages only the keys whose value differs from the rendered one (staged value if present, else approved) through the staging use case, key by key, and answers with one short notice ("No changes to stage.", "3 changes staged.", or the first refused key). A blocked tile stays disabled with its reason (`aria-describedby`) and is never staged; the button is disabled only when no tile of the area can be staged. The per-key routes stay for the API. Mail server settings: each topic group is one area (`POST /ui/system/mail-server/groups/<group>`); a row that is blocked, read-only or already staged has no control, and its Reset is a plain `hx-post` button, never a nested form. A new option area MUST use these blocks and MUST NOT add a per-tile Stage button or its own grid CSS. Owners: `ui.html`, `components.css` (Cards), `settings_area.py`. Check: `tests/web/test_views.py` and `tests/web/test_mail_server_settings.py` (area tests), `changes.spec.mjs` and `mail-server-settings.spec.mjs` (grid and button position).

### 5.5 Cards

- **DMS-CARD-001** Frame: every member of the card family shares one frame definition: `--color-surface`, 1 px `--color-divider` border, `--radius-lg`, `--shadow-panel`. The frame is declared once in the Cards section of `components.css`; legacy class names MAY be listed in its selector group. No other file defines a card frame, card background, card border or card radius. The shared frame is a visual surface only: the content structure and paddings are component-specific (a table, a chart or a queue figure need not share the inner structure or padding of a form card, DMS-CARD-002 and DMS-CARD-003 apply per component).
- **DMS-CARD-002** Variants: default (`--card-padding`, 24 px) for forms, settings and detail content; `ui-card-compact` (`--card-padding-compact`, 16 px) for dashboard tiles, overview cards and queue figures; `ui-card-accent` adds a status edge on the inline-start side whose colour comes from a status `-fg` token, for state summaries. The emphasised total in the queue figures uses `ui-card-accent` or a metric variant, not a thicker border.
  `ui-card-form` limits a simple form workspace to 42rem, capped at its container width, without changing its frame or padding. Panels containing result tables retain their available width.
- **DMS-CARD-003** Anatomy: optional header (card title and optional status badge and actions in one row that wraps), body, optional footer. A long title wraps; it never pushes actions out of the card.
- **DMS-CARD-004** Content: a body shows its content, an empty state or an error state; no empty frame remains. Cards in one grid row SHOULD share their height; stacked cards keep their natural height. Dashboard tiles follow the GridStack sizing of `tiles.css` and the viewport-fit criteria in `tests/README.md`.
- **DMS-CARD-005** Cards SHOULD have no collapse handle in the header: a collapsible header hides the title and actions that identify the card, and the dashboard already offers GridStack widget management for showing and hiding tiles. Hidden content inside a card uses the disclosure component (`ui-disclosure`, native `<details>`), placed in the body. A deviation states its reason in the change (DMS-NORM-001).

### 5.6 Metrics (KPI)

- **DMS-KPI-001** A metric is label (label size), value (`--font-size-kpi`, tabular numbers) and optional note (meta size). `.tile-value` and `.queue-figure-value` use this one definition (both carry `ui-metric-value`); a page MUST NOT set its own KPI size or weight. Textual hero states use the shared variant in DMS-KPI-002; numeric hero values retain the normal KPI size.
- **DMS-KPI-002** An unknown or unavailable value shows a word (*Unknown*, *Unavailable*), never a fabricated zero; the state is distinguishable without colour. The default `ui-metric-unknown` variant shows the word muted and italic at KPI size. Textual hero states use `ui-metric-state` at section-title size and heading line height, so meaningful words such as *Partially verified* need not be truncated. Both variants belong to `components.css`; pages set no own metric style.

### 5.7 Tables

- **DMS-TABLE-001** A table is `ui-table` inside `table-wrap`, with a caption, `th` headers (label size, muted surface) and its own empty state. Rules use `--color-divider`. Cell padding uses `--space-3`; the table scrolls horizontally inside `table-wrap`. A row header (`th scope="row"`) carries the row's data value and uses the body size (`--font-size-body`); only column headers use the label size.
- **DMS-TABLE-002** Anatomy of the data table, as the `table` and `grid` macros render it: `div.table-wrap` (`role="region"`, `aria-label` of the caption, `tabindex="0"`) containing `table.ui-table` with a `caption`, a `thead` of `th scope="col"`, and a `tbody`. A row header is `th scope="row"`. Row actions are `ui-button-compact` (DMS-BTN-003). Below 48rem the table keeps `min-width: 40rem` so the wrapper scrolls horizontally instead of crushing the columns. A caption that duplicates a heading directly above is clipped visually and stays the accessible name. Owner: `components.css` (Tables) and `components/ui.html`. Check: markup contract in `tests/layout/test_macros.py`; horizontal containment at 320 px in `tests/layout/browser/responsive.spec.mjs`.
- **DMS-TABLE-003** States of a data table. Empty: one row whose single cell spans every column and holds an `empty-state` message that names what is missing (the `empty` argument of `grid`, `empty_message` of `table`). Error or unavailable data is a notification above the table (DMS-NOTE-001), never an empty table that reads as "no entries". There is no loading state: tables are server-rendered and replaced as a whole by HTMX. Owner: `components.css` (Tables, Notifications) and the page templates. Check: `tests/layout/test_macros.py` for the empty row; no check yet for the error-versus-empty distinction on each page.
- **DMS-TABLE-004** Data in cells. Numeric columns use tabular numbers (DMS-TYPE-004); technical values use the mono type (DMS-TYPE-003); a long value wraps (`overflow-wrap: anywhere`, DMS-RESP-004) or sits behind a `ui-disclosure` in the cell (as the log table does for lines over 120 characters). Header labels use label size. A column of short status words or identifiers (service names, Default, Running) uses `u-nowrap`; free-text columns use `u-keep-words` (`overflow-wrap: normal`), so a cell wraps between words and never inside one, and the table scrolls inside `table-wrap` when the columns no longer fit. Owner: `components.css` (Tables), `utilities.css`. Check: GATE reports a `.ui-table th` font size other than `--font-size-label`; no word of the System → Services table breaks at 1280 px in `tests/layout/browser/responsive.spec.mjs`; tabular numbers by review MP-1 (manual).
- **DMS-TABLE-005** Intended, not implemented: sortable columns, row selection, sticky header, column resizing and client-side filtering. The only data-table features in the code are server-side search and previous/next paging on the log page (links with `hx-get`, "page n of m"). A new feature of this kind changes this contract first (DMS-CHG-001) and follows these minimums: a sort control is a `<button>` inside the `th` with `aria-sort` on the `th` and a visible indicator that does not rely on colour; a selection column uses `ui-checkbox` with a per-row accessible name; the wrapper stays the only scroll region (DMS-SCROLL-006). Owner: `components.css` (Tables). Check: no check yet (no implementation).
- **DMS-TABLE-006** Compact record table. A table whose rows are one-line records (a timestamp, a name, a count, a badge) uses `grid(..., compact=True, fill=<header>)`, which adds `ui-table-compact`: cell padding `--space-2` vertical, no wrapping inside a cell, cells vertically centred, every column sized to its content except the `ui-cell-fill` column, which takes the remaining width (the same class goes on that column's cells). Rows are about 40 px (`--space-2` padding around one 24 px line); an opened disclosure may grow its row. A table whose rows carry notes, forms, row actions or multi-line values stays at the default density. Currently compact: Recent changes (Changes view). A fully verified apply shows no result box on the Changes view, only a toast; its journal, run times and execution plan open from its Recent changes row, and every other outcome keeps the box. Owner: `components.css` (Tables), `components/ui.html`. Check: `tests/layout/test_macros.py` (markup) and `tests/layout/browser/changes.spec.mjs` (row at most 44 px and a one-line timestamp at 1280 px, no overflow at 375 px).
- **DMS-TABLE-007** One box in the normal states of the Changes view. Nothing staged is one muted line (`text-muted` paragraph, no heading, no panel) directly below the page heading; Recent changes renders only when there is history. A fully verified apply with nothing staged therefore shows exactly one panel (Recent changes). Staged changes are the primary box with Recent changes as the second; failure outcomes keep their result box on top. An empty state of a page that has no other content is a muted line, not a panel. Owner: `web/changes_cart.html`, `web/changes_results.html`. Check: `tests/web/test_changes.py` and `tests/layout/browser/changes.spec.mjs` (panel count).

### 5.8 Status badges and notifications

- **DMS-STATUS-001** A status badge (`ui-status-<tone>`) shows a word on the solid `--color-badge-<tone>-bg` fill with its `--color-badge-<tone>-fg`; the pair is the same in both themes and reaches 4.5:1. Type: badge size (`--font-size-badge`), medium weight, `--line-height-badge`, no wrap; padding `--space-1` `--space-2`, `--radius-sm`, `--shadow-badge`. Its word is always visible. In `forced-colors` it keeps a system-colour border.
- **DMS-STATUS-002** One status vocabulary. `STATUS_VOCABULARY` in `app/templates/components/ui.html` is the only place that maps a status key to a tone and a word; `status_badge(status)` takes a key and nothing else, so one meaning has one word, written in sentence case, with no prefix and no lower-case variant. A context phrase (SPF, DKIM, DNS, Removal) stands next to the badge as separate text, in a column header or in a `title`, never inside the badge. An unknown key renders *Unknown*. A category or kind chip that is no state (log category, hint kind) uses the `tag` macro. Python and scripts that name a state produce the key, or the same word. The words:

  | Word | Keys | Meaning |
  | --- | --- | --- |
  | Missing | `missing` | Something expected is absent: DNS record, key, file, setting |
  | Mismatch | `deviating`, `mismatch` | Present, but differs from the expected value |
  | Correct | `ok`, `correct` | Present and as expected |
  | Unknown | `unknown`, `not_observable`, `timeout`, `open`, `stale` | Not measured, not checked yet, lookup failed or timed out; the cause is detail text |
  | Not supported | `unsupported` | The capability does not exist in this adapter or DMS version |
  | Unavailable | `unavailable` | The data source cannot be reached right now |
  | Analyzing | `analyzing` | Pending: a read of this value is running in the background and its result will replace the badge (rules below); the badge carries the `hourglass_empty` icon |
  | Verified, Not run | `verified`, `not_run` | A check passed, a check has not run |
  | Applied, result unknown | `applied_unknown` | Applied, but not readable back from the mail server |
  | Ready, Active, Enabled, Available, Valid | the same keys | Positive state |
  | Disabled, Inactive | `disabled`, `inactive` | Switched off, not running |
  | Pending, Staged, Started, Offline, Checking, Applying | the same keys | In progress or waiting |
  | Failed, Error, Faulty, Invalid, Conflicted, Rejected, Denied, Locked | the same keys | Negative outcome |
  | No starting point | `no_starting_point` | No starting point is saved yet, so changes cannot be applied; tone *warning*, the reason is in the badge `title` |
  | Successful, Applied, Partially applied, Awaiting external apply, In review, Discarded, Preview, Information, Warning, Action required | `success`, `succeeded` and `applied`, `partial`, `awaiting_external_apply`, `in_review`, `discarded`, `concept-preview`, `info`, `warning`, `action_required` | Change-set lifecycle, audit outcomes and notes. Owner: `ui.html`. Check: `tests/layout/test_badge_vocabulary.py` (every key renders its word; no call site passes a label).
  Analyzing is the pending state and nothing else. The badge keeps the word *Analyzing*, which is its accessible name, and carries the Material Icons ligature `hourglass_empty` (verified in the bundled `material-icons.woff2`) as its leading icon (`ui-status-analyzing`, tone info); no other key, and never *Unknown* or *Unavailable*, carries an icon. A cell or tile too narrow for the word uses `analyzing_icon()`: the icon alone with `role="img"`, `aria-label="Analyzing"` and `title="Analyzing"`, never colour or icon without a name. The icon turns slowly only under `prefers-reduced-motion: no-preference` and stands still in `forced-colors`. Three rules bind every use, and the typed state is `ReadState` in `app/services/read_state.py`:
  Scope: the pending state applies to every displayed value whose read runs outside the request that renders it (a background probe, a cache filled by a background refresh, the metrics sampler, a lookup requested by the page), in every view, tile, table cell, chart caption and script-rendered text; no view is exempt. Until that read has had its first result the value shows *Analyzing*, never `–`, an empty cell, zero, *No data* or *Unknown*; a cell or caption too narrow for the badge uses `analyzing_icon()`. A value read synchronously within the request (the Mail server settings page, the result of an explicitly started DNS or TLS check) has no waiting phase: it shows its value or, when the read failed, *Unknown* or *Unavailable*.
  Number values: once a number value has settled and is not a number, it shows *n/a* in place of *Unknown*, `–`, an empty cell or the former *Unsupported* placeholder (queue figures, dashboard heroes, tiles; `local_number` returns it for a missing number). The state and its reason stay on the status badge and in `aria-describedby`, never as visible filler text; the badge keeps its DMS-STATUS-002 word. While the first read is outstanding the value stays *Analyzing*. *n/a* applies to numbers only, not to times, texts or badges.
  1. The application layer decides, not the template. A field is `ReadState.PENDING` only while a read for that field is in flight or has not yet had its first attempt, and a template never infers it from a missing value. A stale earlier value stays shown as the stale value, a permanent gap (not configured, not supported) stays *Unavailable* or *Not supported*.
  2. A pending field resolves without a manual reload through a bounded refresh: `REFRESH_INTERVAL_SECONDS` apart, at most `REFRESH_LIMIT` times, paused while the page is hidden, and stopped once nothing is pending. `components/pending_refresh.html` and `pending-refresh.js` do this for an HTMX panel, the dashboard quota tile does it in `quota-usage-chart.js`; only the refreshing container carries `aria-live="polite"`, never every badge. The reads keep their own cache intervals and the rate limit. This bounded refresh is the agreed exception to platform Requirement 22.3 (no automatic browser polling); endless or periodic polling stays forbidden.
  3. A read that fails, times out or is rejected becomes *Unknown* or *Unavailable* with its reason, and a field still pending after the last refresh settles as *Unknown* with the reason that no result arrived (`settle`); Analyzing never stays on screen after a final state and never turns into a zero, *Correct* or *Disabled*. The API keeps its representation: a pending tile or row is `unavailable` or `unknown` there.
  Reference use: the Quota usage per mailbox table (dashboard tile and Mailboxes, Quota monitoring) shows *Analyzing* per row while the first read runs and a short reason under *Unknown* for a row that was read and failed.
  Service status: the dashboard tile, the System status hero card and the Running state on System and System → Services show *Analyzing* only while the first background service check has not finished (`CachedServiceProbe.pending`, decided by the adapter); a finished check that failed, a disabled service and a service without a check keep *Unknown*, *Disabled* and *Not supported*. The containers refresh with the bounded `pending_refresh.attrs` and settle after `REFRESH_LIMIT`.
  Page-level pending: a view whose whole read has not had its first attempt (the first mail server version check, the first actual-state snapshot, the first detection of the DMS version) is reported by the application as `DmsUnavailableError.pending` and rendered as *Analyzing* by `ui.unsupported` and `ui.pending_slot()` (markup `data-pending-page`, the pending part `data-pending-only`, the settled part `data-pending-settled`). `pending-refresh.js` asks for the page every `REFRESH_INTERVAL_SECONDS`, at most `REFRESH_LIMIT` times, paused while the page is hidden, replaces `#view-body` once the application no longer reports the read pending (never while a dialog is open or a field has focus) and at the limit shows the settled part, *Unknown* with *No result arrived in time*. Every other failure of the same read stays *Unavailable*. The DKIM and SPF panels show *Analyzing* while the requested DNS lookup has not answered and fall back to *Unknown* after `MAX_LOOKUP_WAIT` asks; the DNS badges of the Domains list and the readiness summary, which read the cache of the background DNS refresh, follow the same rule.
- **DMS-STATUS-003** One answer when the mail server is not connected. The connection state comes only from Readiness (`DmsConnection` in `app/services/readiness.py`, read through `ctx.services.dms_connection()`), never from a page's own failed read. A page-level notice is the `connection_notice` macro in `ui.html`; it renders nothing while connected, and title, badge, reason and next step come from the signal, not from the page. The states, in the order they are derived:

  | State | Title | Badge | Tone |
  | --- | --- | --- | --- |
  | No adapter or incompatible version | No adapter for this mail server | *Failed* | danger: a configuration error the operator fixes |
  | Version check running | Mail server version not confirmed | *Analyzing* | info |
  | Version not confirmed after the check | Mail server version not confirmed | *Unknown* | neutral (grey): reached, not determined |
  | Not connected | Mail server not connected | *Unavailable* | neutral (grey): not reachable |
  | First read outstanding | Mail server is being read | *Analyzing* | info |

  The next step links to the setup page while setup is offered, otherwise to System → Services; its wording lives in Readiness only. *Analyzing* follows the bounded refresh of DMS-STATUS-002. *Not supported* is only for a capability the connected adapter lacks, never for a missing connection or adapter. A read that fails while the connection is confirmed is a read error of that page, shown as *Unknown* with its reason, not as this notice. While the state is not connected, version-unconfirmed, pending or without adapter, the application refuses to stage anything that goes to the DMS (code `dms_not_connected`, the Readiness reason; HTTP 503 in the REST API); manager-owned settings stay usable. Owner: `app/services/readiness.py`, `app/services/dms_connection.py`, `ui.html`. Check: `tests/services/test_readiness.py`, `tests/web/test_readiness.py`, `tests/layout/test_macros.py`, `tests/services/test_staging.py`, `tests/api/test_api_v1.py`.
- **DMS-NOTE-001** Every inline alert (info, success, warning, error) uses `ui-notification` with its tone variant: tone `-bg`, tone `-fg` border on the inline-start side or as a 1 px frame, `--radius-md`, `--space-3` / `--space-4` padding, title in semibold. Errors use `role="alert"`, all others `role="status"` (the `notice` macro). No page defines a local alert class.

- **DMS-TOAST-001** A transient success or error message of an action is a toast and only a toast: it never also appears as an inline notification, and the same text is never shown in a toast and inline at once. An error about an entered value is no such message: it stays in the form next to its field, and the server still answers 422. `base.html` holds the one toast region with two live regions present from page load: `role="status"` (polite) for success, info and warning, `aria-live="assertive"` without `role="alert"` for errors, so an empty region is no second alert on a page that shows its own alert (login). On mobile (48rem and narrower) the region sits in the flow above the shell, is bounded to 40dvh and scrolls; while a toast exists the sticky topbar becomes static and the shell scroll padding is dropped, so a wrapped topbar at 200 % text stays reachable. Each toast is a `ui-notification` of its tone with a close button; it never takes focus. Success and info close after 6 s, paused while hovered or focused; warning and error stay until closed. Text is set with `textContent` only. The server raises a toast on an HTMX response with the `HX-Trigger` event `dms-toast` (`fragment(..., toast=True)`, which then renders no inline notice); scripts call `window.dmsToast` (`show`, `success`, `info`, `warning`, `error`). Not toasts, because they are no messages: the marking of a faulty field (`aria-invalid`, its border) and persistent status displays (*Unknown/Unavailable*, the restarting state, the pending-changes bar, the live status). While a fixed toast region exists, `toast.js` publishes its height as `--toast-clearance`; the scroll owner `.page-content` reserves it as bottom padding and `scroll-padding-block-end` (above 48rem), so a toast never hides the end of the scroll area, and the slide travels `--space-4`. Owner: `toast.js`, `base.html`, `layout.css` (Toast), `app/web/support.py`. Check: `tests/layout/test_templates.py` (region roles), `tests/web/test_views.py` (trigger header), `tests/js/toast.test.mjs` (timing, pause and persistence), and `tests/layout/browser/responsive.spec.mjs` (mobile stacking and reachability; `:184`) and `changes.spec.mjs:134` (toast does not cover the control).

### 5.9 Segmented control

- **DMS-SEG-001** A group of mutually exclusive toggle buttons (the dashboard chart range buttons, `.tile-range-button`) is `ui-segmented` with `ui-segmented-option` buttons carrying `aria-pressed`; a group of links that switch a view (the log categories) is a `nav.ui-segmented` of `a.ui-segmented-option` marking the current one with `aria-current="page"` instead. The pressed or current option uses the primary action tokens; the unpressed uses the muted text on transparent with the control boundary. Focus follows DMS-FOCUS-001.

### 5.10 Tabs

- **DMS-TAB-001** Every tab strip is `ju-tabs` on Bootstrap `nav nav-pills`, behaviour from `ui-tabs.js` and Bootstrap's Tab plugin. Colours are mapped from DMS tokens in the Tabs section. A page MUST NOT style `.nav-link`, `.nav-pills` or `.ju-tabs`.
  The first tab's own box starts on the content edge of the page title and the panels below: the strip's inline padding (`--space-2`, room for the focus ring inside its scroll box) is cancelled by an equal negative inline margin on the strip (`.ju-tabs`, and `.ui-tab-row` for a combined row). Check: `tests/layout/browser/responsive.spec.mjs` (first tab against the title and the content edge, 1 px).
  The `ui-tab-subgroup` part sits inside its owning panel, below the primary strip. Its selected tab uses a muted surface, semibold text and an inline-length bottom border; primary tabs retain the filled action colour. Both levels keep the same control height, focus indicator and keyboard behaviour.

### 5.11 Dialogs

- **DMS-MODAL-001** Every dialog is a native `<dialog class="ui-modal">` opened with `showModal()`, with `aria-labelledby` naming its visible `h2` title. Structure: `ui-modal-header` (title, close button `ui-icon-button` with `aria-label`), `ui-modal-body`, `ui-modal-footer` (Cancel or Close plus at most one primary action). The `dialog`, `form_dialog` and `modal` macros produce it.
- **DMS-MODAL-002** Intent and size are separate axes. Intent: `ui-modal-form` (create, edit, configure), `ui-modal-confirm` (routine confirmation), `ui-modal-critical` (delete, security-relevant change; the consequence is stated in the body and the confirm button is `ui-button-danger`), `ui-modal-info` (information, one Close action). Size: `ui-modal-compact`, default, `ui-modal-wide`, with widths from `--modal-width-compact`, `--modal-width`, `--modal-width-wide`. Header, body and footer padding, title type, border, radius and shadow are the same for every intent and size; a coloured header MUST NOT express intent.
- **DMS-MODAL-003** Dismissal and focus behaviour stays as implemented in `ui.js` (Escape, close button, `data-backdrop-close` only for untouched forms, `data-reset-on-close`); a design change MUST NOT alter it (DMS-SAFE-001). The page behind an open dialog is inert by the native modal; `html:has(dialog:modal)` prevents background scroll.
- **DMS-MODAL-004** Page-scoped dialog overrides (for example `.dashboard-widgets .ui-modal-header`) are not allowed; a different dialog layout is an intent or size variant.
- **DMS-MODAL-005** Focus and the page behind a dialog: when a dialog opens, focus moves into it; while it is open, the page behind it cannot be focused, clicked or reached by keyboard; when it closes, focus returns to the element that opened it while that element is in the DOM and visible, else to `main#main-content`. A proof asserts the observed behaviour; the native `<dialog>` is not assumed. Check: `tests/layout/browser/dialog.spec.mjs` (the existing cases for the page behind the dialog and focus return; the fallback to `main` is to add).

### 5.12 Component states

- **DMS-STATE-001** Every shared interactive component defines each state of this table in light and dark through tokens. A state marked n/a does not apply. A new interactive component adds a row in the same change.

| Component | Default | Hover | Focus | Active / pressed / selected | Disabled | Loading | Error / success |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Button (all emphasis variants) | variant tokens | variant hover token | focus ring | darker variant token | `--color-disabled-*`, no opacity | pending label, `aria-busy`, disabled | n/a |
| Field | surface, control boundary | boundary unchanged | focus ring | n/a | `--color-disabled-*` | n/a | danger boundary, error text, `aria-invalid`; success n/a |
| Checkbox | native, `accent-color` primary | n/a | focus ring | checked mark | disabled tokens | n/a | as field |
| Segmented option | transparent, muted text | muted surface | focus ring | primary tokens, `aria-pressed="true"` | disabled tokens | n/a | n/a |
| Tab | link colour | muted surface | focus ring | primary fill, `aria-selected` | n/a | n/a | n/a |
| Navigation item | sidebar text | muted surface | sidebar focus ring | active-item tokens, `aria-current` | n/a | n/a | n/a |
| Disclosure summary | text | underline | focus ring | open marker | n/a | n/a | n/a |
| Dialog close button | ghost | muted surface | focus ring | n/a | n/a | n/a | n/a |
| Theme toggle | ghost | muted surface | focus ring | n/a | disabled while saving | disabled while saving | failure text in `title` and `aria-label` |

### 5.13 Charts

A chart is a drawing on a `canvas` (Chart.js) inside a card-family frame. Its values reach every user through the text alternative, not through the drawing alone.

- **DMS-CHART-001** Every chart has a text alternative that carries the information of the drawing: the canvas has `role="img"` and an `aria-label` naming the chart, and a visible or programmatically associated summary (`data-chart-summary` with `role="status"`, `ui-chart-alt` or a table) states the range, the key values and any gaps. A tooltip is never the only place a value appears. Check: summary logic in `tests/js/dashboard-charts.test.mjs`; presence of the role, label and a summary with a number on the traffic chart in `tests/layout/browser/dashboard.spec.mjs`; the quota-usage and Anti-Spam charts are not asserted in a browser (to add).
- **DMS-CHART-002** Pointer inspection does not depend on hover alone. A tooltip opens on hover, on tap and, where the chart offers keyboard inspection, on keyboard focus; the interaction mode inspects the nearest point without requiring the pointer to hit a marker exactly (`interaction: { mode: "index", intersect: false }`), so a touch hit area is not smaller than 24 x 24 CSS px. A chart that offers no keyboard inspection is not a focus stop; its values are in the text alternative (DMS-CHART-001). Check: computed configuration in `tests/js/dashboard-charts.test.mjs`; tap on a point at 390 px in `dashboard.spec.mjs` (to add).
- **DMS-CHART-003** Missing data is shown as missing. A value that is not available is a gap (`null`), never a fabricated zero (DMS-KPI-002); a real zero stays a zero. A chart without a single valid value collapses to a one-line summary that names the reason instead of an empty plot, and the state does not depend on colour. Check: `tests/js/dashboard-charts.test.mjs` (gap and empty-summary cases).
- **DMS-CHART-004** Series are not told apart by colour alone. Where more than one series is drawn, each has a second cue that survives greyscale (marker shape, line pattern or a direct label), and a legend entry that is operable is a real button with `aria-pressed`. Series take the categorical `--color-chart-series-*` tokens in order; chart lines are 1.5 px wide and the first seven series each have a distinct colour and dash pattern combination (visible at marker radius 0); status colours are reserved for status (DMS-PRIN-003). Check: configuration assertion in `tests/js/dashboard-charts.test.mjs`; manual acceptance in greyscale for a new multi-series chart.
- **DMS-CHART-005** Chart colours and text come from tokens resolved at runtime in the active theme: a hidden probe element takes `var(<token>)` and `getComputedStyle` returns the computed colour, because a `light-dark()` value read directly from a custom property stays unresolved. Chart scripts hold no raw colour value. The tooltip uses `--color-surface` (background), `--color-text` (title and body) and `--color-divider` (border). A series colour reaches 3:1 against the chart surface in both themes (`tests/layout/test_theme_contrast.py`), and a theme switch redraws the chart without reload. Canvas text uses `--font-sans` at caption size or larger (DMS-TYPE-002). Check: gate rule `check_chart_colours` in `tools/design_contract_extra.py` for raw colour values in chart scripts; resolved token colours of series, grid and tooltip in both themes, and the redraw on a system light/dark switch of the traffic chart, in `tests/layout/browser/dashboard.spec.mjs`. An explicit theme choice and the canvas font are not asserted (to add).
- **DMS-CHART-006** Drawn data is clipped at the plot area and never covers axes, labels or the card edge, also after a zoom, range change or reset. At 320 px the chart, its range control, legend and tooltip stay inside the card without horizontal page overflow; the chart keeps its minimum height token. Check: Playwright case in `tests/layout/browser/design-contract/layout-rules.spec.mjs` at 320 and 1280 px asserts the traffic chart canvas inside its card, a height above 80 px and no horizontal page overflow; plot-area clipping after a zoom, range change or reset, legend and tooltip containment and the minimum height token are not asserted (to add).
- **DMS-CHART-007** Chart anatomy, tokens and owner. A dashboard chart is `article.ui-card.tile` > `.tile-body` > `header.ui-card-header.tile-header` (`h3.ui-card-title`) > `.tile-chart[data-chart]` holding the range group (`.tile-range`, `role="group"`, `aria-label="Time range"`), `.tile-chart-frame` with the `canvas` (`role="img"`, `aria-label`) and the summary line (`p.tile-caption[data-chart-summary][role="status"]`). The quota chart is the same frame with a bar chart and a table (`.quota-table`, visually hidden caption) that lists every value. Chart.js draws the legend below the plot. Tokens read at runtime: `--font-sans`, `--color-text-muted` (text), `--color-divider` (grid), `--color-chart-series-1` to `--color-chart-series-7` as series colours (`SERIES_COLORS` in `dashboard-charts.js`), `--color-surface`, `--color-text` and `--color-divider` for the tooltip, `--color-success-fg`, `--color-warning-fg` and `--color-danger-fg` as quota level colours (`LEVEL_COLORS` in `quota-usage-chart.js`), `--tile-chart-min-height` (frame geometry, local in `tiles.css`). Owner: `tiles.css` (frame and geometry), `dashboard-charts.js` and `quota-usage-chart.js` (behaviour), `components/tile.html` and `components/quota_usage.html` (markup). The legacy `chart` macro and `.ui-chart` of `components.css` are defined and used by no page. Check: the `chart tile` cases of `tests/layout/browser/dashboard.spec.mjs`, `tests/layout/browser/quota-usage.spec.mjs` and `tests/js/dashboard-charts.test.mjs`.
- **DMS-CHART-008** Chart states and the range switch. States: loading (summary "Loading data."), available, with gaps (DMS-CHART-003), no valid value (the frame is hidden through `[data-chart-empty]` and the summary names the reason), load failure (the summary says the series could not be loaded and is retried automatically; the previous drawing stays), and unavailable (the tile shows `.tile-placeholder` with an icon and the reason instead of a chart). The range switch is a group of five mutually exclusive buttons (24 h, 7 d, 30 d, 90 d, 1 y) with `aria-pressed`; the chosen range survives a refresh of the tile; a range change updates the same chart instance without reloading the canvas. The range buttons are `ui-segmented-option` buttons in a `ui-segmented` group (DMS-SEG-001) and keep `.tile-range-button` as their script hook. Owner: `tiles.css`, `dashboard-charts.js`. Check: `tests/layout/browser/dashboard.spec.mjs` (gap, empty, range selector cases) and `tests/js/dashboard-charts.test.mjs`; no check yet for the load-failure state.

### 5.14 Dashboard and tiles

The dashboard has a fixed part and an optional part. Operators scan the fixed part; the optional part is arranged per user.

- **DMS-DASH-001** Anatomy. In order: `page_heading` with the layout toolbar (`.dashboard-toolbar`, `role="group"`), the overview (`#dashboard-overview`: four core cards `.overview-cards`) and the optional detail tiles (`#dashboard-grid`, GridStack, hidden by default). System health has one authoritative hero, not a parallel health banner. The hero carries `data-overview-state` and `data-overview-label`; its card link retains the guided next action. No duplicate No action needed or Page updated line is rendered. The fixed overview is never arranged in GridStack. Its existing HTMX poll/change/live-sync triggers and outer replacement target remain unchanged (DMS-SCROLL-005). Owners: `tiles.css`, `components/tile.html`, `web/dashboard_body.html`, `web/dashboard_overview.html`. Check: dashboard markup, healthy/partial/fault and fragment cases.
- **DMS-DASH-002** Core cards. They sit in one auto-fit grid (`.overview-cards`): four columns from 1300 px, two from 640 px, else one, at equal height. Each `article.ui-card.ui-card-compact.ui-card-hero.overview-card` has `aria-labelledby` and one anatomy: a head row (fixed icon column, `h2` title, decorative chevron), the main value (a state word for System status, a count for the others) and exactly one secondary line (`p.ui-metric-note.overview-sub`, meta size, muted text) that carries the short summary and, only when the state is not the normal one, one `status_badge` (only System status and Open issues may carry one, and none for *verified* or *action required*; Mailboxes and Mail flow never do). Long explanations and secondary counts do not appear in the card: they sit in a hidden list (`ul.overview-detail`, referenced by `aria-describedby` on the card link; the badge also carries the reason as `title`; Mail flow has no gap description in the hero) and on the detail page. The whole card is exactly one link to its detail destination; it holds no other link, so no fragment reads as a status. The shared hero has a 7rem minimum height, never a fixed height or clipped content. Wording is plain: the Mail flow card shows no badge or gap description in the hero when traffic and spam data are missing (that state stays on the Mail traffic panel and the Anti-Spam statistics tab, which show *Unavailable* with their reasons); the Mailboxes card shows no storage gap badge or description in the hero (its storage state stays on the quota panel and the Mailboxes quota tab); Open issues counts pending changes, differences, failed checks, near-limit mailboxes, deferred mail and a down Rspamd and describes them as *N pending changes* and *N failed checks* with their own counts. A state is never colour alone: the System status word carries a state icon, every other state is a badge word on the secondary line. A missing value shows *Unknown* (DMS-KPI-002), never zero. Health colour is limited to the System status word, never the whole frame (DMS-PRIN-002, DMS-PRIN-003). Owners: `components.css` (hero anatomy), `tiles.css` (grid geometry, secondary line). Check: dashboard hero markup contract and `dashboard.spec.mjs` (healthy/partial fit and width cases). Frame, radius and padding remain shared (DMS-CARD-001); breakpoints are `81.25rem` and `40rem` (DMS-RESP-002). Hover (pointers that can hover) and keyboard focus lift the whole card by 2 px with `--shadow-overlay` over `--motion-lift`; with reduced motion the shadow stays and the card does not move; no text of the card is underlined (as in WireBuddy).
- **DMS-DASH-003** Optional tiles. A tile is `article.ui-card.ui-card-compact.tile` with `aria-labelledby`, `data-tile` and `data-tile-state` (`available`, `unavailable`, `simulated`, `unknown`, set by the server). A metric tile shows a value (`.tile-value.ui-metric-value`, `.tile-caption.ui-metric-note`) or a word (`.tile-empty`: *Unknown*, *Not supported*, a reason) and never a fabricated zero; a chart tile follows 5.13. A tile without data shows one line instead of an empty frame (DMS-CARD-004). Metric tiles refresh on the live events `dashboard.changed` and on the resync after a reconnect (`live.js`), with no timer of their own and without moving focus. The Services tile (`data-tile="dms-status"`) is exception-based: one line with a check icon, *All services healthy*, while every checked service is active, otherwise a scrolling list (`.tile-service-scroll`) of only the affected services, each with a link, a status badge and its reason; it also refreshes on `services.updated`. A hidden tile is not rendered visibly; when no tile is visible and the layout is not being edited, the grid is hidden. Owner: `tiles.css` (geometry and tile typography), `components/tile.html`. Check: `dashboard.spec.mjs` (optional tiles without data, tile geometry through a refresh). The value is a `ui-metric-value` (DMS-KPI-001).
- **DMS-DASH-004** Grid and edit mode. GridStack runs in float mode on 12 columns with a row height of 224 px (`GRID_COLUMNS`, `CELL_HEIGHT` in `dashboard-layout.js`); width and height are whole columns and rows. Editing is an explicit state: *Edit dashboard* enters it (label *Editing layout*, a `role="status"` region announces changes), *Done* saves the layout with its version (`PUT`, `DELETE` for a reset), *Cancel* and Escape discard it (Escape only when no field and no widgets dialog has focus), *Reset layout* restores the default inside the session until *Done*. A save failure is announced and the draft stays. Pointer drag and resize exist only while the grid is at least 768 px wide (`MIN_POINTER_GRID_WIDTH`); narrower, the grid is one stacked column in document order and fitting never overwrites the saved desktop layout (DMS-RESP-005). Moving and resizing tiles exist only as pointer drag in the grid, as in `/opt/rct-manager`; there is no button or keyboard alternative (accepted by the owner on 2026-12-06 as a known gap against SC 2.5.7 and SC 2.1.1), and the hero cards, which sit outside the grid, keep their saved order and are only shown or hidden. Owner: `dashboard-layout.js`, `tiles.css` (`.dashboard-grid*`, exception DMS-EX-001). While the grid is not stacked it is pulled outward on both sides by `--dashboard-grid-margin`, so the tile edges line up with the hero cards; the 48 rem threshold is measured against the column width, which includes that margin. In edit mode every cell has a dashed outline in `--color-divider` with an offset of `--space-1`, separate from the solid hover, focus and drag outlines. Check: `tests/js/dashboard-layout.test.mjs` and the `Edit dashboard` cases of `dashboard.spec.mjs`.
- **DMS-DASH-005** Drag and resize handles. The drag grip (`.dashboard-drag-handle`, top centre, `touch-action: none`) and the resize grip (`.ui-resizable-se`, lower-right corner) are out of flow, so edit controls never change a tile's measured height, and sit on `--z-raised`. Both are pointer-only and `aria-hidden`; they are not focus stops. Size: grip 4 x 1.5 rem and corner 1.5 rem with a fine pointer; `--target-min` under `(pointer: coarse)` (DMS-SIZE-002). Owner: `tiles.css`. Check: `dashboard.spec.mjs` ("grips are touch sized and cover no tile content"); DMS-SIZE-002 on the grips is covered by the same case.
- **DMS-DASH-006** Widgets dialog. The compact widgets dialog (`#dashboard-widgets.ui-modal-compact`) matches the add-widget modal of `/opt/rct-manager`: a list with one row per widget (hero cards first, then tiles), the title on the left and one native compact button on the right. The button is Add (primary compact button) or Remove (default compact button), its action name is `Add widget: <title>` or `Remove widget: <title>`, its state is `data-visible`, and it has no `aria-pressed`. A row has no other control; there are no move or width buttons and no help text for them. The row title is never squeezed below 8rem and wraps by word, not letter by letter, down to 320 px. Add and Remove act on the draft through the same layout normalization and the same Done/Cancel save path as the pointer; without GridStack the dialog is the only editor and saves each change at once. The dialog follows DMS-MODAL-001 to DMS-MODAL-005. Owners: `dashboard-layout.js`, `web/dashboard_arrange.html`, `tiles.css` (`.arrange-*`). Check: `dashboard.spec.mjs` (widgets dialog cases of `Edit dashboard`, "without GridStack"), `tests/web/test_dashboard.py`.

### 5.15 Setup wizard

The setup assistant is a page (`/ui/setup`, `web/onboarding_*.html`), not a modal dialog. It guides a first or interrupted installation through steps; the server decides each state and the page shows it.

- **DMS-WIZ-001** Anatomy. `div.wizard[data-wizard]` holds a progress list (`nav.wizard-progress[aria-label="Setup progress"]` with `ol.wizard-steps`), a notice region and one step card (`section.wizard-card[aria-labelledby="wizard-heading"]`). The card has a header (eyebrow *Step n of m*, `h2#wizard-heading[tabindex="-1"][data-wizard-focus]`, hint), the form (`hx_form`, target `#wizard-step`) and the action row (`.wizard-actions`: one primary action and *Cancel setup* with `hx-confirm`). Views: identity, TLS, baseline profile, recovery package, summary, confirmed, plus *unavailable* and *activation*. Owner: `onboarding.css`, `web/onboarding_*.html`, `onboarding.js`. Check: `tests/layout/browser/onboarding.spec.mjs`.
- **DMS-WIZ-002** Step states. A step is `data-state="done"`, `"current"` (with `aria-current="step"`) or `"todo"`. The state reaches every user as a word (visually hidden prefix *Done:*, *Current step:*, *Not available yet:*) and as a marker (check mark or number); the colour only reinforces it. Activation stages carry a state word (running, succeeded, failed) in the same way. A failed stage keeps its cause, value and correction visible. Owner: `onboarding.css`. Check: `onboarding.spec.mjs` (stages, failed stage, resume cases); no check yet for the not-colour-only rule on `todo` markers.
- **DMS-WIZ-003** Layout. Wider than 48rem, the progress list is a rail (15 rem column) that stays sticky at the top of the content owner (DMS-VP-006); narrower, it is a compact strip in which only the current step keeps visible text and the other texts stay in the DOM for assistive technology. Choice cards (TLS mode) use `wizard-choices` of three columns from 48rem. Nothing makes the page scroll horizontally at 320 px. Owner: `onboarding.css`. Check: `onboarding.spec.mjs` ("the summary and progress fit at phone, tablet and desktop widths").
- **DMS-WIZ-004** Focus and errors. After each step swap focus moves to the step heading (`[data-wizard-focus]`) or to the first invalid field; a refused input is shown as field errors next to the fields, keeps the entries and never echoes a password. Step errors and warnings belong on the notification component (DMS-NOTE-001); focus uses the shared rule (DMS-FOCUS-001). Owner: `onboarding.js`, `onboarding.css`. Check: `onboarding.spec.mjs` ("refuses invalid input with field errors"); no check yet that the focus outline is the shared one.
- **DMS-WIZ-005** Session and cancel. One administrator holds the session; another sees *Setup is not available* with a deliberate *Take over the session* action; cancelling asks for confirmation and clears the entered data. A failing probe or an unreachable mail server is shown as its own state, never as verified. Owner: `onboarding_step.html`, `onboarding.js`. Check: `onboarding.spec.mjs` ("keeps one active session", "resumes the entered identity").

### 5.16 First-start setup prompt

- **DMS-SETUP-001** The setup prompt is the only first-start dialog: a native `dialog.ui-modal#setup-prompt` titled *New setup detected* (`layout/setup_prompt.html`, `ui.dialog` macro), shown at most once per browser session to a signed-in user while the setup is not complete, and only when no other modal is open. Body: one question. Footer, in this order: *Don't ask me again* (`value="never"`, kept per browser in `localStorage`), *No* (`value="later"`, kept for the browser session in `sessionStorage`) and the primary link *Yes* to `/ui/setup`, which receives the initial focus. Escape counts as *No*. The prompt has no opener control, so the focus return of DMS-MODAL-005 does not apply to it. Owner: `layout/setup_prompt.html`, `setup-prompt.js`, `components.css` (Dialogs). Check: `tests/layout/browser/onboarding.spec.mjs` (prompt cases), `tests/web/test_readiness.py` (markup and gating).
- **DMS-SETUP-002** The setup prompt follows the dialog contract (DMS-MODAL-001): its header carries the close icon button `ui-icon-button[data-dialog-close][aria-label="Close dialog"]`, and the dialog sets `aria-describedby="setup-prompt-question"`, which resolves to the question paragraph. The `ui.dialog` macro takes `close=True` and `described_by=` for this. The close button is a reachable, sized target (DMS-SIZE-004, and DMS-SIZE-002 on a coarse pointer) and counts as *No*: the prompt stays closed for the browser session, and a reload does not reopen it. Owner: `layout/setup_prompt.html`, `components/ui.html` (`dialog` macro). Check: `tests/layout/browser/setup-prompt.spec.mjs` (close button case), `tests/web/test_readiness.py` (markup).

## 6 Themes and states

### 6.1 Themes

- **DMS-THEME-001** The theme choice is the `data-theme` attribute on `<html>` with the values `system`, `light`, `dark`. The server renders the saved choice (default `system`); `theme.js` resolves `system` with `prefers-color-scheme`, persists the choice (user preference API when signed in, `localStorage` otherwise) and updates the toggle. `system` stays the default choice for users who have not chosen; light is the design reference (DMS-PRIN-006), not a forced default.
- **DMS-THEME-002** `data-theme` is the only theme mechanism of DMS stylesheets. `theme.js` derives `data-bs-theme` from it for Bootstrap's own components; no DMS stylesheet selects on `data-bs-theme`, and no second theme switch is added.
- **DMS-THEME-003** Themes change token values only. Components and pages MUST NOT branch on the theme; the same component has the same structure, sizes and states in every theme.
- **DMS-THEME-004** Each token value of a theme is defined exactly once. The dark values MUST NOT be repeated for the `prefers-color-scheme` case and the explicit `data-theme="dark"` case.
- **DMS-THEME-005** Every token used by a component has a defined value in light and dark. A theme switch while components are visible updates every component without reload.
- **DMS-THEME-006** `color-scheme` follows the resolved theme, so native controls, scrollbars and the dialog backdrop match. While the choice is `system`, a change of the operating-system preference (`prefers-color-scheme`) re-resolves the theme and the effective `color-scheme` live, without reload.

### 6.2 Forced colours and reduced motion

- **DMS-THEME-007** In `forced-colors: active`, every boundary or state carried by colour, background or shadow has a system-colour replacement (border with `CanvasText`, `Highlight` for selection and focus). Shared rules live in the forced-colours groups of `base.css`, `layout.css` and `components.css`; a page adds only rules for its own page-specific elements.
- **DMS-MOTION-001** Non-essential transitions and animations are disabled under `prefers-reduced-motion: reduce`. Shared motion is guarded in `base.css` and `components.css`; a page stylesheet guards its own.

## 7 Responsive behaviour and accessibility

### 7.1 Responsive behaviour

- **DMS-RESP-001** Every page stays usable at a CSS viewport 320 px wide without page-level horizontal scrolling and without clipped or unreachable controls. Content that needs two dimensions (tables, logs, charts) MAY scroll inside its own container.
- **DMS-RESP-002** Layout breakpoint: the shell switches at 48rem (DMS-SHELL-002). Page layouts use `rem`-based media queries or container-relative grids (`repeat(auto-fit, minmax(…))`); pixel breakpoints are not added. A component may add a named `rem` threshold where its content breaks; the registered ones are 30rem (`.mailbox-address`), 40rem and 81.25rem (`.overview-cards`, mobile-first, ascending `min-width`) and 56.25rem (`.overview-gaps` columns). A component's queries do not overlap the shell's: the wizard rail uses `width > 48rem`, the compact strip `width <= 48rem`.
- **DMS-RESP-003** With text scaled to 200 % and at browser zoom up to 400 % (reflow at 320 CSS px), no content or function is lost.
- **DMS-RESP-004** Text, labels and actions wrap; they are not cut off with fixed heights. Truncation with ellipsis is allowed only where the full value stays reachable by a reliable, accessible method that works with touch and keyboard (a detail view, an expandable row, a copy action or a dialog). A `title` attribute MAY supplement that method; it is never the only one. The one-line title of a Logs row (`.log-summary > .log-title`, wider than 48 rem) is cut with an ellipsis on purpose; the full text is the Event value in the opened row (`.log-facts`), which `responsive-matrix.spec.mjs` accepts exactly. TXT record values (DKIM, DMARC) are wrapping readonly textareas sized to their text (`components.css` `.ui-textarea-record`, `copy-text.js`); check: `tests/layout/browser/components-a11y.spec.mjs` (DMARC tab fits 320, 375 and 1280 px).
- **DMS-RESP-005** GridStack keeps its mobile flow and MUST NOT overwrite saved desktop layouts.

### 7.2 Accessibility

- **DMS-A11Y-001** WCAG 2.2 AA, in tiers, in both themes and every defined state: text 4.5:1 (large text 3:1); functional control borders (`--color-border`: inputs, checkboxes, segmented controls), state indicators and focus indicators 3:1; decorative dividers and card frames (`--color-divider`) carry no information alone and are exempt (DMS-COLOR-002). The disabled state is exempt in WCAG; DMS keeps a stricter project standard for it: `--color-disabled-fg` on `--color-disabled-bg` reaches 4.5:1. Check: `tests/layout/test_templates.py` (token pairs).
- **DMS-FOCUS-001** Keyboard focus is shown by the one shared `:focus-visible` rule: 3 px outline in `--color-focus`, 3 px offset; in the sidebar `--color-focus-sidebar`. A component MUST NOT remove or replace it with a weaker indicator; a page MUST NOT define its own focus style. A heading that receives focus programmatically (`h1` to `h6` with `tabindex="-1"`) is shrink-wrapped (`width: fit-content`) so that the ring hugs the text, never the full container width. A focused element is not covered by the sticky topbar (`scroll-padding-top`).
- **DMS-FOCUS-002** A focused element is not hidden by a sticky or overlaid element (WCAG 2.4.11): moving focus by keyboard through every page at 320 px and 1280 px never leaves the focused element's box fully covered by the sticky topbar, the footer, or a popover. Check: Tab walk with a geometry test against the sticky rectangles in `tests/layout/browser/keyboard.spec.mjs` (to add).
- **DMS-A11Y-002** Native elements carry semantics: buttons are `<button type>`, links are `<a href>`, dialogs are `<dialog>`, disclosures are `<details>`. State attributes (`aria-expanded`, `aria-pressed`, `aria-selected`, `aria-current`, `aria-invalid`) follow the visible state at every update.
- **DMS-A11Y-003** Dynamic results reach assistive technology through live regions: `role="status"` for progress and results, `role="alert"` only for failures. The skip link to `#main-content` stays first in the document.
- **DMS-A11Y-004** No function depends on hover alone. Content or controls that appear on hover (tooltips, row actions, chart values) are also reachable by keyboard focus and by touch, or their information is available in text on the page. Check: manual acceptance per new hover feature (keyboard and a coarse-pointer run); chart values by DMS-CHART-001.

### 7.3 Measurement

A claim names the configuration that proves it. These terms are separate.

| Term | Definition |
| --- | --- |
| CSS viewport | Width x height in CSS pixels, for example 320x640 or 1280x720. |
| Effective zoom Z | CSS viewport (W/Z) x (H/Z) at device pixel ratio Z, for example "effective 200 % zoom (640x360 CSS px at DPR 2)". A proxy for reflow, not the browser zoom feature; real browser zoom is a separate check. |
| Text scale | Root font size scaled (for example to 200 %) at an unchanged CSS viewport. |
| Device pixel ratio | Pixel density only. It proves no reflow, zoom or text claim. |
| Reflow | No horizontal page scroll at a CSS viewport 320 px wide. |
| Viewport (unqualified) | Not used alone. The CSS (layout) viewport is the one above. The visual viewport is what the user currently sees: it shrinks with pinch zoom and with the on-screen keyboard on iOS, and it does not reflow the layout. Dynamic viewport units (`dvh`) follow the browser toolbars; `svh` and `lvh` are the smallest and largest case. |
| Browser zoom | The user's page zoom (a browser feature): the CSS viewport width shrinks by the zoom factor while the device pixel ratio grows by the same factor. Pinch zoom on a touch device changes the visual viewport only and proves no reflow. |
| Text enlargement | The user's text-size setting (browser default or minimum font size, operating-system text size): `rem` values grow at an unchanged CSS viewport. "Text scale" above is the measured construction of it. |
| Browser emulation | An automated desktop-engine run (Playwright Chromium, Firefox or WebKit) configured with viewport, pixel ratio, touch, user agent or a device descriptor such as `devices["iPhone 13"]`. It changes parameters of a desktop engine; it is neither the mobile browser nor the hardware. |
| Simulator | A vendor simulator that runs the real mobile operating-system browser build on a host computer (iOS Simulator with Safari, Android Emulator with Chrome). It is software: touch, hardware keyboards, sensors, performance and thermal behaviour are not those of a device. |
| Real device | A physical phone or tablet, reported with model, operating-system version and browser version. |

- **DMS-MEAS-001** A check names what its configuration proves. The label "200 % zoom" is allowed only for an effective-zoom construction or the browser zoom feature; a run that only changes the DPR or only the viewport is named by what it changes (`css-640x360`, `text-200`, `dpr-2`). A reflow claim uses a CSS viewport of 320 px (or reduced by Z). Check: review of the spec and profile names in `tests/layout/browser/support.mjs`; no automated check.
- **DMS-MEAS-002** A rule is measured by the method of this table, in the configuration the rule names (engine, CSS viewport, theme, text scale, input type); a tolerance is a named constant in the owning test (DMS-NORM-004).

| Measured claim | Method |
| --- | --- |
| Page-level horizontal overflow | `document.documentElement.scrollWidth` does not exceed `clientWidth`; a clipped control is found by comparing an element's `scrollWidth` with its `clientWidth` where overflow is hidden. |
| Reachability | The element's box can be scrolled fully into view and is not covered at its centre point (`elementFromPoint`). |
| Contrast | Computed foreground against the computed effective background of the element in the state under test, in the resolved theme, for every state of 5.12; a token pair alone is the static check, not the rendered proof. |
| Target size | Bounding box in CSS px under the pointer type of the claim (`hasTouch` and coarse pointer for DMS-SIZE-002). |
| Visible focus | Computed outline or ring after keyboard navigation (`:focus-visible`), not after a pointer click. |
| Theme | The resolved theme: Light, Dark, and System with emulated `prefers-color-scheme` light and dark. |
| Text scale | Root font size raised to 200 % at the stated viewport, then the same overflow and reachability measurements. |
| Computed component style | `getComputedStyle` of the same component and variant on each page that uses it (DMS-GATE-002). |

- **DMS-MEAS-003** A claim states how its environment was produced with exactly one of the terms above (emulated, simulator, real device) and never with a stronger one. "iPhone", "iOS" or "Safari" in a spec title, project name, report or comment is allowed only for a simulator or real-device run; an emulated run is named for what it configures (for example `webkit-390x844-touch`, "emulated iPhone 13 descriptor"). Owner: `tests/layout/browser/support.mjs` (profile and project names) and every report under DMS-EVID-001. Check: review of spec, project and report titles (manual); a title scan for these words outside a simulator or device record is automatable later (no check yet).


## 8 CSS ownership

### 8.1 Responsibilities

The separation of responsibilities is binding; the number of stylesheets is not. A new stylesheet is created only when it improves the separation.

| Responsibility | Owner | Rule |
| --- | --- | --- |
| Colours, typography, spacing, radii, elevation, z-index, control sizes | `app/static/css/tokens.css` (`@layer tokens`) | DMS-TOK-001 |
| Reset, base typography, shared focus indicator, global motion and forced-colours guards | `base.css` | DMS-FOCUS-001 |
| Single-purpose helpers (`u-*`, `[hidden]`) | `utilities.css` | DMS-PAGE-003 |
| App shell, sidebar, topbar, footer, page frame, auth layout, pending-changes link | `layout.css` | Section 4 |
| Shared components | `components.css`, one section per component of 5.2 | Section 5 |
| Shared HTML structure | `base.html`, `layout/*.html`, `components/ui.html`, `components/tile.html`, `components/quota_usage.html`, `components/password.html` | DMS-SAFE-001 |
| Page composition | `tiles.css` (dashboard, GridStack), `queue.css`, `onboarding.css`, `login.css`, `change-password.css`, `mailbox-create.css`, `alias-create.css`, `logs.css`, `mail-server.css` (mail server settings: stacked topic groups), `ip-enrichment.css` (IP enrichment settings) | 8.2 |
| Page stylesheet wiring | `page_styles` and `page_scripts` in `app/web/views/*.py`, rendered by `web/page.html`; auth pages in their own `styles` block | 8.3 |
| Theme switching | `app/static/js/theme.js` | Section 6 |
| Shared UI behaviour (dialogs, notices, tabs) | `ui.js`, `ui-tabs.js`, `live.js`, `locale-format.js` | DMS-SAFE-001 |
| Execution of checks | `AGENTS.md`, `tools/run-limited.sh` | Section 10 |

- **DMS-OWN-001** Each topic has one owner per layer. A change edits the owner, not a copy.
- **DMS-OWN-002** Markup that JavaScript builds uses the same classes and parts as the macro that renders the server-side equivalent.

### 8.2 Page stylesheets

- **DMS-PAGE-001** A page stylesheet contains layout composition and genuinely page-specific properties only. Allowed: grid and flex arrangement of the page's regions, dashboard positioning, domain-specific layout structure (wizard steps, activation stages), the technically required GridStack rules, page-specific elements that are not shared components (with token values), and the exception rows of section 9.
- **DMS-PAGE-002** Not allowed in a page stylesheet: colours, backgrounds, borders, radii or shadows of a shared component; control heights, paddings or font sizes; card frames or paddings; KPI, heading or label typography; focus styles; selectors that reach into a shared component (`.<page> .ui-button`, `.<page> .ui-input`, `.<page> .ui-modal-header`) to change its appearance; `!important` without an exception row; undefined tokens or `var()` fallbacks for missing tokens.
- **DMS-PAGE-003** A page MAY place a shared component in its layout (`flex`, `grid-area`, `margin` from spacing tokens, `inline-size`) when the rule changes position or extent only.

### 8.3 Cascade

- **DMS-CASC-001** Stylesheet order is fixed by `base.html`: vendor CSS (Bootstrap, Material Icons, IBM Plex Sans, JetBrains Mono), `tokens.css`, `base.css`, `layout.css`, `components.css`, `utilities.css`, then page stylesheets (dashboard: `gridstack.min.css` before `tiles.css`). Only `tokens.css` uses a cascade layer; the other own stylesheets and the vendor CSS are unlayered, so source order and specificity decide.
- **DMS-CASC-002** A shared component rule wins over Bootstrap by source order at equal specificity. Conflicts are fixed by ownership, a variant or a modifier class, not by raising specificity or by `!important` (DMS-TOK-007).
- **DMS-CASC-003** Decided: the planned target is one layer architecture that includes the vendor CSS (Bootstrap, GridStack): one entry stylesheet declares the layer order (`vendor, tokens, base, layout, components, pages, utilities`) and imports the vendor files into `vendor`, so precedence follows the layer and not source order or specificity. It is not implemented. It is introduced as one separate change after the component migration, with the Stylelint and CSS contract checks and the browser matrix of DMS-GATE-004, and that change updates this section, re-verifies DMS-EX-001 (`!important` inverts between layers) and the check for this rule. Until then the current rules stay in force: own component or page rules are not moved into cascade layers while Bootstrap is loaded unlayered, because unlayered vendor rules would override every layered rule. Layering only the own stylesheets, with Bootstrap unlayered, is not an option.

## 9 Exceptions

- **DMS-EXC-001** An exception is a row in the table below with ID (`DMS-EX-<nnn>`), the rule it modifies, scope (file and selector), reason, the check that proves it still holds, the agreement it was granted under and its expiry. A row without a check, an agreement or an expiry is invalid. An exception modifies only the rule it names and only within its scope; every other rule stays in force there. Security boundaries, functional safety and the accessibility minimum stay excluded (DMS-EXC-003).
- **DMS-EXC-002** An exception is bounded by its scope and sets no precedent. A second surface with the same need gets a shared variant (DMS-VAR-002) instead.
- **DMS-EXC-003** Security boundaries, DMS-SAFE-001 and the accessibility minimum have no exceptions.

| ID | Exception to | Scope | Reason | Check | Agreement | Expiry |
| --- | --- | --- | --- | --- | --- | --- |
| DMS-EX-001 | DMS-TOK-007, DMS-PAGE-002 (`!important`) | `tiles.css`, the GridStack rules that reset GridStack inline geometry for the one-column and static flow (`position`, `inset`, `width`, `height`, `transform`, `margin`, `overflow`) | GridStack writes inline styles that only `!important` can override; the rules apply layout only. | `tests/layout/browser/dashboard.spec.mjs` | Agreed by the user on 2026-12-02 for exactly this scope (GridStack inline geometry in the one-column and static flow of `tiles.css`); no other `!important` falls under it | Until the layer change of DMS-CASC-003 re-verifies it |
| DMS-EX-002 | Browser request failure diagnostics | `tests/layout/browser/fixtures.mjs`, Firefox `NS_ERROR_ABORT` for `/ui/events` only; Chromium `net::ERR_ABORTED` and WebKit `Load request cancelled` only for GET `/ui/events` requests recorded as open at that page's persisted `pagehide` | Firefox reports an intentionally closed event stream as a failed request; Chromium and WebKit report the stream closure using engine-specific error text. Other aborts, `ERR_CONNECTION_REFUSED` and HTTP errors stay failures. | `tests/layout/browser/live.spec.mjs`, `tests/layout/browser/queue.spec.mjs`, `tests/layout/browser/diagnostics.spec.mjs` (including a WebKit request started after `pagehide`) | Agreed by the user on 2026-12-02 for Firefox and Chromium; extended by the user on 2026-12-06 only for WebKit `Load request cancelled` when the fixture marks that exact request open at persisted `pagehide` | Until the listed browsers no longer report this abort on stream closure |
| DMS-EX-003 | Browser request failure diagnostics | `tests/layout/browser/fixtures.mjs`, exact paths `/ui/logs/tail` and `/ui/events` (`NAVIGATION_ABORTABLE_PATHS`), method GET, the abort texts in `ABORT_TEXTS` only, and only when a main-frame navigation began after the request started | A live-tail fetch or the live stream that is in flight while the page navigates is aborted by the browser and reported as a failed request. HTTP 4xx/5xx, timeouts, other error texts and an abort without a later navigation stay failures. | `tests/layout/browser/diagnostics.spec.mjs` (navigation abort tolerated; 500, timeout and abort without navigation reported), `tests/layout/browser/reflow.spec.mjs` | Agreed by the user on 2026-12-03 for exactly this scope, including the navigation-bound `/ui/events` abort; the DMS-EX-002 allowance is not widened | Until the Logs page cancels its tail fetch without a navigation-visible abort, or the browsers no longer report the navigation abort |
| DMS-EX-004 | Browser console error diagnostics | Firefox only; exact console error `REFUSED_STREAM_CONSOLE` from `tests/layout/browser/fixtures.mjs` (`[JavaScript Error: "Firefox can’t establish a connection to the server at <origin>/ui/events." {file: "<origin>/static/js/live.js" line: <n>}]`); Changes test "a lost stream is shown, cannot be mistaken for live data and the cart resyncs once after the reconnect" and Logs test "a lost stream shows Reconnecting, requests nothing meanwhile and catches up without duplicates" | Firefox logs a refused EventSource although `live.js` cannot prevent it. The Changes test declares the error window at test start and ends it when the live status reconnects. The Logs test declares it after its deliberate 503 route is installed and ends it when the live status reconnects. Other console errors, HTTP errors, request failures and the same message outside either window stay failures. | The two named lost-stream tests and `tests/layout/browser/diagnostics.spec.mjs` (counter-check) | Agreed by the user on 2026-12-03 for the Changes test; extended by the user on 2026-12-06 only for the Logs test’s simulated-503 reconnect window. DMS-EX-002 and DMS-EX-003 are not widened by this row. | Until Firefox no longer logs a refused EventSource connection to /ui/events as a console error |

- **DMS-EXC-004** Granting. A contract exception, and every tool suppression that stands for one (a Stylelint disable comment, an ignore entry, a skipped, weakened or retried test, a lowered threshold), is added only when the user agreed to that exception before it was added. A user instruction that names the exception is agreement; a general request to make a check pass is not. It is permitted only when the finding is a false positive, or fixing it is impossible or clearly disproportionate because of a constraint outside the change (generated code, a third-party or vendor interface, GridStack inline styles). Without agreement the finding is reported with its cause, why it cannot be fixed and the exception proposed, work that does not depend on it continues, and where no user is reachable the finding is returned as a blocker. Owner: the author of the change; the user grants. Check: review of the change (MP-7); a row names its agreement (DMS-EXC-001).
- **DMS-EXC-005** Form and scope. An exception names the exact rule, selector or element and file, is scoped as narrowly as the tool allows (one declaration before one rule, one rule before one file, one file before a path) and states its reason at the place of the suppression together with its `DMS-EX-<nnn>` ID. A suppression without a row, and a row whose suppression no longer exists, are both invalid. Owner: the author of the change. One override is no exception: the Stylelint override for `tokens.css` alone that switches off only `color-no-hex` and `color-named`, because it is what lets `tokens.css` define colour values (DMS-TOK-001). It needs no `DMS-EX` row. Any further rule switched off for `tokens.css`, or those two rules switched off for any other or wider file scope, is an exception and needs its row. Check: GATE reads the rows and their named checks, and reports a `stylelint-disable` comment in `app/static/css` or a relaxing override in `tools/stylelint.config.mjs` that names no `DMS-EX-<nnn>` row, with the one override above as its only exemption; T-DC holds the negative fixtures for the wider overrides; the reverse direction (a row whose suppression no longer exists) is review MP-7.
- **DMS-EXC-006** Expiry. Every row carries an expiry: a date, or the named change that makes the exception obsolete (for example the layer change of DMS-CASC-003). When the date has passed or the condition is met, the next change that touches the scope removes the exception or renews it with a new agreement under DMS-EXC-004; an expired row is not silently kept. Owner: the author of the change. The gate treats an ISO date (`YYYY-MM-DD`) in the expiry cell as a binding deadline and reports the row as DMS-EXC-006 once that date has passed; this is stricter than the rule text, which asks only for removal or renewal at the next change. An empty or placeholder expiry cell is reported under DMS-EXC-001, not here. A named condition is not machine-checked. Check: GATE (ISO date in the past); review MP-7 for named conditions and for renewals.
- **DMS-EXC-007** Removal and recording. Removing an exception that no longer applies is a fix and needs no agreement; the row, its suppression and any check written only for it go in the same change, and the ID is retired, not reused (DMS-NORM-002). Widening a scope, or moving a further finding under an existing row, is a new exception. A failing check that the change did not cause is reported as a baseline finding apart from the change (DMS-EVID-001), not suppressed. A new row takes the next free `DMS-EX-<nnn>` and fills every column of the table. Owner: the author of the change. Check: review MP-7.

## 10 Quality gates

- **DMS-CHG-001** A change to a global rule, token or shared component updates this contract and its owning check in the same change. A new rule uses the next free ID of its area and names its check. A removed or weakened rule removes or adjusts its check in the same change. The steps are in 10.4; every rule has its owner, level and check in the rule map of 10.2. Owner: the author of the change. Check: review MP-7 decides; GATE (GATE-MAP) only supports it by keeping rules and classification in step.
- **DMS-EVID-001** A report names per claim the check, its configuration (engine, viewport, theme, text scale) and the result. A check that did not run is reported as not run; a skipped check is not a passed check. Known defects that predate a change are reported apart from defects the change introduced.
- **DMS-EVID-002** Evidence has the levels below and the simulator level E-SIM of DMS-EVID-005. E-UNIT: pytest and Node unit and markup tests. E-ENGINE: a desktop or emulated-device Playwright run in Chromium, Firefox or WebKit. E-IOS: a run on a real iPhone or iPad. E-A11Y: a manual pass with assistive technology (screen reader, keyboard only, browser zoom and text size). A report names the level of every claim. Playwright WebKit is E-ENGINE, not E-IOS.
- **DMS-EVID-003** E-IOS and E-A11Y are manual. Without a record of device or tool, OS, browser version, date and result, the check is reported as not run and the behaviour as unverified (iOS keyboard, browser toolbar, safe areas, gestures, screen-reader output). An E-ENGINE result never closes an iOS or assistive-technology claim, and automated checks do not replace a screen-reader pass.
- **DMS-EVID-004** A layer does not report a claim of a higher layer as passed: static checks prove markup, CSS rules and tokens; unit checks prove script logic; browser checks prove computed layout and behaviour. A claim whose check does not exist is an open item (DMS-REF-001), not a covered rule.
- **DMS-EVID-005** Each kind of evidence supports only the claims in this table, and a report names the kind with its level (DMS-EVID-002). E-SIM is a run in a vendor simulator (term in 7.3). Where the table says a simulator "may support" a claim that a rule closes only with E-IOS (DMS-VP-002, DMS-VP-003, DMS-SCROLL-004, DMS-SCROLL-010), that means reproduce or diagnose it; it does not close the rule (DMS-EVID-006). Owner: the author of the report; the levels are owned by this section. Check: review of the report against this table (manual, DMS-EVID-001); no automated check.

| Evidence kind | Level | May support | Does not support |
| --- | --- | --- | --- |
| Static check (Stylelint, template and CSS contract tests, token pairs) | E-UNIT | Markup, declared CSS rules and tokens | Any rendered layout or behaviour |
| Unit check (pytest, Node) | E-UNIT | Script logic and configuration objects | Rendering, browser behaviour |
| Computed-style and geometry check in one engine | E-ENGINE | Computed values, box geometry, overflow and reachability in that engine, at the configuration named | Other engines, real touch, toolbars, keyboards |
| Emulated browser run (viewport, pixel ratio, touch or device descriptor) | E-ENGINE | Layout at that CSS viewport, media and pointer queries, dispatched events | Mobile browser behaviour: dynamic toolbars, on-screen keyboard, safe-area insets, gestures, momentum scrolling, hardware rendering |
| Simulator run | E-SIM | Behaviour of the real mobile browser build in the simulated device: dynamic viewport, toolbar, on-screen keyboard (software keyboard shown), safe-area values | Hardware: touch precision, performance, hardware keyboards, a particular device or OS patch level |
| Real-device run | E-IOS for an iPhone or iPad; another device is reported with its model | Every claim about that model, operating system and browser version | Other models, versions or browsers |
| Manual inspection with assistive technology | E-A11Y | Screen-reader output, keyboard-only use, browser zoom and text size as the user perceives them | Other assistive technology |
| Manual design inspection (greyscale, visual review) | recorded as DMS-EVID-003 requires | The visual judgement the procedure names | Behaviour |

- **DMS-EVID-006** An emulated run is never evidence of a simulator run or of real hardware, and a simulator run is never evidence of a real device. A Playwright WebKit run is a WebKit build in a desktop engine, not Safari on iOS: it has no Safari toolbar, no iOS keyboard, no safe-area insets (`env()` is 0), no iOS gestures and no momentum scrolling. A rule whose Check names an iPhone acceptance (DMS-VP-002 insets, DMS-VP-003, the iOS part of DMS-SCROLL-004 and DMS-SCROLL-010) is closed only by an E-IOS record; an E-SIM record may reproduce and diagnose it but does not close it. A claim without an environment term counts as emulated; a claim without a record counts as not verified (DMS-EVID-003). Owner: the author of the report. Check: review of reports and spec titles (manual, DMS-MEAS-003); no automated check.
- **DMS-GATE-001** Style checks (static) are carried by four checks, each owning its items: the gate (`python3 tools/check_design_contract.py`: every referenced token defined, tokens defined once per theme, raw colours, `!important` outside exception rows, `data-bs-theme` selectors, inline styles in templates, page selectors that restyle a shared component); Stylelint (`npm run lint:css`, config `tools/stylelint.config.mjs`: literal colours, font sizes, spacing, radius, z-index and shadow values outside tokens; see LINT in 10.1); the architecture tests (`tests/layout/test_css_architecture.py`: hidden, focus, disabled and cascade responsibilities); the contrast tests (`tests/layout/test_theme_contrast.py`: contrast of the token pairs per theme state). The rule describes the check architecture and is not itself a testable requirement; each item is checked under the rule that states it.
- **DMS-GATE-002** Component checks: macro markup contracts in `tests/layout/test_macros.py`; computed-style checks in Playwright (`tests/layout/browser/`) that the same component and variant has identical height, padding, radius, border and font on every page that uses it.
- **DMS-GATE-003** Theme checks: `tests/js/theme.test.mjs` (theme logic) and the theme cases of `tests/layout/browser/responsive.spec.mjs` (switch, reload, system preference); the same card, button and field render with defined token values in light and dark.
- **DMS-GATE-004** Browser layout checks (`tests/layout/browser/`): no page-level horizontal overflow and no clipped control at 320 px; the shell and design-contract matrix of 3 engines (Chromium, Firefox, WebKit) x 8 widths (320, 360, 375, 768, 1024, 1280, 1440 and 1920 px) x 3 theme choices (Light, Dark, System) = 72 combinations; separate targeted checks for touch input, landscape orientation, text scale 100 % and 200 %, and browser zoom up to 400 %, which the viewport matrix does not replace; keyboard operation and visible focus (`keyboard.spec.mjs`); forms, dialogs, navigation and HTMX flows (`forms.spec.mjs`, `dialog.spec.mjs`, `navigation.spec.mjs`); dashboard viewport fit (`dashboard.spec.mjs`, criteria in `tests/README.md`).
- **DMS-GATE-005** Visual regression: deliberately chosen reference views per page type (login, dashboard, mail queue, a list page with table, onboarding step, a form dialog) in light and dark at 1280 and 375 px are compared in Playwright. A reference image is accepted only after a human review of the view; an automatically regenerated baseline proves nothing.
- **DMS-GATE-006** Local heavy runs (complete pytest, Playwright, complete Node runs) on a developer machine go through `tools/run-limited.sh` as `AGENTS.md` defines. GitHub Actions applies no local resource limits and uses the capacity of its runner. In both places a suite runs with more than one worker only when it is shown to be isolated (no shared mutable state). Disposable output (screenshots, traces, reports) is written outside the repository; accepted reference images are repository content.
- **DMS-GATE-007** A browser check fails on every uncaught page error and console error of the pages it visits. A known harmless message is filtered only in the shared fixture and matched exactly, never by a broad pattern. Check: `tests/layout/browser/fixtures.mjs` (recorded problems fail the spec).
- **DMS-REF-001** Every file, class and test this contract names exists in the repository, or the gap is tracked outside this contract as an open implementation item until it is implemented.

### 10.1 Check mechanisms and states

- **DMS-MAP-001** Every `DMS-*` rule has exactly one row in the rule map of 10.2 with its owner (the component, template or CSS file that implements it, or the role that applies it), its level, its check and the state of that check. A new rule adds its row in the same change (DMS-CHG-002). The level letters are those of the gate classification in `tools/design_contract_rules.py` (`python3 tools/check_design_contract.py --list-rules`), the machine-readable twin of the map: A fully checked by the static gate, P partly checked by the gate with the rest named, B decided by tests outside the gate (unit, markup and browser layers), M manual, N not a testable requirement. Owner: the author of the change. Check: GATE (GATE-MAP) keeps the ID sets equal; a row per rule, level equality with the gate classification, valid states and resolvable checks and procedures: T-DC.
- **DMS-MAP-002** A row names its check with the mechanisms below and a state. A state is a claim about the existence of the check, not about a result; results are reported under DMS-EVID-001.

| Mechanism | Meaning |
| --- | --- |
| GATE | Static gate: `python3 tools/check_design_contract.py`, a CI step; reads `DESIGN.md`, `app/static/css`, `app/templates` and `app/static/js`. |
| LINT | `npm run lint:css` with `tools/stylelint.config.mjs`. It extends `stylelint-config-standard` and adds rules of this contract (raw colours, font families and sizes, spacing, radius, z-index and shadow literals, `!important`, `data-bs-theme` selectors, viewport media units, page `:focus` styles). The static gate stays the deciding check for the rows that name GATE; a row names LINT only where it relies on it. |
| T-TPL, T-MAC, T-SAFE | `tests/layout/test_templates.py` (layout template markup contracts), `tests/layout/test_macros.py` (macro markup, parsed structure, ARIA references) and `tests/layout/test_template_safety.py` (escaping). |
| T-THEME, T-ARCH, T-FONT | `tests/layout/test_theme_contrast.py` and `tests/layout/test_layout_css_resolution.py` (resolved palettes, effective colour scheme, contrast tiers), `tests/layout/test_css_architecture.py` (parser-based hidden, focus, disabled and cascade responsibilities), `tests/layout/test_typography_assets.py` (font files, tokens, family use). |
| T-DC | `tests/layout/test_design_contract.py`: tree and mutation tests of the gate by defect class, and the rule-map checks of 10.2. |
| T-JS, T-WEB | Node tests `tests/js/<name>.test.mjs` and pytest files under `tests/web`. |
| PW name | The Playwright spec `tests/layout/browser/<name>.spec.mjs`, also in the subfolders `design-contract` and `visual`, in the engines, widths and themes the rule names (DMS-GATE-004). `AXE` is `accessibility.spec.mjs`. |
| MP-n | A manual procedure of 10.3. |

| State | Meaning |
| --- | --- |
| present | The named check exists and covers the rule at its level. |
| partial | The named check exists and covers part of the rule; the rest is named in the cell. |
| to add | The named check does not exist yet. The rule is an open implementation item (DMS-REF-001), not a covered rule (DMS-EVID-004). |
| manual | Only a manual procedure applies. It is complete only as 10.3 defines. |
| none | No check yet. A visible gap. |
| n/a | The rule explains, orders or sets a reporting duty; it is not testable. |

- **DMS-MAP-003** A rule of level M, and the manual part of any other rule, names a procedure of 10.3. A procedure states who performs it, when and which evidence it leaves; a manual check that left no evidence is reported as not run (DMS-EVID-003). Owner: the author of the change; a reviewer other than the author performs the procedure. Check: review MP-7.
- **DMS-MAP-004** When a check named `to add` is written, its row changes to `present` or `partial` in the same change, and the name of an existing check stays stable (DMS-MEAS-001). A check is never narrowed or skipped to turn a row green (DMS-EXC-004). Owner: the author of the change. Check: review MP-7.

### 10.2 Rule map

Owner abbreviations: "all CSS" is every own stylesheet in `app/static/css`; "page css" are the page stylesheets of 8.2; a name in parentheses is the section of `components.css`.

| Rule | Owner | Level | Check | State |
| --- | --- | --- | --- | --- |
| DMS-PRIN-001 | all CSS, templates | P | GATE (via DMS-PAGE-002, DMS-TOK-002); fit to the system: MP-1 | partial |
| DMS-PRIN-002 | templates, components.css | M | MP-2 | manual |
| DMS-PRIN-003 | components.css, page css | M | MP-2 | manual |
| DMS-PRIN-004 | components.css | P | GATE (via DMS-SIZE-003, DMS-ELEV-001) | partial |
| DMS-PRIN-005 | tokens.css | P | GATE (font-family literals); T-FONT (files, tokens, family use); PW typography (rendered families); mono use: MP-1 | partial |
| DMS-PRIN-006 | tokens.css, components.css | M | MP-1 in both themes | manual |
| DMS-NORM-001 | contract | N | not a testable requirement | n/a |
| DMS-NORM-002 | contract | N | GATE (GATE-MAP keeps IDs defined and classified) | present |
| DMS-NORM-003 | contract | N | not a testable requirement | n/a |
| DMS-NORM-004 | contract | N | not a testable requirement | n/a |
| DMS-PREC-001 | contract | N | not a testable requirement | n/a |
| DMS-PREC-002 | contract | N | not a testable requirement | n/a |
| DMS-DESIGN-001 | components.css, page css | P | GATE (via DMS-PAGE-002, DMS-TOK-002); T-DC (defect classes with mutation proofs); PW design-contract (computed styles of every component variant across pages) | present |
| DMS-EXT-001 | templates, all CSS | P | GATE (via DMS-PAGE-002, DMS-TOK-002); parallel systems: MP-1 | partial |
| DMS-EXT-002 | components.css | M | MP-1 | manual |
| DMS-EXT-003 | templates | A | GATE (inline style, style block); T-TPL (no inline script or style) | present |
| DMS-EXT-004 | components.css, page css | M | MP-1 | manual |
| DMS-SAFE-001 | templates, macros, scripts | B | T-MAC; T-TPL; PW specs of the touched page; pytest suite | partial |
| DMS-DOD-001 | contract | M | MP-1 | manual |
| DMS-TOK-001 | tokens.css | A | GATE | present |
| DMS-TOK-002 | tokens.css | A | GATE | present |
| DMS-TOK-003 | all CSS | M | PW design-contract (a component resolves its value from the documented custom property); naming: MP-1 | partial |
| DMS-TOK-004 | tokens.css | A | GATE | present |
| DMS-TOK-005 | tokens.css | M | MP-1 | manual |
| DMS-TOK-006 | tokens.css | M | MP-1 | manual |
| DMS-TOK-007 | all CSS | A | GATE | present |
| DMS-TYPE-001 | tokens.css, all CSS | A | GATE; PW design-contract (every typography role on every page) | present |
| DMS-TYPE-002 | all CSS | A | GATE; PW design-contract (every typography role on every page) | present |
| DMS-TYPE-003 | components.css, templates | M | PW typography (monospace on technical data, sampled); the reverse and the choice of data: MP-1 | partial |
| DMS-TYPE-004 | components.css | M | MP-1 | manual |
| DMS-TYPE-005 | base.css, page css | A | GATE | present |
| DMS-SPACE-001 | all CSS | A | GATE; PW design-contract (no padding or gap outside the token scales) | present |
| DMS-SPACE-002 | components.css | M | MP-1 | manual |
| DMS-SPACE-003 | layout.css, page css | M | MP-1 | manual |
| DMS-SIZE-001 | components.css | P | GATE (static height by size variant); T-DC (control heights not repeated as literals); PW design-contract (computed heights at 320 and 1280 px) | present |
| DMS-SIZE-002 | components.css (coarse-pointer group) | B | PW layout-rules (coarse-pointer target size; Firefox cannot emulate the pointer); static part via DMS-SIZE-001 | partial |
| DMS-SIZE-003 | tokens.css | A | GATE; PW design-contract (radius and size tokens) | present |
| DMS-SIZE-004 | components.css | B | PW layout-rules (target-size measurement on every navigation page) | present |
| DMS-COLOR-001 | tokens.css | P | GATE (via DMS-TOK-001, DMS-A11Y-001); T-THEME (resolved palettes) | partial |
| DMS-COLOR-002 | tokens.css | A | GATE; T-TPL asserts the merged token; T-THEME (divider and control border are separate roles) | present |
| DMS-COLOR-003 | components.css | A | GATE | present |
| DMS-ELEV-001 | tokens.css, components.css | A | GATE; PW design-contract (dialog on the overlay and card on the panel elevation) | present |
| DMS-ELEV-002 | tokens.css | A | GATE | present |
| DMS-ELEV-003 | components.css (Dialogs) | B | PW dialog (390 px case) | partial |
| DMS-ELEV-004 | tokens.css | A | GATE (token order) | present |
| DMS-ELEV-005 | components.css | B | PW layout-rules (domain listbox at 320 and 1280 px) | present |
| DMS-SHELL-001 | layout.css, layout templates | B | PW navigation (landmarks, sidebar) | partial |
| DMS-SHELL-002 | layout.css | B | PW shell-layout (once per shell mode) | partial |
| DMS-SHELL-003 | layout.css, components.css | B | PW responsive (tables stay inside their container); PW responsive-matrix (no clipped or overlapping content) | partial |
| DMS-SHELL-004 | layout.css, ui.js | B | PW navigation; PW responsive (collapse button) | present |
| DMS-SHELL-005 | layout.css, page_heading macro | B | PW layout-rules (one h1, actions never overlap the heading at 320 px); the macro anatomy is not checked | partial |
| DMS-SHELL-006 | layout.css, login.css | B | PW login (fit at device widths) | partial |
| DMS-SHELL-007 | layout.css, ui.js, base.html | B | PW responsive (mobile header height and one-line footer at 320, 375 and 430 px) | partial |
| DMS-SCROLL-001 | layout.css | B | PW shell-layout (once per shell mode) | partial |
| DMS-SCROLL-002 | layout.css, components.css | B | PW layout-rules (nested-scroll walk over every navigation page) | present |
| DMS-SCROLL-003 | layout.css, components.css | P | GATE (declaration); PW responsive (table region and toast close controls are keyboard reachable); PW layout-measure (scroll regions listed); PW keyboard (general scroll reach, to add) | partial |
| DMS-SCROLL-004 | base.css, layout.css | B | PW layout-rules (wheel and keyboard over an open dialog; emulated touch swipe in Chromium only; position after close not asserted unchanged); iOS part: MP-4 | partial |
| DMS-SCROLL-005 | ui.js, live.js | B | T-JS live; PW dashboard (tile geometry stays stable through a metrics refresh) | partial |
| DMS-SCROLL-006 | stylesheet named per row | B | T-SCR (static scan against the registry); PW layout-rules (runtime walk); PW responsive (toast stack) | present |
| DMS-SCROLL-007 | components.css (Dialogs), layout.css | B | PW layout-rules (dialogs); PW responsive (notification stack scroll and focus) | present |
| DMS-SCROLL-008 | ui.js, ui-tabs.js, mailbox-create.js, onboarding.js, logs.js | B | T-SCR (static scan of scrollIntoView) | present |
| DMS-SCROLL-009 | layout.css | B | T-SCR (declaration on both owners); iOS behaviour: MP-4 | present |
| DMS-SCROLL-010 | base.css, layout.css | B | PW layout-rules; T-SCR (declarative lock, no script pins the body; single definition and offset storage not asserted); iOS: MP-4 | partial |
| DMS-VP-001 | layout.css, base.css | A | GATE (vh fallback rule; fixed pixel offset from the viewport edge not checked) | partial |
| DMS-VP-002 | base.html, layout.css | P | GATE (meta tag, env() form); device insets: MP-4 | partial |
| DMS-VP-003 | layout.css, ui.js | M | MP-4 | manual |
| DMS-VP-004 | layout.css, components.css | B | PW reflow (landscape 640x360, every view and the domain-add dialog; other dialogs not opened) | partial |
| DMS-VP-005 | components.css (Fields) | B | PW layout-rules (computed font size of every rendered field at 320 and 1280 px; fields in closed dialogs not measured) | partial |
| DMS-VP-006 | layout.css, base.css, utilities.css, logs.css | B | T-SCR (static scan of fixed and sticky against the registry); device insets: MP-4 | present |
| DMS-VAR-001 | components.css | A | GATE | present |
| DMS-VAR-002 | components.css | P | GATE (a ui- class must be listed in 5.2); justification: MP-1 | partial |
| DMS-VAR-003 | components.css | M | MP-1 | manual |
| DMS-BTN-001 | components.css (Buttons) | P | GATE (static height); PW design-contract (height, padding, radius, font and weight per variant on every page) | present |
| DMS-BTN-002 | components.css (Buttons) | M | MP-1 | manual |
| DMS-BTN-003 | components.css (Buttons) | A | GATE | present |
| DMS-BTN-004 | ui.js, ui.html | B | T-MAC (double-submit block) | partial |
| DMS-BTN-005 | ui.html page_heading, layout.css | B | PW responsive (action right edge, same row as the tabs) | present |
| DMS-BTN-006 | ui.html lead_icon | B | T-MAC (plus icon, aria-hidden, accessible name); PW responsive | present |
| DMS-FORM-001 | ui.html field macro | B | T-MAC | present |
| DMS-FORM-002 | components.css (Fields) | A | GATE; PW design-contract (input and select variants on every page) | present |
| DMS-FORM-003 | ui.html notice region | M | T-MAC (notice region) as a partial check; MP-1 | partial |
| DMS-FORM-004 | ui.html password_field macro, components.css (Fields), password-field.js | B | `tests/layout/test_macros.py` (markup order, buttons per purpose); `tests/web/test_change_password.py` (no Generate or Copy on the required change); PW forms (one row at 1280 and 375 px, copy, empty copy, no copy on current-password fields) | present |
| DMS-FORM-005 | components.css (Fields) | B | PW forms (select appearance, padding and chevron position at 1280 and 375 px) | present |
| DMS-AREA-001 | ui.html settings_area_form, components.css (Cards), settings_area.py | B | `tests/web/test_views.py` (one form and one Stage changes button, changed keys only, no-change notice, blocked tile, partial refusal); PW changes (two columns at 1280 px, one at 375 px, button at the right end) | present |
| DMS-CARD-001 | components.css (Cards) | P | GATE (via DMS-PAGE-002); PW design-contract (one frame across the card family); shared structure: MP-1 | present |
| DMS-CARD-002 | components.css (Cards) | M | PW design-contract (one padding per card variant); MP-1 | partial |
| DMS-CARD-003 | components.css (Cards) | M | MP-1 | manual |
| DMS-CARD-004 | components.css (Cards), tiles.css | B | PW dashboard (readable and unclipped) | partial |
| DMS-CARD-005 | components.css (Cards) | M | MP-1 | manual |
| DMS-KPI-001 | components.css (Metrics) | P | GATE (via DMS-TYPE-001); KPI definition: MP-1 | partial |
| DMS-KPI-002 | tile.html, queue page | B | PW queue (0, Unknown, Unsupported); PW forms (state without number) | present |
| DMS-TABLE-001 | components.css (Tables), ui.html | B | T-MAC (caption, headers, empty state); PW design-contract (table cell geometry) | present |
| DMS-TABLE-002 | components.css (Tables), ui.html | B | T-MAC; PW responsive (containment and named scroll region); PW responsive-matrix (320 px) | present |
| DMS-TABLE-003 | components.css (Tables, Notifications), page templates | B | T-MAC (empty row); error versus empty: none | partial |
| DMS-TABLE-004 | components.css (Tables) | P | PW design-contract (table cell geometry and header role); header token: GATE (`.ui-table th` reads `--font-size-label`); T-DC (violating fixtures); tabular numbers: MP-1 | partial |
| DMS-TABLE-005 | components.css (Tables) | M | MP-1 once the feature exists; a check cannot exist before that (feature not implemented) | manual |
| DMS-TABLE-006 | components.css (Tables), ui.html | B | T-MAC (compact class, fill column); PW changes (row height, one-line timestamp, 375 px containment) | present |
| DMS-TABLE-007 | changes_cart.html, changes_results.html | B | `tests/web/test_changes.py` (one panel after a verified apply); PW changes (panel count, empty cart) | present |
| DMS-STATUS-001 | components.css (Status), ui.html | B | T-TPL (badge states); PW design-contract (one typography, padding and radius per badge); PW forms (badge shades) | present |
| DMS-STATUS-002 | ui.html (`STATUS_VOCABULARY`) | B | T-BADGE (`tests/layout/test_badge_vocabulary.py`: every key renders its word, no call site overrides it, the hourglass icon only on Analyzing, the icon-only variant has a name and a title; `tests/services/test_read_state.py`: Analyzing only from a pending state and never after the limit); `tests/web/test_views.py` (`local_number`), `tests/layout/test_templates.py` and `tests/web/test_dashboard.py`: *n/a* in number slots; per-view coverage of every value read outside the request (scope paragraph): none | partial |
| DMS-STATUS-003 | readiness.py, dms_connection.py, ui.html (`connection_notice`) | B | `tests/services/test_readiness.py` (states, titles, next step); `tests/web/test_readiness.py` (observation, not-supported mapping); T-MAC (`tests/layout/test_macros.py`: notice per state); `tests/services/test_staging.py`, `tests/api/test_api_v1.py` (refusal) | partial |
| DMS-NOTE-001 | components.css (Notifications), ui.html | B | T-MAC (alert versus status); PW design-contract (notification geometry) | partial |
| DMS-TOAST-001 | toast.js, base.html, layout.css, support.py | B | T-TPL (toast region roles); pytest suite (trigger header); T-JS toast (timing and persistence); PW responsive (mobile stack and reachability) | present |
| DMS-SEG-001 | components.css (Segmented), tiles.css | B | PW dashboard (range selector cases); PW design-contract (segmented option geometry); shared definition: MP-1 | partial |
| DMS-TAB-001 | components.css (Tabs) | A | GATE | present |
| DMS-MODAL-001 | components.css (Dialogs), ui.html | B | T-MAC (native dialog, close controls) | present |
| DMS-MODAL-002 | components.css (Dialogs) | M | MP-1 | manual |
| DMS-MODAL-003 | ui.js, components.css (Dialogs) | B | PW dialog | present |
| DMS-MODAL-004 | components.css (Dialogs) | A | GATE | present |
| DMS-MODAL-005 | ui.js | B | PW dialog; PW keyboard (focus into the dialog, Tab stays inside, focus return to the opener); no case for the fallback to `main#main-content` or a click on the page behind | partial |
| DMS-STATE-001 | components.css | B | PW design-contract (hover, pressed and disabled state values in four theme states; :active and focus not covered) | partial |
| DMS-CHART-001 | dashboard-charts.js, tile.html | B | T-JS dashboard-charts; PW dashboard (text alternative of the traffic chart; quota-usage and Anti-Spam charts not asserted) | partial |
| DMS-CHART-002 | dashboard-charts.js | B | T-JS dashboard-charts; PW dashboard (tap case, to add) | partial |
| DMS-CHART-003 | dashboard-charts.js | B | T-JS dashboard-charts; PW dashboard (gap shown as gap) | present |
| DMS-CHART-004 | dashboard-charts.js | B | T-JS dashboard-charts (series cue); greyscale: MP-2 | present |
| DMS-CHART-005 | dashboard-charts.js, quota-usage-chart.js | P | GATE (no raw colour in chart scripts); T-THEME (series contrast); PW dashboard (resolved colours, redraw on a system light/dark switch); explicit theme choice and canvas font not asserted | partial |
| DMS-CHART-006 | tiles.css | B | PW layout-rules (traffic chart inside its card at 320 and 1280 px); plot clipping after zoom or range change, legend, tooltip and minimum height token not asserted | partial |
| DMS-CHART-007 | tiles.css, dashboard-charts.js, quota-usage-chart.js, tile.html | B | PW dashboard, PW quota-usage, T-JS dashboard-charts | present |
| DMS-CHART-008 | tiles.css, dashboard-charts.js | B | PW dashboard, T-JS dashboard-charts; load failure: none | partial |
| DMS-DASH-001 | tiles.css, tile.html | B | PW dashboard | present |
| DMS-DASH-002 | tiles.css | B | PW dashboard (open baseline findings) | partial |
| DMS-DASH-003 | tiles.css, tile.html | B | PW dashboard | present |
| DMS-DASH-004 | dashboard-layout.js, tiles.css | B | T-JS dashboard-layout; PW dashboard | present |
| DMS-DASH-005 | tiles.css | B | PW dashboard (touch tablet: grips are touch sized and cover no tile content) | present |
| DMS-DASH-006 | dashboard-layout.js, dashboard_arrange.html, tiles.css | B | PW dashboard (widgets dialog list, geometry at 320, 375 and 768 px, visibility persistence, without GridStack); T-PY dashboard | present |
| DMS-WIZ-001 | onboarding.css, onboarding.js, onboarding templates | B | PW onboarding | present |
| DMS-WIZ-002 | onboarding.css | B | PW onboarding; not-colour-only markers: none | partial |
| DMS-WIZ-003 | onboarding.css | B | PW onboarding (phone, tablet, desktop) | present |
| DMS-WIZ-004 | onboarding.js, onboarding.css | B | PW onboarding; shared focus outline: none | partial |
| DMS-WIZ-005 | onboarding.js, onboarding_step.html | B | PW onboarding | present |
| DMS-SETUP-001 | setup_prompt.html, setup-prompt.js | B | PW onboarding (prompt cases); T-WEB test_readiness | present |
| DMS-SETUP-002 | setup_prompt.html, ui.html dialog macro | B | PW setup-prompt; T-WEB test_readiness | present |
| DMS-THEME-001 | theme.js, tokens.css | B | T-JS theme; PW responsive (themes) | present |
| DMS-THEME-002 | all CSS | A | GATE | present |
| DMS-THEME-003 | tokens.css | A | GATE; T-THEME (resolved palettes per theme state) | present |
| DMS-THEME-004 | tokens.css | A | GATE; T-THEME (system dark equals explicit dark by resolved values) | present |
| DMS-THEME-005 | tokens.css | P | GATE (via DMS-TOK-004); PW responsive (switching, reload, live OS change); PW design-contract (component state values per theme) | present |
| DMS-THEME-006 | tokens.css, theme.js | A | GATE; T-THEME (effective color-scheme); T-JS theme (live OS change) | present |
| DMS-THEME-007 | base.css, layout.css, components.css | B | PW layout-rules (borders and focus in forced colours; WebKit cannot emulate it) | partial |
| DMS-MOTION-001 | base.css, components.css | P | GATE (reduced-motion guard present) | present |
| DMS-RESP-001 | all CSS | B | PW responsive-matrix (3 engines x 8 widths x Light, Dark, System; clipping, overlap, reachability) | present |
| DMS-RESP-002 | all CSS | A | GATE (pixel breakpoints are baseline findings) | present |
| DMS-RESP-003 | all CSS | B | PW reflow (text scale 200 %, effective zoom 400 % and 200 %) | present |
| DMS-RESP-004 | components.css | M | MP-1 | manual |
| DMS-RESP-005 | tiles.css | B | PW dashboard (small viewports) | partial |
| DMS-A11Y-001 | tokens.css | P | GATE and T-THEME (token pairs per tier in six theme states); PW responsive (rendered contrast tiers); AXE | present |
| DMS-FOCUS-001 | base.css | P | GATE (no page focus styles); T-ARCH (shared ring, none weakened); PW keyboard (perceivable focus) | present |
| DMS-FOCUS-002 | layout.css | B | PW keyboard (uncovered focus indicator) | partial |
| DMS-A11Y-002 | templates, ui.html | M | AXE (both themes) and PW components-a11y (names and states) as partial checks; T-MAC (ARIA references resolve); MP-3 | partial |
| DMS-A11Y-003 | templates, live.js | M | MP-3 | manual |
| DMS-A11Y-004 | components.css, page css | M | MP-5 | manual |
| DMS-MEAS-001 | support.mjs | M | MP-6 | manual |
| DMS-MEAS-002 | contract | N | not a testable requirement (method table) | n/a |
| DMS-MEAS-003 | support.mjs, reports | M | MP-6; title scan: none | manual |
| DMS-OWN-001 | contract, all CSS | P | GATE | present |
| DMS-OWN-002 | scripts, ui.html | M | MP-1 | manual |
| DMS-PAGE-001 | page css | M | MP-1 | manual |
| DMS-PAGE-002 | page css | A | GATE | present |
| DMS-PAGE-003 | page css | M | MP-1 | manual |
| DMS-CASC-001 | base.html | P | GATE (stylesheet order); T-FONT (font stylesheets before the own ones) | present |
| DMS-CASC-002 | all CSS | P | GATE (via DMS-TOK-007); specificity: MP-1 | partial |
| DMS-CASC-003 | all CSS | A | GATE; T-ARCH (behaviour rules of the central stylesheets stay unlayered) | present |
| DMS-EXC-001 | contract | P | GATE (an exception row names an existing check) | present |
| DMS-EXC-002 | contract | M | MP-7 | manual |
| DMS-EXC-003 | contract | N | not a testable requirement | n/a |
| DMS-EXC-004 | author; the user grants | M | MP-7 | manual |
| DMS-EXC-005 | author | P | GATE (rows and named checks; stylelint-disable comments and config overrides against the rows); T-DC (violating fixtures); a row without its suppression: MP-7 | partial |
| DMS-EXC-006 | author | P | GATE (ISO date in the expiry cell that has passed); T-DC (violating fixtures); T-SCR (expiry cell present); named conditions and renewals: MP-7 | partial |
| DMS-EXC-007 | author | M | MP-7 | manual |
| DMS-CHG-001 | contract | M | MP-7 decides; GATE (GATE-MAP) supports | manual |
| DMS-EVID-001 | report author | N | not a testable requirement (reporting rule); MP-6 | n/a |
| DMS-EVID-002 | contract | N | not a testable requirement (levels) | n/a |
| DMS-EVID-003 | report author | N | not a testable requirement (record rule) | n/a |
| DMS-EVID-004 | report author | N | not a testable requirement (layer rule) | n/a |
| DMS-EVID-005 | report author | M | MP-6 | manual |
| DMS-EVID-006 | report author | M | MP-6 | manual |
| DMS-GATE-001 | tools/check_design_contract.py | N | describes the check architecture; its items are checked under the rules that state them (GATE, LINT, T-ARCH, T-THEME) | present |
| DMS-GATE-002 | tests/layout/browser | B | T-MAC (markup); PW design-contract (computed styles of every shared component variant across pages) | present |
| DMS-GATE-003 | tests/js, tests/layout/browser | B | T-JS theme; PW responsive (themes); PW design-contract (theme cases through the public toggle) | present |
| DMS-GATE-004 | tests/layout/browser | B | PW responsive-matrix (72 combinations, System under both OS preferences); PW reflow (text scale, zoom, touch, landscape); PW keyboard; PW forms; PW dialog; PW navigation; PW dashboard (viewport fit) | present |
| DMS-GATE-005 | tests/layout/browser | B | PW reference-views and PW wizard-views (written, no approved reference image yet); tools/check_visual_baselines.py (baseline files) | partial |
| DMS-GATE-006 | AGENTS.md, tools/run-limited.sh | M | MP-6 (report names the wrapper run) | manual |
| DMS-GATE-007 | fixtures.mjs | B | PW diagnostics (the fixture itself) | present |
| DMS-REF-001 | contract | P | GATE | present |
| DMS-MAP-001 | contract, tools/design_contract_rules.py | B | T-DC (a row per rule, level equality, resolvable checks, with negative mutations); GATE (GATE-MAP) supports by keeping the ID sets equal | present |
| DMS-MAP-002 | contract | N | not a testable requirement (vocabulary) | n/a |
| DMS-MAP-003 | author, reviewer | M | MP-7 | manual |
| DMS-MAP-004 | author | M | MP-7 | manual |
| DMS-CHG-002 | author | M | MP-7 decides; GATE (GATE-MAP) supports | manual |
| DMS-CHG-003 | components.css, ui.html | M | GATE (class and token rules, partial); MP-7 | partial |
| DMS-CHG-004 | author | M | MP-6, MP-7 | manual |
| DMS-CHG-005 | author | M | MP-7 | manual |
| DMS-CHG-006 | author | M | MP-7 | manual |
| DMS-EX-001 | tiles.css | A | GATE (applied by DMS-TOK-007); PW dashboard (GridStack geometry) | present |
| DMS-EX-002 | fixtures.mjs | M | PW live, queue and diagnostics (Firefox, Chromium and WebKit stream closure); MP-7 | partial |
| DMS-EX-003 | fixtures.mjs | M | PW diagnostics (negative cases); MP-7 | partial |
| DMS-EX-004 | fixtures.mjs, changes.spec.mjs, logs.spec.mjs | M | PW changes and logs (Firefox lost stream); PW diagnostics (counter-check); MP-7 | partial |

### 10.3 Manual procedures

| ID | Procedure | Who | When | Evidence |
| --- | --- | --- | --- | --- |
| MP-1 | Design review. The reviewer opens every changed view at 1280 and 375 px in the light and the dark theme and walks the rules whose row names MP-1 (principles, token use, variants, anatomy, density, rhythm, wrapping, cascade). An emulated run is enough for this visual judgement. | A reviewer other than the author. | Every change to templates or stylesheets, before merge. | The report lists views, themes, viewports and a verdict per rule ID; each deviation names its fix or its exception ID (DMS-EXC-001). |
| MP-2 | Colour independence. The reviewer views the changed view in greyscale (browser or operating-system filter) in both themes: status, selection and chart series stay distinguishable. | A reviewer other than the author. | A change to status, selection, chart or wizard markers. | View, filter method, theme and verdict. |
| MP-3 | Assistive-technology pass (E-A11Y). Keyboard-only walk and a screen-reader pass of the changed view: names, states, order, and a live region announced once. | A person with the tool; an agent cannot perform it. | Before a page type is reported as accessible, and after a change of its structure or live regions. | Tool and version, operating system, browser version, date and result (DMS-EVID-003). Without it: not run. |
| MP-4 | iPhone acceptance (E-IOS). On a real iPhone or iPad: safe-area insets, a focused field in the lowest form, in a dialog and at 320 px with the keyboard open, scroll lock behind a dialog, overscroll. A simulator run (E-SIM) may precede it and does not close it (DMS-EVID-006). | A person with the device. | Before a rule of the DMS-VP or DMS-SCROLL family that names this procedure is reported as verified, and before a pinned element at the bottom edge is added. | Device model, iOS and Safari version, date, steps and result. Without it: unverified. |
| MP-5 | Hover review. For every feature that appears on hover, the reviewer confirms a keyboard and touch route to the same information or action (DMS-A11Y-004). | A reviewer other than the author. | A change that adds or alters a hover feature. | List of features with the non-hover route. |
| MP-6 | Report and title review. The reviewer compares a report, spec title and profile name with DMS-EVID-001 to DMS-EVID-006 and DMS-MEAS-001 to DMS-MEAS-003: check, configuration and level are named, an emulated run does not carry "iPhone", "iOS" or "Safari", a skipped check is not a pass, and heavy local runs name the wrapper. | A reviewer other than the author. | Every report that claims evidence. | The review note in the report; findings are corrected before the report is accepted. |
| MP-7 | Change and exception review. The reviewer compares the diff with 10.4 and section 9: every changed rule has its map row, check and gate classification; every suppression has a row and an agreement; no check was narrowed to pass. | A reviewer other than the author; the user for an agreement. | Every change that touches this contract, a suppression, an ignore entry or the gate classification. | Review note naming the rule IDs and exception IDs checked; the agreement as a reference to the user's instruction. |

### 10.4 Change procedure

- **DMS-CHG-002** Changing a rule. One change does all of the following, in this order. State the reason (a defect, a need or a contradiction). Edit the rule under its ID when its meaning stays; add a requirement under the next free ID of its area; retire a removed rule's ID without reuse (DMS-NORM-002). Update the rule's row in 10.2, its check and its classification in `tools/design_contract_rules.py`, and the dependent rules, the catalogue of 5.2 and the owner rows of 8.1. Run the narrowest affected checks and report them (DMS-EVID-001). Weakening or removing a rule, or lowering the level of its check, is an exception in the sense of DMS-EXC-004 and needs the user's agreement. Owner: the author of the change. Check: review MP-7 decides; GATE (GATE-MAP) only supports it by keeping rules and classification in step.
- **DMS-CHG-003** Changing a component. A new or changed component or variant follows DMS-VAR-002: justification, a row in 5.2, the implementation in the owner section, the macro, and its check, in one change. The obsolete local rules go in the same change (DMS-EXT-004). A new token (DMS-TOK-006), scroll region (DMS-SCROLL-006) or pinned element (DMS-VP-006) adds its row in the same change. A page-specific need first asks for a variant. Owner: `components.css` and the component's macro. Check: GATE (class and token rules); review MP-7.
- **DMS-CHG-004** Changing a check. A check is added, renamed or moved together with its map row (DMS-MAP-004). A check that changes its measuring configuration changes its name (DMS-MEAS-001). A reference image or snapshot is regenerated only after human review (DMS-GATE-005). A finding the change did not cause is reported as a baseline finding and is not hidden by narrowing the check. Owner: the author of the change. Check: review MP-6 and MP-7.
- **DMS-CHG-005** Contradiction with the implementation. Where the code differs from this contract, the contract is binding and the code is the gap (DMS-PREC-002): the difference is reported as a finding and tracked as an open implementation item (DMS-REF-001). The contract is not edited to match the code unless the code shows the contract to be wrong, and then under DMS-CHG-002; code is not changed in a contract-only change. Owner: the author of the change. Check: review MP-7.
- **DMS-CHG-006** Supplementary documents. The files under the `docs/design/` folder explain procedures, matrices and worked examples. They add no rule and repeat none beyond a reference by ID; a statement that differs from this contract is wrong and is corrected there. Owner: the author of the change. Check: review MP-7.
