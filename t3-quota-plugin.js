/**
 * DSH-style Subscription Quota Ring & Popover Widget for T3 Code (Desktop & Mobile).
 * Replicates @laoyuehanni/dsh-token-usage QuotaButton:
 *  - 28x28 remaining-share ring anchored directly left of the composer model chip
 *  - Zero mutation inside React #root children (body-portaled fixed ring + CSS margin reservation)
 *  - Viewport-clamped body-portaled card matching DSH mobile/desktop visual spec
 *  - Auto-follows active model selection (opencode-go / codex / antigravity Gemini vs Claude&GPT / gemini-web)
 *  - Instant provider pill switcher (opencode-go / codex / antigravity / gemini-web / all) inside the popup
 */
(() => {
  if (window.__T3_DSH_QUOTA_MOUNTED__) return;
  window.__T3_DSH_QUOTA_MOUNTED__ = true;

  const SNAPSHOT_URL = "/t3-quota-snapshot.json";
  const LOCAL_TELEM_URL = "/t3-local-telemetry.json";
  const LOCAL_POLL_MS = 2_500;
  const POLL_MS = 45_000;
  const REMAIN_YELLOW = 60;
  const REMAIN_RED = 20;
  const RING_R = 5.5;
  const RING_C = 2 * Math.PI * RING_R;
  const RING_CAP_REACH = 2;
  const VIEWPORT_MARGIN = 14;
  const GAP = 8;
  const PROVIDER_ORDER = ["opencode-go", "codex", "antigravity", "gemini-web"];
  const STORAGE_KEY_TAB = "t3code:dsh-quota:tab";

  let snapshot = null;
  let isOpen = false;
  let manualTab = null; // null = follow active composer model; or opencode-go | codex | antigravity | gemini-web | all
  let currentAnchor = null;
  let detectedRoute = { provider: "opencode-go", subPool: null };
  let lastAutoKey = "";

  try {
    const saved = localStorage.getItem(STORAGE_KEY_TAB);
    if (saved === "all") manualTab = "all";
  } catch {}

  // Inject scoped stylesheet matching DSH QuotaButton.module.css
  const styleEl = document.createElement("style");
  styleEl.id = "t3-dsh-quota-styles";
  styleEl.textContent = `
    [data-chat-provider-model-picker="true"][data-t3-quota-pad="1"] {
      margin-inline-start: 30px !important;
    }
    #t3-dsh-quota-layer {
      position: fixed;
      inset: 0;
      pointer-events: none;
      z-index: 45;
    }
    .t3dq-trigger {
      position: fixed;
      width: 28px;
      height: 28px;
      border-radius: 999px;
      border: none;
      background: transparent;
      padding: 0;
      margin: 0;
      display: grid;
      place-items: center;
      cursor: pointer;
      pointer-events: auto;
      touch-action: manipulation;
      -webkit-tap-highlight-color: transparent;
      transition: background-color 0.14s ease, opacity 0.12s ease;
    }
    .t3dq-trigger[data-hidden="1"] {
      opacity: 0 !important;
      pointer-events: none !important;
    }
    .t3dq-trigger svg {
      display: block;
    }
    .t3dq-trigger[data-theme="light"] {
      --t3dq-ok: #18b759;
      --t3dq-warn: #eab308;
      --t3dq-err: #ef4444;
      --t3dq-hover: rgba(0, 0, 0, 0.06);
    }
    .t3dq-trigger[data-theme="dark"] {
      --t3dq-ok: #22c55e;
      --t3dq-warn: #f59e0b;
      --t3dq-err: #f87171;
      --t3dq-hover: rgba(255, 255, 255, 0.09);
    }
    .t3dq-trigger:hover,
    .t3dq-trigger[aria-expanded="true"] {
      background: var(--t3dq-hover);
    }

    [data-t3-dsh-bar-pad="1"] {
      margin-bottom: 24px !important;
    }

    /* DSH-exact Composer Footer Telemetry Bar (turns / tok/s / tokens / cache / cost / context ring) */
    .t3lt-bar {
      position: fixed;
      z-index: 2147482000;
      pointer-events: auto;
      display: inline-flex;
      align-items: center;
      gap: 16px;
      padding: 2px 4px;
      background: transparent;
      border: none;
      box-shadow: none;
      font-family: -apple-system, BlinkMacSystemFont, "Inter", "Noto Sans JP", sans-serif;
      font-size: 12px;
      line-height: 18px;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
      text-decoration: none;
      cursor: default;
      user-select: none;
      transition: opacity 0.14s ease;
    }
    .t3lt-bar[data-hidden="1"] {
      opacity: 0 !important;
      pointer-events: none !important;
    }
    .t3lt-bar[data-theme="light"] {
      color: #6b7280;
    }
    .t3lt-bar[data-theme="dark"] {
      color: #8b949e;
    }
    .t3lt-bar[href] {
      cursor: pointer;
    }
    .t3lt-bar[href]:hover {
      opacity: 0.95;
    }
    .t3lt-item {
      display: inline-flex;
      align-items: center;
      gap: 5px;
    }
    .t3lt-strong {
      font-weight: 500;
      color: inherit;
    }
    .t3lt-sep { opacity: 0.55; margin: 0 2px; }
    .t3lt-ico { width: 14px; height: 14px; opacity: 0.78; flex-shrink: 0; }
    .t3lt-ring { width: 14px; height: 14px; flex-shrink: 0; transform: rotate(-90deg); }
    .t3lt-live-dot {
      width: 6px;
      height: 6px;
      border-radius: 999px;
      background: #38bdf8;
      display: inline-block;
      animation: t3lt-pulse 1.1s ease-in-out infinite;
    }
    @keyframes t3lt-pulse {
      0%, 100% { opacity: 1; }
      50% { opacity: 0.3; }
    }
    .t3lt-ctx-btn {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 2px 7px;
      margin: -2px -4px;
      border-radius: 8px;
      border: none;
      background: transparent;
      color: inherit;
      font: inherit;
      cursor: pointer;
      transition: background-color 0.14s ease;
    }
    .t3lt-bar[data-theme="light"] .t3lt-ctx-btn:hover,
    .t3lt-bar[data-theme="light"] .t3lt-ctx-btn[data-open="1"] {
      background: rgba(0, 0, 0, 0.06);
    }
    .t3lt-bar[data-theme="dark"] .t3lt-ctx-btn:hover,
    .t3lt-bar[data-theme="dark"] .t3lt-ctx-btn[data-open="1"] {
      background: rgba(255, 255, 255, 0.09);
    }
    /* DSH-style Context Breakdown Popover Card */
    .t3lt-pop {
      position: fixed;
      z-index: 2147483100;
      width: 288px;
      box-sizing: border-box;
      border-radius: 14px;
      padding: 14px 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Inter", "Noto Sans JP", sans-serif;
      font-size: 13px;
      line-height: 18px;
      font-variant-numeric: tabular-nums;
      pointer-events: auto;
      user-select: none;
      display: none;
    }
    .t3lt-pop[data-theme="light"] {
      background: rgba(255, 255, 255, 0.98);
      border: 1px solid rgba(0, 0, 0, 0.08);
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.12), 0 2px 6px rgba(0, 0, 0, 0.05);
      color: #111827;
      --pop-muted: #6b7280;
      --pop-track: #eceef2;
      --pop-div: rgba(0, 0, 0, 0.06);
    }
    .t3lt-pop[data-theme="dark"] {
      background: rgba(24, 26, 31, 0.98);
      border: 1px solid rgba(255, 255, 255, 0.10);
      box-shadow: 0 14px 36px rgba(0, 0, 0, 0.45), 0 2px 8px rgba(0, 0, 0, 0.25);
      color: #f3f4f6;
      --pop-muted: #9ca3af;
      --pop-track: rgba(255, 255, 255, 0.10);
      --pop-div: rgba(255, 255, 255, 0.08);
    }
    .t3lt-pop-head {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 11px;
    }
    .t3lt-pop-pct { font-weight: 600; font-size: 13.5px; }
    .t3lt-pop-sub { color: var(--pop-muted); font-size: 12.5px; margin-left: 4px; }
    .t3lt-pop-cap { font-weight: 600; font-size: 13px; }
    .t3lt-pop-track {
      height: 5px;
      border-radius: 999px;
      background: var(--pop-track);
      display: flex;
      gap: 2px;
      overflow: hidden;
      margin-bottom: 14px;
    }
    .t3lt-pop-seg {
      height: 100%;
      border-radius: 999px;
      min-width: 3px;
    }
    .t3lt-pop-rows {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .t3lt-pop-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-size: 13px;
    }
    .t3lt-pop-lbl {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      color: var(--pop-muted);
    }
    .t3lt-pop-sw {
      width: 9px;
      height: 9px;
      border-radius: 3px;
      flex-shrink: 0;
    }
    .t3lt-pop-val { font-weight: 500; }
    .t3lt-pop-foot {
      margin-top: 11px;
      padding-top: 9px;
      border-top: 1px solid var(--pop-div);
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-size: 11.5px;
      color: var(--pop-muted);
    }
    .t3lt-pop-foot a {
      color: #60a5fa;
      text-decoration: none;
    }
    .t3lt-pop-foot a:hover { text-decoration: underline; }
    .t3dq-sev-ok { color: var(--t3dq-ok); }
    .t3dq-sev-warn { color: var(--t3dq-warn); }
    .t3dq-sev-exhausted { color: var(--t3dq-err); }

    .t3dq-panel {
      position: fixed;
      z-index: 2147483000;
      box-sizing: border-box;
      width: 332px;
      max-width: calc(100vw - 28px);
      max-height: calc(100dvh - 28px);
      overflow-y: auto;
      overscroll-behavior: contain;
      border-radius: 14px;
      padding: 13px 14px 11px;
      font-family: -apple-system, BlinkMacSystemFont, "Inter", "Noto Sans JP", "Hiragino Sans", sans-serif;
      font-size: 12px;
      line-height: 18px;
      text-align: left;
      pointer-events: auto;
      user-select: none;
      -webkit-user-select: none;
    }
    .t3dq-panel[data-theme="light"] {
      --p-bg: rgba(255, 255, 255, 0.98);
      --p-border: rgba(0, 0, 0, 0.08);
      --p-shadow: 0 10px 30px rgba(0, 0, 0, 0.12), 0 2px 8px rgba(0, 0, 0, 0.05);
      --p-fg1: #111111;
      --p-fg2: #525252;
      --p-fg3: #787878;
      --p-track: rgba(0, 0, 0, 0.065);
      --p-pill-bg: rgba(0, 0, 0, 0.045);
      --p-pill-active: #111111;
      --p-pill-active-fg: #ffffff;
      --p-divider: rgba(0, 0, 0, 0.07);
      --p-ok: #18b759;
      --p-warn: #eab308;
      --p-err: #ef4444;
    }
    .t3dq-panel[data-theme="dark"] {
      --p-bg: rgba(22, 22, 24, 0.98);
      --p-border: rgba(255, 255, 255, 0.12);
      --p-shadow: 0 12px 34px rgba(0, 0, 0, 0.55);
      --p-fg1: #f5f5f5;
      --p-fg2: #b8b8b8;
      --p-fg3: #949494;
      --p-track: rgba(255, 255, 255, 0.11);
      --p-pill-bg: rgba(255, 255, 255, 0.07);
      --p-pill-active: #f0f0f0;
      --p-pill-active-fg: #111111;
      --p-divider: rgba(255, 255, 255, 0.09);
      --p-ok: #22c55e;
      --p-warn: #f59e0b;
      --p-err: #ef4444;
    }
    .t3dq-panel {
      background: var(--p-bg);
      border: 1px solid var(--p-border);
      box-shadow: var(--p-shadow);
      color: var(--p-fg2);
      backdrop-filter: blur(14px);
      -webkit-backdrop-filter: blur(14px);
    }
    .t3dq-section + .t3dq-section {
      margin-top: 11px;
      padding-top: 10px;
      border-top: 1px solid var(--p-divider);
    }
    .t3dq-header {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 8px;
      margin-bottom: 9px;
    }
    .t3dq-title {
      color: var(--p-fg1);
      font-size: 14px;
      font-weight: 600;
      letter-spacing: -0.01em;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .t3dq-plan {
      color: var(--p-fg3);
      font-weight: 400;
      font-size: 12px;
    }
    .t3dq-updated {
      color: var(--p-fg3);
      font-size: 11.5px;
      font-variant-numeric: tabular-nums;
      flex: none;
    }
    .t3dq-card-group + .t3dq-card-group {
      margin-top: 10px;
    }
    .t3dq-card-subtitle {
      color: var(--p-fg2);
      font-size: 11px;
      font-weight: 600;
      line-height: 15px;
      margin-bottom: 5px;
    }
    .t3dq-grid {
      display: grid;
      grid-template-columns: repeat(var(--cols, 3), minmax(0, 1fr));
      gap: 12px;
    }
    .t3dq-col {
      min-width: 0;
    }
    .t3dq-label {
      color: var(--p-fg3);
      font-size: 11.5px;
      line-height: 16px;
      margin-bottom: 2px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .t3dq-value {
      color: var(--p-fg1);
      font-size: 14px;
      font-weight: 700;
      line-height: 19px;
      margin-bottom: 6px;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }
    .t3dq-bar {
      background: var(--p-track);
      border-radius: 999px;
      height: 4.5px;
      overflow: hidden;
    }
    .t3dq-fill {
      height: 100%;
      border-radius: 999px;
      transition: width 0.25s ease;
    }
    .t3dq-bg-ok { background: var(--p-ok); }
    .t3dq-bg-warn { background: var(--p-warn); }
    .t3dq-bg-exhausted { background: var(--p-err); }
    .t3dq-aux {
      color: var(--p-fg3);
      font-size: 11px;
      line-height: 15px;
      margin-top: 5px;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .t3dq-dot {
      display: inline-block;
      width: 5px;
      height: 5px;
      border-radius: 50%;
      vertical-align: middle;
      margin-right: 4px;
      margin-top: -1px;
    }
    .t3dq-err-msg {
      color: var(--p-fg3);
      font-size: 11.5px;
      padding: 2px 0;
    }
    .t3dq-tabs {
      display: flex;
      align-items: center;
      gap: 5px;
      margin-top: 11px;
      padding-top: 9px;
      border-top: 1px solid var(--p-divider);
      flex-wrap: wrap;
    }
    .t3dq-tab {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      border: none;
      border-radius: 999px;
      padding: 3px 8px;
      font-size: 11px;
      line-height: 15px;
      font-weight: 500;
      background: var(--p-pill-bg);
      color: var(--p-fg2);
      cursor: pointer;
      touch-action: manipulation;
      -webkit-tap-highlight-color: transparent;
    }
    .t3dq-tab[data-active="1"] {
      background: var(--p-pill-active);
      color: var(--p-pill-active-fg);
    }
    .t3dq-tab-dot {
      width: 5px;
      height: 5px;
      border-radius: 50%;
      flex: none;
    }
    @media (max-width: 390px) {
      .t3dq-panel {
        padding: 11px 12px 10px;
      }
      .t3dq-grid {
        gap: 9px;
      }
      .t3dq-aux {
        font-size: 10.5px;
      }
    }
  `;
  document.head.appendChild(styleEl);

  const layer = document.createElement("div");
  layer.id = "t3-dsh-quota-layer";
  const triggerBtn = document.createElement("button");
  triggerBtn.type = "button";
  triggerBtn.className = "t3dq-trigger t3dq-sev-ok";
  triggerBtn.setAttribute("aria-haspopup", "dialog");
  triggerBtn.setAttribute("aria-expanded", "false");
  triggerBtn.setAttribute("aria-label", "Subscription quota");
  triggerBtn.setAttribute("data-hidden", "1");
  layer.appendChild(triggerBtn);

  const panelEl = document.createElement("div");
  panelEl.className = "t3dq-panel";
  panelEl.setAttribute("role", "dialog");
  panelEl.setAttribute("aria-label", "Subscription quotas");
  panelEl.style.display = "none";

  function ensureMounted() {
    if (!document.body) return;
    if (!layer.isConnected) document.body.appendChild(layer);
    if (!panelEl.isConnected) document.body.appendChild(panelEl);
  }

  function detectThemeMode() {
    try {
      const bg = getComputedStyle(document.documentElement).getPropertyValue("--background").trim()
        || getComputedStyle(document.body).backgroundColor;
      const probe = document.createElement("div");
      probe.style.color = bg || "#000";
      probe.style.display = "none";
      document.body.appendChild(probe);
      const rgb = getComputedStyle(probe).color;
      probe.remove();
      const m = rgb.match(/(\d+(?:\.\d+)?)/g);
      if (m && m.length >= 3) {
        const [r, g, b] = m.slice(0, 3).map(Number);
        const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
        return lum > 0.55 ? "light" : "dark";
      }
    } catch {}
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function severityOfPct(rem) {
    if (rem === undefined || rem === null || Number.isNaN(rem)) return "ok";
    if (rem < REMAIN_RED) return "exhausted";
    if (rem <= REMAIN_YELLOW) return "warn";
    return "ok";
  }

  function formatPct(val) {
    const r = Math.round(Number(val) * 10) / 10;
    return `${Number.isInteger(r) ? String(r) : r.toFixed(1)}%`;
  }

  function formatClock(ms) {
    if (!ms) return "";
    const d = new Date(ms);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function formatCountdown(resetAtMs, nowMs) {
    const mins = Math.max(0, Math.floor((resetAtMs - nowMs) / 60_000));
    if (mins < 60) return `${mins}m`;
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return `${hrs}h ${mins % 60}m`;
    return `${Math.floor(hrs / 24)}d ${hrs % 24}h`;
  }

  function ringSvgHtml(share) {
    const clamped = Math.min(1, Math.max(0, Number.isFinite(share) ? share : 0));
    const nominal = clamped * RING_C;
    const dashLen = clamped >= 1
      ? RING_C
      : nominal <= RING_CAP_REACH
        ? nominal
        : nominal - RING_CAP_REACH;
    const cap = clamped < 1 ? "round" : "butt";
    const arc = clamped > 0
      ? `<circle cx="7" cy="7" r="${RING_R}" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="${cap}" stroke-dasharray="${dashLen.toFixed(3)} ${RING_C.toFixed(3)}" transform="rotate(-90 7 7)"/>`
      : "";
    return `<svg viewBox="0 0 14 14" width="14" height="14" aria-hidden="true"><circle cx="7" cy="7" r="${RING_R}" fill="none" stroke="currentColor" stroke-width="2" opacity="0.22"/>${arc}</svg>`;
  }

  function findComposerModelPicker() {
    const buttons = document.querySelectorAll('button[data-chat-provider-model-picker="true"], [data-chat-provider-model-picker="true"]');
    let best = null;
    for (const btn of buttons) {
      if (!(btn instanceof HTMLElement)) continue;
      if (btn.closest('[role="dialog"], [data-slot="dialog-popup"]')) continue;
      // Ensure it is the composer toolbar picker, not a settings form picker
      const parent = btn.parentElement;
      const isComposer = btn.hasAttribute("data-composer-shortcut")
        || Boolean(parent && parent.querySelector("[data-resting-block], [data-resting-controls-overflow]"))
        || Boolean(btn.closest("form"));
      if (!isComposer) continue;
      const r = btn.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        best = btn;
      }
    }
    return best;
  }

  function inferProviderFromPicker(btn) {
    if (!btn) return detectedRoute;
    const aria = (btn.getAttribute("aria-label") || "").toLowerCase();
    const txt = (btn.textContent || "").toLowerCase();
    const combined = `${aria} ${txt}`;

    // 1. OpenCode Go models & provider
    if (
      combined.includes("opencode") ||
      combined.includes("glm-") ||
      combined.includes("glm ") ||
      combined.includes("deepseek-v") ||
      combined.includes("deepseek v") ||
      combined.includes("kimi") ||
      combined.includes("minimax")
    ) {
      return { provider: "opencode-go", subPool: null };
    }

    // 1b. Gemini Web bridge (Pi harness: gemini-web-local/gemini-*-task)
    if (
      combined.includes("gemini-web") ||
      combined.includes("gemini web") ||
      /\bgemini[-\s](?:auto|default|carbon|helium|neon)(?:[-\s]?task)?\b/.test(combined)
    ) {
      return { provider: "gemini-web", subPool: null };
    }

    // 2. Antigravity models & provider
    if (
      combined.includes("antigravity") ||
      combined.includes("gemini") ||
      combined.includes("neon") ||
      combined.includes("claude") ||
      combined.includes("sonnet") ||
      combined.includes("opus") ||
      combined.includes("haiku")
    ) {
      const isClaudeOrGpt =
        combined.includes("claude") ||
        combined.includes("sonnet") ||
        combined.includes("opus") ||
        combined.includes("haiku") ||
        combined.includes("gpt");
      return { provider: "antigravity", subPool: isClaudeOrGpt ? "claude_gpt" : "gemini" };
    }

    // 3. Codex models & provider
    if (
      combined.includes("codex") ||
      combined.includes("gpt-6") ||
      combined.includes("gpt-5") ||
      combined.includes("gpt 6") ||
      combined.includes("gpt 5") ||
      combined.includes("-sol") ||
      combined.includes("-terra") ||
      combined.includes("-luna")
    ) {
      return { provider: "codex", subPool: null };
    }

    // Fallback (e.g. local Qwen4): keep previous subscription provider so ring stays useful
    return detectedRoute;
  }

  function finestWindowFor(provData, subPool) {
    if (!provData || !Array.isArray(provData.windows) || provData.windows.length === 0) return null;
    let pool = provData.windows;
    if (subPool) {
      const filtered = pool.filter((w) => w.pool === subPool);
      if (filtered.length > 0) pool = filtered;
    }
    const rank = { five_hour: 0, weekly: 1, other: 2, monthly: 3 };
    let pick = null;
    for (const w of pool) {
      if (!pick || (rank[w.tier] ?? 9) < (rank[pick.tier] ?? 9)) {
        pick = w;
      }
    }
    return pick;
  }

  function worstSeverityForProvider(provData) {
    if (!provData || provData.status !== "ok" || !Array.isArray(provData.windows) || provData.windows.length === 0) {
      return "warn";
    }
    const finest = finestWindowFor(provData, null);
    return finest ? severityOfPct(finest.remainingPercent) : "ok";
  }

  function updateTriggerVisual() {
    const theme = detectThemeMode();
    triggerBtn.setAttribute("data-theme", theme);
    panelEl.setAttribute("data-theme", theme);

    const activeProvKey = (manualTab && manualTab !== "all") ? manualTab : detectedRoute.provider;
    const provData = snapshot?.providers?.[activeProvKey] || null;
    const subPool = activeProvKey === "antigravity" && (!manualTab || manualTab === "antigravity")
      ? detectedRoute.subPool
      : null;
    const finest = finestWindowFor(provData, subPool);

    let share = 1;
    let sev = "ok";
    let tip = "Subscription quotas";

    if (finest && typeof finest.remainingPercent === "number") {
      share = finest.remainingPercent / 100;
      sev = severityOfPct(finest.remainingPercent);
      const labelPrefix = finest.card ? `${activeProvKey} (${finest.card})` : activeProvKey;
      tip = `${labelPrefix}: ${formatPct(finest.remainingPercent)} left`;
    } else if (provData?.status === "error") {
      share = 1;
      sev = "warn";
      tip = `${activeProvKey}: quota unavailable`;
    }

    triggerBtn.className = `t3dq-trigger t3dq-sev-${sev}`;
    triggerBtn.title = tip;
    triggerBtn.setAttribute("aria-label", tip);
    triggerBtn.innerHTML = ringSvgHtml(share);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderProviderSectionHtml(provKey, nowMs) {
    const prov = snapshot?.providers?.[provKey];
    const updatedClock = formatClock(prov?.fetchedAt || snapshot?.fetchedAt);
    const planHtml = prov?.planTier ? `<span class="t3dq-plan"> · ${escapeHtml(prov.planTier)}</span>` : "";

    if (!prov || prov.status !== "ok" || !Array.isArray(prov.windows) || prov.windows.length === 0) {
      const errMsg = prov?.error || "Loading quota snapshot…";
      return `
        <div class="t3dq-section">
          <div class="t3dq-header">
            <span class="t3dq-title">${escapeHtml(provKey)}${planHtml}</span>
            ${updatedClock ? `<span class="t3dq-updated">Updated ${escapeHtml(updatedClock)}</span>` : ""}
          </div>
          <div class="t3dq-err-msg">${escapeHtml(errMsg)}</div>
        </div>
      `;
    }

    // Group windows by card (used by Antigravity: Gemini vs Claude & GPT)
    const groups = [];
    for (const w of prov.windows) {
      const cardName = w.card || "";
      const last = groups[groups.length - 1];
      if (last && last.card === cardName) {
        last.windows.push(w);
      } else {
        groups.push({ card: cardName, windows: [w] });
      }
    }

    const renderCols = (wins) => {
      const cols = Math.min(Math.max(wins.length, 1), 3);
      const colsHtml = wins.map((w) => {
        const rem = typeof w.remainingPercent === "number" ? w.remainingPercent : Math.max(0, 100 - Number(w.usedPercent || 0));
        const sev = severityOfPct(rem);
        const aux = w.resetAt ? `resets in ${formatCountdown(w.resetAt, nowMs)}` : "";
        return `
          <div class="t3dq-col">
            <div class="t3dq-label">${escapeHtml(w.label)}</div>
            <div class="t3dq-value">${escapeHtml(formatPct(rem))}</div>
            <div class="t3dq-bar"><div class="t3dq-fill t3dq-bg-${sev}" style="width:${Math.round(rem)}%"></div></div>
            ${aux ? `<div class="t3dq-aux"><span class="t3dq-dot t3dq-bg-${sev}"></span>${escapeHtml(aux)}</div>` : ""}
          </div>
        `;
      }).join("");
      return `<div class="t3dq-grid" style="--cols:${cols}">${colsHtml}</div>`;
    };

    let bodyHtml = "";
    if (groups.length <= 1 && !groups[0]?.card) {
      bodyHtml = renderCols(groups[0]?.windows || []);
    } else {
      bodyHtml = groups.map((g) => `
        <div class="t3dq-card-group">
          ${g.card ? `<div class="t3dq-card-subtitle">${escapeHtml(g.card)}</div>` : ""}
          ${renderCols(g.windows)}
        </div>
      `).join("");
    }

    return `
      <div class="t3dq-section">
        <div class="t3dq-header">
          <span class="t3dq-title">${escapeHtml(provKey)}${planHtml}</span>
          ${updatedClock ? `<span class="t3dq-updated">Updated ${escapeHtml(updatedClock)}</span>` : ""}
        </div>
        ${bodyHtml}
      </div>
    `;
  }

  function renderPanel() {
    if (!isOpen) {
      panelEl.style.display = "none";
      return;
    }
    const nowMs = Date.now();
    const activeTab = manualTab || detectedRoute.provider;
    const keysToShow = activeTab === "all" ? PROVIDER_ORDER : [activeTab];

    const sectionsHtml = keysToShow.map((k) => renderProviderSectionHtml(k, nowMs)).join("");
    const tabsHtml = [...PROVIDER_ORDER, "all"].map((tabKey) => {
      const isAct = activeTab === tabKey ? "1" : "0";
      if (tabKey === "all") {
        return `<button type="button" class="t3dq-tab" data-tab="all" data-active="${isAct}">all</button>`;
      }
      const sev = worstSeverityForProvider(snapshot?.providers?.[tabKey]);
      return `<button type="button" class="t3dq-tab" data-tab="${tabKey}" data-active="${isAct}"><span class="t3dq-tab-dot t3dq-bg-${sev}"></span>${escapeHtml(tabKey)}</button>`;
    }).join("");

    panelEl.innerHTML = `${sectionsHtml}<div class="t3dq-tabs">${tabsHtml}</div>`;
    panelEl.style.display = "block";
    positionPanel();
  }

  function positionPanel() {
    if (!isOpen || triggerBtn.getAttribute("data-hidden") === "1") return;
    const tr = triggerBtn.getBoundingClientRect();
    const vw = window.visualViewport?.width || window.innerWidth;
    const vh = window.visualViewport?.height || window.innerHeight;
    const vx = window.visualViewport?.offsetLeft || 0;
    const vy = window.visualViewport?.offsetTop || 0;

    const activeTab = manualTab || detectedRoute.provider;
    const targetWidth = activeTab === "codex" ? 276 : 332;
    const clampedW = Math.min(targetWidth, Math.max(220, vw - 2 * VIEWPORT_MARGIN));
    panelEl.style.width = `${clampedW}px`;

    const desiredLeft = tr.left + (tr.width - clampedW) / 2;
    const minLeft = vx + VIEWPORT_MARGIN;
    const maxLeft = Math.max(minLeft, vx + vw - VIEWPORT_MARGIN - clampedW);
    const left = Math.min(Math.max(desiredLeft, minLeft), maxLeft);

    const aboveRoom = tr.top - vy - GAP - VIEWPORT_MARGIN;
    const belowRoom = (vy + vh) - tr.bottom - GAP - VIEWPORT_MARGIN;

    panelEl.style.left = `${Math.round(left)}px`;
    if (aboveRoom >= 165 || aboveRoom >= belowRoom) {
      panelEl.style.top = "";
      panelEl.style.bottom = `${Math.round(window.innerHeight - tr.top + GAP)}px`;
      panelEl.style.maxHeight = `${Math.max(140, Math.round(aboveRoom))}px`;
    } else {
      panelEl.style.bottom = "";
      panelEl.style.top = `${Math.round(tr.bottom + GAP)}px`;
      panelEl.style.maxHeight = `${Math.max(140, Math.round(belowRoom))}px`;
    }
  }

  function syncAnchorAndPosition() {
    ensureMounted();
    const btn = findComposerModelPicker();

    if (currentAnchor && currentAnchor !== btn) {
      currentAnchor.removeAttribute("data-t3-quota-pad");
    }
    currentAnchor = btn;

    if (!btn) {
      triggerBtn.setAttribute("data-hidden", "1");
      if (typeof localBar !== "undefined") localBar.setAttribute("data-hidden", "1");
      if (isOpen) {
        isOpen = false;
        triggerBtn.setAttribute("aria-expanded", "false");
        panelEl.style.display = "none";
      }
      return;
    }

    if (btn.getAttribute("data-t3-quota-pad") !== "1") {
      btn.setAttribute("data-t3-quota-pad", "1");
    }

    const nextRoute = inferProviderFromPicker(btn);
    const routeKey = `${nextRoute.provider}:${nextRoute.subPool || ""}`;
    if (routeKey !== lastAutoKey) {
      lastAutoKey = routeKey;
      detectedRoute = nextRoute;
      if (manualTab !== "all") {
        manualTab = null; // Follow composer model switch automatically!
      }
      updateTriggerVisual();
      if (isOpen) renderPanel();
    }

    const r = btn.getBoundingClientRect();
    const left = Math.round(r.left - 30);
    const top = Math.round(r.top + (r.height - 28) / 2);

    // Check if anchor is clipped offscreen or occluded by a modal/sidebar drawer
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    if (r.width === 0 || r.height === 0 || left < 2 || r.bottom < 0 || r.top > vh || r.left > vw) {
      triggerBtn.setAttribute("data-hidden", "1");
      return;
    }

    const probeX = Math.min(vw - 2, Math.max(2, r.left + Math.min(12, r.width / 2)));
    const probeY = Math.min(vh - 2, Math.max(2, r.top + r.height / 2));
    const topEl = document.elementFromPoint(probeX, probeY);
    const occluded = topEl && !btn.contains(topEl) && !topEl.contains(btn) && topEl !== triggerBtn && !panelEl.contains(topEl);

    if (occluded) {
      triggerBtn.setAttribute("data-hidden", "1");
      return;
    }

    triggerBtn.style.left = `${left}px`;
    triggerBtn.style.top = `${top}px`;
    triggerBtn.setAttribute("data-hidden", "0");
    positionLocalBar(btn);

    if (isOpen) positionPanel();
  }

  async function fetchSnapshot() {
    try {
      const res = await fetch(`${SNAPSHOT_URL}?_=${Date.now()}`, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      if (!res.ok) return;
      const data = await res.json();
      if (data && typeof data === "object" && data.providers) {
        snapshot = data;
        updateTriggerVisual();
        if (isOpen) renderPanel();
      }
    } catch {}
  }

  // Event handlers
  triggerBtn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    isOpen = !isOpen;
    triggerBtn.setAttribute("aria-expanded", String(isOpen));
    if (isOpen) {
      void fetchSnapshot();
      renderPanel();
    } else {
      panelEl.style.display = "none";
    }
  });

  panelEl.addEventListener("click", (ev) => {
    const tabBtn = ev.target instanceof Element ? ev.target.closest("button[data-tab]") : null;
    if (!tabBtn) return;
    ev.stopPropagation();
    const chosen = tabBtn.getAttribute("data-tab");
    if (!chosen) return;
    if (chosen === "all") {
      manualTab = "all";
      try { localStorage.setItem(STORAGE_KEY_TAB, "all"); } catch {}
    } else {
      manualTab = chosen;
      try { localStorage.removeItem(STORAGE_KEY_TAB); } catch {}
    }
    updateTriggerVisual();
    renderPanel();
  });

  document.addEventListener("pointerdown", (ev) => {
    if (!isOpen) return;
    const t = ev.target;
    if (t instanceof Node && (triggerBtn.contains(t) || panelEl.contains(t))) return;
    isOpen = false;
    triggerBtn.setAttribute("aria-expanded", "false");
    panelEl.style.display = "none";
  }, true);

  document.addEventListener("keydown", (ev) => {
    if (isOpen && ev.key === "Escape") {
      isOpen = false;
      triggerBtn.setAttribute("aria-expanded", "false");
      panelEl.style.display = "none";
    }
  });

  let rafQueued = false;
  function scheduleSync() {
    if (rafQueued) return;
    rafQueued = true;
    requestAnimationFrame(() => {
      rafQueued = false;
      syncAnchorAndPosition();
    });
  }

  let localTelem = null;
  let ctxPopOpen = false;
  let ctxHoverTimer = null;
  const localBar = document.createElement("div");
  localBar.className = "t3lt-bar";
  localBar.setAttribute("data-hidden", "1");

  const ctxPop = document.createElement("div");
  ctxPop.className = "t3lt-pop";

  function renderCtxPopover(a, theme) {
    if (!ctxPop.isConnected && document.body) document.body.appendChild(ctxPop);
    if (!a || a.ctx_pct == null) { ctxPop.style.display = "none"; return; }
    ctxPop.setAttribute("data-theme", theme);
    const pct = Math.max(0, Math.min(100, a.ctx_pct));
    const maxTok = a.ctx_max || 131072;
    const usedTok = a.ctx_used || 0;
    const bd = a.ctx_breakdown || {
      system: Math.min(2000, Math.round(usedTok * 0.1)),
      tools: Math.min(12000, Math.round(usedTok * 0.2)),
      messages: Math.max(0, usedTok - Math.min(2000, Math.round(usedTok * 0.1)) - Math.min(12000, Math.round(usedTok * 0.2))),
    };
    const wSys = maxTok > 0 ? Math.max(0, (bd.system / maxTok) * 100) : 0;
    const wTool = maxTok > 0 ? Math.max(0, (bd.tools / maxTok) * 100) : 0;
    const wMsg = maxTok > 0 ? Math.max(0, (bd.messages / maxTok) * 100) : 0;

    const vramText = a.vram_total_gb != null
      ? `VRAM ${a.vram_used_gb ?? "—"} / ${a.vram_total_gb} GB`
      : (a.vram_used_gb != null ? `VRAM ${a.vram_used_gb} GB` : escapeHtml(a.label || "local"));
    const foot = a.panel_url
      ? `<div class="t3lt-pop-foot"><span>${vramText}</span><a href="${escapeHtml(a.panel_url)}" target="_blank" rel="noopener noreferrer">AI Panel ↗</a></div>`
      : `<div class="t3lt-pop-foot"><span>${escapeHtml(a.label)}</span><span>${escapeHtml(a.provider || "cloud")}</span></div>`;

    ctxPop.innerHTML =
      `<div class="t3lt-pop-head">` +
        `<div><span class="t3lt-pop-pct">${Math.round(pct)}%</span><span class="t3lt-pop-sub">of context used</span></div>` +
        `<div class="t3lt-pop-cap">~${fmtTokShort(usedTok)} / ${fmtTokShort(maxTok)}</div>` +
      `</div>` +
      `<div class="t3lt-pop-track">` +
        (wSys > 0 ? `<div class="t3lt-pop-seg" style="width:${wSys.toFixed(2)}%;background:#9ca3af"></div>` : "") +
        (wTool > 0 ? `<div class="t3lt-pop-seg" style="width:${wTool.toFixed(2)}%;background:#a78bfa"></div>` : "") +
        (wMsg > 0 ? `<div class="t3lt-pop-seg" style="width:${wMsg.toFixed(2)}%;background:#3b82f6"></div>` : "") +
      `</div>` +
      `<div class="t3lt-pop-rows">` +
        `<div class="t3lt-pop-row"><span class="t3lt-pop-lbl"><span class="t3lt-pop-sw" style="background:#9ca3af"></span>System prompt</span><span class="t3lt-pop-val">~${fmtTokShort(bd.system)}</span></div>` +
        `<div class="t3lt-pop-row"><span class="t3lt-pop-lbl"><span class="t3lt-pop-sw" style="background:#a78bfa"></span>Tool definitions</span><span class="t3lt-pop-val">~${fmtTokShort(bd.tools)}</span></div>` +
        `<div class="t3lt-pop-row"><span class="t3lt-pop-lbl"><span class="t3lt-pop-sw" style="background:#3b82f6"></span>Messages</span><span class="t3lt-pop-val">~${fmtTokShort(bd.messages)}</span></div>` +
      `</div>` +
      foot;
  }

  function positionCtxPopover() {
    const btn = localBar.querySelector(".t3lt-ctx-btn");
    if (!ctxPopOpen || !btn) { ctxPop.style.display = "none"; return; }
    const a = resolveTelemetryItem(currentAnchor);
    if (!a || a.ctx_pct == null) { ctxPop.style.display = "none"; return; }
    const theme = localBar.getAttribute("data-theme") || "dark";
    renderCtxPopover(a, theme);
    ctxPop.style.display = "block";
    const br = btn.getBoundingClientRect();
    const pw = ctxPop.offsetWidth || 288;
    const ph = ctxPop.offsetHeight || 168;
    const vw = window.innerWidth;
    const left = Math.round(Math.max(12, Math.min(vw - pw - 12, br.left)));
    const top = Math.round(Math.max(12, br.top - ph - 10));
    ctxPop.style.left = `${left}px`;
    ctxPop.style.top = `${top}px`;
  }

  localBar.addEventListener("click", (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest(".t3lt-ctx-btn") : null;
    if (!btn) return;
    ev.stopPropagation();
    ctxPopOpen = !ctxPopOpen;
    btn.setAttribute("data-open", ctxPopOpen ? "1" : "0");
    positionCtxPopover();
  });
  localBar.addEventListener("pointerenter", (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest(".t3lt-ctx-btn") : null;
    if (!btn) return;
    clearTimeout(ctxHoverTimer);
    ctxPopOpen = true;
    btn.setAttribute("data-open", "1");
    positionCtxPopover();
  }, true);
  localBar.addEventListener("pointerleave", () => {
    ctxHoverTimer = setTimeout(() => {
      if (!ctxPop.matches(":hover")) {
        ctxPopOpen = false;
        ctxPop.style.display = "none";
        const btn = localBar.querySelector(".t3lt-ctx-btn");
        if (btn) btn.setAttribute("data-open", "0");
      }
    }, 180);
  });
  ctxPop.addEventListener("pointerenter", () => clearTimeout(ctxHoverTimer));
  ctxPop.addEventListener("pointerleave", () => {
    ctxHoverTimer = setTimeout(() => {
      ctxPopOpen = false;
      ctxPop.style.display = "none";
      const btn = localBar.querySelector(".t3lt-ctx-btn");
      if (btn) btn.setAttribute("data-open", "0");
    }, 160);
  });
  document.addEventListener("pointerdown", (ev) => {
    if (!ctxPopOpen) return;
    const t = ev.target;
    if (t instanceof Node && (localBar.contains(t) || ctxPop.contains(t))) return;
    ctxPopOpen = false;
    ctxPop.style.display = "none";
    const btn = localBar.querySelector(".t3lt-ctx-btn");
    if (btn) btn.setAttribute("data-open", "0");
  }, true);

  function fmtTokShort(n) {
    if (n == null || !Number.isFinite(n)) return "—";
    if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + "M";
    if (n >= 1000) return (n / 1000).toFixed(n >= 100_000 ? 0 : 1) + "K";
    return String(Math.round(n));
  }

  function getCurrentThreadId() {
    const m = window.location.href.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i);
    return m ? m[0].toLowerCase() : null;
  }

  function pickerMatchesItem(pickerText, item) {
    if (!pickerText || !item) return true;
    const p = pickerText.toLowerCase();
    const m = ((item.model || "") + " " + (item.label || "") + " " + (item.provider || "")).toLowerCase();
    if (Array.isArray(item.match_tokens) && item.match_tokens.some((tok) => tok && p.includes(String(tok).toLowerCase()))) {
      return true;
    }
    if (item.local_id && p.includes(String(item.local_id).toLowerCase())) {
      return true;
    }
    if (p.includes("neon")) return m.includes("neon");
    if (p.includes("carbon")) return m.includes("carbon");
    if (p.includes("helium")) return m.includes("helium");
    if (p.includes("hydrogen")) return m.includes("hydrogen");
    if (p.includes("claude")) return m.includes("claude");
    if (p.includes("gpt") || p.includes("codex") || p.includes("sol") || p.includes("astra") || p.includes("terra")) {
      return m.includes("gpt") || m.includes("codex") || m.includes("sol") || m.includes("astra") || m.includes("terra");
    }
    if (item.label && p.includes(String(item.label).toLowerCase())) {
      return true;
    }
    return true;
  }

  function pickerMatchesLocalActive(pickerText, active) {
    if (!pickerText || !active) return false;
    const p = pickerText.toLowerCase();
    if (Array.isArray(active.match_tokens) && active.match_tokens.some((tok) => tok && p.includes(String(tok).toLowerCase()))) {
      return true;
    }
    if (active.id && p.includes(String(active.id).toLowerCase())) {
      return true;
    }
    if (active.label && p.includes(String(active.label).toLowerCase())) {
      return true;
    }
    return false;
  }

  function resolveTelemetryItem(anchorBtn) {
    if (!localTelem) return null;
    const pickerText = anchorBtn ? (anchorBtn.textContent || "").trim() : "";
    const active = localTelem.active || null;
    const isLocalPicker = pickerMatchesLocalActive(pickerText, active);

    const tid = getCurrentThreadId();
    const threads = localTelem.threads || {};
    if (tid && threads[tid] && pickerMatchesItem(pickerText, threads[tid])) {
      return threads[tid];
    }
    // If picker explicitly selects the active local model, prefer live local telemetry
    if (isLocalPicker && active) {
      return active;
    }
    // Match the most recent thread using the same model family as the composer picker
    for (const item of Object.values(threads)) {
      if (pickerMatchesItem(pickerText, item)) {
        return item;
      }
    }
    return isLocalPicker ? active : null;
  }

  function renderLocalBar(anchorBtn) {
    const a = resolveTelemetryItem(anchorBtn || currentAnchor);
    if (!a) {
      localBar.setAttribute("data-hidden", "1");
      return;
    }
    const theme = document.documentElement.classList.contains("dark") || getComputedStyle(document.body).backgroundColor.match(/rgba?\((\d+)/)?.[1] < 128 ? "dark" : "light";
    localBar.setAttribute("data-theme", theme);
    if (a.panel_url) {
      localBar.href = a.panel_url;
      localBar.style.cursor = "pointer";
      localBar.title = "Open local AI panel";
    } else {
      localBar.removeAttribute("href");
      localBar.style.cursor = "default";
      localBar.title = `${a.label} (${a.provider || "cloud"})`;
    }

    const decStr = a.decode_tps != null ? a.decode_tps.toFixed(1) : "—";
    const preStr = a.prefill_tps != null ? Math.round(a.prefill_tps) : null;
    const cacheStr = a.cache_hit_pct != null ? `${Math.round(a.cache_hit_pct)}%` : null;
    const turnsStr = a.turns != null ? `${a.turns} turns` : a.label;
    const dispTok = fmtTokShort(a.total_tokens != null ? a.total_tokens : a.ctx_used);
    const hasCtxPct = a.ctx_pct != null;
    const pct = hasCtxPct ? Math.max(0, Math.min(100, a.ctx_pct)) : 0;
    const pctStr = hasCtxPct ? `${Math.round(pct)}%` : "";
    const ringColor = pct >= 90 ? "#ef4444" : pct >= 70 ? "#f59e0b" : "currentColor";
    const r = 5.0, c = 2 * Math.PI * r;
    const dash = ((pct / 100) * c).toFixed(2);

    const speedTxt = preStr != null
      ? `${turnsStr}<span class="t3lt-sep">·</span>Dec ${decStr} / Pre ${preStr} tok/s`
      : `${turnsStr}<span class="t3lt-sep">·</span>${decStr} tok/s`;

    const tokTxt = cacheStr != null
      ? `${dispTok} tok<span class="t3lt-sep">·</span>Cache hit ${cacheStr}`
      : `${dispTok} tok`;

    const ringPart = hasCtxPct
      ? `<button type="button" class="t3lt-ctx-btn" data-open="${ctxPopOpen ? "1" : "0"}">` +
          `<svg class="t3lt-ring" viewBox="0 0 14 14"><circle cx="7" cy="7" r="${r}" fill="none" stroke="currentColor" stroke-opacity="0.24" stroke-width="1.8"/><circle cx="7" cy="7" r="${r}" fill="none" stroke="${ringColor}" stroke-width="1.8" stroke-dasharray="${dash} ${c.toFixed(2)}" stroke-linecap="round"/></svg>` +
          `<span>${pctStr}</span>` +
        `</button>`
      : "";

    localBar.innerHTML =
      `<span class="t3lt-item" title="${a.label}${a.is_live ? " (推論中)" : ""}">` +
        (a.is_live ? `<span class="t3lt-live-dot"></span>` : `<svg class="t3lt-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 14l4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/></svg>`) +
        `<span>${speedTxt}</span>` +
      `</span>` +
      `<span class="t3lt-item" title="トークン統計">` +
        `<svg class="t3lt-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4 3 9 3s9-1.34 9-3"/></svg>` +
        `<span>${tokTxt}</span>` +
      `</span>` +
      ringPart;
  }

  let paddedComposer = null;
  function positionLocalBar(anchorBtn) {
    if (!localBar.isConnected && document.body) document.body.appendChild(localBar);
    const a = resolveTelemetryItem(anchorBtn);
    if (!a || !anchorBtn) {
      localBar.setAttribute("data-hidden", "1");
      if (paddedComposer) { paddedComposer.removeAttribute("data-t3-dsh-bar-pad"); paddedComposer = null; }
      return;
    }
    renderLocalBar(anchorBtn);
    let box = anchorBtn.closest("form") || anchorBtn.closest("[data-composer]") || anchorBtn.parentElement;
    let cur = anchorBtn.parentElement;
    for (let i = 0; i < 6 && cur && cur !== document.body; i++) {
      const cr = cur.getBoundingClientRect();
      if (cr.width >= 320 && cr.height >= 48 && cr.height <= 320) box = cur;
      cur = cur.parentElement;
    }
    if (box && paddedComposer !== box) {
      if (paddedComposer) paddedComposer.removeAttribute("data-t3-dsh-bar-pad");
      box.setAttribute("data-t3-dsh-bar-pad", "1");
      paddedComposer = box;
    }
    const br = (box || anchorBtn).getBoundingClientRect();
    const vw = window.innerWidth, vh = window.innerHeight;
    if (br.width < 120 || br.bottom < 0 || br.top > vh) {
      localBar.setAttribute("data-hidden", "1");
      return;
    }
    localBar.setAttribute("data-hidden", "0");
    const bw = localBar.offsetWidth || 420;
    const bh = localBar.offsetHeight || 20;
    const left = Math.round(Math.max(8, Math.min(vw - bw - 8, br.left + (br.width - bw) / 2)));
    const top = Math.min(vh - bh - 3, Math.round(br.bottom + 4));
    localBar.style.left = `${left}px`;
    localBar.style.top = `${top}px`;
  }

  async function fetchLocalTelemetry() {
    if (document.hidden) return;
    try {
      const res = await fetch(`${LOCAL_TELEM_URL}?_=${Date.now()}`, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      if (!res.ok) return;
      const data = await res.json();
      if (data && typeof data === "object") {
        localTelem = data;
        renderLocalBar();
        positionLocalBar(currentAnchor);
      }
    } catch {}
  }

  const mo = new MutationObserver(scheduleSync);
  const startBoot = () => {
    ensureMounted();
    mo.observe(document.documentElement, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["aria-label", "class", "style", "data-state"],
    });
    window.addEventListener("resize", scheduleSync, { passive: true });
    window.addEventListener("scroll", scheduleSync, { capture: true, passive: true });
    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", scheduleSync, { passive: true });
      window.visualViewport.addEventListener("scroll", scheduleSync, { passive: true });
    }
    scheduleSync();
    void fetchSnapshot();
    void fetchLocalTelemetry();
    setInterval(() => {
      void fetchSnapshot();
      scheduleSync();
    }, POLL_MS);
    setInterval(() => {
      void fetchLocalTelemetry();
    }, LOCAL_POLL_MS);
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", startBoot, { once: true });
  } else {
    startBoot();
  }
})();
