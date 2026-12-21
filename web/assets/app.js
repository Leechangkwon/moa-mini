/**
 * MOA-Mini Browser Controller (Strict CSP, pure DOM APIs only).
 */

import { isImeComposing, openNativeDialog, setBusy } from "./shell.js";
import { initWorkbenchUtilities } from "./data_util_drawer.js?v=3";
import { initSmartAssistant } from "./smart_assistant.js?v=7";

function readStorage(key, fallback) {
  try {
    return window.localStorage.getItem(key) || fallback;
  } catch {
    return fallback;
  }
}

function writeStorage(key, value) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* ignore private-mode storage errors */
  }
}

function applySavedDisplayPreferences() {
  const savedTheme = readStorage("moa_theme", "light");
  const savedContrast = readStorage("moa_contrast", "normal");
  document.documentElement.dataset.theme = savedTheme;
  document.documentElement.dataset.contrast = savedContrast;

  const themeBtn = document.querySelector('[data-action="toggle-theme"]');
  if (themeBtn) {
    themeBtn.setAttribute("aria-pressed", savedTheme === "dark" ? "true" : "false");
    themeBtn.textContent = savedTheme === "dark" ? "테마: TU 라이트로 전환" : "테마: MARTH 다크로 전환";
  }
  const contrastBtn = document.querySelector('[data-action="toggle-contrast"]');
  if (contrastBtn) {
    contrastBtn.setAttribute("aria-pressed", savedContrast === "high" ? "true" : "false");
  }
}

function finiteOrZero(value) {
  const num = Number(value);
  return Number.isFinite(num) ? num : 0;
}

function formatKrw(value) {
  const safe = finiteOrZero(value);
  return "₩" + Math.round(safe).toLocaleString("ko-KR");
}

function initReportTabs() {
  const tabs = Array.from(document.querySelectorAll("[data-tab-target]"));
  const panels = Array.from(document.querySelectorAll("[data-tab-panel]"));
  if (tabs.length === 0 || panels.length === 0) return;

  const activate = (target) => {
    for (const tab of tabs) {
      const isSelected = tab.getAttribute("data-tab-target") === target;
      tab.setAttribute("aria-selected", isSelected ? "true" : "false");
    }
    for (const panel of panels) {
      const name = panel.getAttribute("data-tab-panel");
      if (target === "all") {
        panel.hidden = name === "sim";
      } else {
        panel.hidden = name !== target;
      }
    }
  };

  for (const tab of tabs) {
    tab.addEventListener("click", () => {
      activate(tab.getAttribute("data-tab-target") || "all");
    });
  }
}

function initQuickFeedbackChips() {
  const tagSelect = document.getElementById("fb-tag");
  const noteArea = document.getElementById("fb-note");
  const chips = Array.from(document.querySelectorAll("[data-feedback-tag]"));
  if (!tagSelect || chips.length === 0) return;

  for (const chip of chips) {
    chip.addEventListener("click", () => {
      const chosen = chip.getAttribute("data-feedback-tag") || "narrative";
      tagSelect.value = chosen;
      for (const other of chips) {
        other.setAttribute("aria-pressed", other === chip ? "true" : "false");
      }
      if (noteArea) {
        noteArea.focus();
      }
    });
  }
}

function initWhatIfSimulator() {
  const simRoot = document.querySelector('[data-sim-root="true"]');
  if (!simRoot) return;

  const baseRev = Math.max(0, finiteOrZero(simRoot.getAttribute("data-base-rev") || "0"));
  const baseEbitda = finiteOrZero(simRoot.getAttribute("data-base-ebitda") || "0");
  const priceSlider = document.getElementById("sim-price");
  const consentSlider = document.getElementById("sim-consent");
  const costSlider = document.getElementById("sim-cost");

  const priceValEl = document.getElementById("sim-price-val");
  const consentValEl = document.getElementById("sim-consent-val");
  const costValEl = document.getElementById("sim-cost-val");
  const outRevEl = document.getElementById("sim-out-rev");
  const outEbitdaEl = document.getElementById("sim-out-ebitda");
  const outMarginEl = document.getElementById("sim-out-margin");

  if (!priceSlider || !consentSlider || !costSlider) return;

  const recompute = () => {
    const pricePct = finiteOrZero(priceSlider.value || "0");
    const consentPp = finiteOrZero(consentSlider.value || "0");
    const costCutPct = finiteOrZero(costSlider.value || "0");

    if (priceValEl) priceValEl.textContent = (pricePct >= 0 ? "+" : "") + pricePct + "%";
    if (consentValEl) consentValEl.textContent = (consentPp >= 0 ? "+" : "") + consentPp + "%p";
    if (costValEl) costValEl.textContent = "-" + costCutPct + "%";

    const revFactor = (1 + pricePct / 100) * (1 + (consentPp * 0.8) / 100);
    const projectedRev = Math.max(0, finiteOrZero(baseRev * revFactor));
    const baseDirectCost = Math.max(0, finiteOrZero((baseRev - baseEbitda) * 0.48));
    const costSavings = baseDirectCost * (costCutPct / 100);
    const revDelta = projectedRev - baseRev;
    const projectedEbitda = finiteOrZero(baseEbitda + revDelta * 0.58 + costSavings);
    const projectedMargin = projectedRev > 0 ? finiteOrZero((projectedEbitda * 100) / projectedRev) : 0;

    if (outRevEl) outRevEl.textContent = formatKrw(projectedRev);
    if (outEbitdaEl) outEbitdaEl.textContent = formatKrw(projectedEbitda);
    if (outMarginEl) outMarginEl.textContent = projectedMargin.toFixed(1) + "%";
  };

  for (const slider of [priceSlider, consentSlider, costSlider]) {
    slider.addEventListener("input", recompute);
  }
  recompute();
}

function initCopyButtons() {
  for (const btn of document.querySelectorAll("[data-copy-target]")) {
    btn.addEventListener("click", async () => {
      const targetId = btn.getAttribute("data-copy-target");
      if (!targetId) return;
      const targetEl = document.getElementById(targetId);
      if (!targetEl) return;
      const text = (targetEl.textContent || "").trim();
      const origLabel = btn.textContent;
      try {
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          await navigator.clipboard.writeText(text);
          btn.textContent = "복사 완료!";
          window.setTimeout(() => {
            btn.textContent = origLabel;
          }, 1800);
        }
      } catch {
        btn.textContent = "수동 복사 필요";
      }
    });
  }
}

function initPasswordToggles() {
  for (const btn of document.querySelectorAll("[data-toggle-pw]")) {
    btn.addEventListener("click", () => {
      const ids = (btn.getAttribute("data-toggle-pw") || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const targets = ids.map((id) => document.getElementById(id)).filter(Boolean);
      if (targets.length === 0) return;
      const show = targets[0].type === "password";
      for (const input of targets) {
        input.type = show ? "text" : "password";
      }
      btn.textContent = show ? "비밀번호 숨기기" : "비밀번호 보기";
      btn.setAttribute("aria-pressed", show ? "true" : "false");
    });
  }
}

function initAutoRedirect() {
  const link = document.querySelector('a[data-auto-redirect="true"]');
  if (link && link.href) {
    window.setTimeout(() => {
      window.location.assign(link.href);
    }, 120);
  }
}

function initConnectWizard() {
  const dlg = document.getElementById("connect-wizard-dialog");
  if (!dlg) return;

  const stepIndicators = Array.from(dlg.querySelectorAll(".wiz-step[data-step]"));
  const stepPanels = Array.from(dlg.querySelectorAll("[data-wiz-panel]"));
  const guidePanels = Array.from(dlg.querySelectorAll("[data-wiz-guide]"));
  const oauthForm = dlg.querySelector('[data-wiz-form="notion-oauth"]');
  const tokenForm = dlg.querySelector('[data-wiz-form="token"]');

  const provSelect = document.getElementById("uc-prov");
  const labelInput = document.getElementById("uc-label");
  const rootLabel = document.getElementById("uc-root-label");
  const rootInput = document.getElementById("uc-root");
  const rlabelInput = document.getElementById("uc-rlabel");
  const secretLabel = document.getElementById("uc-secret-label");
  const secretInput = document.getElementById("uc-secret");
  const maxWrap = dlg.querySelector('[data-wiz-max-wrap="true"]');
  const step3Title = document.getElementById("wiz-step3-title");

  const meta = {
    notion: {
      title: "3단계. Notion 개인 API 토큰 입력",
      labelPh: "예: 이창권 — 전략기획 Notion",
      rootLabel: "수집 시작 Notion 페이지·DB URL 또는 ID",
      rootPh: "Notion 페이지 URL 또는 32자리 ID 입력",
      rlabelPh: "예: 전략기획본부 루트",
      secretLabel: "Notion Internal Integration Token",
      secretPh: "ntn_... (비워두고 .zip 업로드 전용 저장도 가능)",
      showMax: true,
    },
    telegram: {
      title: "3단계. 텔레그램 Bot 정보 입력",
      labelPh: "예: 전략기획팀 단톡방 봇",
      rootLabel: "특정 채팅방 Chat ID (선택 — 비우면 봇 참여 전체방)",
      rootPh: "예: -1001987654321 (선택 입력)",
      rlabelPh: "예: TU 전략기획 본부방",
      secretLabel: "@BotFather 발급 Bot Token",
      secretPh: "123456789:AA...",
      showMax: false,
    },
    figma: {
      title: "3단계. Figma 연동 정보 입력",
      labelPh: "예: 비주얼실 Figma 팀",
      rootLabel: "Figma File / Project Key (선택)",
      rootPh: "Figma 파일 키 입력 (선택)",
      rlabelPh: "예: 제로네이트 디자인 시스템",
      secretLabel: "Figma Personal Access Token",
      secretPh: "figd_...",
      showMax: false,
    },
    daou: {
      title: "3단계. 다우오피스 연동 정보 입력",
      labelPh: "예: 운영지원실 다우오피스",
      rootLabel: "수집 게시판·메일함 코드 (선택)",
      rootPh: "게시판 또는 메일함 식별자 (선택)",
      rlabelPh: "예: 전사 공지·결재함",
      secretLabel: "다우오피스 API 키 또는 앱 토큰",
      secretPh: "발급된 API 토큰 입력",
      showMax: false,
    },
    jandi: {
      title: "3단계. 잔디 (JANDI) 연동 정보 입력",
      labelPh: "예: 강남점 운영 토픽",
      rootLabel: "토픽 ID (Topic ID)",
      rootPh: "예: topic_gangnam_ops",
      rlabelPh: "예: 강남점 운영방",
      secretLabel: "잔디 Incoming/Outgoing Webhook 토큰",
      secretPh: "잔디 웹훅 토큰 입력",
      showMax: false,
    },
    kakao: {
      title: "3단계. 카카오톡 채널 연동 정보 입력",
      labelPh: "예: 티유치과 비즈채널",
      rootLabel: "카카오 채널 ID (선택)",
      rootPh: "카카오 비즈니스 채널 ID",
      rlabelPh: "예: 강남점 예약·문의 채널",
      secretLabel: "카카오 비즈니스 채널 스킬 인증 키",
      secretPh: "REST API / 채널 키 입력",
      showMax: false,
    },
  };

  let currentProvider = "notion";
  let currentMethod = "oauth";

  const showStep = (stepNum) => {
    for (const st of stepIndicators) {
      const s = Number(st.getAttribute("data-step") || "1");
      st.setAttribute("data-state", s < stepNum ? "done" : s === stepNum ? "active" : "pending");
    }
    for (const panel of stepPanels) {
      const p = Number(panel.getAttribute("data-wiz-panel") || "1");
      panel.hidden = p !== stepNum;
    }
    if (stepNum === 2) {
      for (const g of guidePanels) {
        g.hidden = g.getAttribute("data-wiz-guide") !== currentProvider;
      }
    }
    if (stepNum === 3) {
      const useOAuth = currentProvider === "notion" && currentMethod === "oauth" && Boolean(oauthForm);
      if (oauthForm) oauthForm.hidden = !useOAuth;
      if (tokenForm) tokenForm.hidden = useOAuth;
      if (!useOAuth) {
        const cfg = meta[currentProvider] || meta.notion;
        if (provSelect) provSelect.value = currentProvider;
        if (step3Title) step3Title.textContent = cfg.title;
        if (labelInput) labelInput.placeholder = cfg.labelPh;
        if (rootLabel) rootLabel.textContent = cfg.rootLabel;
        if (rootInput) rootInput.placeholder = cfg.rootPh;
        if (rlabelInput) rlabelInput.placeholder = cfg.rlabelPh;
        if (secretLabel) secretLabel.textContent = cfg.secretLabel;
        if (secretInput) secretInput.placeholder = cfg.secretPh;
        if (maxWrap) maxWrap.hidden = !cfg.showMax;
      }
    }
  };

  for (const opener of document.querySelectorAll("[data-wizard-open]")) {
    opener.addEventListener("click", () => {
      const parentDlg = opener.closest("dialog");
      let focusTarget = opener;
      if (parentDlg && parentDlg.open && typeof parentDlg.close === "function") {
        const externalTrigger = parentDlg.id
          ? document.querySelector(`[data-dialog-open="${parentDlg.id}"]`)
          : null;
        if (externalTrigger instanceof HTMLElement) {
          focusTarget = externalTrigger;
        }
        parentDlg.close();
      }
      const prov = opener.getAttribute("data-wizard-provider");
      if (prov) {
        currentProvider = prov;
        currentMethod = prov === "notion" && oauthForm ? "oauth" : "token";
        showStep(2);
      } else {
        currentProvider = "notion";
        currentMethod = oauthForm ? "oauth" : "token";
        showStep(1);
      }
      openNativeDialog(dlg, focusTarget);
    });
  }

  for (const btn of dlg.querySelectorAll("[data-wiz-select-provider]")) {
    btn.addEventListener("click", () => {
      const prov = btn.getAttribute("data-wiz-select-provider") || "notion";
      currentProvider = prov;
      currentMethod = prov === "notion" && oauthForm ? "oauth" : "token";
      showStep(2);
    });
  }

  for (const btn of dlg.querySelectorAll("[data-wiz-method]")) {
    btn.addEventListener("click", () => {
      currentMethod = btn.getAttribute("data-wiz-method") || "token";
      showStep(3);
    });
  }

  for (const navBtn of dlg.querySelectorAll("[data-wiz-go]")) {
    navBtn.addEventListener("click", () => {
      const targetStep = Number(navBtn.getAttribute("data-wiz-go") || "1");
      if (targetStep === 3 && currentProvider !== "notion") {
        currentMethod = "token";
      }
      showStep(targetStep);
    });
  }
}

function initUserDirectoryFilter() {
  const searchInput = document.querySelector('[data-user-search="true"]');
  const filterBtns = Array.from(document.querySelectorAll("[data-user-filter]"));
  const rows = Array.from(document.querySelectorAll("[data-user-row]"));
  const countEl = document.querySelector('[data-user-count="true"]');
  if (rows.length === 0 || (!searchInput && filterBtns.length === 0)) return;

  let activeFilter = "all";

  const applyFilter = () => {
    const q = (searchInput ? searchInput.value : "").trim().toLowerCase();
    let visible = 0;
    for (const row of rows) {
      const hay = (row.getAttribute("data-search") || "").toLowerCase();
      const connCount = Number(row.getAttribute("data-conn-count") || "0");
      const attention = row.getAttribute("data-attention") === "1";

      let matchesFilter = true;
      if (activeFilter === "connected") matchesFilter = connCount > 0;
      else if (activeFilter === "unconnected") matchesFilter = connCount === 0;
      else if (activeFilter === "attention") matchesFilter = attention;

      const matchesSearch = !q || hay.includes(q);
      const show = matchesFilter && matchesSearch;
      row.hidden = !show;
      if (show) visible += 1;
    }
    if (countEl) {
      countEl.textContent = "표시 중 " + visible + "명 / 전체 " + rows.length + "명";
    }
    const listRoot = rows[0] ? rows[0].parentElement : null;
    if (listRoot) {
      let emptyEl = listRoot.querySelector("[data-user-empty='true']");
      if (visible === 0) {
        if (!emptyEl) {
          emptyEl = document.createElement("div");
          emptyEl.setAttribute("data-user-empty", "true");
          emptyEl.className = "alert";
          emptyEl.setAttribute("role", "status");
          emptyEl.textContent = "조건에 맞는 계정이 없습니다. 검색어나 필터를 변경해 주세요.";
          listRoot.appendChild(emptyEl);
        }
        emptyEl.hidden = false;
      } else if (emptyEl) {
        emptyEl.hidden = true;
      }
    }
  };

  if (searchInput) {
    searchInput.addEventListener("input", applyFilter);
  }
  for (const btn of filterBtns) {
    btn.addEventListener("click", () => {
      activeFilter = btn.getAttribute("data-user-filter") || "all";
      for (const other of filterBtns) {
        other.setAttribute("aria-pressed", other === btn ? "true" : "false");
      }
      applyFilter();
    });
  }
}

function initMarketTaxonomyControls() {
  const workspace = document.querySelector('[data-market-workspace="true"]');
  const rail = workspace ? workspace.querySelector(".market-workspace-rail") : null;
  const railToggle = document.querySelector('[data-action="toggle-market-sidebar"]');
  if (workspace && rail && railToggle) {
    const mobileMq = window.matchMedia("(max-width: 960px)");
    const hasActiveFilter = Boolean(rail.querySelector(".filter-box--active"));

    // Inject mobile drawer header (title + close button) and backdrop via pure DOM
    if (!rail.querySelector('[data-mobile-rail-head="true"]')) {
      const head = document.createElement("div");
      head.className = "mobile-rail-head";
      head.setAttribute("data-mobile-rail-head", "true");
      const titleSpan = document.createElement("strong");
      titleSpan.textContent = "검색 · 분류 · 메뉴";
      const closeBtn = document.createElement("button");
      closeBtn.type = "button";
      closeBtn.className = "btn btn--quiet";
      closeBtn.textContent = "✕ 닫기";
      closeBtn.addEventListener("click", () => setMobileRailOpen(false));
      head.appendChild(titleSpan);
      head.appendChild(closeBtn);
      rail.insertBefore(head, rail.firstChild);
    }

    let backdrop = workspace.querySelector('[data-mobile-rail-backdrop="true"]');
    if (!backdrop) {
      backdrop = document.createElement("div");
      backdrop.className = "market-rail-backdrop no-print";
      backdrop.setAttribute("data-mobile-rail-backdrop", "true");
      backdrop.addEventListener("click", () => setMobileRailOpen(false));
      workspace.appendChild(backdrop);
    }

    const syncToggleLabel = () => {
      if (mobileMq.matches) {
        const isOpen = workspace.dataset.mobileRail === "open";
        railToggle.setAttribute("aria-pressed", isOpen ? "true" : "false");
        railToggle.classList.toggle("btn--filter-on", hasActiveFilter);
        railToggle.classList.remove("btn--quiet");
        railToggle.textContent = hasActiveFilter ? "☰ 필터 · 메뉴 (적용중)" : "☰ 필터 · 메뉴";
      } else {
        const collapsed = workspace.classList.contains("market-workspace--collapsed");
        railToggle.setAttribute("aria-pressed", collapsed ? "true" : "false");
        railToggle.classList.add("btn--quiet");
        railToggle.classList.remove("btn--filter-on");
        railToggle.textContent = collapsed ? "▶ 사이드바 펼치기" : "◀ 사이드바 접기";
      }
    };

    function setMobileRailOpen(open) {
      if (open) {
        workspace.dataset.mobileRail = "open";
        document.body.classList.add("mobile-rail-lock");
      } else {
        delete workspace.dataset.mobileRail;
        document.body.classList.remove("mobile-rail-lock");
      }
      syncToggleLabel();
    }

    const applyDesktopCollapsed = (collapsed) => {
      workspace.classList.toggle("market-workspace--collapsed", collapsed);
      syncToggleLabel();
    };

    applyDesktopCollapsed(readStorage("moa_market_sidebar_collapsed", "0") === "1");
    if (typeof mobileMq.addEventListener === "function") {
      mobileMq.addEventListener("change", () => {
        if (!mobileMq.matches) {
          setMobileRailOpen(false);
        }
        syncToggleLabel();
      });
    }

    railToggle.addEventListener("click", () => {
      if (mobileMq.matches) {
        setMobileRailOpen(workspace.dataset.mobileRail !== "open");
      } else {
        const next = !workspace.classList.contains("market-workspace--collapsed");
        writeStorage("moa_market_sidebar_collapsed", next ? "1" : "0");
        applyDesktopCollapsed(next);
      }
    });

    window.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && workspace.dataset.mobileRail === "open") {
        setMobileRailOpen(false);
      }
    });
  }

  for (const dirRow of document.querySelectorAll("tr.market-dir-row[data-row-href]")) {
    dirRow.addEventListener("click", (ev) => {
      const target = ev.target;
      if (target && typeof target.closest === "function" && target.closest("a, button, input, select, form, label")) {
        return;
      }
      const href = dirRow.getAttribute("data-row-href");
      if (href) {
        window.location.assign(href);
      }
    });
  }

  const quickMarketInput = document.querySelector('[data-market-quick-filter="true"]');
  const dirRoot = document.querySelector('[data-market-dir-root="true"]');
  if (quickMarketInput && dirRoot) {
    const rows = Array.from(dirRoot.querySelectorAll("tr.market-dir-row[data-market-search]"));
    const groupHeaders = Array.from(dirRoot.querySelectorAll('tr[data-market-group-header="true"]'));
    const countSpan = document.querySelector('[data-market-visible-count="true"]');
    quickMarketInput.addEventListener("input", () => {
      const q = quickMarketInput.value.trim().toLowerCase();
      let visible = 0;
      for (const r of rows) {
        const hay = r.getAttribute("data-market-search") || "";
        const ok = !q || hay.includes(q);
        r.hidden = !ok;
        if (ok) visible += 1;
      }
      for (const gh of groupHeaders) {
        gh.hidden = Boolean(q);
      }
      if (countSpan) {
        countSpan.textContent = String(visible);
      }
      let emptyBanner = dirRoot.querySelector('[data-market-live-empty="true"]');
      if (visible === 0) {
        if (!emptyBanner) {
          emptyBanner = document.createElement("div");
          emptyBanner.setAttribute("data-market-live-empty", "true");
          emptyBanner.className = "alert";
          emptyBanner.setAttribute("role", "status");
          emptyBanner.textContent = "입력한 검색어와 일치하는 데이터셋 행이 없습니다.";
          dirRoot.appendChild(emptyBanner);
        }
        emptyBanner.hidden = false;
      } else if (emptyBanner) {
        emptyBanner.hidden = true;
      }
    });
  }

  const axisTabs = Array.from(document.querySelectorAll("[data-axis-tab]"));
  const axisPanels = Array.from(document.querySelectorAll("[data-axis-panel]"));
  if (axisTabs.length > 0 && axisPanels.length > 0) {
    for (const tab of axisTabs) {
      tab.addEventListener("click", () => {
        const chosen = tab.getAttribute("data-axis-tab") || "category";
        for (const t of axisTabs) {
          t.setAttribute("aria-selected", t === tab ? "true" : "false");
        }
        for (const panel of axisPanels) {
          panel.hidden = panel.getAttribute("data-axis-panel") !== chosen;
        }
      });
    }
  }

  const contractSel = document.querySelector('[data-contract-selector="true"]');
  const customBox = document.querySelector('[data-custom-ds-fields="true"]');
  if (contractSel && customBox) {
    const syncCustomFields = () => {
      const isCustom = contractSel.value === "custom_table";
      customBox.hidden = !isCustom;
      const titleInput = document.getElementById("col-title");
      if (titleInput) {
        titleInput.required = isCustom;
      }
    };
    contractSel.addEventListener("change", syncCustomFields);
    syncCustomFields();
  }
}

function initWikiReaderControls() {
  const splitBox = document.querySelector('[data-wiki-split="true"]');
  const proseBox = document.querySelector('[data-wiki-prose="true"]');
  const focusBtn = document.querySelector('[data-action="toggle-wiki-focus"]');
  const largeBtn = document.querySelector('[data-action="toggle-wiki-large"]');

  if (proseBox && largeBtn) {
    const applyLarge = (enabled) => {
      proseBox.classList.toggle("md-prose--large", enabled);
      largeBtn.setAttribute("aria-pressed", enabled ? "true" : "false");
      largeBtn.textContent = enabled ? "기본 글자" : "글자 크게";
    };
    applyLarge(readStorage("moa_wiki_large", "0") === "1");
    largeBtn.addEventListener("click", () => {
      const next = !proseBox.classList.contains("md-prose--large");
      writeStorage("moa_wiki_large", next ? "1" : "0");
      applyLarge(next);
    });
  }

  if (splitBox && focusBtn) {
    const applyFocus = (enabled) => {
      splitBox.classList.toggle("market-split-view--focus", enabled);
      focusBtn.setAttribute("aria-pressed", enabled ? "true" : "false");
      focusBtn.textContent = enabled ? "목록 펼치기" : "넓게 읽기";
    };
    focusBtn.addEventListener("click", () => {
      const next = !splitBox.classList.contains("market-split-view--focus");
      applyFocus(next);
    });
  }

  const listRoot = document.querySelector('[data-wiki-doc-list="true"]');
  if (!listRoot) return;

  const activeItem = listRoot.querySelector('.market-doc-item[aria-current="true"]');
  if (activeItem && typeof activeItem.scrollIntoView === "function") {
    activeItem.scrollIntoView({ block: "nearest" });
  }

  const docItems = Array.from(listRoot.querySelectorAll(".market-doc-item"));
  const subBtns = Array.from(document.querySelectorAll("[data-wiki-subfilter]"));
  const quickInput = document.querySelector('[data-wiki-quick-search="true"]');
  const countEl = document.querySelector('[data-wiki-visible-count="true"]');
  let activeSub = "all";

  const applyWikiFilter = () => {
    const q = quickInput ? quickInput.value.trim().toLowerCase() : "";
    let visible = 0;
    for (const item of docItems) {
      const sk = item.getAttribute("data-doc-subkind") || "project";
      const hay = item.getAttribute("data-doc-search") || "";
      const subOk = activeSub === "all" || sk === activeSub;
      const qOk = !q || hay.includes(q);
      const show = subOk && qOk;
      item.hidden = !show;
      if (show) visible += 1;
    }
    if (countEl) {
      countEl.textContent = String(visible);
    }
    let emptyEl = listRoot.querySelector('[data-wiki-empty="true"]');
    if (visible === 0) {
      if (!emptyEl) {
        emptyEl = document.createElement("div");
        emptyEl.setAttribute("data-wiki-empty", "true");
        emptyEl.className = "alert";
        emptyEl.setAttribute("role", "status");
        emptyEl.textContent = "필터 조건에 맞는 문서가 없습니다.";
        listRoot.appendChild(emptyEl);
      }
      emptyEl.hidden = false;
    } else if (emptyEl) {
      emptyEl.hidden = true;
    }
  };

  for (const btn of subBtns) {
    btn.addEventListener("click", () => {
      activeSub = btn.getAttribute("data-wiki-subfilter") || "all";
      for (const other of subBtns) {
        other.setAttribute("aria-pressed", other === btn ? "true" : "false");
      }
      applyWikiFilter();
    });
  }

  if (quickInput) {
    quickInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        if (isImeComposing(ev)) {
          ev.preventDefault();
          return;
        }
        ev.preventDefault();
      }
    });
    quickInput.addEventListener("input", applyWikiFilter);
  }
}

function initMarketRowDrawers() {
  for (const row of document.querySelectorAll("tr.market-row[data-row-dialog]")) {
    row.addEventListener("click", (ev) => {
      const target = ev.target;
      if (target && typeof target.closest === "function" && target.closest("button, a, input, select")) {
        return;
      }
      const dlgId = row.getAttribute("data-row-dialog");
      if (!dlgId) return;
      const dlg = document.getElementById(dlgId);
      const opener = row.querySelector("[data-dialog-open]") || row;
      openNativeDialog(dlg, opener);
    });
  }
}

function initAdvancedFilterToggles() {
  for (const btn of document.querySelectorAll('[data-action="toggle-adv-filter"]')) {
    btn.addEventListener("click", () => {
      const formEl = btn.closest("form") || btn.parentElement;
      if (!formEl) return;
      const panel = formEl.querySelector('[data-adv-filter-panel="true"]');
      if (!panel) return;
      const nextOpen = panel.hidden;
      panel.hidden = !nextOpen;
      btn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
    });
  }
}

function initDocumentInsertButtons() {
  const textarea = document.getElementById("doc-ed-body");
  if (!textarea) return;
  for (const btn of document.querySelectorAll("[data-doc-insert]")) {
    btn.addEventListener("click", () => {
      const rawSnippet = btn.getAttribute("data-doc-insert") || "";
      const snippet = rawSnippet.replaceAll("\\n", "\n");
      const start = typeof textarea.selectionStart === "number" ? textarea.selectionStart : textarea.value.length;
      const end = typeof textarea.selectionEnd === "number" ? textarea.selectionEnd : textarea.value.length;
      const before = textarea.value.slice(0, start);
      const after = textarea.value.slice(end);
      const prefix = before.length > 0 && !before.endsWith("\n") ? "\n" : "";
      textarea.value = before + prefix + snippet + after;
      const nextPos = (before + prefix + snippet).length;
      textarea.focus();
      textarea.setSelectionRange(nextPos, nextPos);
    });
  }
}

function initLazyVaultEditors() {
  if (!document.querySelector('[data-wb-editor="true"], [data-ppt-editor="true"]')) {
    return;
  }
  import("./workbook_editor.js?v=12")
    .then((mod) => {
      if (mod && typeof mod.initVaultEditors === "function") {
        mod.initVaultEditors();
      }
    })
    .catch(() => {
      /* SSR fallback remains readable if module load fails */
    });
}

function initActions() {
  applySavedDisplayPreferences();

  const themeBtn = document.querySelector('[data-action="toggle-theme"]');
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      writeStorage("moa_theme", next);
      themeBtn.setAttribute("aria-pressed", next === "dark" ? "true" : "false");
      themeBtn.textContent = next === "dark" ? "TU 라이트" : "MARTH 다크";
    });
  }

  const contrastBtn = document.querySelector('[data-action="toggle-contrast"]');
  if (contrastBtn) {
    contrastBtn.addEventListener("click", () => {
      const next = document.documentElement.dataset.contrast === "high" ? "normal" : "high";
      document.documentElement.dataset.contrast = next;
      writeStorage("moa_contrast", next);
      contrastBtn.setAttribute("aria-pressed", next === "high" ? "true" : "false");
    });
  }

  for (const btn of document.querySelectorAll('[data-action="print-deck"]')) {
    btn.addEventListener("click", () => window.print());
  }

  for (const opener of document.querySelectorAll("[data-dialog-open]")) {
    opener.addEventListener("click", () => {
      const parentMenu = opener.closest('details[data-popover-menu="true"]');
      if (parentMenu instanceof HTMLDetailsElement) parentMenu.open = false;
      const targetId = opener.getAttribute("data-dialog-open");
      if (!targetId) return;
      const dlg = document.getElementById(targetId);
      openNativeDialog(dlg, opener);
    });
  }

  for (const closer of document.querySelectorAll("[data-dialog-close]")) {
    closer.addEventListener("click", () => {
      const dlg = closer.closest("dialog");
      if (dlg && typeof dlg.close === "function") {
        dlg.close();
      }
    });
  }

  for (const drawer of document.querySelectorAll("dialog.moa-drawer")) {
    drawer.addEventListener("click", (ev) => {
      if (ev.target === drawer && typeof drawer.close === "function") {
        drawer.close();
      }
    });
  }

  for (const formEl of document.querySelectorAll('form[data-ime-safe="true"]')) {
    formEl.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && isImeComposing(ev)) {
        ev.preventDefault();
      }
    });
    formEl.addEventListener("submit", () => {
      const submitBtn = formEl.querySelector('button[type="submit"]');
      if (submitBtn) {
        setBusy(submitBtn, true);
      }
    });
  }

  initPasswordToggles();
  for (const formEl of document.querySelectorAll('form[method="post"]')) {
    if (formEl.getAttribute("data-ime-safe") === "true") continue;
    formEl.addEventListener("submit", () => {
      const submitBtn = formEl.querySelector('button[type="submit"]');
      if (submitBtn) {
        setBusy(submitBtn, true);
      }
    });
  }
  initAutoRedirect();
  initConnectWizard();
  initUserDirectoryFilter();
  initReportTabs();
  initQuickFeedbackChips();
  initWhatIfSimulator();
  initCopyButtons();
  initMarketRowDrawers();
  initMarketTaxonomyControls();
  initWikiReaderControls();
  initAdvancedFilterToggles();
  initDocumentInsertButtons();
  initLazyVaultEditors();
  initPopoverMenus();
  initDriveLifecycleControls();
}

function initPopoverMenus() {
  const menus = Array.from(document.querySelectorAll('details[data-popover-menu="true"]'));
  if (menus.length === 0) return;

  for (const menu of menus) {
    menu.addEventListener("toggle", () => {
      if (menu.open) {
        for (const other of menus) {
          if (other !== menu && other.open) {
            other.open = false;
          }
        }
      }
    });
  }

  document.addEventListener("click", (ev) => {
    const target = ev.target;
    if (!(target instanceof Node)) return;
    for (const menu of menus) {
      if (menu.open && !menu.contains(target)) {
        menu.open = false;
      }
    }
  });

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      for (const menu of menus) {
        if (menu.open) menu.open = false;
      }
    }
  });
}

function initDriveLifecycleControls() {
  const checkAll = document.querySelector('[data-drive-check-all="true"]');
  const rowChecks = Array.from(document.querySelectorAll("[data-drive-check]"));
  const bulkBar = document.querySelector('[data-drive-bulk-bar="true"]');
  const bulkCountEl = document.querySelector('[data-drive-bulk-count="true"]');
  const bulkTrashInput = document.querySelector('[data-bulk-input="trash_ids"]');
  const bulkClearBtn = document.querySelector('[data-drive-bulk-clear="true"]');
  const bulkMoveBtn = document.querySelector('[data-drive-bulk-move="true"]');

  const getSelectedIds = () =>
    rowChecks
      .filter((chk) => chk instanceof HTMLInputElement && chk.checked)
      .map((chk) => chk.getAttribute("data-drive-check") || "")
      .filter(Boolean);

  const syncBulkBar = () => {
    const ids = getSelectedIds();
    if (bulkBar) {
      bulkBar.hidden = ids.length === 0;
    }
    if (bulkCountEl) {
      bulkCountEl.textContent = `${ids.length}개 항목 선택됨`;
    }
    if (bulkTrashInput instanceof HTMLInputElement) {
      bulkTrashInput.value = ids.join(",");
    }
    if (checkAll instanceof HTMLInputElement && rowChecks.length > 0) {
      checkAll.checked = ids.length === rowChecks.length;
    }
  };

  if (checkAll instanceof HTMLInputElement) {
    checkAll.addEventListener("change", () => {
      for (const chk of rowChecks) {
        if (chk instanceof HTMLInputElement) {
          chk.checked = checkAll.checked;
        }
      }
      syncBulkBar();
    });
  }
  for (const chk of rowChecks) {
    chk.addEventListener("change", syncBulkBar);
  }
  if (bulkClearBtn) {
    bulkClearBtn.addEventListener("click", () => {
      if (checkAll instanceof HTMLInputElement) checkAll.checked = false;
      for (const chk of rowChecks) {
        if (chk instanceof HTMLInputElement) chk.checked = false;
      }
      syncBulkBar();
    });
  }

  const renameDlg = document.getElementById("drive-rename-dialog");
  const renameForm = document.querySelector('[data-drive-rename-form="true"]');
  const renameNameIn = document.querySelector('[data-rename-input="name"]');
  const renameSumIn = document.querySelector('[data-rename-input="summary"]');
  for (const btn of document.querySelectorAll("[data-rename-node]")) {
    btn.addEventListener("click", () => {
      const nid = btn.getAttribute("data-rename-node") || "";
      if (!nid || !renameDlg) return;
      if (renameForm instanceof HTMLFormElement) {
        renameForm.action = `/market/drive/${encodeURIComponent(nid)}/rename`;
      }
      if (renameNameIn instanceof HTMLInputElement) {
        renameNameIn.value = btn.getAttribute("data-rename-name") || "";
      }
      if (renameSumIn instanceof HTMLInputElement) {
        renameSumIn.value = btn.getAttribute("data-rename-summary") || "";
      }
      const parentMenu = btn.closest('details[data-popover-menu="true"]');
      if (parentMenu instanceof HTMLDetailsElement) parentMenu.open = false;
      openNativeDialog(renameDlg, btn);
    });
  }

  const moveDlg = document.getElementById("drive-move-dialog");
  const moveIdsIn = document.querySelector('[data-move-input="node_ids"]');
  const openMoveDialog = (ids, trigger) => {
    if (!moveDlg || ids.length === 0) return;
    if (moveIdsIn instanceof HTMLInputElement) {
      moveIdsIn.value = ids.join(",");
    }
    openNativeDialog(moveDlg, trigger);
  };
  if (bulkMoveBtn) {
    bulkMoveBtn.addEventListener("click", () => {
      openMoveDialog(getSelectedIds(), bulkMoveBtn);
    });
  }
  for (const btn of document.querySelectorAll("[data-move-node]")) {
    btn.addEventListener("click", () => {
      const nid = btn.getAttribute("data-move-node") || "";
      const parentMenu = btn.closest('details[data-popover-menu="true"]');
      if (parentMenu instanceof HTMLDetailsElement) parentMenu.open = false;
      if (nid) openMoveDialog([nid], btn);
    });
  }

  const purgeDlg = document.getElementById("drive-purge-dialog");
  const purgeIdsIn = document.querySelector('[data-purge-input="node_ids"]');
  const purgeLbl = document.querySelector('[data-purge-label="true"]');
  for (const btn of document.querySelectorAll("[data-purge-node]")) {
    btn.addEventListener("click", () => {
      const nid = btn.getAttribute("data-purge-node") || "";
      const nm = btn.getAttribute("data-purge-name") || "선택한 항목";
      if (!nid || !purgeDlg) return;
      if (purgeIdsIn instanceof HTMLInputElement) {
        purgeIdsIn.value = nid;
      }
      if (purgeLbl) {
        purgeLbl.textContent = nm;
      }
      openNativeDialog(purgeDlg, btn);
    });
  }

  // Full-screen drag-and-drop multi-file upload on /market/drive
  const dropOverlay = document.querySelector('[data-drive-drop-overlay="true"]');
  const uploadForm = document.querySelector('[data-drive-upload-form="true"]');
  const fileInput = document.getElementById("df-file");
  if (dropOverlay && uploadForm instanceof HTMLFormElement && fileInput instanceof HTMLInputElement) {
    let dragDepth = 0;
    const hasFiles = (ev) => Boolean(ev.dataTransfer && Array.from(ev.dataTransfer.types || []).includes("Files"));
    document.addEventListener("dragenter", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      dragDepth += 1;
      dropOverlay.hidden = false;
    });
    document.addEventListener("dragover", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
    });
    document.addEventListener("dragleave", (ev) => {
      if (!hasFiles(ev)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) dropOverlay.hidden = true;
    });
    document.addEventListener("drop", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      dragDepth = 0;
      dropOverlay.hidden = true;
      const dropped = ev.dataTransfer ? ev.dataTransfer.files : null;
      if (dropped && dropped.length > 0 && typeof DataTransfer !== "undefined") {
        const dt = new DataTransfer();
        for (const f of dropped) {
          dt.items.add(f);
        }
        fileInput.files = dt.files;
        uploadForm.submit();
      }
    });
  }
  initWorkbenchUtilities();
  initPdfViewerControls();
  initSmartAssistant();
}

function initPdfViewerControls() {
  const root = document.querySelector('[data-pdf-viewer-root="true"]');
  if (!(root instanceof HTMLElement)) return;

  const readerPanel = root.querySelector('[data-pdf-panel="reader"]');
  const framePanel = root.querySelector('[data-pdf-panel="frame"]');
  const pageNav = root.querySelector('[data-pdf-page-nav="true"]');
  const readerControls = root.querySelector('[data-pdf-reader-controls="true"]');
  const modeBtns = Array.from(root.querySelectorAll("[data-pdf-mode-btn]"));
  const pageCards = Array.from(root.querySelectorAll("[data-pdf-page-card]"));
  const pageSelect = root.querySelector('[data-pdf-page-select="true"]');
  const prevBtn = root.querySelector('[data-pdf-nav="prev"]');
  const nextBtn = root.querySelector('[data-pdf-nav="next"]');
  const searchInput = root.querySelector('[data-pdf-search="true"]');
  const matchBadge = root.querySelector('[data-pdf-match-badge="true"]');

  const totalPages = pageCards.length;
  const initPageRaw = parseInt(root.getAttribute("data-pdf-initial-page") || "1", 10);
  let currentPage = Number.isFinite(initPageRaw) && initPageRaw >= 1 ? initPageRaw : 1;
  let searchComposing = false;

  const updatePageFilter = () => {
    const selectedVal = pageSelect instanceof HTMLSelectElement ? pageSelect.value : "all";
    const query = searchInput instanceof HTMLInputElement ? searchInput.value.trim().toLowerCase() : "";
    let visibleCount = 0;

    for (const card of pageCards) {
      const cardNo = card.getAttribute("data-pdf-page-card") || "";
      const bodyEl = card.querySelector(".pdf-page-card__body");
      const text = (bodyEl ? bodyEl.textContent || "" : card.textContent || "").toLowerCase();
      const matchesQuery = !query || text.includes(query);
      const matchesPage = query ? matchesQuery : (selectedVal === "all" || cardNo === selectedVal);
      const show = matchesQuery && matchesPage;
      card.hidden = !show;
      if (show) visibleCount += 1;
    }

    if (matchBadge) {
      matchBadge.textContent = query ? `일치 ${visibleCount} / ${totalPages}쪽` : `${totalPages}쪽`;
    }
    if (prevBtn instanceof HTMLButtonElement) {
      prevBtn.disabled = Boolean(query) || totalPages <= 1 || currentPage <= 1;
    }
    if (nextBtn instanceof HTMLButtonElement) {
      nextBtn.disabled = Boolean(query) || totalPages <= 1 || currentPage >= totalPages;
    }
  };

  const setMode = (mode) => {
    const isReader = mode === "reader";
    if (readerPanel instanceof HTMLElement) readerPanel.hidden = !isReader;
    if (framePanel instanceof HTMLElement) framePanel.hidden = isReader;
    if (pageNav instanceof HTMLElement) pageNav.hidden = !isReader;
    if (readerControls instanceof HTMLElement) readerControls.hidden = !isReader;
    for (const btn of modeBtns) {
      const active = btn.getAttribute("data-pdf-mode-btn") === mode;
      btn.setAttribute("aria-selected", active ? "true" : "false");
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    }
    if (isReader) {
      updatePageFilter();
    }
  };

  for (const btn of modeBtns) {
    btn.addEventListener("click", () => {
      const targetMode = btn.getAttribute("data-pdf-mode-btn") || "reader";
      setMode(targetMode);
    });
  }

  if (pageSelect instanceof HTMLSelectElement) {
    pageSelect.addEventListener("change", () => {
      const v = pageSelect.value;
      if (v !== "all") {
        const parsed = parseInt(v, 10);
        if (Number.isFinite(parsed) && parsed >= 1) {
          currentPage = parsed;
        }
      }
      updatePageFilter();
    });
  }

  if (prevBtn instanceof HTMLButtonElement) {
    prevBtn.addEventListener("click", () => {
      if (currentPage > 1) {
        currentPage -= 1;
        if (pageSelect instanceof HTMLSelectElement) pageSelect.value = String(currentPage);
        updatePageFilter();
      }
    });
  }

  if (nextBtn instanceof HTMLButtonElement) {
    nextBtn.addEventListener("click", () => {
      if (currentPage < totalPages) {
        currentPage += 1;
        if (pageSelect instanceof HTMLSelectElement) pageSelect.value = String(currentPage);
        updatePageFilter();
      }
    });
  }

  if (searchInput instanceof HTMLInputElement) {
    searchInput.addEventListener("compositionstart", () => {
      searchComposing = true;
    });
    searchInput.addEventListener("compositionend", () => {
      searchComposing = false;
      updatePageFilter();
    });
    searchInput.addEventListener("input", (ev) => {
      if (searchComposing || ev.isComposing || ev.keyCode === 229) return;
      updatePageFilter();
    });
  }

  const isNarrowViewport = Boolean(window.matchMedia && window.matchMedia("(max-width: 860px)").matches);
  const browserHasInlinePdf = Boolean(window.navigator && window.navigator.pdfViewerEnabled);
  const defaultMode = ((!browserHasInlinePdf || isNarrowViewport) && totalPages > 0) ? "reader" : "frame";
  setMode(defaultMode);

  if (defaultMode === "reader" && currentPage > 1) {
    const targetCard = root.querySelector(`[data-pdf-page-card="${currentPage}"]`);
    if (targetCard instanceof HTMLElement) {
      targetCard.scrollIntoView({ block: "start" });
    }
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initActions);
} else {
  initActions();
}
