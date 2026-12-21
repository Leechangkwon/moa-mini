/**
 * MOA-Mini Smart Data Finder & Deterministic Table Assembler Controller.
 * Strict CSP & Pure DOM only (createElement + textContent, zero raw HTML sinks or inline styles).
 */

import { isImeComposing, openNativeDialog, setBusy } from "./shell.js";

function clearNode(el) {
  while (el && el.firstChild) {
    el.removeChild(el.firstChild);
  }
}

export function initSmartAssistant() {
  const drawer = document.getElementById("smart-assistant-drawer");
  if (!(drawer instanceof HTMLDialogElement)) return;

  const csrfToken = drawer.getAttribute("data-csrf") || "";
  const form = drawer.querySelector('[data-smart-form="true"]');
  const input = document.getElementById("smart-q-input");
  const submitBtn = drawer.querySelector('[data-smart-submit="true"]');
  const pipelineHost = drawer.querySelector('[data-smart-pipeline="true"]');
  const presetsHost = drawer.querySelector('[data-smart-presets="true"]');
  const resultsHost = drawer.querySelector('[data-smart-results="true"]');
  const feedbackHost = drawer.querySelector('[data-smart-feedback="true"]');
  const tabBtns = Array.from(drawer.querySelectorAll("[data-smart-tab]"));
  const saveBtns = Array.from(drawer.querySelectorAll("[data-smart-save]"));
  const appendSheetBtn = drawer.querySelector('[data-smart-save="append_sheet"]');
  const copyTsvBtn = drawer.querySelector('[data-smart-action="copy-tsv"]');
  const wideBtn = drawer.querySelector('[data-smart-action="toggle-wide"]');
  const normActiveBtn = drawer.querySelector('[data-smart-action="normalize-active-sheet"]');

  const ctx = {
    activeTab: "base",
    activeCandidateIdx: 0,
    payload: null,
    workbookNodeId: "",
    workbookParentId: "",
    workbookCanEdit: false,
    folderId: "",
  };

  const syncContextFromPage = () => {
    const wbTrigger = document.querySelector('[data-action="open-smart-workbook"]');
    if (wbTrigger) {
      ctx.workbookNodeId = wbTrigger.getAttribute("data-node-id") || "";
      ctx.workbookParentId = wbTrigger.getAttribute("data-parent-id") || "";
      ctx.workbookCanEdit = wbTrigger.getAttribute("data-can-edit") === "1";
    } else {
      ctx.workbookNodeId = "";
      ctx.workbookParentId = "";
      ctx.workbookCanEdit = false;
    }
    if (normActiveBtn instanceof HTMLElement) {
      normActiveBtn.hidden = !ctx.workbookNodeId;
    }
    if (appendSheetBtn instanceof HTMLButtonElement) {
      appendSheetBtn.hidden = !(ctx.workbookNodeId && ctx.workbookCanEdit);
    }
  };

  const setFeedback = (msg, linkUrl = "", linkLabel = "") => {
    if (!feedbackHost) return;
    clearNode(feedbackHost);
    if (!msg) {
      feedbackHost.hidden = true;
      return;
    }
    feedbackHost.hidden = false;
    const span = document.createElement("span");
    span.className = "smart-feedback-msg";
    span.textContent = msg;
    feedbackHost.appendChild(span);
    if (linkUrl) {
      const a = document.createElement("a");
      a.className = "btn btn--compact btn--gold";
      a.href = linkUrl;
      a.textContent = linkLabel || "바로 열기 →";
      feedbackHost.appendChild(a);
    }
  };

  const getSelectedCandidate = () => {
    if (!ctx.payload) return null;
    const cands = Array.isArray(ctx.payload.candidate_tables) ? ctx.payload.candidate_tables : [];
    if (cands.length > 0) {
      const idx = Math.max(0, Math.min(ctx.activeCandidateIdx, cands.length - 1));
      return cands[idx];
    }
    return null;
  };

  const getActiveTable = () => {
    if (!ctx.payload) return null;
    const cand = getSelectedCandidate();
    const baseSrc = cand ? cand.base_table : ctx.payload.base_table;
    const pivotSrc = cand ? cand.pivot_table : ctx.payload.pivot_table;
    if (ctx.activeTab === "pivot" && pivotSrc && (pivotSrc.rows || []).length > 0) {
      return pivotSrc;
    }
    if (baseSrc && (baseSrc.columns || []).length > 0) {
      return baseSrc;
    }
    return null;
  };

  const syncSaveButtons = () => {
    const p = ctx.payload;
    const tbl = getActiveTable();
    const hasTable = Boolean(tbl && Array.isArray(tbl.rows) && tbl.rows.length > 0);
    const hasBrief = Boolean(p && p.briefing_markdown);
    for (const btn of saveBtns) {
      if (!(btn instanceof HTMLButtonElement)) continue;
      const mode = btn.getAttribute("data-smart-save");
      if (mode === "new_workbook") {
        btn.disabled = !hasTable;
      } else if (mode === "append_sheet") {
        btn.disabled = !(hasTable && ctx.workbookNodeId && ctx.workbookCanEdit);
      } else if (mode === "new_briefing_md") {
        btn.disabled = !hasBrief;
      }
    }
    if (copyTsvBtn instanceof HTMLButtonElement) {
      copyTsvBtn.disabled = !hasTable;
    }
  };

  const renderTableBlock = (tableObj) => {
    const wrap = document.createElement("div");
    wrap.className = "smart-table-card";

    const head = document.createElement("div");
    head.className = "smart-table-card__head";
    const title = document.createElement("strong");
    title.textContent = tableObj.title || "정제 결과 표";
    const meta = document.createElement("span");
    meta.className = "status-meta";
    meta.textContent = `${(tableObj.rows || []).length}행 · ${(tableObj.columns || []).length}열`;
    head.appendChild(title);
    head.appendChild(meta);
    wrap.appendChild(head);

    if (!tableObj.columns || tableObj.columns.length === 0 || !tableObj.rows || tableObj.rows.length === 0) {
      const empty = document.createElement("div");
      empty.className = "smart-empty-state";
      empty.textContent = "정형 표 행이 매칭되지 않았습니다. '문서 · PDF 발췌' 또는 '식별된 출처' 탭을 확인하세요.";
      wrap.appendChild(empty);
      return wrap;
    }

    const scroll = document.createElement("div");
    scroll.className = "table-wrap";
    const table = document.createElement("table");
    table.className = "ir-table";

    const thead = document.createElement("thead");
    const htr = document.createElement("tr");
    for (const colName of tableObj.columns) {
      const th = document.createElement("th");
      th.textContent = String(colName || "");
      htr.appendChild(th);
    }
    thead.appendChild(htr);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    const rowUrls = Array.isArray(tableObj.row_urls) ? tableObj.row_urls : [];
    const lastColIdx = tableObj.columns.length - 1;
    const titleColIdx = tableObj.columns.findIndex((colName) => /(자료|보고서명|파일명|문서명|제목)/.test(String(colName || "")));
    for (let rIdx = 0; rIdx < tableObj.rows.length; rIdx += 1) {
      const row = tableObj.rows[rIdx];
      const rUrl = typeof rowUrls[rIdx] === "string" ? rowUrls[rIdx] : "";
      const tr = document.createElement("tr");
      for (let c = 0; c < tableObj.columns.length; c += 1) {
        const td = document.createElement("td");
        const fullTxt = row[c] !== undefined ? String(row[c]) : "";
        if (c === lastColIdx && rUrl.startsWith("/")) {
          const link = document.createElement("a");
          link.className = "btn btn--quiet btn--compact";
          link.href = rUrl;
          link.textContent = fullTxt.length > 28 ? "원본 열기 →" : (fullTxt || "열기 →");
          link.title = fullTxt;
          td.appendChild(link);
        } else if (c === titleColIdx && c !== lastColIdx && rUrl.startsWith("/")) {
          const titleLink = document.createElement("a");
          titleLink.className = "dir-title-link";
          titleLink.href = rUrl;
          titleLink.textContent = fullTxt.length > 68 ? fullTxt.slice(0, 66) + "…" : fullTxt;
          titleLink.title = fullTxt;
          td.appendChild(titleLink);
        } else if (fullTxt.length > 68) {
          td.textContent = fullTxt.slice(0, 66) + "…";
          td.title = fullTxt;
        } else {
          td.textContent = fullTxt;
        }
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    if (Array.isArray(tableObj.sum_row) && tableObj.sum_row.length > 0) {
      const str = document.createElement("tr");
      str.className = "smart-sum-row";
      for (let c = 0; c < tableObj.columns.length; c += 1) {
        const td = document.createElement("td");
        td.textContent = tableObj.sum_row[c] !== undefined ? String(tableObj.sum_row[c]) : "";
        str.appendChild(td);
      }
      tbody.appendChild(str);
    }
    table.appendChild(tbody);
    scroll.appendChild(table);
    wrap.appendChild(scroll);
    return wrap;
  };

  const renderResults = () => {
    if (!resultsHost || !pipelineHost) return;
    clearNode(pipelineHost);
    clearNode(resultsHost);

    const p = ctx.payload;
    if (presetsHost instanceof HTMLElement) {
      presetsHost.hidden = Boolean(p);
    }
    if (!p) {
      const empty = document.createElement("div");
      empty.className = "smart-empty-state";
      empty.textContent = "검색어를 입력하거나 상단 추천 칩을 눌러 시작하세요.";
      resultsHost.appendChild(empty);
      syncSaveButtons();
      return;
    }

    // Compact collapsible 1-line pipeline summary
    const cand = getSelectedCandidate();
    const curBase = cand ? cand.base_table : p.base_table;
    const curPivot = cand ? cand.pivot_table : p.pivot_table;
    const details = document.createElement("details");
    details.className = "smart-pipeline-details";
    const summary = document.createElement("summary");
    summary.className = "smart-pipeline-summary";
    const baseCount = ((curBase && curBase.rows) || []).length;
    const pivotCount = ((curPivot && curPivot.rows) || []).length;
    const excerptCount = (p.excerpts || []).length;
    const sourceCount = (p.sources || []).length;
    summary.textContent = `⚡ ${p.elapsed_ms || 1}ms · GPU 0MB · 출처 ${sourceCount}건 · ${baseCount}행 정제 (단계 보기)`;
    details.appendChild(summary);
    const listWrap = document.createElement("div");
    listWrap.className = "smart-pipeline-list";
    for (const st of p.pipeline_steps || []) {
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = `${st.step}: ${st.detail}`;
      listWrap.appendChild(chip);
    }
    details.appendChild(listWrap);
    pipelineHost.appendChild(details);

    const tabLabels = {
      base: `정제 표 (${baseCount})`,
      pivot: `피벗 (${pivotCount})`,
      excerpts: `발췌 (${excerptCount})`,
      sources: `출처 (${sourceCount})`,
    };
    for (const btn of tabBtns) {
      const key = btn.getAttribute("data-smart-tab") || "";
      const isAct = key === ctx.activeTab;
      btn.setAttribute("aria-selected", isAct ? "true" : "false");
      btn.setAttribute("aria-pressed", isAct ? "true" : "false");
      if (tabLabels[key]) btn.textContent = tabLabels[key];
    }

    const renderCandidateBar = () => {
      const cands = Array.isArray(p.candidate_tables) ? p.candidate_tables : [];
      if (cands.length <= 1) return;
      const bar = document.createElement("div");
      bar.className = "smart-candidate-bar";
      bar.setAttribute("role", "tablist");
      bar.setAttribute("aria-label", "대체 표 선택");
      cands.forEach((cItem, idx) => {
        const cBtn = document.createElement("button");
        cBtn.type = "button";
        cBtn.className = "chip smart-candidate-chip";
        const isSel = idx === ctx.activeCandidateIdx;
        cBtn.setAttribute("aria-pressed", isSel ? "true" : "false");
        cBtn.textContent = `${idx + 1}. ${cItem.label || "표"}`;
        cBtn.addEventListener("click", () => {
          ctx.activeCandidateIdx = idx;
          renderResults();
        });
        bar.appendChild(cBtn);
      });
      resultsHost.appendChild(bar);
    };

    if (ctx.activeTab === "base") {
      renderCandidateBar();
      resultsHost.appendChild(renderTableBlock(curBase || {}));
    } else if (ctx.activeTab === "pivot") {
      renderCandidateBar();
      resultsHost.appendChild(renderTableBlock(curPivot || {}));
    } else if (ctx.activeTab === "excerpts") {
      const list = p.excerpts || [];
      if (list.length === 0) {
        const empty = document.createElement("div");
        empty.className = "smart-empty-state";
        empty.textContent = "일치하는 PDF·PPT·문서 발췌 문단이 없습니다.";
        resultsHost.appendChild(empty);
      } else {
        for (const ex of list) {
          const card = document.createElement("div");
          card.className = "smart-item-card";
          const top = document.createElement("div");
          top.className = "smart-item-card__head";
          const badge = document.createElement("span");
          badge.className = "badge";
          badge.textContent = ex.format_badge || "DOC";
          const title = document.createElement("strong");
          title.textContent = `${ex.title || ""} (${ex.location || ""})`;
          const link = document.createElement("a");
          link.className = "btn btn--quiet btn--compact";
          link.href = ex.open_url || "/market/drive";
          link.textContent = "원본 열기 →";
          top.appendChild(badge);
          top.appendChild(title);
          top.appendChild(link);
          const body = document.createElement("p");
          body.className = "smart-item-card__snippet";
          body.textContent = ex.snippet || "";
          card.appendChild(top);
          card.appendChild(body);
          resultsHost.appendChild(card);
        }
      }
    } else {
      const srcs = p.sources || [];
      if (srcs.length === 0) {
        const empty = document.createElement("div");
        empty.className = "smart-empty-state";
        empty.textContent = "식별된 원본 자료가 없습니다.";
        resultsHost.appendChild(empty);
      } else {
        for (const src of srcs) {
          const card = document.createElement("div");
          card.className = "smart-item-card";
          const top = document.createElement("div");
          top.className = "smart-item-card__head";
          const badge = document.createElement("span");
          badge.className = "badge";
          badge.textContent = src.format_badge || "FILE";
          const title = document.createElement("strong");
          title.textContent = `${src.file_name || ""} · ${src.location_label || ""}`;
          const link = document.createElement("a");
          link.className = "btn btn--quiet btn--compact";
          link.href = src.open_url || "/market/drive";
          link.textContent = "바로 열기 →";
          top.appendChild(badge);
          top.appendChild(title);
          top.appendChild(link);
          const meta = document.createElement("div");
          meta.className = "status-meta";
          meta.textContent = `일치 점수 ${src.score || 0} · ${(src.reasons || []).join(", ")}`;
          card.appendChild(top);
          card.appendChild(meta);
          resultsHost.appendChild(card);
        }
      }
      if (Array.isArray(p.companion_images) && p.companion_images.length > 0) {
        const imgHead = document.createElement("div");
        imgHead.className = "kpi-tile__label";
        imgHead.textContent = "연관 증빙 이미지";
        resultsHost.appendChild(imgHead);
        for (const im of p.companion_images) {
          const card = document.createElement("div");
          card.className = "smart-item-card";
          const row = document.createElement("div");
          row.className = "smart-item-card__head";
          const lbl = document.createElement("span");
          lbl.textContent = `${im.file_name} (${im.location})`;
          const a = document.createElement("a");
          a.className = "btn btn--quiet btn--compact";
          a.href = im.open_url;
          a.textContent = "열기 →";
          row.appendChild(lbl);
          row.appendChild(a);
          card.appendChild(row);
          resultsHost.appendChild(card);
        }
      }
    }
    syncSaveButtons();
  };

  const executeQuery = async (reqBody) => {
    if (!resultsHost || !pipelineHost) return;
    setFeedback("");
    clearNode(pipelineHost);
    clearNode(resultsHost);
    const loading = document.createElement("div");
    loading.className = "smart-empty-state";
    loading.textContent = "권한 검증 및 표·문서 블록을 분석하고 있습니다...";
    resultsHost.appendChild(loading);
    if (submitBtn instanceof HTMLButtonElement) setBusy(submitBtn, true);

    try {
      const resp = await fetch("/api/smart/query", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify(reqBody),
      });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.error || `HTTP_${resp.status}`);
      }
      ctx.payload = data;
      ctx.activeCandidateIdx = 0;
      ctx.activeTab =
        data.intent && data.intent.operation === "pivot_summary" && data.pivot_table && (data.pivot_table.rows || []).length > 0
          ? "pivot"
          : (data.base_table && (data.base_table.rows || []).length > 0 ? "base" : "excerpts");
      renderResults();
    } catch (err) {
      clearNode(resultsHost);
      const errBox = document.createElement("div");
      errBox.className = "alert alert--danger";
      errBox.textContent = `조회 오류: ${err instanceof Error ? err.message : "요청 실패"}`;
      resultsHost.appendChild(errBox);
    } finally {
      if (submitBtn instanceof HTMLButtonElement) setBusy(submitBtn, false);
    }
  };

  const openDrawer = (triggerEl = null, initialQuery = "") => {
    syncContextFromPage();
    openNativeDialog(drawer, triggerEl || document.activeElement);
    if (input instanceof HTMLInputElement) {
      if (initialQuery) {
        input.value = initialQuery;
      }
      input.focus();
    }
    if (initialQuery) {
      executeQuery({ mode: "search", query: initialQuery });
    }
  };

  // Location A: Global header button + Ctrl+K
  for (const btn of document.querySelectorAll('[data-action="open-smart-assistant"]')) {
    btn.addEventListener("click", () => openDrawer(btn));
  }
  document.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
      ev.preventDefault();
      openDrawer(document.activeElement);
    }
  });

  // Location B: Market / Drive search bar trigger
  for (const btn of document.querySelectorAll('[data-action="open-smart-from-search"]')) {
    btn.addEventListener("click", () => {
      const srcId = btn.getAttribute("data-source-input") || "";
      ctx.folderId = btn.getAttribute("data-folder-id") || "";
      const srcInput = srcId ? document.getElementById(srcId) : null;
      const q = srcInput instanceof HTMLInputElement ? srcInput.value.trim() : "";
      openDrawer(btn, q);
    });
  }

  // Location C: Workbook topbar inline trigger
  for (const btn of document.querySelectorAll('[data-action="open-smart-workbook"]')) {
    btn.addEventListener("click", () => {
      const parentMenu = btn.closest('details[data-popover-menu="true"]');
      if (parentMenu instanceof HTMLDetailsElement) parentMenu.open = false;
      syncContextFromPage();
      const wbRoot = document.querySelector('[data-wb-editor="true"]');
      const sIdx = wbRoot ? Number(wbRoot.getAttribute("data-active-sheet-idx") || "0") : 0;
      openDrawer(btn);
      if (ctx.workbookNodeId) {
        executeQuery({
          mode: "normalize_sheet",
          node_id: ctx.workbookNodeId,
          sheet_idx: Number.isFinite(sIdx) ? sIdx : 0,
        });
      }
    });
  }

  if (normActiveBtn) {
    normActiveBtn.addEventListener("click", () => {
      syncContextFromPage();
      if (!ctx.workbookNodeId) return;
      const wbRoot = document.querySelector('[data-wb-editor="true"]');
      const sIdx = wbRoot ? Number(wbRoot.getAttribute("data-active-sheet-idx") || "0") : 0;
      executeQuery({
        mode: "normalize_sheet",
        node_id: ctx.workbookNodeId,
        sheet_idx: Number.isFinite(sIdx) ? sIdx : 0,
      });
    });
  }

  if (form instanceof HTMLFormElement && input instanceof HTMLInputElement) {
    input.addEventListener("input", () => {
      if (input.value.trim() === "" && presetsHost instanceof HTMLElement) {
        presetsHost.hidden = false;
      }
    });
    input.addEventListener("keydown", (ev) => {
      if (isImeComposing(ev)) return;
    });
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const q = input.value.trim();
      if (!q) return;
      executeQuery({ mode: "search", query: q });
    });
  }

  for (const chip of drawer.querySelectorAll("[data-smart-preset]")) {
    chip.addEventListener("click", () => {
      const q = chip.getAttribute("data-smart-preset") || "";
      if (input instanceof HTMLInputElement) input.value = q;
      if (q) executeQuery({ mode: "search", query: q });
    });
  }

  for (const tb of tabBtns) {
    tb.addEventListener("click", () => {
      ctx.activeTab = tb.getAttribute("data-smart-tab") || "base";
      renderResults();
    });
  }

  if (wideBtn) {
    wideBtn.addEventListener("click", () => {
      const nextWide = !drawer.classList.contains("smart-drawer--wide");
      drawer.classList.toggle("smart-drawer--wide", nextWide);
      wideBtn.setAttribute("aria-pressed", nextWide ? "true" : "false");
      wideBtn.textContent = nextWide ? "⤡ 기본 폭" : "⤢ 넓게";
    });
  }

  if (copyTsvBtn) {
    copyTsvBtn.addEventListener("click", async () => {
      const tbl = getActiveTable();
      if (!tbl) return;
      const lines = [(tbl.columns || []).join("\t")];
      for (const r of tbl.rows || []) {
        lines.push(r.join("\t"));
      }
      if (Array.isArray(tbl.sum_row) && tbl.sum_row.length > 0) {
        lines.push(tbl.sum_row.join("\t"));
      }
      try {
        await navigator.clipboard.writeText(lines.join("\n"));
        setFeedback("표가 클립보드에 복사되었습니다 (엑셀/보고서 붙여넣기 가능)");
      } catch {
        setFeedback("클립보드 권한이 제한되어 복사에 실패했습니다.");
      }
    });
  }

  for (const sBtn of saveBtns) {
    sBtn.addEventListener("click", async () => {
      if (!(sBtn instanceof HTMLButtonElement) || !ctx.payload) return;
      const mode = sBtn.getAttribute("data-smart-save") || "";
      const activeTbl = getActiveTable();
      const rawTitle = (ctx.payload.query || "스마트_정리").slice(0, 48);
      setBusy(sBtn, true);
      setFeedback("저장 중...");
      try {
        const resp = await fetch("/api/smart/save", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": csrfToken,
          },
          body: JSON.stringify({
            save_mode: mode,
            title: rawTitle,
            table: activeTbl,
            briefing_markdown: ctx.payload.briefing_markdown || "",
            target_node_id: ctx.workbookNodeId || "",
            parent_id: ctx.workbookParentId || ctx.folderId || "",
          }),
        });
        const res = await resp.json();
        if (!resp.ok) {
          throw new Error(res.error || `HTTP_${resp.status}`);
        }
        if (mode === "append_sheet" && res.sheet) {
          window.dispatchEvent(new CustomEvent("moa:smart-append-sheet", { detail: { sheet: res.sheet, version: res.current_version } }));
          setFeedback(`현재 엑셀에 [${res.sheet_name}] 시트가 추가되었습니다.`);
        } else {
          setFeedback(`저장 완료 (${res.name || "새 문서"})`, res.open_url || "", "바로 열기 →");
        }
      } catch (err) {
        setFeedback(`저장 실패: ${err instanceof Error ? err.message : "오류"}`);
      } finally {
        setBusy(sBtn, false);
      }
    });
  }
}
