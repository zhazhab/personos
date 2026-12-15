/* PersonOS Studio · shared UI primitives, formatters, API, Markdown cache, sparkline. See DESIGN.md. */
(function (global) {
  "use strict";

  const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC_MAP[c]);
  const isNum = (v) => v != null && v !== "" && typeof v !== "boolean" && Number.isFinite(Number(v));
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const num = (v, d = 1) => (isNum(v) ? Number(v).toFixed(d) : "—");
  const signed = (v, d = 1, sfx = "") => (isNum(v) ? `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(d)}${sfx}` : "—");
  const pct = (v, d = 1, sign = true) => (isNum(v) ? `${sign && Number(v) > 0 ? "+" : ""}${Number(v).toFixed(d)}%` : "—");
  const int = (v) => (isNum(v) ? Math.round(Number(v)).toLocaleString("zh-CN") : "—");
  const cny = (v) => {
    if (!isNum(v)) return "—";
    const n = Math.round(Number(v));
    return `${n < 0 ? "-" : ""}¥${Math.abs(n).toLocaleString("zh-CN")}`;
  };
  const fmtCompactCny = (v, exact = false) => {
    if (!isNum(v)) return "—";
    const n = Number(v), abs = Math.abs(n);
    if (exact || abs < 1000) return `${n < 0 ? "-" : ""}¥${Math.round(abs).toLocaleString("zh-CN")}`;
    return `${n < 0 ? "-" : ""}¥${abs >= 1e6 ? `${(abs / 1e6).toFixed(2)}M` : `${(abs / 1e3).toFixed(1)}K`}`;
  };

  /* ---------- dates & relative time ---------- */
  const WD = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  const pad2 = (n) => String(n).padStart(2, "0");
  const toDate = (v) => {
    if (v == null || v === "") return null;
    if (v instanceof Date) return v;
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(v));
    if (m) return new Date(+m[1], +m[2] - 1, +m[3]);
    const d = new Date(String(v));
    return Number.isNaN(d.getTime()) ? null : d;
  };
  const startOfDay = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const dayDiff = (a, b) => Math.round((startOfDay(a) - startOfDay(b)) / 86400000);
  const hm = (v) => { const d = toDate(v); return d ? `${pad2(d.getHours())}:${pad2(d.getMinutes())}` : ""; };
  const ymd = (v) => { const d = toDate(v); return d ? `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}` : ""; };
  const monthDay = (d) => `${d.getMonth() + 1}月${d.getDate()}日`;
  const withYear = (d, now = new Date()) => (d.getFullYear() === now.getFullYear() ? monthDay(d) : `${d.getFullYear()}年${monthDay(d)}`);
  const dateLong = (v) => { const d = toDate(v); return d ? `${withYear(d)} ${WD[d.getDay()]}` : "—"; };
  const shortDate = (v) => { const d = toDate(v); return d ? `${d.getMonth() + 1}/${d.getDate()}` : "—"; };

  function relTime(v, now = new Date()) {
    const d = toDate(v);
    if (!d) return "—";
    const diff = d - now, mins = Math.round(Math.abs(diff) / 60000), dd = dayDiff(d, now);
    if (diff <= 0) {
      if (mins < 1) return "刚刚";
      if (mins < 60) return `${mins} 分钟前`;
      if (dd === 0) return `${Math.round(mins / 60)} 小时前`;
      if (dd === -1) return `昨天 ${hm(d)}`;
      if (dd > -7) return `${WD[d.getDay()]} ${hm(d)}`;
      return withYear(d, now);
    }
    if (mins < 1) return "马上";
    if (mins < 60) return `${mins} 分钟后`;
    if (dd === 0) return `今天 ${hm(d)}`;
    if (dd === 1) return `明天 ${hm(d)}`;
    if (dd < 7) return `${WD[d.getDay()]} ${hm(d)}`;
    return `${withYear(d, now)} ${hm(d)}`;
  }

  function relDay(v, now = new Date(), withWeekday = false) {
    const d = toDate(v);
    if (!d) return "—";
    const dd = dayDiff(d, now);
    if (dd === 0) return "今天";
    if (dd === -1) return "昨天";
    if (dd === 1) return "明天";
    if (dd > -7 && dd < 7) return WD[d.getDay()];
    return withWeekday ? `${withYear(d, now)} ${WD[d.getDay()]}` : withYear(d, now);
  }

  function duration(hours) {
    if (!isNum(hours)) return "—";
    const total = Math.round(Number(hours) * 60), h = Math.floor(total / 60), m = total % 60;
    return h === 0 ? `${m} 分钟` : m === 0 ? `${h} 小时` : `${h} 小时 ${m} 分`;
  }

  function daysUntilText(days) {
    if (!isNum(days)) return "—";
    const d = Number(days);
    return d > 1 ? `还有 ${d} 天` : d === 1 ? "明天" : d === 0 ? "今天" : `已逾期 ${Math.abs(d)} 天`;
  }

  function nextRunText(v, now = new Date(), { compact = false } = {}) {
    const d = toDate(v);
    if (!d) return "手动触发";
    const diffMs = d - now, dd = dayDiff(d, now);
    const md = `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    const dayPrefix = dd === 0 ? `今天 ${md}` : dd === 1 ? `明天 ${md}` : dd > 1 && dd < 7 ? `${WD[d.getDay()]} ${md}` : `${withYear(d, now)} ${WD[d.getDay()]}`;
    const exact = `${dayPrefix} ${hm(d)}`;
    if (compact || diffMs <= 0) return exact;
    const totalMins = Math.max(1, Math.round(diffMs / 60000));
    let cd = "";
    if (totalMins < 60) cd = `${totalMins} 分钟后`;
    else if (totalMins < 24 * 60) {
      const h = Math.floor(totalMins / 60), m = totalMins % 60;
      cd = m >= 10 && h < 6 ? `${h} 小时 ${m} 分后` : `${Math.round(totalMins / 60)} 小时后`;
    } else {
      const days = Math.floor(totalMins / (24 * 60)), remH = Math.round((totalMins % (24 * 60)) / 60);
      cd = remH > 0 && days < 4 ? `${days} 天 ${remH} 小时后` : `${days} 天后`;
    }
    return `${exact} · ${cd}`;
  }

  const nextRunSpan = (iso, fallback = "仅手动运行", opts = {}) =>
    iso ? `<time datetime="${esc(iso)}" data-next-run${opts.compact ? ' data-compact="1"' : ""}>${esc(nextRunText(iso, new Date(), opts))}</time>` : esc(fallback);

  const PUSH_MODE_LABEL = { asked: "有变动才提醒", always: "完成后提醒", silent: "静默记录" };
  const pushModeLabel = (m) => PUSH_MODE_LABEL[String(m || "").toLowerCase()] || "完成后提醒";

  const relSpan = (iso, fallback = "—") => (iso ? `<time datetime="${esc(iso)}" data-rel>${esc(relTime(iso))}</time>` : esc(fallback));
  const refreshRelTimes = (root = document) => {
    const now = new Date();
    root.querySelectorAll("time[data-rel]").forEach((el) => { el.textContent = relTime(el.getAttribute("datetime"), now); });
    root.querySelectorAll("time[data-next-run]").forEach((el) => { el.textContent = nextRunText(el.getAttribute("datetime"), now, { compact: el.dataset.compact === "1" }); });
  };

  /* ---------- shared API helpers ---------- */
  function isTransientHubError(err) {
    if (!err || err.name === "AbortError") return false;
    if (err.isTransient) return true;
    const status = Number(err.status || 0);
    if (status === 502 || status === 503 || status === 504) return true;
    if (err.data && err.data.draining) return true;
    if (err instanceof TypeError) return true;
    return /failed to fetch|networkerror|load failed|network request failed|err_empty_response|connection|reset|http 50[234]/i.test(String(err.message || ""));
  }

  function sleepMs(ms, signal) {
    return new Promise((resolve) => {
      if (signal && signal.aborted) return resolve();
      const t = setTimeout(() => { signal?.removeEventListener("abort", onAbort); resolve(); }, ms);
      const onAbort = () => { clearTimeout(t); resolve(); };
      signal?.addEventListener("abort", onAbort, { once: true });
    });
  }

  async function waitForHubReady({ maxWaitMs = 15000, previousBootId = "", signal = null } = {}) {
    const delays = [300, 600, 1200, 1500];
    const deadline = Date.now() + Math.max(1000, Number(maxWaitMs || 15000));
    let step = 0, sameBootStable = 0;
    while (Date.now() < deadline) {
      if (signal && signal.aborted) return { ready: false, aborted: true, health: null };
      const delay = delays[Math.min(step, delays.length - 1)];
      step += 1;
      await sleepMs(delay, signal);
      if (signal && signal.aborted) return { ready: false, aborted: true, health: null };
      try {
        const r = await fetch("/api/health", { cache: "no-store", signal });
        if (!r.ok) continue;
        const health = await r.json().catch(() => null);
        if (!health || !health.ok || health.draining) { sameBootStable = 0; continue; }
        if (previousBootId && health.boot_id && health.boot_id === previousBootId) {
          sameBootStable += 1;
          if (sameBootStable < 2) continue;
        }
        return { ready: true, aborted: false, health };
      } catch (err) {
        if (err && err.name === "AbortError") return { ready: false, aborted: true, health: null };
      }
    }
    return { ready: false, aborted: false, health: null };
  }

  async function api(url, body, { method, headers, signal } = {}) {
    const opts = { method: method || (body !== undefined ? "POST" : "GET"), cache: "no-store", signal, headers: { ...headers } };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = typeof body === "string" ? body : JSON.stringify(body);
    }
    const r = await fetch(url, opts);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const err = new Error(data.error || `HTTP ${r.status}`);
      err.status = r.status;
      err.data = data;
      err.isTransient = r.status === 502 || r.status === 503 || r.status === 504 || Boolean(data && data.draining);
      throw err;
    }
    return data;
  }
  const apiGet = (url, opts) => api(url, undefined, opts);
  const apiPost = (url, body = {}, opts) => api(url, body, opts);

  /* ---------- plain-language vocabulary ---------- */
  const LEVEL_TONE = { green: "green", amber: "orange", red: "red" };
  const VERDICT = { good_business: ["好生意", "green"], cannot_judge: ["看不懂", "orange"], not_good_business: ["不是好生意", "red"], bad_business: ["不是好生意", "red"] };
  const SUB_STATUS = { billing_problem: ["扣款异常", "red"], cancelling: ["到期取消", "orange"], active: ["自动续费", "green"], inactive_or_unverified: ["待核对", "gray"] };
  const CYCLE = { monthly: "月付", quarterly: "季付", annual: "年付", yearly: "年付", weekly: "周付" };
  const SEILER = { polarized: "极化型", pyramidal: "金字塔型", threshold: "阈值型" };
  const ACWR_INTERP = { optimal: "适中", sweet_spot: "适中", caution: "偏高，留意", high: "过高", high_risk: "过高", danger: "过高", low: "偏低", detraining: "偏低", undertraining: "偏低" };
  const WORDS = { poor: "偏差", fair: "一般", good: "良好", ok: "正常", strained: "吃紧", fresh: "充沛", caution: "需留意", optimal: "适中", stable: "平稳", declining: "下滑", improving: "提升" };
  const CAT_COLORS = { 餐饮: "#f07340", 购物日用: "#3d85f5", 交通出行: "#29ad9e", 云与开发: "#8c5ceb", 骑行与运动: "#33b86b", 文娱休闲: "#eba629", 订阅与数字服务: "#d9528f", 医疗与生活服务: "#669ec7", 其他: "#8e8e93" };
  const DOMAIN = {
    body: { icon: "heart", tone: "green", label: "身体" },
    finance: { icon: "wallet", tone: "indigo", label: "财务" },
    portfolio: { icon: "ledger", tone: "indigo", label: "资产账本" },
    investing: { icon: "pie", tone: "indigo", label: "投资" },
    cashflow: { icon: "card", tone: "orange", label: "账单" },
    routines: { icon: "repeat", tone: "purple", label: "定时任务" },
    system: { icon: "gear", tone: "gray", label: "系统" },
  };
  const KIND_ICON = { readiness: "heart", review: "building", ledger: "ledger", pr: "sparkle", routine_error: "alert", routine_draft: "doc", routine_due: "repeat" };
  const DUE_REASONS = { on_time: "到点执行", disabled: "已暂停", skipped_by_user: "已跳过本次", manual_only: "仅手动运行", slot_already_completed: "本期已完成", not_reached: "还没到时间", outside_catch_up_window: "已错过补跑窗口", retry_backoff: "失败后等待重试", interval_elapsed: "已到期", not_elapsed: "还没到期" };

  const word = (raw, fallback = "—") => (raw == null || raw === "" ? fallback : WORDS[String(raw).toLowerCase()] || String(raw));
  const plainText = (text) => String(text ?? "").replace(/\b(poor|fair|good|strained|fresh|caution|optimal)\b/gi, (m) => WORDS[m.toLowerCase()] || m);
  function dueReasonText(reason) {
    const r = String(reason || "");
    if (!r) return "";
    if (r.startsWith("catch_up")) return "补跑窗口内";
    if (r.startsWith("max_retries_reached")) return "重试次数已用完";
    if (r.startsWith("host_filtered")) return "不在这台 Mac 上运行";
    if (r.startsWith("invalid_schedule")) return "排期配置有误";
    return DUE_REASONS[r] || "";
  }

  /* ---------- icons (24px grid, stroke) ---------- */
  const ICONS = {
    heart: '<path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z"/>',
    bike: '<circle cx="6" cy="15.5" r="3.5"/><circle cx="18" cy="15.5" r="3.5"/><path d="M6 15.5 9.5 9h5.5l3 6.5M9.5 9l2.5 6.5H6M13.5 6h2.5"/>',
    dumbbell: '<path d="M6.5 7v10M17.5 7v10M3.5 9.5v5M20.5 9.5v5M6.5 12h11"/>',
    pie: '<path d="M11 4.1A8 8 0 1 0 19.9 13H11z"/><path d="M14 3.5a7 7 0 0 1 6.5 6.5H14z"/>',
    card: '<rect x="3" y="5.5" width="18" height="13" rx="2.5"/><path d="M3 10h18M7 15h3"/>',
    repeat: '<path d="M4 10.5V9a3 3 0 0 1 3-3h11"/><path d="m15.5 3 3 3-3 3"/><path d="M20 13.5V15a3 3 0 0 1-3 3H6"/><path d="m8.5 21-3-3 3-3"/>',
    gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
    search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
    appearance: '<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5a8.5 8.5 0 0 1 0 17z" fill="currentColor" stroke="none"/>',
    chevron: '<path d="m9.5 6 6 6-6 6"/>',
    close: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    fork: '<path d="M7 3v7.5a2 2 0 0 0 2 2V21M11 3v7.5a2 2 0 0 1-2 2M9 3v6.5"/><path d="M17 21V3c-2 1.4-3 4-3 7v3h3"/>',
    drop: '<path d="M12 3.5s6 6.2 6 10.5a6 6 0 0 1-12 0c0-4.3 6-10.5 6-10.5z"/>',
    scale: '<rect x="4" y="4" width="16" height="16" rx="4"/><path d="M8.5 10a5 5 0 0 1 7 0L13 12.5h-2z"/>',
    target: '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4.5"/><circle cx="12" cy="12" r=".8" fill="currentColor"/>',
    doc: '<path d="M7 3.5h7l4 4V20a.5.5 0 0 1-.5.5h-10A.5.5 0 0 1 7 20z"/><path d="M14 3.5V8h4M9.5 12h5M9.5 15.5h5"/>',
    alert: '<path d="M10.3 4.5 2.8 18a2 2 0 0 0 1.7 3h15a2 2 0 0 0 1.7-3L13.7 4.5a2 2 0 0 0-3.4 0z"/><path d="M12 10v4M12 17.3v.1"/>',
    moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
    bolt: '<path d="M13 3 5 13.5h6L10 21l8-10.5h-6z"/>',
    sparkle: '<path d="m12 3 2 5.5 5.5 2-5.5 2L12 18l-2-5.5-5.5-2 5.5-2z"/>',
    chart: '<path d="m4 17 5-6 4 3 7-8"/><path d="M4 20.5h16"/>',
    building: '<rect x="5" y="3.5" width="14" height="17" rx="1.5"/><path d="M9 7.5h2M13 7.5h2M9 11h2M13 11h2M9 14.5h2M13 14.5h2M10.5 20.5v-3h3v3"/>',
    ledger: '<path d="M6 3.5h10.5A1.5 1.5 0 0 1 18 5v14a1.5 1.5 0 0 1-1.5 1.5H6z"/><path d="M6 3.5v17M9.5 8h5M9.5 11.5h5"/>',
    play: '<path d="M8 5.5v13l10.5-6.5z"/>',
    copy: '<rect x="8.5" y="8.5" width="11.5" height="11.5" rx="2.5"/><path d="M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5"/>',
    phone: '<rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M11 18.5h2"/>',
    terminal: '<rect x="3" y="4.5" width="18" height="15" rx="2.5"/><path d="m7 9.5 3 2.5-3 2.5M12.5 15h4"/>',
    inbox: '<path d="M3.5 13.5 6 5.5h12l2.5 8v5a1 1 0 0 1-1 1h-15a1 1 0 0 1-1-1z"/><path d="M3.5 13.5h5l1 2h5l1-2h5"/>',
    okCircle: '<circle cx="12" cy="12" r="8.5"/><path d="m8 12.5 2.7 2.7 5.8-5.7"/>',
    warnCircle: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V13M12 16.3v.1"/>',
    xCircle: '<circle cx="12" cy="12" r="8.5"/><path d="m9 9 6 6M15 9l-6 6"/>',
    info: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5M12 7.9v.1"/>',
    bulb: '<path d="M12 3.5a5.5 5.5 0 0 0-3 10.1V16h6v-2.4a5.5 5.5 0 0 0-3-10.1z"/><path d="M9.5 19.5h5"/>',
    calendar: '<rect x="4" y="5" width="16" height="15" rx="2.5"/><path d="M4 9.5h16M8.5 3v4M15.5 3v4"/>',
    bell: '<path d="M18 8a6 6 0 1 0-12 0c0 7-3 8.5-3 8.5h18s-3-1.5-3-8.5M10.3 20a2 2 0 0 0 3.4 0"/>',
    swap: '<path d="M7 16V4m0 0-3 3m3-3 3 3M17 8v12m0 0 3-3m-3 3-3-3"/>',
    arrowDown: '<path d="M12 5v14M6.5 13.5 12 19l5.5-5.5"/>',
    arrowUp: '<path d="M12 19V5M6.5 10.5 12 5l5.5 5.5"/>',
    flame: '<path d="M12 21a6 6 0 0 0 6-6c0-4-3-6.5-4.5-10-1 3-3.5 4-3.5 7-1-.5-1.8-1.6-2-3-1.3 1.6-2 3.4-2 6a6 6 0 0 0 6 6z"/>',
    chat: '<path d="M4.5 12a7.5 7.5 0 1 1 3.3 6.2L4 19.5l1.2-3.4A7.4 7.4 0 0 1 4.5 12z"/><path d="M9 11.5h6M9 14.5h3.5"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    stop: '<rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" stroke="none"/>',
    trash: '<path d="M4.5 7h15M9.5 7V5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v2M7 7l1 12.5a1 1 0 0 0 1 .9h6a1 1 0 0 0 1-.9L17 7"/>',
    camera: '<path d="M4 8.5A2 2 0 0 1 6 6.5h2l1.2-1.8a1 1 0 0 1 .8-.4h4a1 1 0 0 1 .8.4L16 6.5h2a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z"/><circle cx="12" cy="13" r="3.5"/>',
    quote: '<path d="M10 11H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h3a1 1 0 0 1 1 1v5c0 3-1.8 5-4.5 6"/><path d="M20 11h-4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h3a1 1 0 0 1 1 1v5c0 3-1.8 5-4.5 6"/>',
    layers: '<path d="m12 4 8 4.5-8 4.5-8-4.5z"/><path d="m4 13 8 4.5 8-4.5"/><path d="m4 17.5 8 4.5 8-4.5"/>',
    pencil: '<path d="M16.5 4.5a2.1 2.1 0 0 1 3 3L8 19l-4 1 1-4z"/>',
    eye: '<path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/>',
    eyeOff: '<path d="M3 3l18 18M10.6 10.6a2.8 2.8 0 0 0 3.8 3.8M9.9 5.3A9.6 9.6 0 0 1 12 5.5c6 0 9.5 6.5 9.5 6.5a17 17 0 0 1-3.3 4.2M6.2 7.5A17 17 0 0 0 2.5 12s3.5 6.5 9.5 6.5a9.4 9.4 0 0 0 4.3-1"/>',
    wallet: '<path d="M4 7.5A2.5 2.5 0 0 1 6.5 5h11A2.5 2.5 0 0 1 20 7.5v9a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 16.5z"/><path d="M16 12h4"/><circle cx="16.5" cy="12" r="1" fill="currentColor" stroke="none"/>',
  };
  ICONS.today = ICONS.heart;
  ICONS.sparkles = ICONS.sparkle;
  const icon = (name, cls = "") => `<svg class="icon${cls ? ` ${cls}` : ""}" viewBox="0 0 24 24" aria-hidden="true" focusable="false">${ICONS[name] || ICONS.info}</svg>`;

  /* ---------- markdown renderer + bounded memo cache ---------- */
  const MD_CACHE = new Map();
  function inlineMd(text) {
    return esc(text)
      .replace(/\[\[[^\]|]+\|([^\]]+)\]\]|\[\[([^\]]+)\]\]/g, (_, a, b) => `<span class="tag">${a || b}</span>`)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
  }

  function renderMarkdown(md) {
    const src = String(md || "");
    if (!src) return "";
    const hit = MD_CACHE.get(src);
    if (hit !== undefined) return hit;
    const out = [];
    let mode = "", codeBuf = [];
    const close = () => {
      if (mode === "ul") out.push("</ul>");
      else if (mode === "ol") out.push("</ol>");
      else if (mode === "tbl") out.push("</tbody></table></div>");
      mode = "";
    };
    for (const raw of src.split(/\r?\n/)) {
      const line = raw.trim();
      if (line.startsWith("```")) {
        if (mode === "code") { mode = ""; out.push(`<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`); }
        else { close(); mode = "code"; codeBuf = []; }
        continue;
      }
      if (mode === "code") { codeBuf.push(raw); continue; }
      if (!line || line === "---") { close(); continue; }
      if (line.startsWith("|") && line.endsWith("|")) {
        if (mode && mode !== "tbl") close();
        const cells = line.slice(1, -1).split("|").map((c) => c.trim());
        if (cells.every((c) => /^:?-+:?$/.test(c))) continue;
        if (mode !== "tbl") { mode = "tbl"; out.push(`<div class="table-wrap"><table><thead><tr>${cells.map((c) => `<th>${inlineMd(c)}</th>`).join("")}</tr></thead><tbody>`); }
        else out.push(`<tr>${cells.map((c) => `<td>${inlineMd(c)}</td>`).join("")}</tr>`);
        continue;
      }
      if (mode === "tbl") close();
      const hmMatch = /^(#{1,3})\s+(.*)$/.exec(line);
      if (hmMatch) { close(); const lvl = hmMatch[1].length + 1; out.push(`<h${lvl}>${inlineMd(hmMatch[2])}</h${lvl}>`); continue; }
      if (line.startsWith("> ")) { close(); out.push(`<blockquote>${inlineMd(line.slice(2))}</blockquote>`); continue; }
      if (line.startsWith("- ") || line.startsWith("* ")) {
        if (mode !== "ul") { close(); mode = "ul"; out.push("<ul>"); }
        out.push(`<li>${inlineMd(line.slice(2))}</li>`); continue;
      }
      const ol = /^\d+\.\s+(.*)$/.exec(line);
      if (ol) {
        if (mode !== "ol") { close(); mode = "ol"; out.push("<ol>"); }
        out.push(`<li>${inlineMd(ol[1])}</li>`); continue;
      }
      close();
      out.push(`<p>${inlineMd(line)}</p>`);
    }
    if (mode === "code") out.push(`<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`);
    else close();
    const html = out.join("");
    if (src.length <= 24000) {
      if (MD_CACHE.size >= 500) MD_CACHE.delete(MD_CACHE.keys().next().value);
      MD_CACHE.set(src, html);
    }
    return html;
  }

  /* ---------- inline sparkline (keeps #today independent of charts.js) ---------- */
  function sparkline(values, color, kind = "line") {
    const clean = (values || []).map((v) => (isNum(v) ? Number(v) : null));
    const valid = clean.filter((v) => v != null);
    if (valid.length < 2) return "";
    const W = 96, H = 24, p = 2, min = kind === "bar" ? 0 : Math.min(...valid), span = Math.max(...valid) - min || 1;
    if (kind === "bar") {
      const bw = Math.max(2, (W - p * 2) / clean.length - 1.5);
      return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">${clean.map((v, i) => {
        if (v == null || v <= 0) return "";
        const h = Math.max(1.5, ((v - min) / span) * (H - p * 2));
        return `<rect x="${(p + (i / clean.length) * (W - p * 2)).toFixed(1)}" y="${(H - p - h).toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="1" style="fill:${color}"/>`;
      }).join("")}</svg>`;
    }
    const d = clean.reduce((acc, v, i) => {
      if (v == null) return acc;
      const x = (p + (i / Math.max(clean.length - 1, 1)) * (W - p * 2)).toFixed(1);
      const y = (H - p - ((v - min) / span) * (H - p * 2)).toFixed(1);
      return acc + (acc ? "L" : "M") + `${x},${y}`;
    }, "");
    return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><path d="${d}" vector-effect="non-scaling-stroke" style="fill:none;stroke:${color};stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round"/></svg>`;
  }

  /* ---------- components ---------- */
  const badge = (text, tone = "gray") => `<span class="badge tone-${tone}">${esc(text)}</span>`;
  const progress = (value, tone = "blue", label = "") => {
    const p = clamp(isNum(value) ? Number(value) : 0, 0, 100);
    return `<div class="progress tone-${tone}" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(p)}"${label ? ` aria-label="${esc(label)}"` : ""}><i style="width:${p.toFixed(1)}%"></i></div>`;
  };
  const empty = ({ icon: ic = "info", title, hint = "", action = "", tone = "gray" }) =>
    `<div class="empty tone-${tone}">${icon(ic, "empty-icon")}<p class="empty-title">${esc(title)}</p>${hint ? `<p class="empty-hint">${esc(hint)}</p>` : ""}${action}</div>`;

  function row({ icon: ic, tone = "gray", title = "", titleHtml, sub = "", subHtml, value = "", valueHtml, attrs = "", chevron, trailing = "", cls = "" }) {
    const interactive = Boolean(attrs), tag = interactive ? "button" : "div", showChevron = chevron ?? interactive;
    return `<div class="row${ic ? " has-icon" : ""}${cls ? ` ${cls}` : ""}"><${tag} class="row-main"${interactive ? ` type="button" ${attrs}` : ""}>${ic ? `<span class="row-icon tone-${tone}">${icon(ic)}</span>` : ""}<span class="row-text"><span class="row-title">${titleHtml ?? esc(title)}</span>${subHtml || sub ? `<span class="row-sub">${subHtml ?? esc(sub)}</span>` : ""}</span>${valueHtml || value ? `<span class="row-value">${valueHtml ?? esc(value)}</span>` : ""}${showChevron ? icon("chevron", "row-chevron") : ""}</${tag}>${trailing}</div>`;
  }

  const section = (title, inner, { trailing = "", id = "", cls = "", sub = "" } = {}) =>
    `<section class="section${cls ? ` ${cls}` : ""}"${id ? ` id="${esc(id)}"` : ""}>${title || trailing ? `<header class="section-head"><h2 class="section-title">${esc(title)}</h2>${trailing}</header>` : ""}${sub ? `<p class="section-sub">${sub}</p>` : ""}${inner}</section>`;

  const pageHead = (title, subHtml = "", actionsHtml = "") =>
    `<header class="page-head"><div class="page-titles"><h1 class="large-title" tabindex="-1">${esc(title)}</h1>${subHtml ? `<p class="page-sub">${subHtml}</p>` : ""}</div>${actionsHtml ? `<div class="page-actions">${actionsHtml}</div>` : ""}</header>`;

  const seg = (name, options, value, label = "") =>
    `<div class="seg" role="radiogroup" data-seg="${esc(name)}"${label ? ` aria-label="${esc(label)}"` : ""}><span class="seg-thumb" aria-hidden="true"></span>${options.map(([v, text]) => `<button type="button" class="seg-item" role="radio" aria-checked="${String(v) === String(value)}" data-value="${esc(v)}">${esc(text)}</button>`).join("")}</div>`;

  // Zero-reflow segmented thumb placement (batch reads, clear transition next rAF)
  let _segResetQueue = [], _segRaf = 0;
  function layoutSeg(el, animate = false) {
    const thumb = el.querySelector(".seg-thumb"), on = el.querySelector('.seg-item[aria-checked="true"]');
    if (!thumb || !on) return;
    const w = on.offsetWidth, x = on.offsetLeft - 2;
    if (!animate) thumb.style.transition = "none";
    thumb.style.width = `${w}px`;
    thumb.style.transform = `translateX(${x}px)`;
    if (!animate) {
      _segResetQueue.push(thumb);
      if (!_segRaf) _segRaf = requestAnimationFrame(() => {
        _segRaf = 0;
        for (const t of _segResetQueue) t.style.transition = "";
        _segResetQueue = [];
      });
    }
  }
  function layoutAllSegs(root, animate = false) {
    const jobs = [];
    root.querySelectorAll(".seg").forEach((el) => {
      const thumb = el.querySelector(".seg-thumb"), on = el.querySelector('.seg-item[aria-checked="true"]');
      if (thumb && on) jobs.push([thumb, on.offsetWidth, on.offsetLeft - 2]);
    });
    for (const [thumb, w, x] of jobs) {
      if (!animate) thumb.style.transition = "none";
      thumb.style.width = `${w}px`;
      thumb.style.transform = `translateX(${x}px)`;
      if (!animate) _segResetQueue.push(thumb);
    }
    if (!animate && _segResetQueue.length && !_segRaf) {
      _segRaf = requestAnimationFrame(() => { _segRaf = 0; for (const t of _segResetQueue) t.style.transition = ""; _segResetQueue = []; });
    }
  }

  const chips = (name, options, value, label = "") =>
    `<div class="chips" role="radiogroup" data-chips="${esc(name)}"${label ? ` aria-label="${esc(label)}"` : ""}>${options.map(([v, text]) => `<button type="button" class="chip" role="radio" aria-checked="${String(v) === String(value)}" data-value="${esc(v)}">${esc(text)}</button>`).join("")}</div>`;

  const metric = ({ label, value, unit = "", delta = "", deltaTone = "", extra = "", attrs = "", cls = "" }) => {
    const tag = attrs ? "button" : "div";
    return `<${tag} class="metric${cls ? ` ${cls}` : ""}"${attrs ? ` type="button" ${attrs}` : ""}><span class="metric-label">${esc(label)}</span><span class="metric-value"><span class="num">${esc(value)}</span>${unit ? `<span class="metric-unit">${esc(unit)}</span>` : ""}</span>${delta ? `<span class="metric-delta${deltaTone ? ` text-${deltaTone}` : ""}">${delta}</span>` : ""}${extra}</${tag}>`;
  };

  global.PersonOSUI = {
    esc, isNum, clamp, num, signed, pct, int, cny, fmtCompactCny,
    toDate, dayDiff, hm, ymd, dateLong, shortDate, relTime, relDay, duration, daysUntilText, relSpan, nextRunText, nextRunSpan, pushModeLabel, refreshRelTimes, WD,
    api, apiGet, apiPost, isTransientHubError, waitForHubReady,
    LEVEL_TONE, VERDICT, SUB_STATUS, CYCLE, SEILER, ACWR_INTERP, CAT_COLORS, DOMAIN, KIND_ICON,
    word, plainText, dueReasonText,
    icon, inlineMd, renderMarkdown, sparkline,
    badge, progress, empty, row, section, pageHead, seg, layoutSeg, layoutAllSegs, chips, metric,
  };
})(window);
