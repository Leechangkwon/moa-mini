# DESIGN.md

Design contract for `MOA-Mini`, merging the **ZERONATE TU & MARTH v1.9** brand system (`harness/specs/04-design-uiux.md`, `web/assets/tokens.css`) with anti-slop editorial clarity and WCAG 2.2 AA rigor.

## Overview & Aesthetic Reference
`MOA-Mini` combines two disciplined modes for a hospital/MSO executive workspace and investor IR Data Room:
- **TU Mode (Default Light)**: Crisp, architectural clinical clarity using warm black `#1a1612` ink on matte light canvas `#f4f4f4` / `#ffffff` sheets, anchored sparingly by signature TU Orange `#ff4d00`.
- **MARTH Mode (`[data-theme="dark"]`)**: Calm luxury dark executive presentation using warm black `#1a1612` / deep `#111111` surfaces, subtle warm stroke `#5f4838`, and champagne MARTH Gold `#c69371`.
- **High Contrast Mode (`[data-contrast="high"]`)**: Independent accessibility override maximizing text and border separation in both light and dark themes.

All assets remain **100% local** under `web/assets/` (`font-src 'self'`, strict CSP, zero external CDNs or third-party icon libraries).

## Color System (TU Light / MARTH Dark)
- **Light Surfaces (TU)**: `#f4f4f4` canvas (`--bg`), `#ffffff` sheet (`--surface`), `#fafafa` zebra (`--table-zebra`), `#f9f6f2` warm alternate (`--surface-alt`).
- **Light Ink & Structure (TU)**: `#1a1612` primary warm black (`--tu-black`, never pure `#000`), `#4f4f4f` secondary (`--fg-2`), `#666666` muted (`--muted`, WCAG AA), `#e9e9e9` decorative divider (`--line`), `#808080` interactive control border (`--line-strong`, WCAG AA `3:1`).
- **Light Brand Accent (TU)**: `#ff4d00` signature decorative/ring accent (`--tu-orange`, `--accent`), `#c23a00` AA-accessible primary fill & accent text (`--primary`, `--accent-text`, hover `#9e2f00`), `rgba(255, 148, 102, 0.08)` soft tint (`--accent-soft`).
- **Dark Surfaces (MARTH)**: `#111111` deep canvas (`--bg`), `#1a1612` card/surface (`--surface`), `#241d17` secondary surface (`--surface-2`), `#3b2c22` warm brown alt (`--surface-alt`).
- **Dark Ink & Accent (MARTH)**: `#f4f4f4` primary (`--fg`), `#d2d2d2` secondary (`--fg-2`), `#b4b4b4` muted (`--muted`), `#5f4838` decorative stroke (`--line`), `#986f52` interactive control border (`--line-strong`), `#c69371` MARTH Gold (`--marth-gold`, hover `#b37e5c`, deep `#986f52`).
- **Semantic Status**: Success `#17694a` on `#eef7f2` (dark `#5cd09f` on `#122d22`); Warning `#7d583e` on `#faf4ef` (dark `#c69371` on `#2b2017`); Danger `#b42318` on `#fff1f0` (dark `#ff6b63` on `#361715`).
- **QR Contrast Exception**: `.moa-qr-wrap` always locks `#ffffff` background, `#111111` ink, and `#767676` border in every theme/contrast mode for mobile camera scanning.

## Typography, Spacing & Layout Rhythm
- **Fonts (Local WOFF only)**: `"Pretendard"` (`pretendard-regular.woff` 100–499, `pretendard-bold.woff` 500–900) for UI/body with `-0.045em` tracking; `"Condor", "Optima", Georgia, serif` (`condor-light.woff`, `condor-regular.woff`) for the `ZERONATE` display wordmark and eyebrows (`-0.06em` display tracking).
- **Korean Readability & Metrics**: `word-break: keep-all`, `font-variant-numeric: tabular-nums`, `text-wrap: balance` on multi-line headings, `line-height: 1.55` (body `14px`).
- **Type Scale**: `11px` eyebrow, `12px` meta, `12.5px` sm/nav, `14px` body, `14.5px` lead, `15px` card title, `20px` KPI, `24px` slide title, `clamp(26px, 3.4vw, 36px)` hero.
- **Radii Scale**: `4px` (`--r-sm`), `8px` (`--r-ctl`), `12px` (`--r-panel`), `16px` (`--r-card`), `22px` (`--r-slide`), `999px` (`--r-pill`).
- **Touch Targets & Print**: All interactive controls keep `min-height: 44px; display: inline-flex; align-items: center;` (compact utility strips/single-line mobile bars may use `36px–38px` when needed to preserve above-the-fold content). Executive/IR print decks use `@page { size: A4 landscape; margin: 7mm; }` with `.moa-nav` / `.no-print` hidden.
- **Shared Primitives**: Reuse `.moa-nav`, `.slide-frame`, `.slide-accent-bar`, `.card`, `.card-dark`, `.kpi-tile`, `.ir-table`, `.notice-banner`, `.chip` (`.chip--gold`), `.monogram`, `.moa-footer--quiet`.

## Viewport Chrome Budget & Toolbar Density (Anti-Bloat Contract)
- **Above-the-Fold Content Budget**: Total top chrome (`.moa-nav` + `.wb-app-topbar` + viewer/filter sub-bar) MUST stay `<= 250px` (`<= 30%` of `844px` height) on `390×844` mobile and `<= 180px` (`<= 20%`) on `1440×900` desktop so primary content starts clearly above the fold (`>= 65%` mobile / `>= 78%` desktop).
- **Single-Line Bar Rule**: `.moa-nav__actions`, `.wb-app-topbar`, and `.tab-bar` MUST use `flex-wrap: nowrap` (or horizontal scroll strip) and NEVER wrap vertically into multi-row button stacks.
- **Progressive Disclosure & Overflow Menu (`⋯`)**: Keep at most **1 primary CTA + 1–2 core navigation/mode controls** visible in any topbar; move infrequent step-up auth (`대외비 재인증`), breadcrumbs/paths, pin, version history, share, clone, and export/download items into `<details>` popovers (`nav-profile-menu` / `⋯`).
- **Zero Stacked Duplicate Actions**: Never duplicate the same CTA (e.g. `원본 열기`, `다운로드`) across `.wb-app-topbar` and a child viewer toolbar.
- **Responsive Label Compaction**: Collapse verbose account names and secondary prefixes to monogram/compact labels (`[관 ▾]`, `✦ 검색`, `←`) at `<= 760px` with explicit `aria-label`.

## Do's
- **Do** use CSS custom properties from `web/assets/tokens.css` (zero raw hex literals in feature JS/CSS except `.moa-qr-wrap`).
- **Do** keep one primary `.btn--primary` action per view/modal with Korean verb labels (`보고서 열기`, `스냅샷 잠금`, `승인 반영`).
- **Do** implement **Loading**, **Empty**, and **Error** states (with actionable guidance/retry) on every data-driven view.
- **Do** keep executive/IR slides focused: one clear conclusion sentence per slide, `<= 4` bullets, `>= 30%` whitespace, and `<= 5` columns in data tables where practical.
- **Do** preserve `aria-current="page"`, `aria-pressed`, `aria-busy="true"`, native `<dialog>`, Korean IME composition guards (`isComposing || keyCode === 229`), and `@media (prefers-reduced-motion: reduce)`.
- **Do** verify `1440px`, `900px`, and `390px` viewports across TU Light, MARTH Dark, and High Contrast modes.

## Don'ts
- **Don't** introduce purple-blue gradients, neon glows, decorative blur blobs, or unrequested glassmorphism (keep `backdrop-filter` limited to `.moa-nav`).
- **Don't** introduce external fonts, CSS, JS, icon CDNs, inline `style=""`, `innerHTML`, or `document.write` (`R4`).
- **Don't** nest bordered boxes inside bordered boxes or stack heavy shadows beyond `--shadow-canvas` / `--shadow-card`.
- **Don't** fabricate placeholder metrics, ungrounded percentages, or `NaN` / `Infinity` / `undefined` values (`R3`, `IBCS-04`).
- **Don't** clutter headings, navigation, or bullets with emoji spam.
- **Don't** use low-contrast grays (`#9CA3AF` 2.54:1, `#D1D5DB` 1.47:1) when authoring new text or interactive control borders.

## Measured WCAG 2.2 AA Contrast Status (`web/assets/tokens.css`)
Target: `>= 4.5:1` normal text, `>= 3.0:1` large text and interactive control borders. Verified ratios after semantic AA remediation (raw brand anchors `#ff4d00`, `#1a1612`, `#c69371` preserved):

- **TU Light**: `--fg #1a1612 / #fff` (`17.99:1`), `--fg-2 #4f4f4f / #fff` (`8.19:1`), `--muted #666666` (`5.74:1` on `#fff`, `5.22:1` on `#f4f4f4`, `4.94:1` on `accent-soft`/`#f4f4f4`), `--primary` & `--accent-text #c23a00` (`5.39:1` on `#fff`, `4.90:1` on `#f4f4f4`, `4.63:1` on `accent-soft`/`#f4f4f4`), `--primary-hover #9e2f00 / #fff` (`7.34:1`), `--accent #ff4d00 / #1a1612` (`5.41:1`), `--line-strong #808080` (`3.95:1` on `#fff`, `3.59:1` on `#f4f4f4`), `--ok #17694a / #eef7f2` (`6.09:1`), `--warn #7d583e / #faf4ef` (`5.77:1`), `--danger #b42318 / #fff1f0` (`5.98:1`).
- **TU High Contrast**: `--primary` & `--accent-text #b83700 / #fff` (`5.86:1`), `--muted #333333`, `--line-strong #1a1612`.
- **MARTH Dark**: `--fg #f4f4f4 / #1a1612` (`16.36:1`), `--fg-2 #d2d2d2 / #1a1612` (`11.90:1`), `--muted #b4b4b4 / #1a1612` (`8.68:1`), `--marth-gold #c69371` (`6.69:1` on `#1a1612`, `5.17:1` on `accent-soft`, `4.98:1` on `#3b2c22`), `--line-strong #986f52` (`4.05:1` on `#1a1612`, `3.75:1` on `#241d17`, `4.25:1` on `#111111`), `--ok #5cd09f / #122d22` (`7.71:1`), `--warn #c69371 / #2b2017` (`5.91:1`), `--danger #ff6b63 / #361715` (`5.84:1`).
- **Decorative-only Note**: Raw `--line` (`#e9e9e9` light / `#5f4838` dark) is reserved for non-interactive dividers and card framing; interactive controls must always use `--line-strong`. `.moa-qr-wrap` border uses `#767676` (`4.54:1` on `#fff`).

Note: Keep the `06_browser_modern.mjs` required brand anchors (`#ff4d00`, `#1a1612`, `#c69371`, `Pretendard`, `tabular-nums`, `.moa-qr-wrap`) intact.

```yaml
tokens:
  colors:
    tu:
      orange: "#ff4d00"
      orangeHover: "#e04400"
      orangePressed: "#ff9466"
      black: "#1a1612"
      gray700: "#4f4f4f"
      gray600: "#808080"
      gray300: "#d2d2d2"
      gray200: "#e9e9e9"
      gray100: "#f4f4f4"
      white: "#ffffff"
      error: "#ff463c"
    marth:
      gold: "#c69371"
      goldDeep: "#986f52"
      goldSub: "#b37e5c"
      stroke: "#5f4838"
      black: "#1a1612"
      brown: "#3b2c22"
      surfaceDeep: "#111111"
    semanticLight:
      primary: "#c23a00"
      primaryHover: "#9e2f00"
      accentText: "#c23a00"
      muted: "#666666"
      lineStrong: "#808080"
      ok: "#17694a"
      okBg: "#eef7f2"
      warn: "#7d583e"
      warnBg: "#faf4ef"
      danger: "#b42318"
      dangerBg: "#fff1f0"
    semanticDark:
      lineStrong: "#986f52"
      ok: "#5cd09f"
      okBg: "#122d22"
      warn: "#c69371"
      warnBg: "#2b2017"
      danger: "#ff6b63"
      dangerBg: "#361715"
    qrFixed:
      bg: "#ffffff"
      fg: "#111111"
      border: "#767676"
  typography:
    sans: "'Pretendard', system-ui, -apple-system, 'Segoe UI', sans-serif"
    display: "'Condor', 'Optima', Georgia, serif"
    mono: "ui-monospace, 'Cascadia Code', 'SFMono-Regular', Menlo, Consolas, monospace"
    bodySize: "14px"
    lineHeight: 1.55
    trackingBody: "-0.045em"
    trackingDisplay: "-0.06em"
    wordBreak: "keep-all"
    numericVariant: "tabular-nums"
  scale:
    eyebrow: "11px"
    meta: "12px"
    sm: "12.5px"
    body: "14px"
    lead: "14.5px"
    card: "15px"
    kpi: "20px"
    slide: "24px"
    hero: "clamp(26px, 3.4vw, 36px)"
  radii:
    sm: "4px"
    ctl: "8px"
    panel: "12px"
    card: "16px"
    slide: "22px"
    pill: "999px"
  print:
    pageSize: "A4 landscape"
    margin: "7mm"
```
