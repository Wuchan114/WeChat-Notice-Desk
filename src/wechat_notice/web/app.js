/* global window, document, fetch, FormData */
"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const state = {
  page: "inbox",
  dashboard: null,
  notices: [],
  filters: { status: "new", importance: "", category: "", q: "" },
  events: [],
  calMonth: new Date(new Date().getFullYear(), new Date().getMonth(), 1),
  selectedDate: "",
  settings: null,
  groupsData: null,
  groupFilter: "all",
  groupQuery: "",
  groupSort: "wechat",
  lastRunKey: undefined,
  pollBusy: false,
  sourceAvailable: null,
  pendingSettingsDirty: false,
};

const PAGE_META = {
  inbox: { eyebrow: "INBOX", title: "通知收件箱" },
  calendar: { eyebrow: "CALENDAR", title: "日程" },
  groups: { eyebrow: "GROUPS", title: "群组" },
  settings: { eyebrow: "SETTINGS", title: "设置" },
};

const CATEGORY_LABEL = {
  deadline: "截止待办",
  event: "会议活动",
  announcement: "公告提醒",
  opportunity: "机会资源",
  info: "一般资讯",
  social: "零散约定",
};

const IMPORTANCE_LABEL = { high: "高重要", medium: "中重要", low: "低重要" };
const KIND_LABEL = {
  text: "文本",
  quote: "引用回复",
  link: "链接卡片",
  file: "文件",
  location: "位置",
  voice: "语音",
  system: "系统消息",
  image: "图片",
  video: "视频",
  emoji: "表情",
  transfer: "转账",
  unknown: "其他",
};

const WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
const MONTH_SHORT = ["1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"];

// -------------------------------------------------------------------- security
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[ch]);
}

function safeUrl(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  try {
    const url = new URL(raw, window.location.origin);
    if (url.protocol === "http:" || url.protocol === "https:") return url.href;
  } catch (_err) {
    // ignore invalid URLs
  }
  return "";
}

// ----------------------------------------------------------------------- HTTP
async function api(path, options = {}) {
  const init = {
    method: options.method || "GET",
    headers: { Accept: "application/json" },
    ...options,
  };
  delete init.body;
  if (options.body !== undefined) {
    init.headers = { ...init.headers, "Content-Type": "application/json" };
    init.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (_err) {
    throw new Error("无法连接本机服务，请确认 WeChat Notice Desk 仍在运行。");
  }
  const contentType = response.headers.get("content-type") || "";
  let payload = null;
  if (contentType.includes("application/json")) {
    try {
      payload = await response.json();
    } catch (_err) {
      payload = null;
    }
  } else {
    payload = await response.text();
  }
  if (!response.ok) {
    let detail = payload && payload.detail;
    if (Array.isArray(detail)) {
      detail = detail.map((item) => item.msg || "参数不正确").join("；");
    }
    if (detail && typeof detail === "object") detail = JSON.stringify(detail);
    throw new Error(detail || `请求失败（${response.status}）`);
  }
  return payload;
}

// ---------------------------------------------------------------------- utils
function debounce(fn, delay = 250) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), delay);
  };
}

function pad2(number) {
  return String(number).padStart(2, "0");
}

function dateKey(date) {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

function parseDateKey(key) {
  const [year, month, day] = String(key).split("-").map(Number);
  return new Date(year, (month || 1) - 1, day || 1);
}

function todayKey() {
  return dateKey(new Date());
}

function formatNumber(value) {
  const num = Number(value || 0);
  return Number.isFinite(num) ? num.toLocaleString("zh-CN") : "0";
}

function formatTokens(total) {
  const value = Number(total || 0);
  if (!value) return "";
  return value >= 10000 ? `${(value / 10000).toFixed(1)} 万` : formatNumber(value);
}

function formatUtc(iso, withSeconds = false) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  const options = {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  };
  if (withSeconds) options.second = "2-digit";
  try {
    return new Intl.DateTimeFormat("zh-CN", options).format(date);
  } catch (_err) {
    return date.toLocaleString();
  }
}

function formatTimeOnly(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(date);
  } catch (_err) {
    return "";
  }
}

function formatClockTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(date);
  } catch (_err) {
    return "";
  }
}

function formatShortDateTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(date);
  } catch (_err) {
    return "";
  }
}

function relativeTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const diff = Date.now() - date.getTime();
  if (diff < 0) return formatShortDateTime(iso);
  if (diff < 60 * 1000) return "刚刚";
  if (diff < 60 * 60 * 1000) return `${Math.floor(diff / 60000)} 分钟前`;
  if (diff < 24 * 60 * 60 * 1000) return `${Math.floor(diff / 3600000)} 小时前`;
  if (diff < 7 * 24 * 60 * 60 * 1000) return `${Math.floor(diff / 86400000)} 天前`;
  return new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric" }).format(date);
}

function parseLocalDateTime(value) {
  const raw = String(value || "").trim();
  if (!raw) return null;
  if (raw.length === 10) {
    const d = parseDateKey(raw);
    d.setHours(23, 59, 59, 0);
    return d;
  }
  const d = new Date(raw);
  return Number.isNaN(d.getTime()) ? null : d;
}

function formatLocalSchedule(value, allDay = false) {
  if (!value) return "";
  const raw = String(value);
  if (raw.length === 10) {
    const date = parseDateKey(raw);
    const currentYear = new Date().getFullYear();
    const yearPrefix = date.getFullYear() === currentYear ? "" : `${date.getFullYear()}年`;
    return `${yearPrefix}${date.getMonth() + 1}月${date.getDate()}日`;
  }
  const [datePart, timePart] = raw.split("T");
  const [year, month, day] = datePart.split("-").map(Number);
  const hhmm = timePart ? timePart.slice(0, 5) : "";
  const currentYear = new Date().getFullYear();
  const yearPrefix = year === currentYear ? "" : `${year}年`;
  let out = `${yearPrefix}${month}月${day}日`;
  if (hhmm && !allDay) out += ` ${hhmm}`;
  return out;
}

function formatEventRange(event) {
  const start = event.start_at;
  const end = event.end_at;
  if (event.all_day) {
    if (end && end !== start) {
      return `${formatLocalSchedule(start, true)} – ${formatLocalSchedule(end, true)} · 全天`;
    }
    return `${formatLocalSchedule(start, true)} · 全天`;
  }
  const startDate = String(start).slice(0, 10);
  const endDate = end ? String(end).slice(0, 10) : "";
  if (!end) return formatLocalSchedule(start, false);
  if (endDate === startDate) return `${formatLocalSchedule(start, false)} – ${String(end).slice(11, 16)}`;
  return `${formatLocalSchedule(start, false)} – ${formatLocalSchedule(end, false)}`;
}

function formatEpochLocal(epochSeconds) {
  const date = new Date(Number(epochSeconds || 0) * 1000);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function formatDurationShort(startIso, endIso) {
  const start = new Date(startIso).getTime();
  const end = new Date(endIso).getTime();
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return "";
  const seconds = Math.round((end - start) / 1000);
  if (seconds < 60) return `${seconds} 秒`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} 分钟`;
  return `${(seconds / 3600).toFixed(seconds < 36000 ? 1 : 0)} 小时`;
}

function toast(message, type = "info", timeout = 4200) {
  const stack = $("#toasts");
  const item = document.createElement("div");
  item.className = `toast ${type}`;
  item.textContent = message;
  stack.appendChild(item);
  window.setTimeout(() => {
    item.classList.add("leaving");
    window.setTimeout(() => item.remove(), 260);
  }, timeout);
}

function setButtonBusy(button, busy, busyLabel) {
  if (!button) return;
  const label = button.querySelector("span") || button;
  if (!button.dataset.originalLabel) button.dataset.originalLabel = label.textContent;
  button.disabled = busy;
  if (busy && busyLabel) label.textContent = busyLabel;
  if (!busy) label.textContent = button.dataset.originalLabel || label.textContent;
}

// ------------------------------------------------------------------ navigation
function closeMobileNav() {
  $(".sidebar").classList.remove("open");
}

async function goTo(page, options = {}) {
  if (!PAGE_META[page]) page = "inbox";
  state.page = page;
  $$(".nav-item").forEach((button) => button.classList.toggle("active", button.dataset.page === page));
  $$(".page").forEach((section) => section.classList.toggle("active", section.dataset.pageName === page));
  $("#pageEyebrow").textContent = PAGE_META[page].eyebrow;
  $("#pageTitle").textContent = PAGE_META[page].title;
  closeMobileNav();
  if (options.updateHash !== false) {
    try {
      window.history.replaceState(null, "", `#${page}`);
    } catch (_err) {
      // file:// and embedded webviews may restrict history; navigation still works.
    }
  }
  try {
    if (page === "inbox") await loadNotices();
    if (page === "calendar") await loadEvents();
    if (page === "groups") await loadGroups();
    if (page === "settings") {
      await Promise.all([loadSettings(), loadRuns()]);
    }
  } catch (err) {
    toast(err.message || "加载页面失败", "error");
  }
}

async function refreshCurrentPage() {
  if (state.page === "inbox") await loadNotices();
  if (state.page === "calendar") await loadEvents();
  if (state.page === "groups") await loadGroups({ quiet: true });
  if (state.page === "settings") await loadRuns();
}

// ------------------------------------------------------------- dashboard/status
function applySidebarState() {
  const dashboard = state.dashboard;
  if (!dashboard) return;
  const llmOk = Boolean(dashboard.llm && dashboard.llm.configured);
  $("#sideLlmDot").className = `status-dot ${llmOk ? "ok" : "warn"}`;
  $("#sideLlmText").textContent = llmOk ? "已连接" : "未配置";
  $("#sideVersion").textContent = `v${dashboard.version || "0.1.0"}`;
  const high = Number(dashboard.counts?.notices_high_new || 0);
  const badge = $("#navHighBadge");
  badge.hidden = high === 0;
  badge.textContent = high > 99 ? "99+" : String(high);
  $("#navGroupCount").textContent = dashboard.counts?.groups_enabled ? `${dashboard.counts.groups_enabled}` : "";
}

function renderDashboard() {
  const d = state.dashboard;
  if (!d) return;
  const c = d.counts || {};
  $("#statHigh").textContent = formatNumber(c.notices_high_new);
  $("#statNew").textContent = formatNumber(c.notices_new);
  $("#statPending").textContent = formatNumber(c.pending_messages);
  $("#statEvents").textContent = formatNumber(c.events_upcoming);
  $("#llmNotice").hidden = Boolean(d.llm && d.llm.configured);
  $("#staleNotice").hidden = Number(c.groups_enabled || 0) > 0;
  applySidebarState();

  const sync = d.sync || {};
  const run = sync.last_run;
  const running = Boolean(sync.running);
  const dot = $("#syncDot");
  const stateText = $("#syncStateText");
  const subText = $("#syncSubText");
  const btn = $("#btnSync");
  const btnLabel = $("#btnSyncLabel");

  btn.classList.toggle("loading", running);
  btn.disabled = running;
  btnLabel.textContent = running ? "正在同步…" : "立即同步";

  if (running) {
    dot.className = "live-dot busy";
    stateText.textContent = sync.current_trigger === "scheduled" ? "定时刷新与同步中…" : "正在刷新快照并同步…";
    subText.textContent = "先刷新 WeChatDataAnalysis 快照，再提取并分析新消息";
    return;
  }
  if (!run) {
    dot.className = "live-dot";
    stateText.textContent = "尚未同步";
    subText.textContent = "每 5 分钟自动刷新并同步";
    return;
  }
  const statusMap = { success: "上次同步成功", partial: "上次同步部分完成", failed: "上次同步失败", running: "同步中…" };
  stateText.textContent = statusMap[run.status] || "同步状态未知";
  dot.className = `live-dot ${run.status === "success" ? "ok" : run.status === "failed" ? "err" : "warn"}`;
  const next = sync.next_run_at ? formatTimeOnly(sync.next_run_at) : "";
  const when = run.finished_at ? relativeTime(run.finished_at) : "刚刚";
  subText.textContent = `${when}${next ? ` · 下次 ${next}` : ""}`;
  const btnState = btn;
  btnState.title = run.error || "";
}

async function loadDashboard(options = {}) {
  try {
    const data = await api("/api/dashboard");
    state.dashboard = data;
    renderDashboard();
    const run = data.sync?.last_run || null;
    const runKey = run ? `${run.id}:${run.status}` : null;
    if (state.lastRunKey === undefined) {
      state.lastRunKey = runKey;
    } else if (runKey && runKey !== state.lastRunKey && !data.sync?.running) {
      state.lastRunKey = runKey;
      if (run.status === "success") toast("同步完成，通知流已更新");
      else if (run.status === "partial") toast("同步部分完成，可能有群或消息分析失败", "warn");
      else if (run.status === "failed") toast("上次同步失败，请检查数据源或同步记录", "error");
      await refreshCurrentPage();
    } else {
      state.lastRunKey = runKey;
    }
  } catch (err) {
    if (!options.silent) toast(err.message || "无法读取运行状态", "error");
  }
}

async function checkSourceStatus(force = false) {
  try {
    const data = await api("/api/source/status");
    state.sourceAvailable = Boolean(data.available);
    const dot = $("#sideSourceDot");
    dot.className = `status-dot ${data.available ? "ok" : "off"}`;
    $("#sideSourceText").textContent = data.available ? "在线" : "未连接";
    if (data.available && state.page === "groups") {
      const alert = $("#sourceAlert");
      if (alert) alert.hidden = true;
    }
    if (!data.available) $("#sideSourceText").title = data.error || "";
  } catch (_err) {
    state.sourceAvailable = false;
    $("#sideSourceDot").className = "status-dot off";
    $("#sideSourceText").textContent = "未知";
  }
}

async function triggerSync() {
  const button = $("#btnSync");
  if (button.disabled) return;
  button.disabled = true;
  button.classList.add("loading");
  $("#btnSyncLabel").textContent = "正在启动…";
  try {
    await api("/api/sync", { method: "POST" });
    toast("已开始同步，完成后会自动刷新通知流");
    await loadDashboard({ silent: true });
    // Short sync runs can finish before the regular 5-second dashboard poll.
    // Check a few times shortly after starting so the UI feels responsive.
    window.setTimeout(pollRuntime, 700);
    window.setTimeout(pollRuntime, 1800);
    window.setTimeout(pollRuntime, 3200);
  } catch (err) {
    toast(err.message || "启动同步失败", "error");
    button.disabled = false;
    button.classList.remove("loading");
    $("#btnSyncLabel").textContent = "立即同步";
  }
}

async function pollRuntime() {
  if (document.hidden || state.pollBusy) return;
  state.pollBusy = true;
  try {
    await loadDashboard({ silent: true });
  } finally {
    state.pollBusy = false;
  }
}

// ------------------------------------------------------------------- inbox UI
async function loadNotices() {
  const list = $("#noticeList");
  if (!state.notices.length) list.innerHTML = '<div class="loading-block">正在读取通知流…</div>';
  const params = new URLSearchParams();
  if (state.filters.status) params.set("status", state.filters.status);
  if (state.filters.importance) params.set("importance", state.filters.importance);
  if (state.filters.category) params.set("category", state.filters.category);
  if (state.filters.q.trim()) params.set("q", state.filters.q.trim());
  params.set("limit", "300");
  try {
    const data = await api(`/api/notices?${params.toString()}`);
    state.notices = data.items || [];
    renderNotices();
  } catch (err) {
    list.innerHTML = `<div class="empty-state"><div class="empty-symbol">!</div><h3>通知流加载失败</h3><p>${escapeHtml(err.message || "请稍后再试")}</p></div>`;
  }
}

function hasActiveNoticeFilters() {
  return Boolean(state.filters.importance || state.filters.category || state.filters.q.trim());
}

function noticeEmptyState() {
  const filtersActive = hasActiveNoticeFilters() || state.filters.status !== "new";
  if (filtersActive) {
    return `<div class="empty-state">
      <div class="empty-symbol">⌕</div>
      <h3>没有符合条件的通知</h3>
      <p>换一个筛选条件，或清除搜索内容后再看看。</p>
      <div class="empty-actions"><button type="button" class="btn btn-ghost btn-small" data-notice-action="clear-filters">清除筛选</button></div>
    </div>`;
  }
  const groups = Number(state.dashboard?.counts?.groups_enabled || 0);
  const pending = Number(state.dashboard?.counts?.pending_messages || 0);
  if (groups === 0) {
    return `<div class="empty-state">
      <div class="empty-symbol">✦</div>
      <h3>从选择第一个通知群开始</h3>
      <p>只有你主动启用的群会被读取。选好群之后点击“立即同步”，重要通知会在这里被整理成卡片。</p>
      <div class="empty-actions"><button type="button" class="btn btn-primary" data-goto="groups">去选择群组</button></div>
    </div>`;
  }
  if (pending > 0) {
    return `<div class="empty-state">
      <div class="empty-symbol">◌</div>
      <h3>已读到新消息，正在等待分析</h3>
      <p>现在有 ${formatNumber(pending)} 条消息排队等待 AI 分析。下次定时同步或点击“立即同步”后会生成摘要。</p>
    </div>`;
  }
  return `<div class="empty-state">
    <div class="empty-symbol">✓</div>
    <h3>这里暂时很安静</h3>
    <p>当前没有需要处理的新通知。下一次同步会继续检查你启用的群。</p>
  </div>`;
}

function noticeScheduleHtml(notice) {
  const chips = [];
  if (notice.event_start) {
    let text = formatLocalSchedule(notice.event_start, notice.all_day);
    if (notice.event_end) text += ` – ${formatLocalSchedule(notice.event_end, notice.all_day)}`;
    chips.push(`<span class="meta-item schedule-chip"><span class="meta-icon">◷</span><span>活动 <strong>${escapeHtml(text)}</strong></span></span>`);
  } else if (notice.due_at) {
    const dueDate = parseLocalDateTime(notice.due_at);
    const urgent = dueDate && dueDate.getTime() - Date.now() <= 48 * 3600 * 1000;
    chips.push(`<span class="meta-item schedule-chip ${urgent ? "urgent" : ""}"><span class="meta-icon">◷</span><span>截止 <strong>${escapeHtml(formatLocalSchedule(notice.due_at, notice.all_day))}</strong></span></span>`);
  }
  if (notice.location) {
    chips.push(`<span class="meta-item"><span class="meta-icon">⌖</span>${escapeHtml(notice.location)}</span>`);
  }
  const link = safeUrl(notice.url);
  if (link) {
    chips.push(`<a class="meta-item" href="${escapeHtml(link)}" target="_blank" rel="noopener noreferrer">查看链接 ↗</a>`);
  }
  if (notice.confidence !== undefined && notice.confidence !== null) {
    chips.push(`<span class="meta-item"><span class="meta-icon">◇</span>AI 置信度 <strong>${Math.round(Number(notice.confidence) * 100)}%</strong></span>`);
  }
  return chips.join("");
}

function noticeActionsHtml(notice) {
  const pieces = [];
  const hasTime = Boolean(notice.event_start || notice.due_at);
  if (notice.event_id) {
    pieces.push('<button type="button" class="btn btn-mini btn-schedule scheduled" data-goto="calendar">已加入日程 ↗</button>');
  } else if (hasTime) {
    pieces.push('<button type="button" class="btn btn-mini btn-schedule" data-notice-action="schedule">＋ 加入日程</button>');
  } else {
    pieces.push('<span class="btn btn-mini disabled" title="通知中没有明确的日期或时间">缺少时间</span>');
  }
  if (notice.status === "new") {
    pieces.push('<button type="button" class="btn btn-mini plain done" data-notice-action="done">✓ 完成</button>');
    pieces.push('<button type="button" class="btn btn-mini plain" data-notice-action="dismiss">忽略</button>');
  } else {
    pieces.push('<button type="button" class="btn btn-mini plain" data-notice-action="reopen">重新打开</button>');
  }
  return pieces.join("");
}

function noticeCardHtml(notice) {
  const importance = ["high", "medium", "low"].includes(notice.importance) ? notice.importance : "low";
  const category = CATEGORY_LABEL[notice.category] || CATEGORY_LABEL.info;
  const title = escapeHtml(notice.title);
  const summary = escapeHtml(notice.summary);
  return `<article class="notice-card importance-${importance}" data-notice-id="${notice.id}">
    <div class="notice-accent"></div>
    <div class="notice-main">
      <div class="notice-top">
        <div class="badge-row">
          <span class="importance-badge importance-${importance}"><i></i>${IMPORTANCE_LABEL[importance]}</span>
          <span class="category-badge">${escapeHtml(category)}</span>
          <span class="group-chip">${escapeHtml(notice.group_name || "未知群")}</span>
        </div>
        <span class="notice-received" title="整理时间">${escapeHtml(relativeTime(notice.created_at))}</span>
      </div>
      <h3 class="notice-title">${title}</h3>
      <p class="notice-summary">${summary}</p>
      ${notice.action_required ? `<div class="action-box"><span>我要做</span><strong>${escapeHtml(notice.action_required)}</strong></div>` : ""}
      <div class="notice-meta">${noticeScheduleHtml(notice)}</div>
      ${notice.importance_reason ? `<div class="reason-line">判断依据：${escapeHtml(notice.importance_reason)}</div>` : ""}
      <div class="notice-bottom">
        <button type="button" class="source-toggle" data-source-toggle="${notice.id}" aria-expanded="false">查看原文 <b>${notice.source_count || 0}</b><span class="caret">▾</span></button>
        <div class="notice-actions">${noticeActionsHtml(notice)}</div>
      </div>
      <div class="source-panel" id="source-panel-${notice.id}" hidden></div>
    </div>
  </article>`;
}

function renderNotices() {
  const list = $("#noticeList");
  if (!state.notices.length) {
    list.innerHTML = noticeEmptyState();
    return;
  }
  list.innerHTML = state.notices.map(noticeCardHtml).join("");
}

async function toggleNoticeSources(noticeId, button) {
  const panel = document.getElementById(`source-panel-${noticeId}`);
  if (!panel) return;
  const willOpen = panel.hidden;
  panel.hidden = !willOpen;
  button.classList.toggle("open", willOpen);
  button.setAttribute("aria-expanded", String(willOpen));
  if (!willOpen || panel.dataset.loaded === "1") return;
  panel.innerHTML = '<div class="source-loading">正在读取原文…</div>';
  try {
    const detail = await api(`/api/notices/${noticeId}`);
    const sources = detail.sources || [];
    if (!sources.length) {
      panel.innerHTML = '<div class="source-error">本地原文库中暂时找不到这条通知的原文。</div>';
    } else {
      panel.innerHTML = sources.map((source) => {
        const bodyParts = [];
        if (source.title && source.title !== source.text) bodyParts.push(source.title);
        if (source.text) bodyParts.push(source.text);
        if (source.voice_transcript && !source.text.includes(source.voice_transcript)) bodyParts.push(`语音转写：${source.voice_transcript}`);
        if (source.url) bodyParts.push(source.url);
        const link = safeUrl(source.url);
        return `<div class="source-item">
          <div class="source-head">
            <b>${escapeHtml(source.sender_name || "未知成员")}</b>
            <span>${escapeHtml(formatEpochLocal(source.sent_at))}</span>
            <span>${escapeHtml(KIND_LABEL[source.kind] || source.kind || "消息")}</span>
            ${link ? `<a href="${escapeHtml(link)}" target="_blank" rel="noopener noreferrer">打开链接 ↗</a>` : ""}
          </div>
          <div class="source-text">${escapeHtml(bodyParts.join("\n\n") || "（无文本内容）")}</div>
          ${source.quote_text ? `<div class="source-quote">引用：${escapeHtml(source.quote_text)}</div>` : ""}
        </div>`;
      }).join("");
    }
    panel.dataset.loaded = "1";
  } catch (err) {
    panel.innerHTML = `<div class="source-error">读取原文失败：${escapeHtml(err.message || "未知错误")}</div>`;
  }
}

async function handleNoticeAction(action, noticeId, button) {
  const notice = state.notices.find((item) => Number(item.id) === Number(noticeId));
  if (!notice) return;
  if (action === "clear-filters") {
    state.filters = { status: "new", importance: "", category: "", q: "" };
    syncFilterControls();
    await loadNotices();
    return;
  }
  if (button) button.disabled = true;
  try {
    if (action === "schedule") {
      const result = await api(`/api/notices/${noticeId}/schedule`, { method: "POST" });
      notice.event_id = result.event.id;
      toast(result.created ? "已加入本地日历" : "这条通知已经在日程里了");
      renderNotices();
      await loadDashboard({ silent: true });
    } else if (action === "done" || action === "dismiss") {
      const newStatus = action === "done" ? "done" : "dismissed";
      await api(`/api/notices/${noticeId}`, { method: "PATCH", body: { status: newStatus } });
      notice.status = newStatus;
      toast(action === "done" ? "已标记为完成" : "已忽略这条通知");
      await loadNotices();
      await loadDashboard({ silent: true });
    } else if (action === "reopen") {
      await api(`/api/notices/${noticeId}`, { method: "PATCH", body: { status: "new" } });
      notice.status = "new";
      toast("已重新放回待处理");
      await loadNotices();
      await loadDashboard({ silent: true });
    }
  } catch (err) {
    toast(err.message || "操作失败", "error");
    if (button) button.disabled = false;
  }
}

function syncFilterControls() {
  $$("#statusPills .filter-pill").forEach((button) => {
    button.classList.toggle("active", button.dataset.status === state.filters.status);
  });
  $("#filterImportance").value = state.filters.importance;
  $("#filterCategory").value = state.filters.category;
  $("#searchNotices").value = state.filters.q;
}

// ---------------------------------------------------------------- calendar UI
function eventOnDay(event, key) {
  const start = String(event.start_at || "");
  const end = String(event.end_at || start);
  if (event.all_day) return start.slice(0, 10) <= key && key <= end.slice(0, 10);
  return start.slice(0, 10) === key;
}

function eventsOnDay(key) {
  return state.events
    .filter((event) => eventOnDay(event, key))
    .sort((a, b) => String(a.start_at).localeCompare(String(b.start_at)) || Number(a.id) - Number(b.id));
}

function eventTimeLabel(event) {
  if (event.all_day) return "全天";
  const start = String(event.start_at || "").slice(11, 16);
  const end = event.end_at ? String(event.end_at) : "";
  if (!end) return start;
  if (String(event.end_at).slice(0, 10) === String(event.start_at).slice(0, 10)) {
    return `${start} – ${end.slice(11, 16)}`;
  }
  return `${start} → ${formatLocalSchedule(end, false)}`;
}

async function loadEvents() {
  try {
    const data = await api("/api/events");
    state.events = data.items || [];
    renderCalendar();
  } catch (err) {
    toast(err.message || "读取日程失败", "error");
  }
}

function renderCalendar() {
  const grid = $("#calendarGrid");
  const first = new Date(state.calMonth.getFullYear(), state.calMonth.getMonth(), 1);
  const month = state.calMonth.getMonth();
  const year = state.calMonth.getFullYear();
  $("#calMonthLabel").textContent = `${year}年 ${month + 1}月`;
  const offset = (first.getDay() + 6) % 7;
  const startDay = new Date(year, month, 1 - offset);
  const today = todayKey();
  let html = "";
  for (let index = 0; index < 42; index += 1) {
    const dayDate = new Date(startDay.getFullYear(), startDay.getMonth(), startDay.getDate() + index);
    const key = dateKey(dayDate);
    const dayEvents = eventsOnDay(key);
    const visible = dayEvents.slice(0, 3);
    const hiddenCount = dayEvents.length - visible.length;
    const classes = ["cal-day"];
    if (dayDate.getMonth() !== month) classes.push("other-month");
    if (key === today) classes.push("today");
    if (key === state.selectedDate) classes.push("selected");
    const eventsHtml = visible.map((event) => {
      const sourceClass = event.source === "notice" ? "source-notice" : "source-manual";
      const prefix = event.all_day ? "" : `${eventTimeLabel(event)} `;
      const label = event.all_day ? (event.title || "全天日程") : `${prefix}${event.title || "日程"}`;
      return `<button type="button" class="cal-event ${sourceClass} ${event.all_day ? "all-day" : ""}" data-event-id="${event.id}" title="${escapeHtml(event.title || "")}">${escapeHtml(label)}</button>`;
    }).join("");
    html += `<div class="${classes.join(" ")}" role="button" tabindex="0" aria-label="${escapeHtml(`${month + 1}月${dayDate.getDate()}日，${dayEvents.length}项日程`)}" data-cal-day="${key}">
      <span class="cal-day-num">${dayDate.getDate()}</span>
      <div class="cal-events">${eventsHtml}${hiddenCount > 0 ? `<span class="cal-event-more">还有 ${hiddenCount} 项</span>` : ""}</div>
    </div>`;
  }
  grid.innerHTML = html;
  renderSelectedDay();
  renderUpcoming();
}

function renderSelectedDay() {
  const key = state.selectedDate || todayKey();
  const date = parseDateKey(key);
  $("#selectedDayLabel").textContent = `${date.getMonth() + 1}月${date.getDate()}日 · ${WEEKDAYS[date.getDay()]}`;
  const events = eventsOnDay(key);
  const wrap = $("#selectedDayEvents");
  if (!events.length) {
    wrap.innerHTML = '<div class="side-empty">这一天还没有安排。点右上角的 ＋ 手动添加，或在通知卡片里一键加入日程。</div>';
    return;
  }
  wrap.innerHTML = events.map((event) => {
    return `<button type="button" class="agenda-item source-${event.source === "notice" ? "notice" : "manual"}" data-event-id="${event.id}">
      <span class="agenda-time">${escapeHtml(eventTimeLabel(event))}</span>
      <span class="agenda-title">${escapeHtml(event.title)}</span>
      <span class="agenda-meta">${escapeHtml(event.location ? `${event.location} · ` : "")}${escapeHtml(event.source === "notice" ? "来自通知" : "手动添加")}</span>
    </button>`;
  }).join("");
}

function upcomingEvents(limit = 5) {
  const today = todayKey();
  return state.events
    .filter((event) => String(event.end_at || event.start_at || "").slice(0, 10) >= today)
    .sort((a, b) => {
      const aKey = a.all_day ? `${String(a.start_at).slice(0, 10)}T00:00:00` : String(a.start_at);
      const bKey = b.all_day ? `${String(b.start_at).slice(0, 10)}T00:00:00` : String(b.start_at);
      return aKey.localeCompare(bKey) || Number(a.id) - Number(b.id);
    })
    .slice(0, limit);
}

function renderUpcoming() {
  const wrap = $("#upcomingEvents");
  const events = upcomingEvents();
  if (!events.length) {
    wrap.innerHTML = '<div class="side-empty">接下来没有日程。日程可以手动新建，也可以从有明确时间的通知一键加入。</div>';
    return;
  }
  wrap.innerHTML = events.map((event) => {
    const start = parseDateKey(String(event.start_at).slice(0, 10));
    const timeText = event.all_day ? "全天" : eventTimeLabel(event);
    return `<button type="button" class="upcoming-item" data-event-id="${event.id}">
      <span class="upcoming-date"><b>${start.getDate()}</b><small>${MONTH_SHORT[start.getMonth()]}</small></span>
      <span class="upcoming-info"><strong>${escapeHtml(event.title)}</strong><span>${escapeHtml(timeText)}${event.location ? ` · ${escapeHtml(event.location)}` : ""}</span></span>
    </button>`;
  }).join("");
}

function changeMonth(delta) {
  const year = state.calMonth.getFullYear();
  const month = state.calMonth.getMonth();
  state.calMonth = new Date(year, month + delta, 1);
  const now = new Date();
  if (state.calMonth.getFullYear() === now.getFullYear() && state.calMonth.getMonth() === now.getMonth()) {
    state.selectedDate = todayKey();
  } else {
    state.selectedDate = dateKey(state.calMonth);
  }
  renderCalendar();
}

function selectDay(key) {
  state.selectedDate = key;
  const date = parseDateKey(key);
  if (date.getMonth() !== state.calMonth.getMonth() || date.getFullYear() !== state.calMonth.getFullYear()) {
    state.calMonth = new Date(date.getFullYear(), date.getMonth(), 1);
  }
  renderCalendar();
}

// -------------------------------------------------------------- event editor
function setEventInputTypes(allDay) {
  $("#eventStart").type = allDay ? "date" : "datetime-local";
  $("#eventEnd").type = allDay ? "date" : "datetime-local";
}

function toEventInputValue(value, allDay) {
  if (!value) return "";
  const raw = String(value);
  return allDay ? raw.slice(0, 10) : raw.slice(0, 16);
}

function openEventModal(eventId = null) {
  const backdrop = $("#eventModal");
  const idInput = $("#eventId");
  const allDayInput = $("#eventAllDay");
  const titleInput = $("#eventTitle");
  const startInput = $("#eventStart");
  const endInput = $("#eventEnd");
  const locationInput = $("#eventLocation");
  const reminderInput = $("#eventReminder");
  const descriptionInput = $("#eventDescription");
  const deleteButton = $("#btnDeleteEvent");
  const event = eventId ? state.events.find((item) => Number(item.id) === Number(eventId)) : null;

  if (event) {
    idInput.value = String(event.id);
    $("#eventModalTitle").textContent = "编辑日程";
    $("#eventModalEyebrow").textContent = "EDIT EVENT";
    titleInput.value = event.title || "";
    allDayInput.checked = Boolean(event.all_day);
    setEventInputTypes(Boolean(event.all_day));
    startInput.value = toEventInputValue(event.start_at, event.all_day);
    endInput.value = toEventInputValue(event.end_at || "", event.all_day);
    locationInput.value = event.location || "";
    const reminder = Array.isArray(event.reminder_minutes) && event.reminder_minutes.length
      ? event.reminder_minutes[0]
      : 0;
    reminderInput.value = String(reminder);
    descriptionInput.value = event.description || "";
    deleteButton.hidden = false;
  } else {
    idInput.value = "";
    $("#eventModalTitle").textContent = "新建日程";
    $("#eventModalEyebrow").textContent = "NEW EVENT";
    titleInput.value = "";
    allDayInput.checked = false;
    setEventInputTypes(false);
    const date = state.selectedDate || todayKey();
    startInput.value = `${date}T09:00`;
    endInput.value = `${date}T10:00`;
    locationInput.value = "";
    reminderInput.value = String(state.settings?.default_reminder_minutes ?? 60);
    descriptionInput.value = "";
    deleteButton.hidden = true;
  }
  backdrop.hidden = false;
  titleInput.focus();
}

function closeEventModal() {
  $("#eventModal").hidden = true;
}

function convertEventTimesForAllDay(allDay) {
  const startInput = $("#eventStart");
  const endInput = $("#eventEnd");
  const startValue = startInput.value;
  const endValue = endInput.value;
  setEventInputTypes(allDay);
  if (allDay) {
    const startDate = startValue ? startValue.slice(0, 10) : (state.selectedDate || todayKey());
    startInput.value = startDate;
    endInput.value = endValue ? endValue.slice(0, 10) : startDate;
  } else {
    const baseDate = startValue ? startValue.slice(0, 10) : (state.selectedDate || todayKey());
    startInput.value = startValue.includes("T") ? startValue.slice(0, 16) : `${baseDate}T09:00`;
    endInput.value = endValue.includes("T") ? endValue.slice(0, 16) : `${baseDate}T10:00`;
  }
}

async function saveEventForm(formEvent) {
  formEvent.preventDefault();
  const id = $("#eventId").value;
  const title = $("#eventTitle").value.trim();
  if (!title) {
    toast("请填写日程标题", "warn");
    return;
  }
  const allDay = $("#eventAllDay").checked;
  const startAt = $("#eventStart").value;
  const endAt = $("#eventEnd").value || null;
  const reminderRaw = $("#eventReminder").value;
  const reminderMinutes = reminderRaw === "" ? [] : [Number(reminderRaw)];
  if (reminderMinutes.some((value) => !Number.isFinite(value) || value < 0)) {
    toast("提醒分钟数不正确", "warn");
    return;
  }
  const payload = {
    title,
    all_day: allDay,
    start_at: startAt,
    end_at: endAt,
    location: $("#eventLocation").value.trim(),
    description: $("#eventDescription").value.trim(),
    reminder_minutes: reminderMinutes,
  };
  if (!startAt) {
    toast("请选择开始时间", "warn");
    return;
  }
  const saveButton = $("#btnSaveEvent");
  setButtonBusy(saveButton, true, "保存中…");
  try {
    if (id) {
      await api(`/api/events/${id}`, { method: "PATCH", body: payload });
      toast("日程已更新");
    } else {
      await api("/api/events", { method: "POST", body: payload });
      toast("日程已创建");
    }
    closeEventModal();
    await loadEvents();
    await loadDashboard({ silent: true });
  } catch (err) {
    toast(err.message || "保存日程失败", "error");
  } finally {
    setButtonBusy(saveButton, false);
  }
}

async function deleteCurrentEvent() {
  const id = $("#eventId").value;
  if (!id) return;
  if (!window.confirm("确定删除这个日程吗？删除后无法恢复。")) return;
  const button = $("#btnDeleteEvent");
  button.disabled = true;
  try {
    await api(`/api/events/${id}`, { method: "DELETE" });
    closeEventModal();
    toast("日程已删除");
    await loadEvents();
    await loadDashboard({ silent: true });
  } catch (err) {
    toast(err.message || "删除日程失败", "error");
    button.disabled = false;
  }
}

// ------------------------------------------------------------------ groups UI
async function loadGroups(options = {}) {
  const list = $("#groupList");
  if (!options.quiet || !state.groupsData) {
    list.innerHTML = '<div class="loading-block">正在读取可用的群聊…</div>';
  }
  try {
    const data = await api("/api/groups/available");
    state.groupsData = data;
    const alert = $("#sourceAlert");
    alert.hidden = true;
    state.sourceAvailable = true;
    $("#sideSourceDot").className = "status-dot ok";
    $("#sideSourceText").textContent = "在线";
    renderAccountSelect(data.accounts || [], data.selected_account || "");
    renderGroupList();
    renderGroupSummary();
  } catch (err) {
    state.sourceAvailable = false;
    $("#sideSourceDot").className = "status-dot off";
    $("#sideSourceText").textContent = "未连接";
    $("#sourceAlert").hidden = false;
    $("#sourceAlertText").textContent = err.message || "请确认 WeChatDataAnalysis 正在运行并已生成快照。";
    $("#groupList").innerHTML = `<div class="group-empty-filter">暂时读不到群列表。启动 WeChatDataAnalysis 并完成一次解密后，再点“刷新群列表”。</div>`;
  }
}

function renderAccountSelect(accounts, selected) {
  const select = $("#accountSelect");
  if (accounts.length <= 1) {
    select.hidden = true;
    return;
  }
  select.hidden = false;
  select.innerHTML = accounts.map((account) => `<option value="${escapeHtml(account.id)}">${escapeHtml(account.label || account.id)}</option>`).join("");
  select.value = selected;
}

function renderGroupSummary() {
  const data = state.groupsData;
  if (!data) return;
  const groups = data.groups || [];
  const enabled = groups.filter((group) => group.enabled).length;
  $("#groupEnabledCount").textContent = formatNumber(enabled);
  $("#groupSourceUrl").textContent = state.dashboard?.source?.base_url || "—";
}

function filteredGroups() {
  const data = state.groupsData;
  if (!data) return [];
  const query = state.groupQuery.trim().toLowerCase();
  const filtered = (data.groups || []).filter((group) => {
    if (state.groupFilter === "enabled" && !group.enabled) return false;
    if (state.groupFilter === "disabled" && group.enabled) return false;
    if (query && !String(group.name || "").toLowerCase().includes(query)) return false;
    return true;
  });
  if (state.groupSort === "name") {
    return filtered.sort((a, b) => {
      const byName = String(a.name || "").localeCompare(String(b.name || ""), "zh-CN", {
        numeric: true,
        sensitivity: "base",
      });
      return byName || Number(a.wechat_order || 0) - Number(b.wechat_order || 0);
    });
  }
  // Default: preserve the order WeChatDataAnalysis returns from session.db,
  // which mirrors the WeChat desktop chat list (pinned first, recent next).
  return filtered.sort(
    (a, b) => Number(a.wechat_order ?? 1e9) - Number(b.wechat_order ?? 1e9)
  );
}

function renderGroupList() {
  const list = $("#groupList");
  const groups = filteredGroups();
  if (!groups.length) {
    const hasAny = Boolean(state.groupsData && (state.groupsData.groups || []).length);
    list.innerHTML = `<div class="group-empty-filter">${hasAny ? "没有符合筛选条件的群。试试换个关键词或查看全部。" : "还没有发现可用的群聊。"}</div>`;
    return;
  }
  list.innerHTML = groups.map((group) => {
    const name = String(group.name || "未命名群");
    const firstChar = Array.from(name.trim())[0] || "群";
    const tags = [];
    if (group.is_enterprise_group) tags.push('<span class="group-tag enterprise">企业微信群</span>');
    if (group.is_top) tags.push('<span class="group-tag pinned">置顶</span>');
    if (group.tracked && group.enabled) tags.push('<span class="group-tag">监控中</span>');
    let metaBits = [];
    if (group.tracked) {
      metaBits.push(`本地 ${formatNumber(group.message_count)} 条消息`);
      if (group.pending_count > 0) metaBits.push(`${formatNumber(group.pending_count)} 条待分析`);
      if (group.enabled && group.last_synced_at) metaBits.push(`上次同步 ${escapeHtml(formatUtc(group.last_synced_at))}`);
      if (group.enabled && group.last_sync_status === "error") metaBits.push("最近同步失败");
    } else {
      metaBits.push("尚未读取");
    }
    return `<div class="group-row ${group.enabled ? "enabled" : ""}" data-conversation="${escapeHtml(group.conversation_id)}">
      <div class="group-avatar">${escapeHtml(firstChar)}</div>
      <div class="group-info">
        <div class="group-title">${escapeHtml(name)}${tags.join("")}</div>
        <div class="group-meta">${metaBits.map((bit) => `<span>${bit}</span>`).join('<span class="dot-divider">·</span>')}</div>
      </div>
      <button type="button" class="group-switch ${group.enabled ? "on" : ""}" role="switch" aria-checked="${group.enabled ? "true" : "false"}" aria-label="${group.enabled ? "停用" : "启用"} ${escapeHtml(name)}" data-group-toggle="${escapeHtml(group.conversation_id)}"></button>
    </div>`;
  }).join("");
}

async function toggleGroup(conversationId, button) {
  const data = state.groupsData;
  if (!data) return;
  const group = (data.groups || []).find((item) => item.conversation_id === conversationId);
  if (!group) return;
  button.classList.add("busy");
  const willEnable = !group.enabled;
  try {
    let item;
    if (group.tracked && group.group_id) {
      const response = await api(`/api/groups/${group.group_id}`, { method: "PATCH", body: { enabled: willEnable } });
      item = response.item;
    } else {
      const response = await api("/api/groups", {
        method: "POST",
        body: {
          account_id: data.selected_account,
          conversation_id: group.conversation_id,
          name: group.name,
          is_enterprise_group: Boolean(group.is_enterprise_group),
          enabled: true,
        },
      });
      item = response.item;
    }
    group.tracked = true;
    group.enabled = Boolean(item.enabled);
    group.group_id = item.id;
    group.message_count = item.message_count || 0;
    group.pending_count = item.pending_count || 0;
    group.notice_count = item.notice_count || 0;
    group.last_synced_at = item.last_synced_at || null;
    group.last_sync_status = item.last_sync_status || null;
    toast(willEnable ? "已启用这个群，点击“立即同步”开始读取" : "已停用这个群，之后不会再读取新消息");
    renderGroupList();
    renderGroupSummary();
    await loadDashboard({ silent: true });
  } catch (err) {
    toast(err.message || "更新群设置失败", "error");
    button.classList.remove("busy");
  }
}

// ---------------------------------------------------------------- settings UI
function humanDuration(seconds) {
  const s = Number(seconds || 0);
  if (s % 3600 === 0) return `${s / 3600} 小时`;
  if (s % 60 === 0) return `${s / 60} 分钟`;
  return `${s} 秒`;
}

function renderSettings() {
  const s = state.settings;
  if (!s) return;
  const configured = Boolean(s.llm && s.llm.configured);
  $("#llmConfigState").textContent = configured ? "已连接" : "未配置";
  $("#llmConfigState").className = `config-state ${configured ? "ok" : "warn"}`;
  $("#settingsModel").textContent = s.llm?.model || "deepseek-chat";
  $("#settingsInterval").textContent = `每 ${humanDuration(s.sync_interval_seconds || 300)}`;
  $("#deepseekKeyInput").placeholder = configured ? "已安全保存，输入新 Key 可替换" : "sk-…";
  $("#preferencesText").value = s.preferences_text || "";
  $("#highKeywords").value = s.high_priority_keywords || "";
  $("#lowKeywords").value = s.low_priority_keywords || "";
  $("#backfillDays").value = s.backfill_days ?? 7;
  $("#reminderMinutes").value = s.default_reminder_minutes ?? 60;
  $("#autoAddEvents").checked = Boolean(s.auto_add_events);
  $("#autoAddConfidence").value = String(s.auto_add_min_confidence ?? 0.8);
  $("#confidenceValue").textContent = `${Math.round(Number(s.auto_add_min_confidence ?? 0.8) * 100)}%`;
  $("#confidenceField").classList.toggle("dimmed", !s.auto_add_events);
  state.pendingSettingsDirty = false;
  updateConfidenceLabel();
}

function updateConfidenceLabel() {
  const value = Number($("#autoAddConfidence").value || 0.8);
  $("#confidenceValue").textContent = `${Math.round(value * 100)}%`;
  $("#confidenceField").classList.toggle("dimmed", !$("#autoAddEvents").checked);
}

function markSettingsDirty() {
  state.pendingSettingsDirty = true;
  const note = $("#saveNote");
  note.textContent = "有尚未保存的修改";
  note.classList.remove("saved");
}

async function loadSettings() {
  const data = await api("/api/settings");
  state.settings = data;
  renderSettings();
}

async function saveLlmKey(formEvent) {
  formEvent.preventDefault();
  const input = $("#deepseekKeyInput");
  const key = input.value.trim();
  if (!key) {
    toast("请输入新的 DeepSeek API Key；不填写会保留原有 Key", "warn");
    return;
  }
  if (key.length < 8) {
    toast("API Key 看起来太短了", "warn");
    return;
  }
  const button = $("#btnSaveKey");
  setButtonBusy(button, true, "保存中…");
  try {
    await api("/api/llm/key", { method: "PUT", body: { api_key: key } });
    input.value = "";
    toast("DeepSeek API Key 已保存在本机");
    await loadSettings();
    await loadDashboard({ silent: true });
  } catch (err) {
    toast(err.message || "保存 API Key 失败", "error");
  } finally {
    setButtonBusy(button, false);
  }
}

async function savePreferences(formEvent) {
  formEvent.preventDefault();
  const backfill = Number($("#backfillDays").value);
  const reminder = Number($("#reminderMinutes").value);
  const confidence = Number($("#autoAddConfidence").value);
  if (!Number.isInteger(backfill) || backfill < 1 || backfill > 90) {
    toast("首次回看天数需要是 1 到 90 的整数", "warn");
    return;
  }
  if (!Number.isInteger(reminder) || reminder < 0 || reminder > 43200) {
    toast("默认提醒时间需要在 0 到 43200 分钟之间", "warn");
    return;
  }
  const payload = {
    preferences_text: $("#preferencesText").value.trim(),
    high_priority_keywords: $("#highKeywords").value.trim(),
    low_priority_keywords: $("#lowKeywords").value.trim(),
    backfill_days: backfill,
    default_reminder_minutes: reminder,
    auto_add_events: $("#autoAddEvents").checked,
    auto_add_min_confidence: Math.max(0, Math.min(1, confidence)),
  };
  const button = $("#btnSaveSettings");
  setButtonBusy(button, true, "保存中…");
  try {
    const data = await api("/api/settings", { method: "PATCH", body: payload });
    state.settings = data;
    renderSettings();
    const note = $("#saveNote");
    note.textContent = "已保存";
    note.classList.add("saved");
    toast("整理偏好已保存");
    await loadDashboard({ silent: true });
  } catch (err) {
    toast(err.message || "保存设置失败", "error");
  } finally {
    setButtonBusy(button, false);
  }
}

function runStatusLabel(status) {
  return { success: "完成", partial: "部分完成", failed: "失败", running: "进行中" }[status] || status || "未知";
}

function renderRuns(runs) {
  const wrap = $("#syncRuns");
  if (!runs.length) {
    wrap.innerHTML = '<div class="loading-block small">还没有同步记录。启用群组后点击右上角的“立即同步”。</div>';
    return;
  }
  wrap.innerHTML = runs.map((run) => {
    const triggerLabel = run.trigger === "scheduled" ? "定时" : "手动";
    const details = run.details || {};
    const notes = Array.isArray(details.notes) ? details.notes : [];
    const tokenTotal = Number(run.prompt_tokens || 0) + Number(run.completion_tokens || 0);
    const refreshedEvents = Array.isArray(details.snapshot_refreshes)
      ? details.snapshot_refreshes.reduce((total, item) => total + Number(item.success_count || 0), 0)
      : 0;
    const parts = [
      `${Number(run.groups_ok || 0)}/${Number(run.groups_total || 0)} 个群`,
      ...(refreshedEvents ? [`刷新 ${formatNumber(refreshedEvents)} 个数据库`] : []),
      `读取 ${formatNumber(run.messages_fetched)} 条`,
      `新增 ${formatNumber(run.messages_new)} 条`,
      `分析 ${formatNumber(run.analysis_messages)} 条`,
      `生成 ${formatNumber(run.notices_created)} 条通知`,
    ];
    if (tokenTotal) parts.push(`${formatNumber(tokenTotal)} tokens`);
    const duration = formatDurationShort(run.started_at, run.finished_at);
    if (duration) parts.push(`耗时 ${duration}`);
    const problems = [];
    if (run.error) problems.push(run.error);
    if (Array.isArray(details.group_errors)) {
      for (const item of details.group_errors) problems.push(`${item.group_name || "群"}：${item.error}`);
    }
    if (Array.isArray(details.analysis_errors)) {
      for (const item of details.analysis_errors) problems.push(`AI 分析：${item.error}`);
    }
    for (const note of notes) {
      if (run.status !== "success") problems.push(note);
    }
    return `<div class="run-item">
      <span class="run-mark ${escapeHtml(run.status || "")}"></span>
      <div class="run-info">
        <div class="run-head">${escapeHtml(runStatusLabel(run.status))}<span class="run-tag">${triggerLabel}</span><span class="run-time">${escapeHtml(formatUtc(run.started_at))}</span></div>
        <div class="run-detail">${escapeHtml(parts.join(" · "))}</div>
        ${problems.length && (run.status === "failed" || run.status === "partial") ? `<div class="run-error">${escapeHtml([...new Set(problems)].slice(0, 4).join("；"))}</div>` : ""}
      </div>
    </div>`;
  }).join("");
}

async function loadRuns() {
  try {
    const data = await api("/api/sync/runs?limit=12");
    renderRuns(data.items || []);
  } catch (err) {
    $("#syncRuns").innerHTML = `<div class="loading-block small">${escapeHtml(err.message || "同步记录加载失败")}</div>`;
  }
}

// ------------------------------------------------------------------ event wiring
function bindEvents() {
  document.addEventListener("click", (event) => {
    const goto = event.target.closest("[data-goto]");
    if (goto) {
      event.preventDefault();
      goTo(goto.dataset.goto);
      return;
    }
    const closer = event.target.closest("[data-close-modal]");
    if (closer) closeEventModal();
  });

  $$(".nav-item").forEach((button) => {
    button.addEventListener("click", () => goTo(button.dataset.page));
  });
  $("#mobileMenuBtn").addEventListener("click", () => $(".sidebar").classList.toggle("open"));
  $("#btnSync").addEventListener("click", triggerSync);

  // inbox
  $("#statusPills").addEventListener("click", (event) => {
    const pill = event.target.closest("[data-status]");
    if (!pill) return;
    state.filters.status = pill.dataset.status;
    $$("#statusPills .filter-pill").forEach((button) => button.classList.toggle("active", button === pill));
    loadNotices();
  });
  $("#filterImportance").addEventListener("change", (event) => {
    state.filters.importance = event.target.value;
    loadNotices();
  });
  $("#filterCategory").addEventListener("change", (event) => {
    state.filters.category = event.target.value;
    loadNotices();
  });
  const searchHandler = debounce(() => loadNotices(), 300);
  $("#searchNotices").addEventListener("input", (event) => {
    state.filters.q = event.target.value;
    searchHandler();
  });
  $("#btnRefreshNotices").addEventListener("click", () => loadNotices());
  $("#noticeList").addEventListener("click", async (event) => {
    const toggle = event.target.closest("[data-source-toggle]");
    if (toggle) {
      event.preventDefault();
      await toggleNoticeSources(toggle.dataset.sourceToggle, toggle);
      return;
    }
    const actionButton = event.target.closest("[data-notice-action]");
    if (!actionButton) return;
    event.preventDefault();
    const card = actionButton.closest("[data-notice-id]");
    const noticeId = card ? card.dataset.noticeId : "";
    await handleNoticeAction(actionButton.dataset.noticeAction, noticeId, actionButton);
  });

  // calendar
  $("#calPrev").addEventListener("click", () => changeMonth(-1));
  $("#calNext").addEventListener("click", () => changeMonth(1));
  $("#calToday").addEventListener("click", () => {
    const now = new Date();
    state.calMonth = new Date(now.getFullYear(), now.getMonth(), 1);
    state.selectedDate = todayKey();
    renderCalendar();
  });
  $("#btnNewEvent").addEventListener("click", () => openEventModal(null));
  $("#btnAddOnDay").addEventListener("click", () => openEventModal(null));
  $("#calendarGrid").addEventListener("click", (event) => {
    const eventButton = event.target.closest("[data-event-id]");
    if (eventButton) {
      event.stopPropagation();
      openEventModal(eventButton.dataset.eventId);
      return;
    }
    const day = event.target.closest("[data-cal-day]");
    if (day) selectDay(day.dataset.calDay);
  });
  $("#calendarGrid").addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const day = event.target.closest("[data-cal-day]");
    if (day && event.target === day) {
      event.preventDefault();
      selectDay(day.dataset.calDay);
    }
  });
  $("#selectedDayEvents").addEventListener("click", (event) => {
    const item = event.target.closest("[data-event-id]");
    if (item) openEventModal(item.dataset.eventId);
  });
  $("#upcomingEvents").addEventListener("click", (event) => {
    const item = event.target.closest("[data-event-id]");
    if (item) openEventModal(item.dataset.eventId);
  });
  $("#eventModalClose").addEventListener("click", closeEventModal);
  $("#btnCancelEvent").addEventListener("click", closeEventModal);
  $("#eventModal").addEventListener("click", (event) => {
    if (event.target === $("#eventModal")) closeEventModal();
  });
  $("#eventAllDay").addEventListener("change", (event) => convertEventTimesForAllDay(event.target.checked));
  $("#eventForm").addEventListener("submit", saveEventForm);
  $("#btnDeleteEvent").addEventListener("click", deleteCurrentEvent);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (!$("#eventModal").hidden) closeEventModal();
      closeMobileNav();
    }
  });

  // groups
  $("#btnRefreshGroups").addEventListener("click", async () => {
    const button = $("#btnRefreshGroups");
    if (button.disabled) return;
    button.disabled = true;
    try {
      await Promise.all([loadGroups(), checkSourceStatus(true)]);
      toast("群列表已刷新");
    } finally {
      button.disabled = false;
    }
  });
  const groupSearch = debounce(() => renderGroupList(), 150);
  $("#searchGroups").addEventListener("input", (event) => {
    state.groupQuery = event.target.value;
    groupSearch();
  });
  $("#groupFilterPills").addEventListener("click", (event) => {
    const pill = event.target.closest("[data-group-filter]");
    if (!pill) return;
    state.groupFilter = pill.dataset.groupFilter;
    $$("#groupFilterPills .filter-pill").forEach((button) => button.classList.toggle("active", button === pill));
    renderGroupList();
  });
  $("#groupSort").addEventListener("change", (event) => {
    state.groupSort = event.target.value === "name" ? "name" : "wechat";
    try {
      window.localStorage.setItem("wechatNotice.groupSort", state.groupSort);
    } catch (_err) {
      // private mode / file:// can deny localStorage; the choice still works in-memory.
    }
    renderGroupList();
  });
  $("#accountSelect").addEventListener("change", async (event) => {
    try {
      await api("/api/settings", { method: "PATCH", body: { monitored_account: event.target.value } });
      toast("已切换要查看的微信账号");
      await loadGroups();
    } catch (err) {
      toast(err.message || "切换账号失败", "error");
    }
  });
  $("#groupList").addEventListener("click", (event) => {
    const button = event.target.closest("[data-group-toggle]");
    if (!button) return;
    toggleGroup(button.dataset.groupToggle, button);
  });

  // settings
  $("#llmForm").addEventListener("submit", saveLlmKey);
  $("#preferencesForm").addEventListener("submit", savePreferences);
  $("#preferencesForm").addEventListener("input", markSettingsDirty);
  $("#preferencesForm").addEventListener("change", markSettingsDirty);
  $("#autoAddEvents").addEventListener("change", () => {
    updateConfidenceLabel();
    markSettingsDirty();
  });
  $("#autoAddConfidence").addEventListener("input", updateConfidenceLabel);
  $("#btnRefreshRuns").addEventListener("click", () => loadRuns());
}

async function init() {
  const initialPage = ["inbox", "calendar", "groups", "settings"].includes(window.location.hash.slice(1))
    ? window.location.hash.slice(1)
    : "inbox";
  const now = new Date();
  state.calMonth = new Date(now.getFullYear(), now.getMonth(), 1);
  state.selectedDate = todayKey();
  try {
    const savedSort = window.localStorage.getItem("wechatNotice.groupSort");
    if (savedSort === "name" || savedSort === "wechat") state.groupSort = savedSort;
  } catch (_err) {
    // ignore unavailable localStorage
  }
  const sortSelect = $("#groupSort");
  if (sortSelect) sortSelect.value = state.groupSort;
  bindEvents();
  await checkSourceStatus();
  await loadDashboard({ silent: true });
  await goTo(initialPage);
  window.setInterval(pollRuntime, 5000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) pollRuntime();
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
