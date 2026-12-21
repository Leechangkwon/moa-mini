---
trigger: model_decision
description: Apply when creating or modifying web UI, HTML templates, CSS tokens/styles, SVG charts, executive/IR report layouts, or Korean presentation HTML/print views in moa-mini.
---

# UI & Executive / IR Presentation HTML Rules

Read `DESIGN.md` and `harness/specs/04-design-uiux.md` before changing `web/`.

## Strict CSP & Pure DOM (`R4`)
- Render DOM exclusively with `document.createElement` and `textContent`.
- Zero `innerHTML`, `outerHTML`, `document.write`, `eval`, inline `style=""`, inline `<script>`, or `on*` handlers.
- Zero external assets: no Google Fonts, no icon CDNs (e.g., Lucide CDN), no external CSS/JS. Use local WOFF fonts and shared CSS/inline-safe assets under `web/assets/`.
- Enforce `Cache-Control: no-store` for authenticated API/report JSON; do not Service-Worker cache live KPIs.

## Anti-Slop Bans & Brand Fidelity (`ZERONATE TU & MARTH v1.9`)
- Use CSS variables from `web/assets/tokens.css` (TU Light default, MARTH Dark `[data-theme="dark"]`, High Contrast `[data-contrast="high"]`). Avoid raw hex literals in feature JS/CSS except `.moa-qr-wrap` (`#ffffff` bg / `#111111` ink).
- No purple-blue gradients, neon glows, decorative blur blobs, or unrequested glassmorphism (keep `backdrop-filter` restricted to `.moa-nav`).
- No heavy drop shadows beyond `--shadow-canvas` / `--shadow-card`; no nested box-on-box clutter.
- No fake metrics, placeholder scores, `NaN`, `Infinity`, `undefined`, or emoji spam (`R3`, `IBCS-04`).

## Korean Typography, Alignment & Responsive Layout
- Local `"Pretendard"` (`-0.045em` body tracking) + `"Condor"` display serif (`-0.06em`), `word-break: keep-all`, `font-variant-numeric: tabular-nums`, and `text-wrap: balance` on multi-line headings.
- Enforce `min-height: 44px; display: inline-flex; align-items: center;` on interactive controls, `.toolbar > select { width: auto; }`, `white-space: nowrap` on nav items, and `vertical-align: middle` on table cells.
- **Viewport Chrome Budget & Progressive Disclosure**: Keep combined top bars (`<= 250px` on `390×844` mobile, `<= 180px` on `1440×900` desktop), enforce `flex-wrap: nowrap` on `.moa-nav__actions` and `.wb-app-topbar`, move secondary actions (`대외비 재인증`, `경로`, `고정`, `버전`, `공유`, `다운로드`) into `<details>` overflow popovers, and never duplicate CTAs across stacked toolbars.
- Verify layouts at `1440px`, `900px`, and `390px` across light, dark, and high-contrast modes plus `@media (prefers-reduced-motion: reduce)`.

## Accessibility, Contrast & Required UI States
- Target WCAG 2.2 AA (`>= 4.5:1` normal text, `>= 3.0:1` large text and interactive control borders). Do not introduce `#9CA3AF` or `#D1D5DB` on new UI elements; use `--accent-text`, `--muted`, `--primary`, and `--line-strong` from `DESIGN.md` / `web/assets/tokens.css`.
- Every data-driven view must clearly render **Loading**, **Empty**, and **Error** (with actionable retry or guidance) states.
- One primary `.btn--primary` action per view/modal with Korean verb labels; quiet non-redundant `.moa-footer--quiet`.
- Set `aria-current="page"`, `aria-pressed`, and `aria-busy="true"` during async mutations; use native `<dialog>` (`showModal()`) with `Escape` close and focus restoration; guard inputs/chats with Korean IME checks (`ev.isComposing || ev.keyCode === 229`); pause polling/WS on `document.hidden` (`visibilitychange`).

## Executive / IR Presentation HTML & Print Rules
- **One slide/section = one conclusion sentence** with explicit IBCS metadata (entity, period, metric, unit `KRW`/`USD`/`%`).
- Keep slides concise (`<= 4` bullets, `>= 30%` open whitespace, `<= 5` data table columns where practical; no nested lists inside table cells).
- Maintain `@page { size: A4 landscape; margin: 7mm; }` and `@media print` with `break-inside: avoid` on cards, tables, and `.slide-frame`, hiding `.moa-nav` and `.no-print`.
- For deck-style HTML slides, enforce a `1920x1080` (`16:9`) stage invariant on screen with responsive scaling alongside `@page { size: A4 landscape; margin: 7mm; }` for print.
- Anti-slop layout check: avoid nested card-in-card boxes, excessive pill badges, or decorative glow; rely on hairline dividers, `>= 30%` whitespace, and clear typographic hierarchy.
- Use `.slide-frame`, `.slide-accent-bar`, `.card`, `.card-dark`, `.kpi-tile`, `.ir-table`, `.notice-banner`, `.chip`, and `.monogram`.

## Verification
- Run `node harness/gates/06_browser_modern.mjs` and `python harness/gates/02_security_asvs.py` (or `python harness/runner.py`).
