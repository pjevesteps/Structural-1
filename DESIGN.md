# StructFlow — Design System Specification

> Single source of truth for StructFlow's dark-first CAD/BIM structural engineering interface.  
> Canonical CSS tokens live in [`frontend/src/styles/tokens.css`](frontend/src/styles/tokens.css) and are imported first by [`frontend/src/style.css`](frontend/src/style.css).

---

## 1. Visual Identity & Engineering Ethos

StructFlow presents a **technical CAD/BIM studio** tailored for licensed structural engineers working with **NSCP 2015 / ACI 318 / ASCE 7** workflows (PDF plan import, 2D/3D framing geometry, member sizing, seismic/wind load generation, analysis/design review, AutoCAD DXF/DWG drafting, and OBO calculation reports).

Core principles:
- **Dark-first precision:** Low-glare slate/navy surfaces (`#090e17` canvas over a subtle `24px × 24px` blueprint grid line overlay at `rgba(148,163,184,.04)`) keep bright structural diagrams, DCR bars, and status pills legible during long engineering sessions.
- **High-density tabular clarity:** Compact spacing, `1px` hairline borders, sticky table headers, and `font-variant-numeric: tabular-nums` align engineering quantities vertically.
- **Offline-first & CSP-safe:** Zero external font CDNs, zero third-party stylesheet fetches. All visual tokens resolve locally to remain compliant with StructFlow's strict `font-src 'self' data:` CSP and offline PWA service worker.
- **Accessible engineering signifiers:** Status never relies on color alone — badges pair explicit labels (`PASS`, `FAIL`, `WARN`, `READY`, `LOCKED`, `VECTOR`, `SCANNED`, `HYBRID`) with bordered tonal backgrounds and WCAG AA/AAA foreground contrast.

---

## 2. Color Palette & Semantic Tokens

All tokens are declared in `:root` inside `frontend/src/styles/tokens.css`.

### 2.1 Preserved Core / Legacy Tokens (13 Verbatim)

| Token | Value | Role |
|---|---|---|
| `--bg-canvas` | `#090e17` | Primary app background & drafting canvas |
| `--bg-panel` | `#0f172a` | Header, cards, sidebars, toolbars, modals |
| `--bg-card` | `#131c2e` | Secondary buttons, hovered cards, pinned thumbnails |
| `--border` | `#1e293b` | Default `1px` structural hairline border |
| `--border-hover` | `#334155` | Emphasized/hovered control & table-head border |
| `--text-main` | `#e2e8f0` | Default body text |
| `--text-muted` | `#94a3b8` | Labels, metadata, table headers, secondary copy |
| `--accent-emerald` | `#10b981` | Primary action button fill & live pulse dot |
| `--accent-cyan` | `#38bdf8` | Active tabs, focus ring, primary links, highlights |
| `--accent-amber` | `#f59e0b` | Warnings, offline banner accent, review states |
| `--accent-crimson` | `#ef4444` | Errors, fail borders, destructive actions |
| `--font-sans` | `Inter, system-ui, -apple-system, "Segoe UI", sans-serif` | Offline-safe UI sans stack |
| `--font-mono` | `"JetBrains Mono", "Cascadia Code", ui-monospace, SFMono-Regular, Consolas, monospace` | Offline-safe numeric/code mono stack |

### 2.2 Semantic Surface, Border, Text, Brand & Status Tokens

- **Surfaces:** `--surface-void` (`#070c14`), `--surface-stage` (`#0a101b`), `--surface-locked` (`#0b1120`), `--surface-input` (`#0b1320`), `--surface-table-head` (`#0c1322`), `--surface-bar` (`#0c1424`), `--surface-subpanel` (`#0e1828`), `--surface-module` (`#111d2e`), `--surface-selected` (`#132438`), `--surface-control` (`#1b2a40`).
- **Borders:** `--border-divider` (`#223147`), `--border-row` (`#233349`), `--border-module` (`#26364d`), `--border-input` (`#2b3c55`), `--border-control` (`#304560`), `--border-control-strong` (`#344860`), `--border-hover-strong` (`#475569`).
- **Text:** `--text-bright` (`#f8fafc`), `--text-heading` (`#f1f5f9`), `--text-primary` (`#eaf0f6`), `--text-secondary` (`#d8e3f0`), `--text-body` (`#cbd5e1`), `--text-subtle` (`#9baabe`), `--text-meta` (`#8999ae`).
- **Brand / Emerald / Teal:** `--brand-emerald` (`#10b981`), `--brand-emerald-hover` (`#34d399`), `--brand-teal` (`#45c9a8`), `--brand-mint` (`#50d2b0`), `--brand-mint-soft` (`#6ee7b7`), `--brand-mint-pale` (`#7be0c3`), `--brand-mint-text` (`#a7f3d0`).
- **Dark-Ink Contrast Pairs:** `--ink-on-emerald` (`#042f2e`), `--ink-on-logo` (`#021f1e`), `--ink-on-teal` (`#08251f`), `--ink-on-cyan` (`#082f49`).
- **Cyan / Links / Focus:** `--accent-cyan-solid` (`#0ea5e9`), `--link-color` (`#7dd3fc`), `--link-hover` (`#bae6fd`), `--focus-ring` (`#38bdf8`).
- **Status & Semantic Surfaces:** `--status-pass` (`#6ee7b7`), `--status-warn` (`#fcd34d`), `--status-warn-soft` (`#fde68a`), `--status-error` (`#fca5a5`), `--status-error-soft` (`#f5b5be`), `--status-danger` (`#dc2626`), `--status-danger-hover` (`#b91c1c`), `--surface-offline` (`#2b2010`), `--surface-error` (`#2d161b`), `--border-error` (`#7a313e`), `--surface-sev-error` (`#3a171f`), `--surface-sev-warn` (`#332412`), `--surface-sev-info` (`#14283e`), `--surface-badge-pass` (`#065f46`), `--surface-badge-stale` (`#92400e`), `--status-warn-bright` (`#fbbf24`), `--status-error-bright` (`#f87171`), `--status-error-pink` (`#fda4af`), `--text-white` (`#ffffff`), `--paper-bg` (`#ffffff`, print sheet background), `--paper-ink` (`#0f172a`, print sheet ink).

### 2.3 Verified WCAG 2.1 Contrast Pairs

Dark ink is **mandatory** on bright emerald, teal, and cyan fills; bright cyan links are mandatory on dark surfaces.

| Foreground | Background | Ratio | WCAG Level | Usage |
|---|---|---:|---|---|
| `#042f2e` (`--ink-on-emerald`) | `#10b981` (`--brand-emerald`) | 5.70:1 | AA | Primary `button` |
| `#042f2e` (`--ink-on-emerald`) | `#34d399` (`--brand-emerald-hover`) | 7.53:1 | AAA | Primary `button:hover` |
| `#021f1e` (`--ink-on-logo`) | `#10b981` (`--brand-emerald`) | 6.80:1 | AA | `.logo` gradient base |
| `#021f1e` (`--ink-on-logo`) | `#34d399` (`--brand-emerald-hover`) | 8.97:1 | AAA | `.logo` gradient highlight |
| `#08251f` (`--ink-on-teal`) | `#45c9a8` (`--brand-teal`) | 7.86:1 | AAA | `.pdf-upload-btn`, active PDF mode |
| `#082f49` (`--ink-on-cyan`) | `#38bdf8` (`--accent-cyan`) | 6.48:1 | AA | `.resume-btn`, `.filter-btn.active`, active module tab |
| `#082f49` (`--ink-on-cyan`) | `#0ea5e9` (`--accent-cyan-solid`) | 5.01:1 | AA | `.pdv-seg.active`, `.pdv-pin-btn:hover` |
| `#7dd3fc` (`--link-color`) | `#090e17` (`--bg-canvas`) | 11.59:1 | AAA | `a, a:visited` |
| `#bae6fd` (`--link-hover`) | `#090e17` (`--bg-canvas`) | 14.56:1 | AAA | `a:hover` |
| `#e2e8f0` (`--text-main`) | `#090e17` (`--bg-canvas`) | 15.67:1 | AAA | Default body copy |
| `#94a3b8` (`--text-muted`) | `#0f172a` (`--bg-panel`) | 6.96:1 | AA | Captions, table headers |
| `#50d2b0` (`--brand-mint`) | `#0f172a` (`--bg-panel`) | 9.51:1 | AAA | Review/check section headings |
| `#50d2b0` (`--brand-mint`) | `#090e17` (`--bg-canvas`) | 10.29:1 | AAA | Accent text on canvas |
| `#ffffff` | `#dc2626` (`--status-danger`) | 4.83:1 | AA | `button.danger` |
| `#1b365d` | `#ffffff` | 12.12:1 | AAA | `.report-paper a` (isolated print preview) |
| `#0f172a` | `#ffffff` | 17.85:1 | AAA | `.report-paper` body copy |

---

## 3. Typography & Offline Font Stack

- **UI Sans (`--font-sans`):** `Inter, system-ui, -apple-system, "Segoe UI", sans-serif`
- **Technical Mono (`--font-mono`):** `"JetBrains Mono", "Cascadia Code", ui-monospace, SFMono-Regular, Consolas, monospace`
- **Strict offline policy:** Do **not** add `<link>` tags for Google Fonts or external font CDNs. StructFlow enforces CSP `font-src 'self' data:` and must render crisply offline in PWA mode using installed system/local fonts.
- **Numeric alignment:** Apply `font-variant-numeric: tabular-nums` on `code`, `.mono`, `.sizing-table`, `.data-table`, `.pdv-studio`, `.pdv-inspector`, `.geom-stats-grid strong`, `.pdf-cursor-readout`, `.phase-seg`, and `.grid i`.
- **Type scale:**
  - Micro labels & uppercase badges: `9px`–`10px` (`font-weight: 700–800`, tracked `0.4px–1.6px`).
  - Dense studio controls, pills, table cells, inputs: `10.5px`–`12px`.
  - Section headings & cards: `12.5px`–`14px` (`.dash-section-head h2` / module header `h2`: `17px–18px`).
  - Mobile form inputs (`<= 768px`): forced to `16px` to prevent iOS Safari auto-zoom on focus.

---

## 4. Spacing, Radius & Density Scale

| Token | Value | Typical Use |
|---|---|---|
| `--space-1` | `4px` | Pill/tab gaps, compact inline spacing |
| `--space-2` | `8px` | Control groups, button/chip gaps, inner card rows |
| `--space-3` | `12px` | Panel padding, section gutters, `.shell` mobile side inset |
| `--space-4` | `16px` | Workspace column gaps, modal padding |
| `--space-5` | `20px` | Desktop `.shell` horizontal padding |
| `--space-6` | `24px` | Modal backdrop padding, blueprint grid pitch |

| Radius Token | Value | Typical Use |
|---|---|---|
| `--radius-xs` | `4px` | Code tags, phase segments, status pills |
| `--radius-sm` | `6px` | Buttons, inputs, compact chips, `.mini-btn` |
| `--radius-md` | `8px` | Panels, cards, banners, dropdown menus, review rows |
| `--radius-lg` | `10px` | Viewports, modals, `.pdv-studio`, module drawers |
| `--radius-pill` | `999px` | Live pulse dot, fully rounded status dots |

---

## 5. Surfaces, Borders & Elevation

### Surface Depth Ladder (Deepest → Highest)
1. `--surface-void` (`#070c14`) — 3D/2D canvases, PDF viewport backdrop, `.std` code preview
2. `--bg-canvas` (`#090e17`) — Root viewport, blueprint grid base, form inputs inside panels
3. `--surface-stage` (`#0a101b`) — Legacy PDF stage container
4. `--surface-locked` (`#0b1120`) / `--surface-input` (`#0b1320`) — Locked pills, compact numeric inputs, `.report-paper-wrap`
5. `--surface-table-head` (`#0c1322`) / `--surface-bar` (`#0c1424`) — Sticky table headers, jump bar, 2D studio bar
6. `--surface-subpanel` (`#0e1828`) — Nested review rows, level cards, inspector cards, filter bars
7. `--bg-panel` (`#0f172a`) — Primary cards, headers, sidebars, toolbars, modals
8. `--surface-module` (`#111d2e`) — Module workspace containers, settings bars, sheet cards
9. `--bg-card` (`#131c2e`) — Secondary buttons, hovered module cards, pinned view tiles
10. `--surface-selected` (`#132438`) — Active candidate rows, selected section cards, active sheet cards
11. `--surface-control` (`#1b2a40`) — `.mini-btn` resting surface

### Borders, Shadows & Z-Index
- Borders are `1px solid` hairlines stepping from `--border` → `--border-divider` → `--border-row` → `--border-module` → `--border-input` → `--border-control` → `--border-hover` → `--border-hover-strong`.
- **Elevation tokens:**
  - `--shadow-menu`: `0 16px 40px rgba(0, 0, 0, .55)` (`.user-menu-panel`)
  - `--shadow-modal`: `0 24px 64px rgba(0, 0, 0, .65)` (`.modal`, `.m3d-modal`)
- **Z-index scale:**
  - `--z-sticky: 2` (sticky table `thead th`, canvas HUD overlays)
  - `--z-menu: 60` (`.user-menu-panel`)
  - `--z-modal: 1000` (`.m3d-modal-backdrop`)
  - `--z-backdrop: 1200` (`.modal-backdrop`)
- **Transitions:** `--transition-fast: .15s` for button/card hover feedback.

---

## 6. Component Anatomy & Interactive States

- **Buttons & CTA Hierarchy (Single Primary per Screen/Modal):**
  - Base `button`: neutral dark-slate (`--bg-card` fill, `--text-body` ink, `--border-hover` border); hover (`--border` bg, `--border-hover-strong`, `--text-bright`). Custom buttons never flash emerald on hover.
  - Primary (`button.primary`, `button.btn-primary`): `--brand-emerald` fill + `--ink-on-emerald` text; hover `--brand-emerald-hover`; disabled uses muted slate (`--bg-card` / `--text-muted` / `--border-hover` at `opacity: .72`) rather than faded green.
  - Secondary (`.secondary`): `--bg-card` fill + `--text-body` text + `--border-hover`; hover `--border` bg + `--border-hover-strong` border + `--text-bright` text.
  - Active Mode / Filter / Module Switcher (`.pdf-modes button.active`, `.mod-switch-btn.active`): subtle cyan tint (`rgba(56,189,248,.16)` + `--accent-cyan` border + `--link-hover` text) so active toggles never compete with the sole solid-emerald CTA.
  - Workflow Resume / Active Tab (`.resume-btn`, `.filter-btn.active`, `.geom-floor-tabs.loads-tabs button:not(.secondary)`): `--accent-cyan` fill + `--ink-on-cyan` dark text (hover preserves `--ink-on-cyan`).
  - Destructive (`button.danger`): `--status-danger` fill + `#ffffff` text; hover `--status-danger-hover`.
  - Compact Icon Action (`.mini-btn`): `28px × 28px` desktop (`44px × 44px` at `<= 768px`), `--surface-control` fill, `.on-approve` / `.on-reject` semantic toggles.
- **Connection Indicator (`.cmd-conn`):** Sibling `<span className="cmd-conn-dot pulse" aria-hidden="true" />` (`7px × 7px` circle, emerald when connected, amber for `.status`) beside the `"Connected"` text inside `.cmd-conn`.
- **Forms, Labels & File Inputs:** Base `label` renders neutral form typography (`--font-sans`, `11px`, `--text-subtle`). Uppercase mono emerald section kickers are scoped to `.kicker` and structural header/sidebar kicker slots. File inputs style `::file-selector-button` / `::-webkit-file-upload-button` using `--bg-card`, `--border-hover`, and `--text-body`.
- **In-Module Switcher (`.mod-switcher`) & Project Rows:** Open modules display a single-row horizontally scrollable `01–08` switcher bar (cyan-tinted active pill, `44px` min-height on `<= 768px`). Dashboard `.projects nav button.secondary` uses a unified neutral-slate action strip (with cyan hover border), and `.proj-code-pill` truncates long strings cleanly (`max-width: 240px; text-overflow: ellipsis`) with `title` tooltip.
- **Above-the-Fold Workspace Priority:** Module 02 (`PdfImporter`) places the Layer/Opacity bar + live `.pdf-viewport` immediately below the mode bar (above Scale/Regions/Detection panels); Module 07 (`CadDrawings`) defaults `Per-Page Sheet Composer` collapsed (`aria-expanded`) so `S-1` renders above the `900px` desktop fold. Module 06 `.design-param-toggles` groups the 3 checkboxes onto a balanced full-width second row.
- **Token-Backed Module Classes:** Extracted static inline-style hex clusters live in `.vv-*` (`VerificationCenter`), `.rb-deliv-*` / `.rb-badge-*` / `.rb-check-pill` (`ReportBuilder`), `.pm-*` (`ProjectManagement`), and `.auth-*` / `.vv-trigger-*` (`App`).
- **Badges & Pills:** `.code-compliance-pill`, `.status-pill` (`.pass`, `.warn`, `.fail`, `.status-approved`, `.status-review`, `.status-stale`, `.status-ready`, `.status-locked`), `.design-status-pill`, `.rb-badge` (`.rb-badge-ready`, `.rb-badge-stale`, `.rb-badge-missing`), `.pdf-badge` (`class-vector`, `class-scanned`, `class-hybrid`, `sheet-*`).
- **Data Tables (`.sizing-table`, `.data-table`):** Wrapped in `overflow: auto; max-height: 480px`, sticky `thead th` on `--surface-table-head`, `tabular-nums`, cyan hover tint (`rgba(56,189,248,.06)`), selected row `#182d46`.
- **Modals & Backdrops:** Fullscreen dimmed blur (`rgba(2,6,23,.78); backdrop-filter: blur(4px)`), `--bg-panel` card with `--border-hover` and `--shadow-modal`.
- **Links:** Global `a, a:visited` use `--link-color` (`#7dd3fc`) with `text-decoration: underline; text-underline-offset: 2px`; hover `--link-hover` (`#bae6fd`); `:focus-visible` uses `2px solid var(--focus-ring)`.

---

## 7. Layout Grid & Verified `@media` Breakpoints

- Primary shell: `.shell` (`max-width: 1420px; margin: auto;`) with `env(safe-area-inset-*)` padding.
- Dashboard module cards: 4-column CSS grid (`.grid`) stepping to 2 columns (`<= 1024px`) and 1 column (`<= 600px`).
- Engineering workspaces (`.pdf-workspace`, `.geom-workspace`, `.pdv-workspace`, `.sizing-split`): split viewport + right inspector/sidebar collapsing cleanly to single column on narrower screens.

### Complete Verified `@media` Breakpoint Inventory (`frontend/src/style.css`)

| Query | Key Layout Behavior |
|---|---|
| `max-width: 1100px` | Collapse `.geom-workspace`, `.geom-viewports.layout-split`, `.sizing-split`, `.pdv-workspace`, `.pdv-viewports.mode-split` to 1 column; move `.pdv-inspector` border to top. |
| `max-width: 1024px` | `.grid` drops from 4 to 2 columns; `.projects article` stacks vertically. |
| `max-width: 980px` | Collapse `.pdf-workspace` and `.pdf-controls-strip` to 1 column; remove `.pdf-review-col` max-height cap. |
| `max-width: 900px` | Collapse `.cad-sheet-groups` to 1 column. |
| `max-width: 768px` | Mobile/tablet ergonomics: `44px` minimum touch targets (including `.mini-btn`), `16px` inputs, 2-column `.geom-options-bar` / `.design-param-bar` grids, scrollable `.loads-tabs` & tables, stacked `.pdv-3d-pane`. |
| `max-width: 760px` | Collapse `.report-form-grid`, `.report-toggles-grid`, `.report-paper-meta`, `.report-paper-kpis` to 1 column. |
| `max-width: 600px` | Safe-area shell padding (`12px`), `.grid` 1 column, 2-column `.projects nav`, `300px` compact 2D/3D/PDF viewports, `340px` CAD viewport, full-width modals, compact `.report-paper` padding (`16px 14px`). |
| `max-width: 560px` | Full-width `.pdf-topbar-actions` and `.pdf-select`. |
| `max-width: 520px` | Compact `.shell` (`0 12px 24px`), `gap: 8px` grid, flexible `.proj-meta-col`, single-column `.loads-check-field`. |
| `max-width: 420px` | Auto-fit `.geom-options-bar .pdf-modes` buttons (`minmax(100px, 1fr)`). |
| `prefers-reduced-motion: reduce` | Collapse animations, transitions, and smooth scrolling to `0.01ms` / `auto`, and render `.sf-skeleton` shimmer placeholders as flat static surfaces (`animation: none`). |
| `@media print` | Clean A4/Letter output (`@page { margin: 12mm; }`): hide app/module chrome, reset dark shell backgrounds/overflow, expand `.report-paper` full width, repeat `thead`, and prevent split table rows/cards/figures. |

---

## 8. Accessibility, Touch Targets & Focus Rings

- **Touch targets (`<= 768px`):** Primary buttons, `.secondary`, `.pipe-pill`, `.filter-btn`, `.pdf-chip`, `.user-menu-item`, `.geom-floor-tabs.loads-tabs button`, **and `.mini-btn`** enforce `min-height: 44px` (with `.mini-btn` also enforcing `min-width: 44px`).
- **Focus rings:** Global `:where(button,a,input,select,textarea,[tabindex="0"],[role="tab"],[role="button"]):focus-visible` and `a:focus-visible` apply `outline: 2px solid var(--focus-ring); outline-offset: 2px;`. `.pdf-upload-btn:focus-within` applies the same ring to the visually hidden file input wrapper.
- **No iOS input auto-zoom:** `input[type="text"], input[type="number"], input[type="password"], select, textarea` step up to `font-size: 16px` at `<= 768px`.
- **Safe-area & gesture hygiene:** `.shell` respects `env(safe-area-inset-left/right/bottom)`. Interactive canvases (`.pdf-viewport`, `.geom-canvas-3d`, `.geom-svg-2d`, `.cad-viewport`, `.pdv-3d-canvas`, `.pdv-2d-svg`, `.m3d-canvas`) set `touch-action: none` for deterministic pinch-to-zoom and 2-finger pan.
- **Semantic tables & ARIA controls:** All 263 `<th>` headers carry explicit `scope="col"` (with `scope="colgroup"` / `scope="row"` rules enforced where applicable). Preset/camera/pipeline buttons expose descriptive `aria-label` values; active filter/segmented toggles (`LoadGenerator`, `VerificationCenter`, `ReportBuilder`, `GeometryBuilder`, `PostDesignViewer`) expose `aria-pressed`; collapsible panels (`Detection Settings`, `DXF Layers`, `Sheet Composer`, `Expand Studio`, `Expand 2D`) expose `aria-expanded`.
- **Loading skeletons & reduced motion:** Initial session check, module `<Suspense>`, project configuration, engineer profile modal, and PDF preview states render `role="status" aria-live="polite"` token-backed `.sf-skeleton*` shimmer placeholders paired with `.sf-visually-hidden` (or visible) status text. Under `@media (prefers-reduced-motion: reduce)`, animations/transitions neutralize and `.sf-skeleton` drops to a flat static `--surface-subpanel` fill.

---

## 9. Print / OBO Report Sheet Isolation

Module 08's on-screen calculation report preview (`.report-paper*`) is intentionally isolated from the dark studio theme so engineers can inspect Office of the Building Official (OBO) deliverables in light paper proportions:

- **Outer frame (`.report-paper-wrap`):** Dark recessed stage (`#0b1320`, `#26364d` border, `18px` padding).
- **Paper sheet (`.report-paper`):** Fixed `#ffffff` background, `#0f172a` body ink, `max-width: 780px`, `padding: 28px 32px` (`16px 14px` on `<= 600px`), `box-shadow: 0 12px 32px rgba(0,0,0,.45)`.
- **Institutional palette inside `.report-paper`:** Navy `#1b365d` headers, borders, table heads, total banner, and **link color isolation** (`.report-paper a, .report-paper a:visited { color: #1b365d }`, `.report-paper a:hover { color: #0f172a }`); `#f8fafc` / `#f1f5f9` callouts; `#cbd5e1` / `#e2e8f0` rules; `#dcfce7`/`#047857` pass and `#fee2e2`/`#b91c1c` fail badges.
- **Additive `@media print` stylesheet (`frontend/src/style.css`):** Existing `.report-paper*` screen rules remain untouched; a dedicated additive `@media print` block appended at the end of `style.css` sets `@page { margin: 12mm; }`, hides workstation chrome (`.cmd-header`, `.mod-switcher`, `.geom-header`, `.geom-sidebar`, toolbars, buttons, modals, banners, footer), resets dark shell/wrapper backgrounds (`--paper-bg` / `--paper-ink`) and scroll clipping, renders `.report-paper` full width with `print-color-adjust: exact`, repeats table headers (`thead { display: table-header-group; }`), and avoids mid-row/mid-figure page splits (`break-inside: avoid`). Official OBO-ready PDF and DOCX deliverables continue to be generated server-side by Module 08 (`backend/app/reports/`).
