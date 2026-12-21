/**
 * MOA-Mini Pure DOM & Modern Web Shell Helpers
 * Strict CSP compliant: createElement + textContent only, zero raw HTML sinks or inline styles.
 */

export function isImeComposing(ev) {
  return Boolean(ev && (ev.isComposing || ev.keyCode === 229));
}

export function attachImeSafeSubmit(formEl, onSubmit) {
  if (!formEl) return;
  formEl.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && isImeComposing(ev)) {
      ev.preventDefault();
    }
  });
  formEl.addEventListener("submit", (ev) => {
    ev.preventDefault();
    onSubmit(ev);
  });
}

export function setBusy(buttonEl, busy, busyLabel = "처리 중...") {
  if (!buttonEl) return;
  const preserveLabel = buttonEl.hasAttribute("data-preserve-label");
  if (busy) {
    if (!preserveLabel && !buttonEl.dataset.originalLabel) {
      buttonEl.dataset.originalLabel = buttonEl.textContent || "";
    }
    buttonEl.setAttribute("aria-busy", "true");
    buttonEl.disabled = true;
    if (!preserveLabel) {
      buttonEl.textContent = busyLabel;
    }
  } else {
    buttonEl.removeAttribute("aria-busy");
    buttonEl.disabled = false;
    if (!preserveLabel && buttonEl.dataset.originalLabel) {
      buttonEl.textContent = buttonEl.dataset.originalLabel;
    }
  }
}

export function openNativeDialog(dialogEl, triggerEl) {
  if (!dialogEl || typeof dialogEl.showModal !== "function") return;
  const restoreTarget = triggerEl || document.activeElement;
  const handleClose = () => {
    dialogEl.removeEventListener("close", handleClose);
    if (restoreTarget && typeof restoreTarget.focus === "function") {
      restoreTarget.focus();
    }
  };
  dialogEl.addEventListener("close", handleClose);
  dialogEl.showModal();
}

export function createVisibilityPoller(pollFn, intervalMs = 15000) {
  let timerId = null;

  const start = () => {
    if (timerId !== null || document.hidden) return;
    timerId = window.setInterval(() => {
      if (!document.hidden) {
        pollFn();
      }
    }, intervalMs);
  };

  const stop = () => {
    if (timerId !== null) {
      window.clearInterval(timerId);
      timerId = null;
    }
  };

  const onVisibilityChange = () => {
    if (document.hidden) {
      stop();
    } else {
      pollFn();
      start();
    }
  };

  document.addEventListener("visibilitychange", onVisibilityChange);
  if (!document.hidden) {
    start();
  }

  return () => {
    stop();
    document.removeEventListener("visibilitychange", onVisibilityChange);
  };
}

export function renderStatusBadge(containerEl, label, kind = "info") {
  if (!containerEl) return;
  while (containerEl.firstChild) {
    containerEl.removeChild(containerEl.firstChild);
  }
  const span = document.createElement("span");
  span.className = "badge";
  span.dataset.kind = kind;
  span.textContent = label;
  containerEl.appendChild(span);
}
