---
name: web-modern
description: >-
  Applies Modern Web Guidance (lazy imports, aspect-ratio, content-visibility,
  Korean IME composition guard, visibilitychange pausing, native dialog, strict CSP
  pure DOM, and no-store API headers). Use when editing frontend JS/CSS in web/.
---

# Skill: Modern Web Guidance (`web-modern`)

## When to Load
Load when implementing frontend asset loading, forms, dialogs, polling/WebSockets, or performance optimizations in `web/`.

## Non-Negotiable Rules
1. Lazy-load heavy modules (`Excalidraw`, `DuckDB-Wasm`, `ECharts`) via dynamic `import()` only when needed.
2. Reserve `aspect-ratio` on slide/image containers for zero CLS; apply `content-visibility: auto` on long result lists.
3. Protect all forms/inputs with Korean IME guard (`ev.isComposing || ev.keyCode === 229`).
4. Pause polling/WebSocket heartbeats on `document.hidden` (`visibilitychange`).
5. Use native `<dialog>` (`showModal()`) with `Escape` handling and focus restoration.
6. Keep DOM pure (`createElement` + `textContent`), strict CSP (`script-src 'self'`), and `Cache-Control: no-store` for API JSON (never SW-cache live KPIs).

## Verification
`node harness/gates/06_browser_modern.mjs`
