/**
 * MOA-Mini Browser Controller (Strict CSP, pure DOM APIs only).
 */

import { isImeComposing, openNativeDialog, setBusy } from "./shell.js";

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
    themeBtn.textContent = savedTheme === "dark" ? "TU 라이트" : "MARTH 다크";
  }
  const contrastBtn = document.querySelector('[data-action="toggle-contrast"]');
  if (contrastBtn) {
    contrastBtn.setAttribute("aria-pressed", savedContrast === "high" ? "true" : "false");
  }
}

function formatKrw(value) {
  return "₩" + Math.round(value).toLocaleString("ko-KR");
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

  const baseRev = Number(simRoot.getAttribute("data-base-rev") || "0");
  const baseEbitda = Number(simRoot.getAttribute("data-base-ebitda") || "0");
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
    const pricePct = Number(priceSlider.value || "0");
    const consentPp = Number(consentSlider.value || "0");
    const costCutPct = Number(costSlider.value || "0");

    if (priceValEl) priceValEl.textContent = (pricePct >= 0 ? "+" : "") + pricePct + "%";
    if (consentValEl) consentValEl.textContent = (consentPp >= 0 ? "+" : "") + consentPp + "%p";
    if (costValEl) costValEl.textContent = "-" + costCutPct + "%";

    const revFactor = (1 + pricePct / 100) * (1 + (consentPp * 0.8) / 100);
    const projectedRev = Math.max(0, baseRev * revFactor);
    const baseDirectCost = Math.max(0, (baseRev - baseEbitda) * 0.48);
    const costSavings = baseDirectCost * (costCutPct / 100);
    const revDelta = projectedRev - baseRev;
    const projectedEbitda = baseEbitda + revDelta * 0.58 + costSavings;
    const projectedMargin = projectedRev > 0 ? (projectedEbitda * 100) / projectedRev : 0;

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
      if (parentDlg && parentDlg.open && typeof parentDlg.close === "function") {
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
      openNativeDialog(dlg, opener);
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
  initAutoRedirect();
  initConnectWizard();
  initUserDirectoryFilter();
  initReportTabs();
  initQuickFeedbackChips();
  initWhatIfSimulator();
  initCopyButtons();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initActions);
} else {
  initActions();
}
