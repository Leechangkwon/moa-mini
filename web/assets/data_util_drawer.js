/**
 * MOA-Mini Workbench Data Utilization, Quick Peek, Sibling Switcher & Pin Controller.
 * Strict CSP & Pure DOM only (createElement + textContent).
 */

import { isImeComposing, openNativeDialog, setBusy } from "./shell.js";

function clearNode(el) {
  while (el && el.firstChild) {
    el.removeChild(el.firstChild);
  }
}

function colLetter(colIdx) {
  let out = "";
  let n = colIdx + 1;
  while (n > 0) {
    const rem = (n - 1) % 26;
    out = String.fromCharCode(65 + rem) + out;
    n = Math.floor((n - 1) / 26);
  }
  return out;
}

function parseNumericCell(raw) {
  if (raw === null || raw === undefined) return null;
  const s = String(raw).trim();
  if (!s || s === "-") return null;
  const clean = (s.startsWith("₩") ? s.slice(1) : s).replaceAll(",", "");
  if (clean.endsWith("%")) {
    const p = Number(clean.slice(0, -1));
    return Number.isFinite(p) ? p / 100 : null;
  }
  const n = Number(clean);
  return clean !== "" && Number.isFinite(n) ? n : null;
}

function formatSliceAsTsv(rows, bounds) {
  const lines = [];
  for (let r = bounds.minR; r <= bounds.maxR; r += 1) {
    const cols = [];
    for (let c = bounds.minC; c <= bounds.maxC; c += 1) {
      cols.push(rows[r] && rows[r][c] !== undefined ? String(rows[r][c]) : "");
    }
    lines.push(cols.join("\t"));
  }
  return lines.join("\n");
}

function formatSliceAsMarkdown(rows, bounds) {
  const lines = [];
  const colCount = bounds.maxC - bounds.minC + 1;
  for (let r = bounds.minR; r <= bounds.maxR; r += 1) {
    const cols = [];
    for (let c = bounds.minC; c <= bounds.maxC; c += 1) {
      const val = rows[r] && rows[r][c] !== undefined ? String(rows[r][c]) : "";
      cols.push(val.replaceAll("\n", " ").replaceAll("|", "·"));
    }
    lines.push("| " + cols.join(" | ") + " |");
    if (r === bounds.minR) {
      lines.push("| " + new Array(colCount).fill("---").join(" | ") + " |");
    }
  }
  return lines.join("\n");
}

function formatSliceAsJson(rows, bounds) {
  const hdrRow = rows[bounds.minR] || [];
  const headers = [];
  for (let c = bounds.minC; c <= bounds.maxC; c += 1) {
    const h = String(hdrRow[c] || "").trim();
    headers.push(h || `col_${c + 1}`);
  }
  const items = [];
  const startR = bounds.maxR > bounds.minR ? bounds.minR + 1 : bounds.minR;
  for (let r = startR; r <= bounds.maxR; r += 1) {
    const obj = {};
    for (let idx = 0; idx < headers.length; idx += 1) {
      const c = bounds.minC + idx;
      obj[headers[idx]] = rows[r] && rows[r][c] !== undefined ? String(rows[r][c]) : "";
    }
    items.push(obj);
  }
  return JSON.stringify(items, null, 2);
}

function steppedWidthClass(ratio) {
  const clamped = Math.max(0, Math.min(1, Number.isFinite(ratio) ? ratio : 0));
  const pct = Math.round((clamped * 100) / 5) * 5;
  return `util-bar-w-${pct}`;
}

export function initWorkbenchUtilities() {
  // 1. Toggle collapsible sibling file switcher & data utilization inspector inside 100dvh editor
  const filesBtns = Array.from(document.querySelectorAll('[data-action="toggle-editor-files"]'));
  const filesRail = document.querySelector('[data-editor-files-rail="true"]');
  if (filesBtns.length > 0 && filesRail) {
    for (const filesBtn of filesBtns) {
      filesBtn.addEventListener("click", () => {
        const parentMenu = filesBtn.closest('details[data-popover-menu="true"]');
        if (parentMenu instanceof HTMLDetailsElement) parentMenu.open = false;
        const nextHidden = !filesRail.hidden;
        filesRail.hidden = nextHidden;
        for (const b of filesBtns) {
          b.setAttribute("aria-pressed", nextHidden ? "false" : "true");
        }
      });
    }
  }

  const utilBtns = Array.from(document.querySelectorAll('[data-action="toggle-data-util"]'));
  const utilRail = document.querySelector('[data-data-util-rail="true"]');
  if (utilBtns.length > 0 && utilRail) {
    for (const utilBtn of utilBtns) {
      utilBtn.addEventListener("click", () => {
        const parentMenu = utilBtn.closest('details[data-popover-menu="true"]');
        if (parentMenu instanceof HTMLDetailsElement) parentMenu.open = false;
        const nextHidden = !utilRail.hidden;
        utilRail.hidden = nextHidden;
        for (const b of utilBtns) {
          b.setAttribute("aria-pressed", nextHidden ? "false" : "true");
        }
      });
    }
  }

  // 2. Document side-by-side live split editor toggle
  const splitBtn = document.querySelector('[data-action="toggle-doc-split"]');
  const splitHost = document.querySelector('[data-doc-split-host="true"]');
  if (splitBtn && splitHost) {
    splitBtn.addEventListener("click", () => {
      const readPanel = splitHost.querySelector('[data-tab-panel="doc-read"]');
      const editPanel = splitHost.querySelector('[data-tab-panel="doc-edit"]');
      const active = !splitHost.classList.contains("doc-split-active");
      splitHost.classList.toggle("doc-split-active", active);
      splitBtn.setAttribute("aria-pressed", active ? "true" : "false");
      if (active) {
        if (readPanel) readPanel.hidden = false;
        if (editPanel) editPanel.hidden = false;
      } else if (readPanel && editPanel) {
        readPanel.hidden = false;
        editPanel.hidden = true;
      }
    });
  }

  // 3. Pin / Unpin toggle inside editor topbar
  for (const pinBtn of document.querySelectorAll("[data-drive-pin]")) {
    pinBtn.addEventListener("click", async () => {
      const nid = pinBtn.getAttribute("data-drive-pin") || "";
      const csrf = pinBtn.getAttribute("data-csrf") || "";
      if (!nid) return;
      setBusy(pinBtn, true);
      try {
        const res = await fetch(`/market/drive/${encodeURIComponent(nid)}/pin`, {
          method: "POST",
          headers: {
            Accept: "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
          },
          body: new URLSearchParams({ csrf_token: csrf }),
        });
        if (res.ok) {
          const data = await res.json();
          const pinned = Boolean(data && data.pinned);
          for (const matchingBtn of document.querySelectorAll(`[data-drive-pin="${nid}"]`)) {
            matchingBtn.setAttribute("aria-pressed", pinned ? "true" : "false");
            matchingBtn.textContent = pinned ? "★ 고정됨" : "☆ 고정";
          }
        }
      } catch {
        /* ignore network errors */
      } finally {
        setBusy(pinBtn, false);
      }
    });
  }

  // 4. Quick Peek Drawer on /market/drive
  const peekDlg = document.getElementById("drive-peek-drawer");
  const peekTitle = peekDlg ? peekDlg.querySelector('[data-peek-title="true"]') : null;
  const peekBody = peekDlg ? peekDlg.querySelector('[data-peek-body="true"]') : null;

  if (peekDlg && peekBody) {
    for (const btn of document.querySelectorAll("[data-peek-node]")) {
      btn.addEventListener("click", async (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const nid = btn.getAttribute("data-peek-node") || "";
        if (!nid) return;
        clearNode(peekBody);
        const loadingP = document.createElement("p");
        loadingP.className = "status-meta";
        loadingP.textContent = "미리보기를 불러오는 중...";
        peekBody.appendChild(loadingP);
        if (peekTitle) peekTitle.textContent = "빠른 미리보기";
        openNativeDialog(peekDlg, btn);

        try {
          const res = await fetch(`/api/drive/${encodeURIComponent(nid)}/peek`, {
            headers: { Accept: "application/json" },
          });
          clearNode(peekBody);
          if (!res.ok) {
            const errP = document.createElement("p");
            errP.className = "alert alert--danger";
            errP.textContent = "미리보기를 불러오지 못했습니다 (" + String(res.status) + ").";
            peekBody.appendChild(errP);
            return;
          }
          const data = await res.json();
          if (peekTitle) peekTitle.textContent = String(data.name || "미리보기");

          const metaDiv = document.createElement("div");
          metaDiv.className = "status-meta";
          metaDiv.textContent = `${data.summary || ""} · v${data.current_version || 1} · 소유자 ${data.owner_user_id || ""}`;
          peekBody.appendChild(metaDiv);

          if (Array.isArray(data.sheet_names) && data.sheet_names.length > 0) {
            const chipRow = document.createElement("div");
            chipRow.className = "ds-tag-row";
            for (const sn of data.sheet_names.slice(0, 14)) {
              const sp = document.createElement("span");
              sp.className = "chip";
              sp.textContent = String(sn);
              chipRow.appendChild(sp);
            }
            peekBody.appendChild(chipRow);
          }

          if (Array.isArray(data.preview_rows) && data.preview_rows.length > 0) {
            const wrap = document.createElement("div");
            wrap.className = "peek-table-wrap";
            const tbl = document.createElement("table");
            tbl.className = "ir-table";
            const tb = document.createElement("tbody");
            for (const rowVals of data.preview_rows) {
              const tr = document.createElement("tr");
              for (const cellVal of rowVals) {
                const td = document.createElement("td");
                td.textContent = String(cellVal || "");
                tr.appendChild(td);
              }
              tb.appendChild(tr);
            }
            tbl.appendChild(tb);
            wrap.appendChild(tbl);
            peekBody.appendChild(wrap);
          } else if (data.preview_text) {
            const pre = document.createElement("pre");
            pre.className = "peek-pre";
            pre.textContent = String(data.preview_text);
            peekBody.appendChild(pre);
          }

          const actRow = document.createElement("div");
          actRow.className = "row";
          const openLink = document.createElement("a");
          openLink.className = "btn btn--primary";
          openLink.href = String(data.open_href || `/market/drive/${nid}`);
          openLink.textContent = "전체 편집기 · 뷰어로 열기";
          const dlLink = document.createElement("a");
          dlLink.className = "btn";
          dlLink.href = String(data.raw_href || `/market/drive/${nid}/raw?download=1`);
          dlLink.textContent = "원본 다운로드";
          actRow.appendChild(openLink);
          actRow.appendChild(dlLink);
          peekBody.appendChild(actRow);
        } catch {
          clearNode(peekBody);
          const errP = document.createElement("p");
          errP.className = "alert alert--danger";
          errP.textContent = "네트워크 오류로 미리보기를 불러오지 못했습니다.";
          peekBody.appendChild(errP);
        }
      });
    }
  }

  // 5. Data Utilization Panel inside Workbook Editor
  if (utilRail) {
    const rangeEl = utilRail.querySelector('[data-util-range="true"]');
    const statsEl = utilRail.querySelector('[data-util-stats="true"]');
    const barsEl = utilRail.querySelector('[data-util-bars="true"]');
    const copyStatusEl = utilRail.querySelector('[data-util-copy-status="true"]');
    const promoteForm = utilRail.querySelector('[data-util-promote-form="true"]');
    const promoteSheetIdx = utilRail.querySelector('[data-util-promote-sheet-idx="true"]');
    const promoteStatus = utilRail.querySelector('[data-util-promote-status="true"]');

    let lastSelection = null;

    document.addEventListener("moa:wb-selection", (ev) => {
      const d = ev && ev.detail ? ev.detail : null;
      if (!d || !Array.isArray(d.rows)) return;
      lastSelection = d;
      if (promoteSheetIdx instanceof HTMLInputElement) {
        promoteSheetIdx.value = String(d.sheetIdx || 0);
      }

      const rowSpan = d.maxR - d.minR + 1;
      const colSpan = d.maxC - d.minC + 1;
      const refLbl =
        d.minR === d.maxR && d.minC === d.maxC
          ? `${colLetter(d.minC)}${d.minR + 1}`
          : `${colLetter(d.minC)}${d.minR + 1}:${colLetter(d.maxC)}${d.maxR + 1}`;
      if (rangeEl) {
        rangeEl.textContent = `선택: ${d.sheetName || "Sheet"} · ${refLbl} (${rowSpan}행 × ${colSpan}열)`;
      }

      const nums = [];
      const barEntries = [];
      for (let r = d.minR; r <= d.maxR; r += 1) {
        let rowNum = null;
        for (let c = d.minC; c <= d.maxC; c += 1) {
          const v = parseNumericCell(d.rows[r] ? d.rows[r][c] : "");
          if (v !== null) {
            nums.push(v);
            if (rowNum === null) rowNum = v;
          }
        }
        if (rowNum !== null && barEntries.length < 8) {
          const lblCell = d.rows[r] ? String(d.rows[r][d.minC] || `${r + 1}행`).trim() : `${r + 1}행`;
          barEntries.push({ label: lblCell || `${r + 1}행`, val: rowNum });
        }
      }

      if (statsEl) {
        if (nums.length === 0) {
          statsEl.textContent = "선택 범위에 숫자 셀이 없습니다.";
        } else {
          const sorted = [...nums].sort((a, b) => a - b);
          const sum = nums.reduce((acc, x) => acc + x, 0);
          const avg = sum / nums.length;
          const mid = sorted.length % 2 === 1
            ? sorted[(sorted.length - 1) / 2]
            : (sorted[sorted.length / 2 - 1] + sorted[sorted.length / 2]) / 2;
          const fmt = (n) => (Number.isFinite(n) ? Number(n.toFixed(2)).toLocaleString("ko-KR") : "0");
          statsEl.textContent =
            `합계 ${fmt(sum)} · 평균 ${fmt(avg)} · 중앙 ${fmt(mid)} · 최소 ${fmt(sorted[0])} · 최대 ${fmt(sorted[sorted.length - 1])} (${nums.length}개)`;
        }
      }

      if (barsEl) {
        clearNode(barsEl);
        if (barEntries.length > 0) {
          const maxAbs = Math.max(...barEntries.map((e) => Math.abs(e.val)), 1);
          for (const ent of barEntries) {
            const row = document.createElement("div");
            row.className = "util-bar-row";
            const lbl = document.createElement("span");
            lbl.className = "util-bar-lbl";
            lbl.textContent = ent.label;
            const track = document.createElement("div");
            track.className = "util-bar-track";
            const fill = document.createElement("div");
            fill.className = "util-bar-fill " + steppedWidthClass(Math.abs(ent.val) / maxAbs);
            track.appendChild(fill);
            row.appendChild(lbl);
            row.appendChild(track);
            barsEl.appendChild(row);
          }
        } else {
          const emptyHint = document.createElement("div");
          emptyHint.className = "wb-util-empty";
          emptyHint.textContent = "숫자 범위를 드래그하면 행별 막대 비교가 표시됩니다.";
          barsEl.appendChild(emptyHint);
        }
      }
    });

    for (const cbtn of utilRail.querySelectorAll("[data-util-copy]")) {
      cbtn.addEventListener("click", async () => {
        if (!lastSelection) return;
        const fmt = cbtn.getAttribute("data-util-copy") || "tsv";
        let payload = "";
        if (fmt === "md") {
          payload = formatSliceAsMarkdown(lastSelection.rows, lastSelection);
        } else if (fmt === "json") {
          payload = formatSliceAsJson(lastSelection.rows, lastSelection);
        } else {
          payload = formatSliceAsTsv(lastSelection.rows, lastSelection);
        }
        try {
          if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            await navigator.clipboard.writeText(payload);
            if (copyStatusEl) copyStatusEl.textContent = `✅ ${fmt.toUpperCase()} 형식으로 복사되었습니다.`;
          } else if (copyStatusEl) {
            copyStatusEl.textContent = "브라우저 클립보드 권한을 확인해 주세요.";
          }
        } catch {
          if (copyStatusEl) copyStatusEl.textContent = "복사 중 오류가 발생했습니다.";
        }
      });
    }

    if (promoteForm) {
      promoteForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (isImeComposing(ev)) return;
        const subBtn = promoteForm.querySelector('button[type="submit"]');
        setBusy(subBtn, true);
        if (promoteStatus) promoteStatus.textContent = "데이터 마켓 테이블로 발행 중...";
        try {
          const res = await fetch(promoteForm.action, {
            method: "POST",
            headers: {
              Accept: "application/json",
              "Content-Type": "application/x-www-form-urlencoded",
            },
            body: new URLSearchParams(new FormData(promoteForm)),
          });
          const data = await res.json();
          if (res.ok && data && data.ok) {
            if (promoteStatus) {
              clearNode(promoteStatus);
              const link = document.createElement("a");
              link.href = String(data.redirect || `/market/${data.dataset_id}`);
              link.className = "btn btn--compact";
              link.textContent = "✅ 발행 완료 · 마켓 테이블 열기 →";
              promoteStatus.appendChild(link);
            }
          } else if (promoteStatus) {
            promoteStatus.textContent = "발행 실패: " + String((data && data.error) || res.status);
          }
        } catch {
          if (promoteStatus) promoteStatus.textContent = "발행 요청 중 네트워크 오류가 발생했습니다.";
        } finally {
          setBusy(subBtn, false);
        }
      });
    }
  }
}
