# Spec 04: MOA-Mini Design & UI/UX Guidelines (Inherited from MOA DESIGN.md & UI-UX-GUIDELINES.md)

## 1. Core Principles
- **UI never decides permissions**: Buttons/badges reflect convenience only; server `authz` gates every request.
- **Zero external assets**: No external fonts, CSS, JS, or icon CDNs. Zero inline `style=""`, `<script>`, `on*` attributes, or `innerHTML`.
- **One primary action per view/modal**: Exactly one `.btn--primary` per screen or dialog header; secondary actions use `.btn--quiet` / `.btn--plain`, irreversible actions use `.btn--danger` with confirmation.
- **Korean-first clarity**: Action labels end in Korean verbs (e.g., `보고서 열기`, `스냅샷 잠금`, `승인 반영`), `word-break: keep-all` prevents mid-word breaks.
- **Shared component CSS only**: Compose screens using shared primitives (`.panel`, `.card`, `.btn`, `.badge`, `.table-wrap`, `.toolbar`, `.modal`). Screen-specific CSS is limited to grid/column layout wrappers.

## 2. Alignment, Touch Targets & Responsive Rules
- Every interactive control (`a`, `button`, `summary`, `.btn`, `.nav-link`) with `min-height: 44px` MUST use `display: inline-flex; align-items: center;` so text never floats to the top.
- Single-line header/toolbar centerline: `white-space: nowrap` on nav items and `.toolbar > select { width: auto; }` (never let full-width select rules break inline toolbars).
- Table cells (`th`, `td`) default to `vertical-align: middle`.
- Verify layouts at `1440px` (desktop), `900px` (tablet/fold), and `390px` (mobile) without horizontal overflow or clipped buttons.

## 3. Brand Palette, Semantic Tokens & Typography (`ZERONATE_IR_v1.9_TU_Full`)
- **Brand Identity (`TU Mode & MARTH Dark Mode`)**:
  - **TU Mode (Default Light)**: Signature Orange `#ff4d00` (`--tu-orange`), Warm Black `#1a1612` (`--tu-black`, never pure `#000`), Neutral Grays (`#4f4f4f`, `#808080`, `#d2d2d2`, `#e9e9e9`), Canvas `#f4f4f4`, Surface `#ffffff`, Error `#ff463c`.
  - **MARTH Mode (`[data-theme="dark"]`)**: MARTH Gold `#c69371` (`--marth-gold`), Deep Gold `#986f52`, Sub `#b37e5c`, Stroke `#5f4838`, Warm Black `#1a1612`, Brown `#3b2c22`, Deep Surface `#111111`, Radial Glow `rgba(184, 133, 98, 0.24)`.
- **Font Family & Numeric Alignment**: Local WOFF `"Pretendard"` (`pretendard-regular.woff` 100–499, `pretendard-bold.woff` 500–900 via `font-src 'self'`) with `-0.045em` body tracking, `"Condor", "Optima", "Marcellus", "Julius Sans One", Georgia, serif` flared display serif for `ZERONATE` wordmark, `font-variant-numeric: tabular-nums`, and `word-break: keep-all`.
- **Type Scale**: `11px` (eyebrow), `12px` (meta), `12.5px` (sm/nav), `14px` (body, `line-height: 1.55`), `14.5px` (lead), `15px` (card-title), `20px` (KPI), `24px` (slide-title), `clamp(26px, 3.4vw, 36px)` (hero).
- **Radii Scale**: `4px` (`--r-sm`), `8px` (`--r-ctl`), `12px` (`--r-panel`), `16px` (`--r-card`), `22px` (`--r-slide`), `999px` (`--r-pill`).
- **Themes**: TU Light (default), MARTH Dark (`[data-theme="dark"]`), and High Contrast (`[data-contrast="high"]`) switch independently, plus `@media (prefers-reduced-motion: reduce)`.
- **QR Contrast Exception**: `.moa-qr-wrap` always retains fixed `#ffffff` background and `#111111` ink even in dark/high-contrast modes for mobile camera scanning.

## 4. Shared Primitives, Shell & Print Layout
- **Executive / IR Components**: `.moa-nav`, `.slide-frame`, `.slide-accent-bar`, `.card`, `.card-dark`, `.kpi-tile`, `.ir-table` (`tr.em-row`), `.notice-banner`, `.chip` (`.chip--gold`), `.monogram`.
- **Print / PDF Deck**: `@page { size: A4 landscape; margin: 7mm; }` and `@media print` hide `.moa-nav`/`.no-print` and preserve crisp paper cards.
- **Content-first quiet footer**: Do not duplicate header nav links in the footer; show a quiet single-line meta bar (`.moa-footer--quiet`, `12px`, `--muted`).
- **Active state & busy state**: Mark active nav items with `aria-current="page"`, toggles with `aria-pressed`, async submits with `aria-busy="true"` + `disabled`.
- **Native dialogs & IME**: Use `<dialog>` with `Escape` + focus restoration; guard all inputs/chats with `isComposing || keyCode === 229`.

## 5. MVP Shared Shell & 5-Tier Button Contract
- **Core Navigation Focus (<= 4 items)**: Top nav surfaces only `데이터 마켓` (`/market`), `폴더 자료함` (`/market/drive`), `데이터 수집` (`/market/collect`), and `계정 · 권한` (`/users`, `SUPER_ADMIN`/`EXECUTIVE` only). Default authenticated landing route is `/market` (`/` redirects internal users to `/market`; `/dashboard` preserves legacy KPI view). Omit unready `보고서·IR` nav link and floating `.fab-messenger` button.
- **Unified Profile Popover**: Consolidate theme toggle (`TU 라이트` / `MARTH 다크`), high-contrast toggle, `/account`, `/users` shortcut, and `/logout` into a single right-side `<details class="nav-profile-menu">` popover alongside optional step-up reauth.
- **5-Tier Button Hierarchy (`8px` `--r-ctl` / `6px` ribbon)**: Separate clickable actions (`.btn--primary` 1 per view/modal, `.btn`, `.btn--quiet`, `.btn--danger` / `.btn--danger-solid`, `.wb-tool-btn`) from non-clickable `.status-meta` indicators.

## 6. Viewport Chrome Budget & Progressive Disclosure
- **Above-the-Fold Chrome Cap**: Combined top bars (`.moa-nav` + `.wb-app-topbar` + viewer/filter sub-bar) MUST stay `<= 250px` at `390×844` mobile (`<= 180px` at `1440×900` desktop) so primary content starts above the fold.
- **Single-Line Bar Contract**: `.moa-nav__actions`, `.wb-app-topbar`, and `.tab-bar` use `flex-wrap: nowrap` and MUST NOT wrap into multi-row button walls.
- **Progressive Disclosure (`⋯` Overflow) & Zero Duplicates**: Visible topbars expose at most 1 primary CTA + 1–2 core controls; secondary actions (`대외비 재인증`, `경로`, `고정`, `버전`, `공유`, `다운로드`) live inside `<details>` popovers (`nav-profile-menu` / `⋯`) and are never duplicated across stacked bars.
