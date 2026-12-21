---
name: design-uiux
description: >-
  Enforces the ZERONATE TU & MARTH v1.9 design system, DESIGN.md contract, local
  Pretendard/Condor typography, accessibility states, and A4 landscape print layout.
  Use when creating or modifying HTML templates, CSS tokens, or frontend UI in web/.
  Do NOT use for backend-only SQL or Python connector edits.
---

# Skill: Design & UI/UX Guidelines (`design-uiux`)

## When to Load
Load when creating or modifying any HTML template, CSS token/stylesheet, or interactive frontend JS in `web/`.

## Non-Negotiable Rules
1. Read `DESIGN.md`, `harness/specs/04-design-uiux.md`, and `.agents/rules/ui-and-pt-html.md` before writing UI code.
2. Base all styling on the **ZERONATE TU & MARTH v1.9** brand system (TU Light: `#ff4d00` orange, `#1a1612` warm black, `#f4f4f4` canvas; MARTH Dark: `#c69371` gold, `#1a1612` warm black, `#111111` deep surface), local `Pretendard` + `Condor` fonts, and `font-variant-numeric: tabular-nums` via `:root` CSS variables in `web/assets/tokens.css`—never hardcode raw hex colors in feature JS/CSS (except `.moa-qr-wrap` fixed `#ffffff`/`#111111` contrast).
3. Reuse the shared primitives in `tokens.css` (`.moa-nav`, `.slide-frame`, `.slide-accent-bar`, `.card`, `.card-dark`, `.kpi-tile`, `.ir-table`, `.notice-banner`, `.chip`, `.monogram`) and maintain `@page { size: A4 landscape; margin: 7mm; }` for executive/IR print views.
4. Enforce `min-height: 44px; display: inline-flex; align-items: center;` on interactive controls, `.toolbar > select { width: auto; }`, and `word-break: keep-all`.
5. One primary `.btn--primary` per view/modal, Korean verb button labels, semantic badge colors only; quiet single-line footer without duplicating header navigation links; set `aria-current="page"`, `aria-pressed`, and `aria-busy="true"`.
6. Enforce the **Viewport Chrome Budget**: combined top chrome `<= 250px` on `390×844` mobile (`<= 180px` on `1440×900` desktop), `flex-wrap: nowrap` on `.moa-nav__actions` and `.wb-app-topbar`, progressive disclosure via `nav-profile-menu` / `⋯` popovers, and zero duplicate CTAs across stacked bars.

## Verification
Run `node harness/gates/06_browser_modern.mjs` and inspect `1440px` / `900px` / `390px` viewports in light, dark, and high-contrast modes plus A4 landscape print preview.

## Compound Hook
When a layout misalignment or contrast issue is discovered, add a deterministic CSS/DOM assertion to `harness/gates/06_browser_modern.mjs`.
