/* PersonOS Studio controller · iOS-style information architecture (DESIGN.md §2, §5, §6). */
(function () {
  "use strict";

  const UI = window.PersonOSUI;
  const { esc, icon, isNum, apiGet, apiPost } = UI;
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const PAGES = ["chat", "today", "body", "finance", "routines", "system"];
  const PRIMARY_PAGES = ["chat", "today", "body", "finance"];
  const PAGE_TITLE = { chat: "对话", today: "今天", body: "身体", finance: "财务", routines: "定时任务", system: "系统" };
  const LENS_ALIAS = { pulse: "today", agent: "chat", investing: "finance", cashflow: "finance", portfolio: "finance" };
  const ACCOUNT_TYPES = [
    ["debit", "储蓄卡"],
    ["mmf", "货基（余额宝/零钱通/朝朝宝）"],
    ["brokerage_cash", "券商闲置现金"],
    ["credit", "信用卡待还"],
    ["housing_fund", "公积金"],
    ["loan", "房贷/消费贷"],
  ];
  const KICKER = { wiki: "投资研究 · 只读", body: "运动科学 · 只读", routines: "定时任务报告", profile: "个人上下文", memory: "长期记忆", cashflow: "账单指南" };
  const SNAP_REASON = (label) => ({
    icloud_dataless: `${label}快照还在 iCloud 里，没有下载到这台 Mac`,
    missing: `还没有${label}快照`,
    parse_error: `${label}快照读取失败`,
  });
  const CASHFLOW_REASON = SNAP_REASON("账单");
  const BODY_REASON = SNAP_REASON("身体");
  const PORT_STALE = { export_stale: "导出已过期", market_conflicts: "行情来源有分歧", ledger_conflicts: "账本有冲突", sync_incomplete: "同步未完成" };
  const E1RM_NAME = { bench: "杠铃卧推", low_bar_squat: "低杠深蹲", deadlift: "硬拉", paused_deficit: "暂停垫高硬拉" };
  const GOAL_STATUS = { good: ["达标", "green", "okCircle"], caution: ["需留意", "orange", "warnCircle"], alert: ["警告", "red", "xCircle"], info: ["进行中", "blue", "info"], unknown: ["数据不足", "gray", "info"] };
  const GOAL_ICON = { wkg: "bolt", weight: "scale", sleep: "moon", intake: "drop" };
  const FEED_TOPIC_TONE = { ai_eng: "blue", investing: "green", forums: "orange", fitness: "teal" };
  const TX_SOURCE = { gmail_receipt: "Gmail 收据", cmb_chatdb_sms: "招行短信", cmb_sms: "招行短信", cmb_html_statement: "招行电子账单", cmb_pdf_statement: "招行 PDF 账单" };
  const METRICS = [
    ["hrv_overnight", "夜间 HRV"], ["rhr", "静息心率"], ["sleep_stages", "睡眠分期"], ["sleep_hours", "睡眠时长"],
    ["pmc", "体能曲线"], ["tss", "骑行负荷"], ["weight_kg", "体重"], ["tdee_kcal", "日消耗"],
  ];

  const state = {
    data: null, sig: "", lastFetchAt: 0, loadError: null,
    page: "chat", rendered: {}, scroll: {}, pendingScroll: null,
    dayIdx: null, metric: "hrv_overnight", range: 30, pcUnit: "watts", rideOpen: null,
    financeScope: "overview", financeOv: null, financeLoading: false, financeError: null,
    portDash: null, portCmp: [], portCmpReqSeq: 0, portBenchmark: "sp-500",
    portShowExact: false, portSortKey: "weight", portSortDir: "desc", portLoading: false, portError: null,
    invSector: "全部", invHeldOnly: false,
    cfMonth: null, cfQuery: "", cfChartMode: "share", cfRemoteTxns: null, cfTxMeta: null, cfTxFallback: false, cfTxReqSeq: 0,
    routineFilter: "all", running: null, runningSync: null, routineDetailId: null,
    feedTopic: "highlights", feedSheetTopic: "all", feedActiveSheet: null, feedRefreshing: false,
    palItems: [], palIdx: 0, palCacheKey: "", palCache: null,
  };

  /* ---------------- perf marks & lazy charts ---------------- */
  window.__personosPerf = [];
  const perfMark = (name, t0) => window.__personosPerf.push({ name, ms: Number((performance.now() - t0).toFixed(2)) });

  let chartsPromise = null;
  function ensureCharts() {
    if (window.PersonOSCharts) return Promise.resolve(window.PersonOSCharts);
    if (!chartsPromise) {
      chartsPromise = new Promise((resolve, reject) => {
        const s = document.createElement("script");
        s.src = "/charts.js";
        s.onload = () => resolve(window.PersonOSCharts);
        s.onerror = () => { chartsPromise = null; reject(new Error("图表模块加载失败")); };
        document.head.appendChild(s);
      });
    }
    return chartsPromise;
  }

  /* ---------------- small helpers ---------------- */
  const pageOf = (lens) => { const p = LENS_ALIAS[lens] || lens; return PAGES.includes(p) ? p : "chat"; };
  const toneOf = (s) => UI.LEVEL_TONE[s] || "gray";
  const smoothBehavior = () => (window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");
  const docAttrs = (domain, path, title, kicker) =>
    `data-doc="${esc(domain)}" data-doc-path="${esc(path)}" data-doc-title="${esc(title || "")}" data-doc-kicker="${esc(kicker || KICKER[domain] || "")}"`;
  function itemDocAttrs(it) {
    if (it.doc && it.doc.path) return docAttrs(it.doc.domain, it.doc.path, it.doc.title);
    if (it.action_doc) {
      const p = String(it.action_doc).split("|");
      return docAttrs(p[0], p[1], p.length >= 4 ? p.slice(2, -1).join("|") : p[2] || "");
    }
    return "";
  }
  function hashStr(str) {
    let h = 0x811c9dc5;
    for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193); }
    return `${(h >>> 0).toString(36)}.${str.length}`;
  }
  function signature(d) {
    if (!d) return "";
    const b = d.body || {}, rd = b.readiness || {}, ink = b.intake || {}, cyc = b.cycling || {};
    const p = d.portfolio || {}, cf = d.cashflow || {}, cfs = cf.summary || {}, cfa = cf.analytics || {}, fin = d.finance || {};
    const inv = d.investing || {}, rt = d.routines || {}, fd = d.feed || {}, mem = d.memory || {}, cal = d.calendar || {}, sys = d.system || {};
    return hashStr([
      b.available, b.reason, b.generated_at, b.as_of_date, rd.tone, rd.level, rd.label, rd.headline, rd.data_lag_days,
      ink.protein_g, ink.carbs_g, ink.calories_kcal, (b.energy_today || {}).total_burn_kcal, (b.energy_today || {}).same_day_ready,
      (b.series_60d || []).length, (b.this_week || []).length, cyc.tsb, (cyc.recent_activities || []).length,
      ((b.goals || {}).items || []).map((g) => `${g.key}:${g.status}:${g.value_text}`).join(","),
      d.triage_archived_count || 0,
      (d.triage_queue || []).map((t) => `${t.id || t.title}:${t.severity}:${t.detail || ""}`).join("|"),
      p.available, p.generated_at, (p.valuation || {}).valuationDate, (p.performance || {}).month, (p.holdings || []).length,
      (inv.companies || []).map((c) => `${c.slug}:${c.verdict}:${c.days_to_review}:${c.is_held}`).join(","),
      cf.available, cf.reason, cf.generated_at, cfs.total_transactions, cfs.focus_month_spend_cny, cfs.current_month_spend_cny, cfs.at_risk_subscriptions_count, cfa.period_total_cny,
      fin.available, fin.accounts_count, fin.stale_accounts_count, fin.has_cash_anchor, (fin.attention_items || []).length, fin.runway_months,
      (rt.routines || []).map((r) => `${r.id}:${r.enabled}:${r.due}:${r.skip_slot || ""}:${r.next_trigger || ""}:${r.schedule_label || ""}:${UI.dueReasonText(r.due_reason)}:${(r.latest_run || {}).finished_at || ""}:${(r.latest_run || {}).status || ""}`).join("|"),
      (rt.recent_runs || []).length, (rt.upcoming_timeline || []).length, (rt.system_schedules || []).length,
      fd.available, fd.generated_at, (fd.summary || {}).visible_count, (fd.summary || {}).saved_count,
      (fd.sources || []).map((s) => `${s.id}:${s.enabled}:${s.status}:${s.count}`).join(","),
      (fd.items || []).map((i) => `${i.id}:${i.saved ? 1 : 0}`).join(","),
      mem.preferences_count, mem.active_decisions_count, mem.due_decisions_count, (mem.pending_draft || {}).draft_id, (mem.pending_draft || {}).status,
      (mem.decisions || []).map((x) => `${x.id}:${x.status}`).join(","),
      cal.available, (cal.events || []).length, (cal.reminders || []).length,
      sys.ok_count, sys.warning_count, sys.error_count,
    ].join("\x1f"));
  }

  /* ---------------- toast & clipboard ---------------- */
  let toastTimer = null;
  function toast(msg, { actionLabel, onAction, duration = 3000 } = {}) {
    const el = $("#toast"), btn = $("#toast-action");
    $("#toast-text").textContent = msg;
    btn.hidden = !actionLabel;
    btn.textContent = actionLabel || "";
    btn.onclick = actionLabel ? () => { el.classList.remove("is-visible"); onAction && onAction(); } : null;
    el.classList.add("is-visible");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("is-visible"), duration);
  }
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); toast("已复制"); }
    catch { toast("复制失败，请手动选择文本"); }
  }

  /* ---------------- appearance ---------------- */
  const APPEARANCE_KEY = "personos.appearance";
  const APPEARANCE_LABEL = { auto: "跟随系统", light: "浅色", dark: "深色" };
  const currentAppearance = () => { const v = document.documentElement.dataset.appearance; return v === "light" || v === "dark" ? v : "auto"; };
  function setAppearance(mode, announce = true) {
    const m = mode === "light" || mode === "dark" ? mode : "auto";
    document.documentElement.dataset.appearance = m;
    try { localStorage.setItem(APPEARANCE_KEY, m); } catch {}
    $$("#appearance-menu [data-appearance]").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.appearance === m)));
    $$('[data-seg="appearance"]').forEach((segEl) => {
      $$(".seg-item", segEl).forEach((b) => b.setAttribute("aria-checked", String(b.dataset.value === m)));
      UI.layoutSeg(segEl, true);
    });
    if (announce) toast(`外观：${APPEARANCE_LABEL[m]}`);
  }
  function toggleAppearanceMenu(open) {
    const menu = $("#appearance-menu"), btn = $("#appearance-btn"), willOpen = open ?? menu.hidden;
    menu.hidden = !willOpen;
    btn.setAttribute("aria-expanded", String(willOpen));
    if (willOpen) {
      const r = btn.getBoundingClientRect();
      menu.style.top = `${r.bottom + 8}px`;
      menu.style.right = `${Math.max(8, window.innerWidth - r.right)}px`;
      ($('[aria-checked="true"]', menu) || $("[data-appearance]", menu)).focus();
    }
  }
  const cycleAppearance = () => { const o = ["auto", "light", "dark"]; setAppearance(o[(o.indexOf(currentAppearance()) + 1) % 3]); };

  /* ---------------- inbox (done / snooze, per device) ---------------- */
  const INBOX_KEY = "personos.inbox.v1";
  let inbox = {};
  function loadInbox() {
    try {
      const raw = JSON.parse(localStorage.getItem(INBOX_KEY) || "{}"), cutoff = Date.now() - 30 * 86400000;
      Object.keys(raw).forEach((k) => { if (!raw[k] || (raw[k].at || 0) < cutoff) delete raw[k]; });
      inbox = raw;
    } catch { inbox = {}; }
  }
  const saveInbox = () => { try { localStorage.setItem(INBOX_KEY, JSON.stringify(inbox)); } catch {} };
  const itemId = (it) => it.id || hashStr(`${it.domain}|${it.title}`);
  const itemSig = (it) => hashStr(`${it.title}|${it.detail || ""}`);
  function isHidden(it) {
    const rec = inbox[itemId(it)];
    if (!rec) return false;
    return rec.state === "snoozed" ? Date.now() < rec.until : rec.state === "done" && rec.sig === itemSig(it);
  }
  function inboxItems() {
    const all = ((state.data || {}).triage_queue || []).filter((it) => it.kind !== "readiness");
    return { all, visible: all.filter((it) => !isHidden(it)) };
  }
  function markInbox(id, rec, serverAction, days = 3) {
    const it = inboxItems().all.find((x) => itemId(x) === id);
    if (!it) return;
    const prev = inbox[id], pos = inboxItems().visible.findIndex((x) => itemId(x) === id);
    inbox[id] = { ...rec, sig: itemSig(it), at: Date.now() };
    saveInbox();
    renderInbox();
    const rows = $$("#today-inbox .row-main");
    const next = rows[Math.min(Math.max(pos, 0), rows.length - 1)] || $("#today-inbox .section-title");
    if (next) next.focus({ preventScroll: true });

    const revert = () => { if (prev) inbox[id] = prev; else delete inbox[id]; saveInbox(); renderInbox(); };
    apiPost("/api/triage/action", { id, action: serverAction, days })
      .then((body) => {
        if (body.ok === false) throw new Error(body.error || "保存待办状态失败，已回滚");
        if (body.state) adoptState(body.state);
        toast(rec.state === "done" ? "已完成" : `已延后 ${days} 天`, {
          actionLabel: "撤销",
          onAction: () => {
            revert();
            apiPost("/api/triage/action", { id, action: "restore" })
              .then((res) => { if (res.state) adoptState(res.state); renderInbox(); })
              .catch(() => toast("撤销同步失败，请稍后重试"));
          },
        });
      })
      .catch((err) => { revert(); toast(err.message || "网络异常，未能保存待办状态"); });
  }

  /* ---------------- sheet (detail) ---------------- */
  let sheetSeq = 0, sheetReturnFocus = null;
  const sheetOpen = () => $("#sheet").classList.contains("is-open");
  const setBackgroundInert = (on) => $$(".navbar, #stage, .tabbar, .skip-link").forEach((el) => (on ? el.setAttribute("inert", "") : el.removeAttribute("inert")));
  const loadingBody = (text) => `<div class="sheet-loading"><span class="spinner" aria-hidden="true"></span>${esc(text)}</div>`;
  function openSheet({ kicker = "", title = "", badges = "", body = "" }) {
    const seq = ++sheetSeq, sheet = $("#sheet");
    if (!sheetOpen()) sheetReturnFocus = document.activeElement;
    $("#sheet-kicker").textContent = kicker;
    $("#sheet-title").textContent = title;
    $("#sheet-badges").innerHTML = badges;
    $("#sheet-body").innerHTML = body;
    $("#sheet-obsidian").hidden = true;
    sheet.classList.add("is-open");
    sheet.removeAttribute("inert");
    sheet.setAttribute("aria-hidden", "false");
    $("#sheet-backdrop").classList.add("is-open");
    document.documentElement.classList.add("is-locked");
    setBackgroundInert(true);
    $("#sheet-body").scrollTop = 0;
    $("#sheet-close").focus({ preventScroll: true });
    return seq;
  }
  const sheetStale = (seq) => seq !== sheetSeq || !sheetOpen();
  function closeSheet() {
    if (!sheetOpen()) return;
    sheetSeq += 1;
    state.feedActiveSheet = null;
    state.routineDetailId = null;
    const sheet = $("#sheet");
    sheet.classList.remove("is-open");
    sheet.setAttribute("aria-hidden", "true");
    sheet.setAttribute("inert", "");
    $("#sheet-backdrop").classList.remove("is-open");
    document.documentElement.classList.remove("is-locked");
    setBackgroundInert(false);
    if (sheetReturnFocus && document.contains(sheetReturnFocus)) sheetReturnFocus.focus({ preventScroll: true });
  }

  async function openAsyncSheet({ kicker, title, loading, url, extra, errTitle, onData }) {
    const seq = openSheet({ kicker, title, body: loadingBody(loading) });
    try {
      const [payload, extraRes] = await Promise.all([apiGet(url), extra ? extra() : null]);
      if (sheetStale(seq)) return;
      if (payload.error) throw new Error(payload.error);
      onData(payload, extraRes);
    } catch (err) {
      if (!sheetStale(seq)) $("#sheet-body").innerHTML = UI.empty({ icon: "alert", title: errTitle || "加载失败", hint: String(err.message || err), tone: "orange" });
    }
  }

  function openCompanyCard(slug) {
    if (!slug) return;
    openAsyncSheet({
      kicker: "公司生意卡", title: slug, loading: "正在解析重点研究卡…", errTitle: "没能解析研究卡",
      url: `/api/investing/company?slug=${encodeURIComponent(slug)}`,
      onData: (payload) => {
        const c = payload.company;
        if (!c) throw new Error("未找到公司生意卡");
        const vTone = c.verdict === "good_business" ? "green" : (c.verdict === "not_good_business" || c.verdict === "bad_business" ? "red" : "orange");
        const name = c.display_name || c.company || slug;
        $("#sheet-title").textContent = name;
        $("#sheet-badges").innerHTML = [
          UI.badge(c.verdict_label || "未定", vTone),
          c.verdict_status_label ? UI.badge(c.verdict_status_label, c.verdict_status === "draft" ? "orange" : "green") : "",
          c.is_held ? UI.badge("当前持仓", "blue") : "",
          c.sector ? UI.badge(c.sector, "gray") : "",
          c.exclusion_label ? UI.badge(c.exclusion_label, c.exclusion_result === "pass" ? "green" : (c.exclusion_result === "watch" || c.exclusion_result === "insufficient_history" ? "orange" : "red")) : "",
          (c.integrity_is_alert || ["concern", "fail", "veto"].includes(c.integrity_flag))
            ? UI.badge(c.integrity_label || "诚信警示", ["veto", "fail"].includes(c.integrity_flag) ? "red" : "orange") : "",
          c.next_review ? UI.badge(`下次复核 ${c.next_review}`, isNum(c.days_to_review) && c.days_to_review <= 14 ? "orange" : "gray") : "",
        ].filter(Boolean).join("");
        if (c.obsidian_uri) { const a = $("#sheet-obsidian"); a.href = c.obsidian_uri; a.hidden = false; }

        const pb = c.payback, tr = c.triggers || {}, exclRows = c.exclusion_rows || [];
        const renderTriggers = (list, label, tone) => list?.length ? `<div class="card mb-sm accent-l tone-${tone}"><div class="kicker text-${tone} mb-sm">${esc(label)}</div>${list.map((t) => `<div class="mb-sm sep-b"><div style="font-weight:600;font-size:13px">${esc(t.title)}</div><div class="cap mt-sm" style="line-height:1.55">${esc(t.detail)}</div>${t.latest_reading ? `<div class="cap mt-sm">${UI.badge("最新读数", tone)} ${esc(t.latest_reading)}</div>` : ""}</div>`).join("")}</div>` : "";
        const bullets = (arr) => (arr || []).map((b) => `<div class="mb-sm">${b.title ? `<b>${esc(b.title)}：</b>` : ""}${esc(b.detail)}</div>`).join("");
        const fold = (t, inner) => (inner ? `<details class="card fold-card mb-sm"><summary>${esc(t)}</summary><div class="cap mt-sm" style="line-height:1.6">${inner}</div></details>` : "");
        const fiveQ = (c.five_questions || []).map((q) => `<div class="mb-sm"><b>${esc(q.index)}. ${esc(q.question)}</b><div>${esc(q.answer)}</div></div>`).join("");
        $("#sheet-body").innerHTML = `<div class="sub-box mb-md"><div class="kicker">一句话结论</div><div class="mt-sm">${esc(c.one_liner || "暂无结论")}</div></div>
          ${pb ? UI.section("回本卡核心底牌", `<div class="metric-grid is-3">${UI.metric({ label: "中性股东现金", value: pb.neutral_cash_range || "—" })}${UI.metric({ label: "压力端现金", value: pb.stress_cash_range || "—" })}${UI.metric({ label: "10年增速假设", value: pb.growth_10y_range || "—" })}</div>`) : ""}
          ${(tr.premise?.length || tr.falsification?.length) ? UI.section("核心跟踪与证伪线", renderTriggers(tr.premise, "前提破位线（当下假设破了立刻复核）", "red") + renderTriggers(tr.falsification, "终局证伪线（中长期结果验收）", "orange")) : ""}
          ${exclRows.length ? UI.section("排除线体检（十年底子）", `<div class="list">${exclRows.map((r) => { const rt = r.status === "fail" ? "red" : r.status === "pass" ? "green" : "orange"; return UI.row({ icon: r.status === "fail" ? "alert" : "check", tone: rt, title: r.name, sub: `十年：${r.ten_year}${r.recent && r.recent !== "—" ? ` · 近期：${r.recent}` : ""}`, valueHtml: UI.badge(r.verdict, rt), chevron: false }); }).join("")}</div>`) : ""}
          ${c.bear_case ? UI.section("最强反方（Bear Case）", `<div class="card accent-l tone-red" style="font-size:13px;line-height:1.6">${esc(c.bear_case)}</div>`) : ""}
          ${UI.section("深度拆解（按需展开）", fold("业务拆解与苦生意反证", bullets(c.business_breakdown) + bullets(c.bad_business_check)) + fold("五个核心问题（护城河 / 定价 / 现金）", fiveQ) + fold("数字和故事矛盾吗", bullets(c.contradictions)) + fold("管理层与股东", (c.management_summary ? `<p class="mb-sm">${esc(c.management_summary)}</p>` : "") + bullets(c.management_points)))}
          <div class="row-flex mt-md"><button type="button" class="btn btn-filled" data-ask-ai="${esc(`请对照 ${name} 的生意卡前提破位线和终局证伪线，帮我复核最新公开进展与核心风险。`)}">${icon("chat", "icon-inline")}带这张卡问 AI 复核</button>${c.payback_doc_path ? `<button type="button" class="btn btn-tinted" ${docAttrs("wiki", c.payback_doc_path, `${name} · 回本卡`)}>回本卡原文</button>` : ""}<button type="button" class="btn btn-plain" ${docAttrs("wiki", c.doc_path, name)}>生意卡原文</button></div>`;
      },
    });
  }

  function openDoc(domain, path, title, kicker) {
    if (!domain || !path) return;
    openAsyncSheet({
      kicker: kicker || KICKER[domain] || "文档", title: title || path, loading: "正在读取…", errTitle: "没能读取这份文档",
      url: `/api/doc?domain=${encodeURIComponent(domain)}&path=${encodeURIComponent(path)}`,
      onData: (doc) => {
        const meta = doc.meta || {}, badges = [];
        if (meta.verdict && UI.VERDICT[meta.verdict]) badges.push(UI.badge(...UI.VERDICT[meta.verdict]));
        if (meta.verdict_status) badges.push(UI.badge({ confirmed: "已确认", provisional: "暂定", draft: "草稿" }[meta.verdict_status] || meta.verdict_status, "gray"));
        if (meta.next_review) {
          const days = UI.dayDiff(UI.toDate(meta.next_review) || new Date(), new Date());
          badges.push(UI.badge(`下次复核 ${UI.dateLong(meta.next_review)} · ${UI.daysUntilText(days)}`, days < 0 ? "red" : days <= 14 ? "orange" : "gray"));
        }
        if (meta.updated) badges.push(UI.badge(`更新于 ${UI.dateLong(meta.updated)}`, "gray"));
        $("#sheet-badges").innerHTML = badges.join("");
        if (doc.obsidian_uri) { const a = $("#sheet-obsidian"); a.href = doc.obsidian_uri; a.hidden = false; }
        const matched = domain === "routines" ? findRoutineDraftByPath(path) : null;
        const confirmBar = matched ? `<div id="sheet-routine-confirm" data-doc-path="${esc(path)}">${routineConfirmBannerHtml(matched.routine, matched.run, { inSheet: true })}</div>` : "";
        $("#sheet-body").innerHTML = `${confirmBar}<div class="prose">${UI.renderMarkdown(domain === "routines" ? UI.plainText(doc.markdown) : doc.markdown)}</div>`;
      },
    });
  }

  function openRide(id, title) {
    if (!id) return;
    openAsyncSheet({
      kicker: "骑行详情 · Intervals.icu", title: title || "骑行", loading: "正在加载逐秒数据和轨迹…", errTitle: "没能加载这次骑行",
      url: `/api/body/activity?id=${encodeURIComponent(id)}`, extra: ensureCharts,
      onData: (payload, C) => {
        const s = payload.summary || {};
        $("#sheet-title").textContent = s.name || title || "骑行";
        $("#sheet-badges").innerHTML = [
          s.date ? UI.badge(UI.dateLong(s.date), "gray") : "",
          isNum(s.distance_km) ? UI.badge(`${Number(s.distance_km).toFixed(1)} km`, "blue") : "",
          isNum(s.elevation_m) ? UI.badge(`爬升 ${Math.round(s.elevation_m)} m`, "orange") : "",
        ].join("");
        C.rideDetail($("#sheet-body"), payload);
      },
    });
  }

  /* ---------------- curated feed ---------------- */
  function safeUrl(raw) {
    try { const u = new URL(String(raw || "").trim()); return u.protocol === "http:" || u.protocol === "https:" ? u.href : ""; }
    catch { return ""; }
  }
  const feedTopicChips = (topics, active, attr) =>
    `<div class="chips mb-sm">${topics.map(([id, lbl]) => `<button type="button" class="chip${active === id ? " is-selected" : ""}" ${attr}="${esc(id)}" aria-pressed="${active === id}">${esc(lbl)}</button>`).join("")}</div>`;

  function feedCardHtml(it) {
    const href = safeUrl(it.url), discHref = safeUrl(it.discussion_url);
    const tone = FEED_TOPIC_TONE[it.topic] || "gray";
    const age = it.published_at ? UI.relSpan(it.published_at) : (isNum(it.age_hours) ? (it.age_hours < 24 ? `${Math.max(1, Math.round(it.age_hours))} 小时前` : `${Math.round(it.age_hours / 24)} 天前`) : "");
    const stats = [isNum(it.score) && it.score > 0 ? `${it.score} 赞` : "", isNum(it.comments) && it.comments > 0 ? `${it.comments} 评` : ""].filter(Boolean).join(" · ");
    const reasons = (it.relevance_reasons || []).map((r) => `<span>${esc(r)}</span>`).join(" · ");
    const titleInner = href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer" style="color:var(--label);font-weight:600">${esc(it.title)}</a>` : `<strong>${esc(it.title)}</strong>`;
    return `<article class="card stack-sm"><div class="row-flex-sm cap">${UI.badge(it.topic_label || "精选", tone)}${(it.matched_companies || []).map((c) => UI.badge(c, "blue")).join(" ")}<span>${esc(it.source_name || "")}</span>${age ? `<span>· ${age}</span>` : ""}${stats ? `<span class="num">· ${esc(stats)}</span>` : ""}</div><div style="font-size:14.5px;line-height:1.45">${titleInner}</div>${it.summary ? `<p class="cap" style="margin:0;line-height:1.55">${esc(it.summary)}</p>` : ""}${reasons ? `<div class="kicker" style="font-weight:400">${reasons}</div>` : ""}<div class="row-flex">${href ? `<a class="btn btn-tinted btn-sm" href="${esc(href)}" target="_blank" rel="noopener noreferrer">打开原文 ↗</a>` : ""}${discHref ? `<a class="btn btn-plain btn-sm" href="${esc(discHref)}" target="_blank" rel="noopener noreferrer">原帖讨论 ↗</a>` : ""}${it.ai_prompt ? `<button type="button" class="btn btn-plain btn-sm" data-ask-ai="${esc(it.ai_prompt)}">${icon("chat", "icon-inline")}让 AI 精读</button>` : ""}<button type="button" class="btn btn-plain btn-sm" data-feed-save="${esc(it.id)}" data-feed-saved="${it.saved ? "1" : "0"}">${it.saved ? "★ 已藏" : "☆ 收藏"}</button><button type="button" class="btn btn-plain btn-sm muted" data-feed-dismiss="${esc(it.id)}">不看</button></div></article>`;
  }

  function feedFilteredList(fd, topic) {
    if (!fd || !fd.available) return [];
    if (topic === "saved") return fd.saved_items || [];
    if (topic === "highlights") return fd.highlights || (fd.items || []).slice(0, 8);
    return (fd.items || []).filter((it) => it.topic === topic);
  }

  function feedActiveTopics(fd) {
    const raw = (fd && Array.isArray(fd.topics) && fd.topics.length) ? fd.topics : [{ id: "ai_eng", label: "知识分享" }, { id: "fitness", label: "健身" }];
    return raw.map((t) => [String(t.id), String(t.label || t.id)]);
  }

  function feedSectionInner(d) {
    const fd = d.feed || {}, sum = fd.summary || {};
    const activeTopics = feedActiveTopics(fd);
    const topics = [["highlights", "精选"], ...activeTopics, ["saved", `收藏${sum.saved_count ? ` (${sum.saved_count})` : ""}`]];
    if (state.feedTopic !== "highlights" && state.feedTopic !== "saved" && !activeTopics.some(([id]) => id === state.feedTopic)) state.feedTopic = "highlights";
    const trailing = `<div class="row-flex-sm">
      <button type="button" class="btn btn-plain btn-sm" data-feed-refresh="1"${state.feedRefreshing ? " disabled" : ""}>${state.feedRefreshing ? "拉取中…" : "刷新内容"}</button>
      <button type="button" class="btn btn-plain btn-sm" data-feed-sources="1">管理源 (${UI.int((fd.sources || []).filter((s) => s.enabled).length)})</button>
      ${(fd.items || []).length > 6 ? `<button type="button" class="btn btn-plain btn-sm" data-feed-all="1">全部 ${UI.int(sum.visible_count || (fd.items || []).length)} 条</button>` : ""}
    </div>`;
    let body;
    if (!fd.available) {
      body = UI.empty({ icon: "sparkle", title: "尚未拉取关注领域精选内容", hint: "点击右上角「刷新内容」，自动聚合各大公司技术博客、土豆姐分享与健身内容（每条均带规范原文链接）。", action: '<button type="button" class="btn btn-tinted" data-feed-refresh="1">立即拉取</button>' });
    } else {
      const list = feedFilteredList(fd, state.feedTopic);
      body = feedTopicChips(topics, state.feedTopic, "data-feed-topic") +
        (list.length ? `<div class="feed-grid">${list.slice(0, 6).map(feedCardHtml).join("")}</div>` : UI.empty({ icon: "sparkle", title: "该分类下暂无内容", hint: "可以切回「精选」或点右上角刷新最新内容。" }));
    }
    return `<div class="section-head"><h2 class="section-title">为你精选</h2>${trailing}</div>${body}`;
  }
  const feedSectionHtml = (d) => `<section class="section span-full" id="today-feed">${feedSectionInner(d)}</section>`;
  function renderTodayFeed() {
    const host = $("#today-feed");
    if (host && state.data) host.innerHTML = feedSectionInner(state.data);
  }

  function openFeedAllSheet(topic = state.feedSheetTopic || state.feedTopic) {
    const fd = (state.data || {}).feed || {};
    const activeTopics = feedActiveTopics(fd);
    const topics = [["all", `全部 (${(fd.items || []).length})`], ...activeTopics, ["saved", `收藏 (${(fd.saved_items || []).length})`]];
    const validIds = new Set(topics.map(([id]) => id));
    const eff = topic === "highlights" || !validIds.has(topic) ? "all" : (topic || "all");
    state.feedSheetTopic = eff;
    state.feedActiveSheet = "all";
    const shown = eff === "all" ? (fd.items || []) : feedFilteredList(fd, eff);
    openSheet({
      kicker: "关注领域内容推送", title: `全部精选（${shown.length} 条）`,
      body: feedTopicChips(topics, eff, "data-feed-sheet-topic") + `<div class="stack">${shown.length ? shown.map(feedCardHtml).join("") : UI.empty({ icon: "sparkle", title: "暂无条目" })}</div>`,
    });
  }

  function openFeedSourcesSheet() {
    state.feedActiveSheet = "sources";
    const fd = (state.data || {}).feed || {};
    const sources = fd.sources || [];
    const topicOptions = feedActiveTopics(fd).map(([id, lbl]) => `<option value="${esc(id)}">${esc(lbl)}</option>`).join("");
    const stBadge = (s) => UI.badge(...(s.status === "ok" ? [`${s.count || 0} 条`, "green"] : s.status === "pending" ? ["待拉取", "blue"] : s.status === "error" ? ["异常", "red"] : ["已关闭", "gray"]));
    const rows = sources.map((s) => `<div class="card row-between"><div class="trunc" style="flex:1"><div class="row-flex-sm"><strong>${esc(s.name)}</strong>${UI.badge(s.topic_label || s.topic, FEED_TOPIC_TONE[s.topic] || "gray")}${stBadge(s)}</div><div class="kicker trunc mt-sm" style="font-weight:400">${esc(s.url || "")}</div></div><div class="row-flex-sm" style="flex:none"><button type="button" class="btn btn-sm ${s.enabled ? "btn-tinted" : "btn-plain"}" data-feed-src-toggle="${esc(s.id)}" data-feed-src-next="${s.enabled ? "0" : "1"}">${s.enabled ? "已开启" : "开启"}</button>${s.builtin ? "" : `<button type="button" class="btn btn-plain btn-sm text-red" data-feed-src-del="${esc(s.id)}">删除</button>`}</div></div>`).join("");
    openSheet({
      kicker: "内容源管理（公开 RSS / YouTube / X 合规源）", title: `已配置 ${sources.length} 个数据源`,
      body: `<form id="feed-add-source-form" class="card stack mb-md"><strong style="font-size:13px">添加自定义内容源（支持公司 Blog RSS/Atom、YouTube 频道、或自建 RSSHub X 路由）</strong><div class="grid-2"><input class="input" name="name" placeholder="名称，如 X · @poteto" required /><select class="input" name="topic">${topicOptions}</select></div><input class="input" name="url" type="url" placeholder="https://... (RSS / Atom / RSSHub 链接)" required /><div class="row-flex"><select class="input input-auto" name="kind"><option value="rss">RSS / Atom / RSSHub</option><option value="youtube_atom">YouTube 频道 Atom</option><option value="discourse_top">Discourse 论坛 JSON</option></select><button type="submit" class="btn btn-filled btn-sm">添加并保存</button></div></form><div class="stack">${rows}</div>`,
    });
    bindSheetForm("#feed-add-source-form", "/api/feed/source", (fd) => ({ action: "add", name: String(fd.get("name") || "").trim(), topic: String(fd.get("topic") || "ai_eng"), kind: String(fd.get("kind") || "rss"), url: String(fd.get("url") || "").trim() }), (res) => {
      if (res.state) adoptState(res.state);
      toast("已添加内容源，正在拉取最新内容…");
      openFeedSourcesSheet();
      triggerFeedRefresh({ reopenSheet: "sources" });
    }, "添加内容源失败");
  }

  function bindSheetForm(sel, url, toPayload, onOk, errFallback = "保存失败") {
    $(sel)?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        const res = await apiPost(url, toPayload(new FormData(ev.currentTarget)));
        if (res.ok === false) throw new Error(res.error || errFallback);
        onOk(res);
      } catch (err) { toast(err.message || errFallback); }
    });
  }

  async function triggerFeedRefresh(opts = {}) {
    if (state.feedRefreshing) return;
    state.feedRefreshing = true;
    renderTodayFeed();
    try {
      const res = await apiPost("/api/feed/refresh", {});
      if (res.state) adoptState(res.state);
      toast(res.ok ? `已更新精选内容（${res.visible_count || 0} 条 · ${res.sources_ok || 0} 源正常）` : (res.error || "刷新内容失败"));
    } catch (err) { toast(err.message || "拉取内容源失败，请稍后重试"); }
    finally {
      state.feedRefreshing = false;
      renderTodayFeed();
      if (sheetOpen() && (opts.reopenSheet === "sources" || state.feedActiveSheet === "sources")) openFeedSourcesSheet();
      else if (sheetOpen() && state.feedActiveSheet === "all") openFeedAllSheet(state.feedSheetTopic || "all");
    }
  }

  async function runFeedItemAction(id, action, reopenSheetTopic = null) {
    try {
      const res = await apiPost("/api/feed/action", { id, action });
      if (!res.ok) throw new Error(res.error || "操作失败");
      if (res.state) adoptState(res.state);
      renderTodayFeed();
      if (reopenSheetTopic && sheetOpen()) openFeedAllSheet(reopenSheetTopic);
      toast({ save: "已收藏", unsave: "已取消收藏", dismiss: "已隐藏该条", restore_all: "已恢复全部隐藏内容" }[action] || "已更新");
    } catch (err) { toast(err.message || "操作同步失败"); }
  }

  function sendPromptToChat(prompt) {
    if (!prompt) return;
    closeSheet();
    go("chat");
    const ready = window.PersonOSChat?.ensureMainThread ? window.PersonOSChat.ensureMainThread().catch(() => {}) : Promise.resolve();
    ready.finally(() => setTimeout(() => {
      const input = $("#chat-input");
      if (input) { input.value = prompt; input.dispatchEvent(new Event("input", { bubbles: true })); input.focus(); }
    }, 120));
  }

  /* ---------------- charts mount / resize ---------------- */
  const charts = new Map();
  const io = "IntersectionObserver" in window
    ? new IntersectionObserver((entries) => {
        entries.forEach((e) => {
          const rec = charts.get(e.target);
          if (!rec) return;
          rec.visible = e.isIntersecting;
          if (e.isIntersecting && rec.width !== e.target.clientWidth) drawChart(e.target);
        });
      }, { rootMargin: "240px 0px" })
    : null;

  function drawChart(el) {
    const rec = charts.get(el);
    if (!rec || !el.isConnected) return;
    if (!window.PersonOSCharts) {
      ensureCharts().then(() => { if (charts.get(el) === rec && el.isConnected) drawChart(el); }).catch(() => {});
      return;
    }
    rec.draw(el, window.PersonOSCharts);
    rec.width = el.clientWidth;
  }
  function mountChart(el, draw) {
    if (!el) return;
    if (!window.PersonOSCharts) ensureCharts().catch(() => {});
    charts.forEach((_, k) => { if (!k.isConnected) { charts.delete(k); io && io.unobserve(k); } });
    const prev = charts.get(el);
    charts.set(el, { draw, width: -1, visible: prev ? prev.visible : false });
    if (io) { io.observe(el); if (prev && prev.visible) drawChart(el); }
    else drawChart(el);
  }
  let resizeTimer = null;
  function onResize() {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      charts.forEach((rec, el) => { if (el.isConnected && rec.visible && el.clientWidth !== rec.width) drawChart(el); });
      UI.layoutAllSegs(pageEl(state.page));
    }, 150);
  }

  /* ---------------- router & rendering pipeline ---------------- */
  const pageEl = (p) => $(`#page-${p}`);
  function routeFromHash() {
    const raw = decodeURIComponent(location.hash.replace(/^#\/?/, "")).split("?")[0];
    const parts = raw.split("/").filter(Boolean);
    const first = parts[0] || "today";
    const second = parts[1] || "";
    if (first === "investing" || first === "portfolio") return { page: "finance", scope: "investing", canonicalHash: "#finance/investing" };
    if (first === "cashflow") return { page: "finance", scope: "cashflow", canonicalHash: "#finance/cashflow" };
    if (first === "finance") {
      const sc = ["overview", "investing", "cashflow"].includes(second) ? second : null;
      return { page: "finance", scope: sc, canonicalHash: null };
    }
    return { page: pageOf(first), scope: null, canonicalHash: null };
  }
  function go(page, { scrollTo, financeScope } = {}) {
    let targetPage = page;
    let scope = financeScope || null;
    if (targetPage === "investing" || targetPage === "portfolio") { targetPage = "finance"; scope = scope || "investing"; }
    else if (targetPage === "cashflow") { targetPage = "finance"; scope = scope || "cashflow"; }
    else targetPage = pageOf(targetPage);
    state.pendingScroll = scrollTo || null;
    const scopeChanged = Boolean(scope && scope !== state.financeScope);
    if (scope && ["overview", "investing", "cashflow"].includes(scope)) state.financeScope = scope;
    const targetHash = targetPage === "finance" && scope && scope !== "overview" ? `#finance/${scope}` : `#${targetPage}`;
    if (location.hash === targetHash) {
      showPage(targetPage, true, scopeChanged);
    } else {
      location.hash = targetHash;
    }
  }
  function showPage(page, userInitiated = false, forceRender = false) {
    if (page !== state.page) state.scroll[state.page] = window.scrollY;
    const prev = state.page;
    state.page = page;
    PAGES.forEach((p) => { const el = pageEl(p); if (el) el.hidden = p !== page; });
    $$("[data-nav]").forEach((a) => (a.dataset.nav === page ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
    document.title = `${PAGE_TITLE[page] || "PersonOS"} · PersonOS`;
    ensureRendered(page, forceRender);
    if (page !== "chat" && (!state.data || Date.now() - state.lastFetchAt > 60000)) refresh();
    if (state.pendingScroll) {
      const target = $(state.pendingScroll);
      state.pendingScroll = null;
      if (target) requestAnimationFrame(() => target.scrollIntoView({ behavior: smoothBehavior(), block: "start" }));
    } else if (prev !== page) window.scrollTo(0, state.scroll[page] || 0);
    if (userInitiated && prev !== page) $(".large-title", pageEl(page))?.focus({ preventScroll: true });
  }

  const RENDER = {};
  function ensureRendered(page, force = false) {
    const el = pageEl(page);
    if (page === "chat") {
      if (window.PersonOSChat) window.PersonOSChat.mountMainPage(el, state.data);
      return;
    }
    if (!state.data) {
      el.innerHTML = state.loadError
        ? `${UI.pageHead(PAGE_TITLE[page])}${UI.empty({ icon: "alert", title: "连不上本机的 PersonOS 服务", hint: state.loadError, tone: "orange", action: '<button class="btn btn-filled" data-action="retry">重试</button>' })}`
        : `${UI.pageHead(PAGE_TITLE[page], '<span class="skeleton skeleton-text"></span>')}<div class="skeleton-stack" aria-busy="true" aria-label="正在加载"><div class="skeleton skeleton-card"></div><div class="skeleton skeleton-card is-short"></div><div class="skeleton skeleton-card"></div></div>`;
      return;
    }
    if (!force && state.rendered[page] === state.sig) return;
    const t0 = performance.now();
    RENDER[page](state.data, el);
    state.rendered[page] = state.sig;
    UI.layoutAllSegs(el);
    perfMark(`render:${page}`, t0);
  }

  function updateChrome(d) {
    const rd = (d.body || {}).readiness || {}, dot = $("#brand-dot");
    dot.className = `brand-dot tone-${toneOf(rd.tone || rd.level)}`;
    dot.title = rd.label ? `训练准入：${rd.label}` : "";
    const n = inboxItems().visible.length;
    $$("[data-badge-for=today]").forEach((b) => { b.textContent = n > 9 ? "9+" : String(n); b.hidden = n === 0; });
  }

  let refreshSeq = 0, bootRefreshTimer = null, stateInFlight = false;
  async function refresh({ manual = false } = {}) {
    if (!manual && stateInFlight) return;
    clearTimeout(bootRefreshTimer);
    bootRefreshTimer = null;
    const seq = ++refreshSeq, btn = $("#refresh-btn");
    if (!manual) stateInFlight = true;
    btn.setAttribute("aria-busy", "true");
    const fetchOnce = () => (manual ? apiPost("/api/refresh", {}) : apiGet("/api/state"));
    try {
      let data;
      try {
        data = await fetchOnce();
      } catch (firstErr) {
        if (!UI.isTransientHubError(firstErr)) throw firstErr;
        const probe = await UI.waitForHubReady({ maxWaitMs: 15000 });
        if (seq !== refreshSeq) return;
        if (!probe.ready) throw firstErr;
        data = await fetchOnce();
        window.PersonOSChat?.onHubReconnected?.(probe.health);
      }
      if (seq !== refreshSeq) return;
      applyData(data);
      if (manual) { pairingPromise = null; toast("已刷新"); }
    } catch (err) {
      if (seq !== refreshSeq) return;
      if (!state.data) { state.loadError = err.message; ensureRendered(state.page, true); }
      if (manual || !state.data) toast(`刷新失败：${err.message}`);
    } finally {
      if (!manual) stateInFlight = false;
      if (seq === refreshSeq) btn.removeAttribute("aria-busy");
    }
  }
  function applyData(data) {
    const t0 = performance.now(), sig = signature(data), changed = sig !== state.sig;
    state.lastFetchAt = Date.now();
    state.loadError = null;
    state.data = data;
    state.sig = sig;
    updateChrome(data);
    if (state.page !== "chat") {
      if (changed) ensureRendered(state.page);
      else UI.refreshRelTimes(pageEl(state.page));
    }
    perfMark(changed ? "apply:changed" : "apply:unchanged", t0);
  }
  function adoptState(data) { refreshSeq += 1; $("#refresh-btn").removeAttribute("aria-busy"); applyData(data); }

  /* ================= shared nutrition card (Today + Body) ================= */
  function nutritionCardHtml(body, { detailed = false } = {}) {
    const fuel = body.fueling || {}, intake = body.intake || {}, energy = body.energy_today || {};
    const carbsGoal = (isNum(energy.recommended_carbs_g) && energy.recommended_carbs_g > 0 ? energy.recommended_carbs_g
      : isNum(intake.carbs_goal_g) && intake.carbs_goal_g > 0 ? intake.carbs_goal_g
        : fuel.carb_g_range?.length === 2 ? Math.round((fuel.carb_g_range[0] + fuel.carb_g_range[1]) / 2) : 0);
    const protGoal = isNum(energy.recommended_protein_g) && energy.recommended_protein_g > 0 ? energy.recommended_protein_g : (intake.protein_goal_g || 150);
    const hasC = isNum(intake.carbs_g), hasP = isNum(intake.protein_g), cVal = hasC ? intake.carbs_g : 0, pVal = hasP ? intake.protein_g : 0;
    const fmtMacro = (has, val, goal, rawVal) => (detailed
      ? (has ? (goal > 0 ? `${UI.int(val)} / ${UI.int(goal)} g` : `${UI.int(val)} g`) : (goal > 0 ? `未记录 · 建议 ${UI.int(goal)} g` : "未记录"))
      : (goal > 0 ? `${UI.int(rawVal)} / ${UI.int(goal)} g` : `${UI.int(rawVal)} g`));
    const burnKcal = isNum(energy.total_burn_kcal) ? Math.round(energy.total_burn_kcal) : null;
    const hasIn = isNum(intake.calories_kcal) && Number(intake.calories_kcal) > 0;
    const inKcal = Math.round(Number(intake.calories_kcal || (!detailed ? energy.intake_kcal : 0) || 0));
    const tgt = isNum(energy.target_intake_kcal) ? Math.round(energy.target_intake_kcal) : burnKcal;
    const sameDay = Boolean(energy.same_day_ready ?? energy.is_today);
    const rem = detailed ? (sameDay && isNum(energy.remaining_kcal) ? Math.round(energy.remaining_kcal) : null) : (tgt != null ? tgt - inKcal : null);
    const bd = detailed && isNum(energy.basal_kcal) && isNum(energy.active_kcal) ? ` (基${Math.round(energy.basal_kcal)}+动${Math.round(energy.active_kcal)})` : "";
    const right = detailed
      ? (sameDay ? `消耗 <b>${burnKcal}</b>${bd} · 已摄入 <b>${hasIn ? inKcal : "未记录"}</b>${rem != null ? (rem >= 0 ? ` · 还可摄入 <b class="text-green">${rem}</b> kcal` : ` · 超目标 <b class="text-red">${Math.abs(rem)}</b> kcal`) : ""}`
        : `参考消耗 <b>${burnKcal}</b>${bd} · 建议摄入 <b>${tgt ?? burnKcal}</b> kcal · 今日已摄入 <b>${hasIn ? `${inKcal} kcal` : "未记录"}</b>`)
      : `消耗 <b>${burnKcal}</b> · 摄入 <b>${inKcal}</b> · ${rem >= 0 ? `余 ${rem}` : `超 ${Math.abs(rem)}`} kcal`;
    const sd = String(energy.date || "").slice(5).replace("-", "/");
    const energyBlock = burnKcal != null ? `<div class="intake-item span-full sep-b"><div class="intake-head"><span class="nowrap">${icon("flame", "icon-inline text-orange")}${detailed ? `今日热量收支${!sameDay && sd ? `（参考 ${esc(sd)}）` : ""}` : "热量收支"}</span><span class="num">${right}</span></div>${UI.progress(tgt > 0 && (!detailed || hasIn) ? Math.min(100, (inKcal / tgt) * 100) : 0, rem != null && rem < -100 ? "red" : "green", "热量进度")}</div>` : "";
    return `<div class="card intake-card">${energyBlock}
      <div class="intake-item"><div class="intake-head"><span>${icon("flame", "icon-inline text-green")}蛋白建议</span><span class="num">${fmtMacro(hasP, pVal, protGoal, intake.protein_g)}</span></div>${UI.progress(protGoal > 0 ? Math.min(100, (pVal / protGoal) * 100) : 0, "green", "蛋白进度")}</div>
      <div class="intake-item"><div class="intake-head"><span>${icon("fork", "icon-inline text-orange")}碳水建议</span><span class="num">${fmtMacro(hasC, cVal, carbsGoal, cVal)}</span></div>${UI.progress(carbsGoal > 0 ? Math.min(100, (cVal / carbsGoal) * 100) : 0, "orange", "碳水进度")}</div>
      ${detailed ? `<p class="footnote">${esc(energy.status_label || "根据今日训练负荷与 Apple 健康消耗动态推荐碳水与蛋白；拍照发给 AI 可自动估算热量")}</p>` : ""}</div>`;
  }

  /* ================= PAGE: 今天 ================= */
  function statusCard(body) {
    const rd = body.readiness || {}, tone = toneOf(rd.tone || rd.level), sig = rd.signals || {}, cyc = body.cycling || {};
    const series = (body.series_60d || []).slice(-14), hrv = sig.hrv || {}, rhr = sig.rhr || {}, sleep = sig.sleep || {};
    const asOf = hrv.as_of || sleep.as_of || body.as_of_date;
    const delta = (v, unit, digits, base = "28 天均值") => {
      if (!isNum(v)) return "";
      const n = Number(v);
      return Math.abs(n) < 0.05 ? `与${base}持平` : `${icon(n < 0 ? "arrowDown" : "arrowUp", "icon-inline")}比 ${base}${n < 0 ? "低" : "高"} ${Math.abs(n).toFixed(digits)}${unit}`;
    };
    const tiles = [
      UI.metric({ label: "夜间 HRV", value: UI.num(hrv.overnight_value ?? hrv.value, 1), unit: "ms", delta: delta(hrv.delta_pct_vs_28d, "%", 0), deltaTone: toneOf(hrv.status), extra: UI.sparkline(series.map((d) => d.hrv_overnight ?? d.hrv), "var(--indigo)"), attrs: 'data-go-metric="hrv_overnight"' }),
      UI.metric({ label: "静息心率", value: UI.num(rhr.value, 0), unit: "bpm", delta: delta(rhr.delta_bpm_vs_28d, "", 1), deltaTone: toneOf(rhr.status), extra: UI.sparkline(series.map((d) => d.rhr), "var(--red)"), attrs: 'data-go-metric="rhr"' }),
      UI.metric({ label: "睡眠", value: UI.num(sleep.hours, 1), unit: "h", delta: isNum(sleep.baseline_28d) ? `28 天均值 ${Number(sleep.baseline_28d).toFixed(1)} h` : "", deltaTone: toneOf(sleep.status), extra: UI.sparkline(series.map((d) => d.sleep_hours), "var(--indigo)", "bar"), attrs: 'data-go-metric="sleep_stages"' }),
      UI.metric({ label: "训练状态 TSB", value: UI.signed(cyc.tsb, 1), delta: isNum(cyc.acwr) ? `ACWR ${Number(cyc.acwr).toFixed(2)}${cyc.acwr_interpretation ? ` · ${esc(UI.ACWR_INTERP[cyc.acwr_interpretation] || UI.word(cyc.acwr_interpretation))}` : ""}` : "", deltaTone: toneOf((sig.acwr || {}).status), extra: UI.sparkline(series.map((d) => d.tss), "var(--orange)", "bar"), attrs: 'data-go-metric="pmc"' }),
    ];
    const reasons = (rd.reasons || []).slice(0, 3);
    return `<section class="card status-card tone-${tone} area-status" aria-labelledby="status-headline">
      <div class="status-top"><span class="status-chip tone-${tone}"><i class="dot" aria-hidden="true"></i>${esc(rd.label || "待同步")}</span>${asOf ? `<span class="status-asof">依据${esc(UI.relDay(asOf, new Date(), true))}的数据</span>` : ""}</div>
      <h2 class="status-headline" id="status-headline">${esc(rd.headline || "还没有今天的恢复数据")}</h2>
      ${reasons.length ? `<ul class="status-reasons">${reasons.map((r) => `<li>${UI.inlineMd(r)}</li>`).join("")}</ul>` : ""}
      <div class="metric-grid">${tiles.join("")}</div>
    </section>`;
  }

  function planHtml(body) {
    const t = (body.this_week || []).find((x) => x.is_today) || null, fuel = body.fueling || {};
    const isRest = (s) => !s || /^休息/.test(s);
    const stDone = t ? (t.actual_strength || []) : [], rDone = t ? (t.actual_cycling || []) : [];
    const pRide = t ? ((t.planned_cycling || [])[0] || {}).name : "";
    const rows = [
      UI.row({ icon: "dumbbell", tone: "green", title: "力量", sub: stDone.length ? `已完成：${stDone.map((s) => s.title || s.name || "力量课").join("、")}` : (t && t.blueprint_strength) || "—", valueHtml: stDone.length ? UI.badge("已完成", "green") : isRest(t && t.blueprint_strength) ? UI.badge("休息", "gray") : "", attrs: 'data-go-section="body-strength"' }),
      UI.row({ icon: "bike", tone: "blue", title: "骑行", sub: rDone.length ? `已完成：${rDone.map((a) => a.name || "骑行").join("、")}` : pRide || (t && t.blueprint_cycling) || "—", valueHtml: rDone.length ? UI.badge("已完成", "green") : isRest(pRide || (t && t.blueprint_cycling)) ? UI.badge("休息", "gray") : "", attrs: 'data-go-section="body-training"' }),
      UI.row({ icon: "fork", tone: "orange", title: `补给${fuel.tier_label ? ` · ${fuel.tier_label}` : ""}`, sub: fuel.carb_g_range && fuel.protein_g_range ? `碳水 ${fuel.carb_g_range[0]}–${fuel.carb_g_range[1]} g · 蛋白 ${fuel.protein_g_range[0]}–${fuel.protein_g_range[1]} g` : "缺少称重数据，暂不换算克数", chevron: false }),
    ];
    return `<div class="list">${rows.join("")}</div>${nutritionCardHtml(body, { detailed: true })}`;
  }

  function inboxInner() {
    const { all, visible } = inboxItems();
    const hidden = Math.max(Number((state.data || {}).triage_archived_count || 0), all.length - visible.length);
    if (!visible.length && !hidden) return "";
    const head = `<header class="section-head"><h2 class="section-title">待处理${visible.length ? ` <span class="count-badge">${visible.length}</span>` : ""}</h2>${hidden ? `<button type="button" class="btn btn-plain btn-sm" data-action="inbox-restore">恢复已处理的 ${hidden} 项</button>` : ""}</header>`;
    if (!visible.length) return head;
    const rows = visible.map((it) => {
      const meta = UI.DOMAIN[it.domain] || UI.DOMAIN.system, id = esc(itemId(it));
      const open = it.company_slug ? `data-company-slug="${esc(it.company_slug)}"` : (itemDocAttrs(it) || `data-go="${esc(pageOf(it.action_lens || it.domain))}"`);
      const canConfirmDraft = it.kind === "routine_draft" && it.routine_id && it.routine_id !== "memory_dream";
      const conf = it.confirmation || {};
      const confirmBlocked = conf.proposal_status === "blocked";
      const confirmBtn = canConfirmDraft
        ? `<button type="button" class="btn btn-filled btn-sm" data-routine-confirm="${esc(it.routine_id)}" data-run-id="${esc(it.run_id || "")}" data-confirm-action="confirm"${confirmBlocked ? " disabled" : ""}>${icon("check", "icon-inline")}${esc(conf.action_label || "确认计划")}</button>`
        : "";
      const aiBtn = it.action_prompt
        ? `<button type="button" class="btn ${canConfirmDraft ? "btn-tinted" : "btn-filled"} btn-sm" data-ask-ai="${esc(it.action_prompt)}">${esc(it.action_label || "让 AI 处理")}</button>`
        : "";
      return UI.row({
        icon: UI.KIND_ICON[it.kind] || meta.icon,
        tone: it.severity === "high" ? "red" : it.severity === "medium" ? "orange" : meta.tone,
        titleHtml: `${it.severity === "high" ? `${UI.badge("紧急", "red")} ` : ""}${UI.inlineMd(it.title)}`,
        subHtml: UI.inlineMd(it.detail || it.domain_label || ""), attrs: open, cls: "row-inbox",
        trailing: `<div class="row-actions">${confirmBtn}${aiBtn}<button type="button" class="icon-btn icon-btn-sm" data-inbox-snooze="${id}" aria-label="延后3天" title="延后 3 天">${icon("clock")}</button><button type="button" class="icon-btn icon-btn-sm" data-inbox-done="${id}" aria-label="标记完成" title="标记完成">${icon("check")}</button></div>`,
      });
    }).join("");
    return `${head}<div class="list">${rows}</div>`;
  }
  function renderInbox() {
    const host = $("#today-inbox");
    if (host) { const html = inboxInner(); host.innerHTML = html; host.hidden = !html; }
    if (state.data) updateChrome(state.data);
  }

  function goalRow(it, full = false) {
    const [label, tone, sIcon] = GOAL_STATUS[it.status] || GOAL_STATUS.unknown;
    const notes = (full ? [it.detail, it.nudge] : [it.nudge || it.detail]).filter(Boolean);
    return `${full ? '<div class="goal goal-full card">' : '<a class="goal" href="#body" data-go-section="body-goals">'}
      <span class="row-icon tone-${tone}">${icon(GOAL_ICON[it.key] || "target")}</span>
      <span class="goal-main">
        <span class="goal-top"><span class="goal-title">${esc(it.title)}</span><span class="goal-status text-${tone}">${icon(sIcon, "icon-inline")}${label}</span></span>
        <span class="goal-value"><b class="num">${esc(it.value_text ?? "—")}</b><span class="goal-target"> / ${esc(it.target_text ?? "—")}</span></span>
        ${isNum(it.progress_pct) ? UI.progress(it.progress_pct, tone, `${it.title}进度`) : ""}
        <span class="goal-summary">${esc(it.summary || "")}</span>
        ${notes.map((n) => `<span class="goal-note${it.nudge && n === it.nudge ? " is-nudge" : ""}">${it.nudge && n === it.nudge ? icon("bulb", "icon-inline") : ""}${esc(n)}</span>`).join("")}
      </span>${full ? "</div>" : "</a>"}`;
  }

  function dayDetail(d) {
    if (!d) return "";
    const h = d.health || {}, rides = d.actual_cycling || [], lifts = d.actual_strength || [];
    const stats = [
      ["夜间 HRV", isNum(h.hrv_sdnn_overnight) ? `${Number(h.hrv_sdnn_overnight).toFixed(1)} ms` : "—"],
      ["静息心率", isNum(h.resting_hr) ? `${Math.round(h.resting_hr)} bpm` : "—"],
      ["睡眠", isNum(h.sleep_hours) ? `${Number(h.sleep_hours).toFixed(1)} h` : "—"],
      ["步数", UI.int(h.steps)],
    ];
    return `<div class="day-detail-head"><b>${esc(UI.dateLong(d.date))}</b>${d.is_today ? UI.badge("今天", "blue") : ""}</div>
      <div class="day-detail-plan">
        <p><span class="muted">力量</span>${lifts.length ? esc(`已完成：${lifts.map((s) => s.title || s.name || "力量课").join("、")}`) : esc(d.blueprint_strength || "休息")}</p>
        <p><span class="muted">骑行</span>${rides.length ? esc(rides.map((a) => `${a.name || "骑行"}（${isNum(a.tss) ? Math.round(a.tss) : "—"} TSS）`).join("、")) : esc(((d.planned_cycling || [])[0] || {}).name || d.blueprint_cycling || "休息")}</p>
      </div>
      <dl class="stat-row">${stats.map(([k, v]) => `<div><dt>${k}</dt><dd class="num">${esc(v)}</dd></div>`).join("")}</dl>`;
  }

  function weekHtml(body) {
    const week = body.this_week || [];
    if (!week.length) return UI.empty({ icon: "calendar", title: "本周还没有排期" });
    if (state.dayIdx == null || state.dayIdx >= week.length) {
      const ti = week.findIndex((d) => d.is_today);
      state.dayIdx = ti >= 0 ? ti : week.length - 1;
    }
    const isRest = (s) => !s || /^休息/.test(s), strip = (s) => String(s || "休息").replace(/（[^）]*）/g, "").trim();
    const days = week.map((d, i) => {
      const st = d.blueprint_strength, cy = ((d.planned_cycling || [])[0] || {}).name || d.blueprint_cycling;
      const stDone = (d.actual_strength || []).length > 0, cyDone = (d.actual_cycling || []).length > 0;
      return `<button type="button" class="day${d.is_today ? " is-today" : ""}" data-day="${i}" aria-pressed="${i === state.dayIdx}">
        <span class="day-head"><span class="day-name">${esc(d.day_cn)}${d.is_today ? " · 今天" : ""}</span><span class="day-date num">${esc(UI.shortDate(d.date))}</span></span>
        <span class="day-slot${stDone ? " is-done" : ""}${isRest(st) ? " is-rest" : ""}">${icon(stDone ? "check" : "dumbbell", "icon-inline")}<span>${esc(strip(st))}</span></span>
        <span class="day-slot${cyDone ? " is-done" : ""}${isRest(cy) ? " is-rest" : ""}">${icon(cyDone ? "check" : "bike", "icon-inline")}<span>${esc(strip(cy))}</span></span>
      </button>`;
    }).join("");
    return `<div class="week" role="group" aria-label="本周排期">${days}</div><div class="card day-detail" id="day-detail">${dayDetail(week[state.dayIdx])}</div>`;
  }

  function overviewHtml(d) {
    const inv = d.investing || {}, port = d.portfolio || {}, cf = d.cashflow || {}, fin = d.finance || {}, rt = d.routines || {}, routines = rt.routines || [];
    const attention = fin.attention_items || [];
    const next = (inv.companies || []).filter((c) => isNum(c.days_to_review)).sort((a, b) => a.days_to_review - b.days_to_review)[0];
    const cfMonth = cf.summary?.focus_month || cf.summary?.current_month;
    const cfSpend = cf.summary?.focus_month_spend_cny ?? cf.summary?.current_month_spend_cny;
    let finSub = "";
    if (attention.length) {
      finSub = attention[0].title;
    } else {
      const parts = [];
      if (cf.available && isNum(cfSpend)) parts.push(`${cfMonth || "本月"}净消费 ${UI.fmtCompactCny(cfSpend, state.portShowExact)}`);
      if (isNum(fin.runway_months)) parts.push(`安全垫 ${Number(fin.runway_months).toFixed(1)} 月`);
      if (next) parts.push(`${next.company} ${UI.daysUntilText(next.days_to_review)}复核`);
      finSub = parts.join(" · ") || "查看净资产、投资组合与月度收支";
    }
    const finValHtml = attention.length
      ? `<span class="text-orange">${attention.length} 项待关注</span>`
      : (port.available && isNum((port.performance || {}).month) ? `本月 ${UI.pct(port.performance.month)}` : "");
    const draft = routines.filter((r) => r.id !== "memory_dream").map((r) => r.latest_run).find((lr) => lr && lr.awaiting_confirmation && lr.status === "ok");
    const failed = routines.find((r) => (r.latest_run || {}).status === "error");
    const nu = rt.next_upcoming;
    const rtSub = failed ? `${failed.name} 上次运行失败` : draft ? `${draft.title} 待你确认` : nu ? `下次：${nu.name} · ${UI.nextRunText(nu.next_trigger)}` : `已启用 ${rt.enabled_count || 0} 项定时任务`;
    const rtVal = failed ? "需处理" : draft ? "待确认" : nu ? UI.relTime(nu.next_trigger) : "";
    return `<div class="list">
      ${UI.row({ icon: "wallet", tone: "indigo", title: "财务", sub: finSub, valueHtml: finValHtml, attrs: 'data-go="finance"' })}
      ${UI.row({ icon: "repeat", tone: "purple", title: "定时任务", sub: rtSub, value: rtVal, attrs: 'data-go="routines"' })}
    </div>`;
  }

  RENDER.today = (d, el) => {
    const body = d.body || {}, rd = body.readiness || {}, lag = Number(rd.data_lag_days) || 0;
    const sub = `${esc(UI.dateLong(new Date()))} · 身体数据${body.generated_at ? ` ${UI.relSpan(body.generated_at)}更新` : "未同步"}${lag > 0 ? ` · 健康数据滞后 ${lag} 天` : ""}`;
    const inboxContent = inboxInner();
    if (!body.available) {
      el.innerHTML = `${UI.pageHead("今天", sub)}<div class="today-layout is-lite">
        <section class="card area-status">${UI.empty({ icon: "heart", title: BODY_REASON[body.reason] || "还没有身体数据", hint: "身体数据回到这台 Mac 后，这里会给出今天的训练建议、目标进度和本周排期" })}</section>
        <section class="section area-inbox" id="today-inbox"${inboxContent ? "" : " hidden"}>${inboxContent}</section>
        ${feedSectionHtml(d)}${UI.section("概览", overviewHtml(d), { cls: "area-overview" })}
      </div>`;
      return;
    }
    const cal = d.calendar || {}, calEvents = (cal.events || []).filter((e) => e.is_today).slice(0, 4), calRems = (cal.reminders || []).slice(0, 4);
    const calHtml = cal.available && (calEvents.length || calRems.length)
      ? UI.section("日程与提醒（来自 Apple 日历）", `<div class="list">
          ${calEvents.map((e) => UI.row({ icon: "calendar", tone: "blue", title: e.title, sub: `${e.all_day ? "全天" : (e.local_time || UI.hm(e.start) || "今日")}${e.calendar ? ` · ${e.calendar}` : ""}`, chevron: false })).join("")}
          ${calRems.map((r) => UI.row({ icon: "bell", tone: r.overdue ? "red" : "gray", title: r.title, sub: `${r.overdue ? "已逾期 · " : ""}${r.local_due_date || UI.ymd(r.due) || "未设日期"}${r.list ? ` · ${r.list}` : ""}`, chevron: false })).join("")}
        </div>`) : "";
    const goalItems = (body.goals && body.goals.items) || [];
    const goalsHtml = body.goals && body.goals.available !== false && goalItems.length
      ? `<div class="goal-list card">${goalItems.map((it) => goalRow(it)).join("")}</div>`
      : UI.empty({ icon: "target", title: "还没有目标数据", hint: (body.goals && body.goals.headline) || "" });
    el.innerHTML = `${UI.pageHead("今天", sub)}<div class="today-layout">
      ${statusCard(body)}
      ${UI.section("今日安排与营养", planHtml(body), { cls: "area-plan" })}
      <section class="section area-inbox" id="today-inbox"${inboxContent ? "" : " hidden"}>${inboxContent}</section>
      ${calHtml}
      ${UI.section("目标", goalsHtml, { cls: "area-goals", trailing: '<a class="btn btn-plain btn-sm" href="#body" data-go-section="body-goals">详情</a>' })}
      ${UI.section("本周", weekHtml(body), { cls: "area-week", trailing: '<a class="btn btn-plain btn-sm" href="#body">看趋势</a>' })}
      ${UI.section("概览", overviewHtml(d), { cls: "area-overview" })}
      ${feedSectionHtml(d)}
    </div>`;
  };

  /* ================= PAGE: 身体 ================= */
  function drawTrend() {
    const host = $("#body-trend-chart");
    if (!host || !state.data) return;
    const body = state.data.body || {};
    mountChart(host, (el, C) => C.telemetry(el, { series: body.series_60d || [], metric: state.metric, range: state.range, policy: body.policy || {}, bodyComposition: body.body_composition || {}, goals: body.goals || {} }));
  }
  function drawPowerCurve() {
    const host = $("#body-power-chart");
    if (!host || !state.data) return;
    const body = state.data.body || {};
    mountChart(host, (el, C) => C.powerCurve(el, (body.cycling || {}).power_curves, { unit: state.pcUnit, targetWkg: ((body.goals || {}).wkg || {}).target }));
  }
  function intensityBarInline(seiler) {
    if (!seiler || !isNum(seiler.z1_pct)) return UI.empty({ icon: "chart", title: "暂无近 28 天强度分布" });
    const z = [["低强度", Number(seiler.z1_pct) || 0, "var(--green)"], ["阈值", Number(seiler.z2_pct) || 0, "var(--orange)"], ["高强度", Number(seiler.z3_pct) || 0, "var(--red)"]];
    return `<div class="stackbar" role="img" aria-label="${esc(z.map(([l, p]) => `${l} ${p.toFixed(1)}%`).join("，"))}">${z.map(([, p, c]) => `<i style="width:${p}%;background:${c}"></i>`).join("")}</div><div class="legend">${z.map(([l, p, c]) => `<span class="legend-item"><i class="legend-swatch" style="--c:${c}"></i>${l} <b class="num">${p.toFixed(1)}%</b></span>`).join("")}</div>`;
  }
  function anchorsHtml(cyc) {
    const anchors = (((cyc.power_curves || {}).anchors) || []).filter((a) => a.sec >= 60);
    if (!anchors.length) return "";
    const wk = state.pcUnit === "wkg", fmt = (o) => (wk ? (isNum(o.wkg) ? Number(o.wkg).toFixed(2) : "—") : isNum(o.watts) ? String(Math.round(o.watts)) : "—");
    return `<div class="list anchors">${anchors.map((a) => {
      const all = a.all || {}, d42 = a["42d"] || {};
      return UI.row({ title: a.cp_label || a.label, sub: `近 42 天 ${fmt(d42)} ${wk ? "W/kg" : "W"} · 最佳于 ${UI.dateLong(all.date)}`, valueHtml: `<b class="num">${fmt(all)}</b> ${wk ? "W/kg" : "W"}`, attrs: all.activity_id ? `data-ride="${esc(all.activity_id)}" data-ride-title="${esc(`${a.cp_label || a.label}最佳 · ${all.activity_name || ""}`)}"` : "" });
    }).join("")}</div>`;
  }
  function ridesHtml(cyc) {
    const rides = (cyc.recent_activities || []).slice(0, 8);
    if (!rides.length) return UI.empty({ icon: "bike", title: "最近没有骑行" });
    return `<div class="list">${rides.map((a, i) => {
      const open = state.rideOpen === i;
      const stats = [["标准化功率", isNum(a.normalized_power) ? `${Math.round(a.normalized_power)} W` : "—"], ["平均功率", isNum(a.avg_power) ? `${Math.round(a.avg_power)} W` : "—"], ["平均心率", isNum(a.avg_hr) ? `${Math.round(a.avg_hr)} bpm` : "—"], ["效率 EF", UI.num(a.ef, 2)], ["爬升", isNum(a.elevation_m) ? `${Math.round(a.elevation_m)} m` : "—"], ["有氧解耦", isNum(a.decoupling) ? `${Number(a.decoupling).toFixed(1)}%` : "—"]];
      return `<div class="row has-icon row-ride${open ? " is-open" : ""}">
        <button type="button" class="row-main" data-ride-row="${i}" aria-expanded="${open}">
          <span class="row-icon tone-blue">${icon("bike")}</span>
          <span class="row-text"><span class="row-title">${esc(a.name || "骑行")}</span><span class="row-sub">${esc(UI.relDay(a.date, new Date(), true))} · ${esc(UI.duration(a.duration_hours))} · ${UI.num(a.distance_km, 1)} km${isNum(a.decoupling) ? ` · 解耦 ${Number(a.decoupling).toFixed(1)}%` : ""}</span></span>
          <span class="row-value"><b class="num">${isNum(a.tss) ? Math.round(a.tss) : "—"}</b> TSS</span>${icon("chevron", "row-chevron")}
        </button>
        ${open ? `<div class="row-expand"><dl class="stat-row">${stats.map(([k, v]) => `<div><dt>${k}</dt><dd class="num">${v}</dd></div>`).join("")}</dl>${a.id ? `<button type="button" class="btn btn-tinted btn-sm" data-ride="${esc(a.id)}" data-ride-title="${esc(a.name || "骑行")}">${icon("chart", "icon-inline")}查看全程曲线与轨迹</button>` : ""}</div>` : ""}
      </div>`;
    }).join("")}</div>`;
  }
  function strengthHtml(body) {
    const st = body.strength || {}, srep = body.latest_strength_report || null;
    const pr = srep && (srep.exercises || []).length
      ? `<div class="list">${srep.exercises.map((ex) => UI.row({ icon: ex.is_new_pr ? "sparkle" : "dumbbell", tone: ex.is_new_pr ? "green" : "gray", titleHtml: `${esc(ex.exercise)}${ex.is_new_pr ? ` ${UI.badge("新 PR", "green")}` : ""}`, sub: `${(ex.sets || []).map((s) => `${s.weight}×${s.reps}`).join(" / ")} · ${isNum(ex.delta_e1rm) ? `比 ${UI.dateLong(ex.previous_day)} ${UI.signed(ex.delta_e1rm, 1, " kg")}` : "首次记录"}`, valueHtml: `<b class="num">${UI.num(ex.best_e1rm, 1)}</b> kg` })).join("")}</div>`
      : UI.empty({ icon: "dumbbell", title: "最近没有力量课对比" });
    const e1rm = Object.values(st.latest_e1rm || {});
    const reports = ((state.data.routines || {}).routines || []).filter((r) => r.domain === "body" && r.latest_run && r.latest_run.doc_path);
    const docs = [
      ...reports.map((r) => UI.row({ icon: "doc", tone: "purple", title: r.latest_run.title || r.name, subHtml: UI.inlineMd(UI.plainText(r.latest_run.summary || "")), attrs: docAttrs("routines", r.latest_run.doc_path, r.latest_run.title || r.name) })),
      ...(body.research_briefs || []).filter((b) => b.doc_path).map((b) => UI.row({ icon: "doc", tone: "teal", title: b.title, sub: `运动科学周报 · ${UI.dateLong(b.date)}`, attrs: docAttrs("body", b.doc_path, b.title) })),
      body.kb_doc_path ? UI.row({ icon: "bulb", tone: "yellow", title: "运动科学知识库", sub: "训练与恢复的依据", attrs: docAttrs("body", body.kb_doc_path, "运动科学知识库") }) : "",
    ].join("");
    return UI.section("最近一次力量课", pr, { sub: srep ? `${esc(UI.dateLong(srep.date))} · ${esc(st.phase_label || "")} · 第 ${esc(st.current_week ?? "—")} / 12 周` : "" }) +
      (e1rm.length ? UI.section("三大项估算 1RM", `<div class="list">${e1rm.map((it) => UI.row({ title: E1RM_NAME[it.variant] || it.variant, sub: `第 ${it.week} 周 · ${UI.dateLong(it.date)} · ${it.weight} kg × ${it.reps} @ RPE ${it.rpe}`, valueHtml: `<b class="num">${UI.num(it.e1rm, 1)}</b> kg` })).join("")}</div>`) : "") +
      UI.section("今日热量与营养建议", nutritionCardHtml(body)) +
      (docs ? UI.section("报告与资料", `<div class="list">${docs}</div>`) : "");
  }

  RENDER.body = (d, el) => {
    const body = d.body || {};
    if (!body.available) { el.innerHTML = UI.pageHead("身体") + UI.empty({ icon: "heart", title: BODY_REASON[body.reason] || "还没有身体数据", hint: "身体数据回到这台 Mac 后，会显示目标进度、恢复、训练和体重趋势" }); return; }
    const rd = body.readiness || {}, sig = rd.signals || {}, cyc = body.cycling || {}, bc = body.body_composition || {}, goals = body.goals || {};
    const stages = (sig.sleep || {}).stages || {}, stTot = (Number(stages.deep_hours) || 0) + (Number(stages.rem_hours) || 0) + (Number(stages.core_hours) || 0) || 1;
    const tone = toneOf(rd.tone || rd.level), seiler = cyc.seiler_tid_28d || {};
    const recovery = [
      UI.metric({ label: "夜间 HRV", value: UI.num((sig.hrv || {}).overnight_value ?? (sig.hrv || {}).value, 1), unit: "ms", delta: `7 天 ${UI.num((sig.hrv || {}).baseline_7d, 1)} · 28 天 ${UI.num((sig.hrv || {}).baseline_28d, 1)}`, deltaTone: toneOf((sig.hrv || {}).status), attrs: 'data-metric-pick="hrv_overnight"' }),
      UI.metric({ label: "静息心率", value: UI.num((sig.rhr || {}).value, 0), unit: "bpm", delta: `28 天均值 ${UI.num((sig.rhr || {}).baseline_28d, 1)}（${UI.signed((sig.rhr || {}).delta_bpm_vs_28d, 1)}）`, deltaTone: toneOf((sig.rhr || {}).status), attrs: 'data-metric-pick="rhr"' }),
      UI.metric({ label: "睡眠", value: UI.num((sig.sleep || {}).hours, 1), unit: "h", deltaTone: toneOf((sig.sleep || {}).status), delta: `深睡 ${UI.num(stages.deep_hours, 1)} · REM ${UI.num(stages.rem_hours, 1)} · 核心 ${UI.num(stages.core_hours, 1)} h`, extra: `<span class="stackbar is-thin" aria-hidden="true"><i style="width:${((Number(stages.deep_hours) || 0) / stTot) * 100}%;background:var(--indigo)"></i><i style="width:${((Number(stages.core_hours) || 0) / stTot) * 100}%;background:var(--tint)"></i><i style="width:${((Number(stages.rem_hours) || 0) / stTot) * 100}%;background:var(--teal)"></i></span>`, attrs: 'data-metric-pick="sleep_stages"' }),
      UI.metric({ label: "腕温 / 呼吸", value: UI.num((sig.wrist_temp || {}).value, 1), unit: "°C", delta: `偏差 ${UI.signed((sig.wrist_temp || {}).delta_c_vs_28d, 2, "°C")} · 呼吸 ${UI.num((sig.respiratory_rate || {}).value, 1)} 次/分`, deltaTone: toneOf((sig.wrist_temp || {}).status) }),
      UI.metric({ label: "体成分", value: UI.num(bc.weight_kg, 1), unit: "kg", delta: `体脂 ${UI.num(bc.body_fat_pct, 1)}% · 瘦体重 ${UI.num(bc.lean_mass_kg, 1)} kg`, attrs: 'data-metric-pick="weight_kg"' }),
      UI.metric({ label: "骑行能力 FTP", value: isNum(cyc.ftp) ? String(Math.round(cyc.ftp)) : "—", unit: "W", delta: `W′ ${UI.num(cyc.w_prime_kj, 1)} kJ · 峰值 ${isNum(cyc.p_max) ? Math.round(cyc.p_max) : "—"} W`, attrs: 'data-metric-pick="pmc"' }),
    ];
    const goalCards = (goals.items || []).length
      ? `<div class="goal-grid">${goals.items.map((it) => goalRow(it, true)).join("")}</div>${((goals.wkg || {}).next_test || {}).name ? `<p class="footnote">${icon("calendar", "icon-inline")}下一次测试课：${esc(goals.wkg.next_test.name)}</p>` : ""}`
      : UI.empty({ icon: "target", title: "还没有目标数据" });
    el.innerHTML = `${UI.pageHead("身体", `数据截至 ${esc(UI.dateLong(body.as_of_date))} · ${UI.relSpan(body.generated_at)}同步`)}
      ${UI.section("目标", `${goals.headline ? `<p class="lead">${esc(goals.headline)}</p>` : ""}${goalCards}`, { id: "body-goals" })}
      ${UI.section("恢复", `<div class="recovery-head"><span class="status-chip tone-${tone}"><i class="dot" aria-hidden="true"></i>${esc(rd.label || "待同步")}</span><span>${esc(rd.headline || "")}</span></div><div class="metric-grid is-3">${recovery.join("")}</div>`, { id: "body-recovery" })}
      ${UI.section("趋势", `<div class="card chart-card" id="body-trend"><div class="chart-toolbar">${UI.chips("metric", METRICS, state.metric, "指标")}${UI.seg("range", [[14, "14 天"], [30, "30 天"], [60, "60 天"]], state.range, "时间范围")}</div><div class="chart" id="body-trend-chart"></div></div>`)}
      ${UI.section("功率曲线", `<div class="card chart-card"><div class="chart-toolbar">${UI.seg("pc-unit", [["watts", "瓦"], ["wkg", "W/kg"]], state.pcUnit, "单位")}</div><div class="chart" id="body-power-chart"></div></div><div id="body-anchors">${anchorsHtml(cyc)}</div>`, { sub: "点按某一时长可打开创下最佳的那次骑行" })}
      <div class="two-col">
        <div id="body-training">${UI.section("训练", `<div class="card"><div class="intensity-head"><span>近 28 天强度分布</span>${seiler.classification ? UI.badge(UI.SEILER[String(seiler.classification).toLowerCase()] || seiler.classification, "green") : ""}</div>${intensityBarInline(seiler)}<p class="footnote">近 7 天 ${UI.int(cyc.tss_7d)} TSS · 近 28 天 ${UI.int(cyc.tss_28d)} TSS${isNum(seiler.polarization_index) ? ` · 极化指数 ${Number(seiler.polarization_index).toFixed(2)}` : ""}</p></div><div id="body-rides">${ridesHtml(cyc)}</div>`)}</div>
        <div id="body-strength">${strengthHtml(body)}</div>
      </div>`;
    drawTrend();
    drawPowerCurve();
  };

  /* ================= PAGE: 投资 (Portfolio 平移) ================= */
  function portFmt(v, prefix = "¥", signed = false) {
    if (!isNum(v)) return "—";
    const n = Number(v), abs = Math.abs(n), sign = n < 0 ? "-" : signed && n > 0 ? "+" : "";
    if (prefix === "¥" && !state.portShowExact && abs >= 1000) return `${sign}${UI.fmtCompactCny(abs, false)}`;
    if (state.portShowExact || abs < 1000) return `${sign}${prefix}${abs.toLocaleString("zh-CN", { maximumFractionDigits: prefix ? 2 : 4 })}`;
    return `${sign}${prefix}${abs >= 1e6 ? `${(abs / 1e6).toFixed(2)}M` : `${(abs / 1e3).toFixed(2)}K`}`;
  }

  async function loadPortfolioComparison() {
    const seq = ++state.portCmpReqSeq, reqBm = state.portBenchmark;
    state.portCmp = [];
    if (!reqBm) return;
    try {
      const data = await apiGet(`/api/portfolio/comparison?ids=${encodeURIComponent(reqBm)}`);
      if (seq === state.portCmpReqSeq && state.portBenchmark === reqBm) state.portCmp = Array.isArray(data) ? data : [];
    } catch { if (seq === state.portCmpReqSeq && state.portBenchmark === reqBm) state.portCmp = []; }
  }

  async function loadPortfolioLive({ force = false } = {}) {
    if (state.portLoading || (state.portDash && !force)) return;
    state.portLoading = true;
    state.portError = null;
    const reqBm = state.portBenchmark, cmpSeq = ++state.portCmpReqSeq;
    try {
      const [data, cmp] = await Promise.all([
        apiGet("/api/portfolio/dashboard"),
        reqBm ? apiGet(`/api/portfolio/comparison?ids=${encodeURIComponent(reqBm)}`).catch(() => []) : Promise.resolve([]),
      ]);
      if (data && data.portfolio) {
        state.portDash = data;
        const bms = data.benchmarks || [];
        if (state.portBenchmark && !bms.some((b) => b.benchmarkId === state.portBenchmark)) {
          state.portBenchmark = bms[0] ? bms[0].benchmarkId : "";
          await loadPortfolioComparison();
        } else if (cmpSeq === state.portCmpReqSeq && state.portBenchmark === reqBm) {
          state.portCmp = Array.isArray(cmp) ? cmp : [];
        }
      }
    } catch (err) { state.portError = err.message; }
    finally {
      state.portLoading = false;
      if (state.page === "finance" && state.data) RENDER.finance(state.data, pageEl("finance"));
    }
  }

  async function loadFinanceLive({ force = false } = {}) {
    if (state.financeLoading || (state.financeOv && !force)) return;
    state.financeLoading = true;
    state.financeError = null;
    try {
      const data = await apiGet("/api/finance/overview");
      if (data && typeof data === "object") state.financeOv = data;
    } catch (err) { state.financeError = err.message; }
    finally {
      state.financeLoading = false;
      if (state.page === "finance" && state.data) RENDER.finance(state.data, pageEl("finance"));
    }
  }

  function toggleFinanceAddMenu(open, anchorEl = null) {
    const menu = $("#finance-add-menu");
    if (!menu) return;
    const btn = anchorEl || $("#finance-add-btn");
    const willOpen = open ?? menu.hidden;
    menu.hidden = !willOpen;
    if (btn) btn.setAttribute("aria-expanded", String(willOpen));
    if (willOpen && btn) {
      const r = btn.getBoundingClientRect();
      menu.style.top = `${r.bottom + 8}px`;
      menu.style.right = `${Math.max(8, window.innerWidth - r.right)}px`;
      $("[data-finance-add]", menu)?.focus();
    }
  }

  function _financeAccountsList() {
    const ovAcc = ((state.financeOv || {}).accounts_overview || {}).accounts;
    if (Array.isArray(ovAcc)) return ovAcc;
    const cfAcc = (((state.data || {}).cashflow || {}).accounts_overview || {}).accounts;
    return Array.isArray(cfAcc) ? cfAcc : [];
  }

  function openAccountCreateSheet() {
    const todayIso = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
    const typeOpts = ACCOUNT_TYPES.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
    openSheet({
      kicker: "财务账户与负债", title: "新增账户并校准余额",
      body: `<form id="finance-account-form" class="form-stack stack">
        <label class="field"><span>账户名称</span><input name="name" class="input" required maxlength="48" placeholder="如：招行储蓄卡 / 余额宝 / 招行信用卡 / 公积金" /></label>
        <label class="field"><span>账户类型</span><select name="type" class="input">${typeOpts}</select></label>
        <div class="grid-2">
          <label class="field"><span>当前余额（¥ CNY）</span><input name="balance_cny" type="number" step="0.01" min="0" class="input" placeholder="如 50000（负债填待还金额）" /></label>
          <label class="field"><span>校准日期</span><input name="as_of" type="date" class="input" value="${todayIso}" /></label>
        </div>
        <label class="field"><span>机构（可选）</span><input name="institution" class="input" maxlength="48" placeholder="如：招商银行 / 支付宝 / 富途" /></label>
        <label class="field"><span>备注（可选）</span><input name="note" class="input" maxlength="160" placeholder="例如：工资主卡" /></label>
        <p class="cap">账户与余额锚点仅保存在本机隔离目录，永不写入 Git 或跨领域简报。</p>
        <div class="row-end"><button type="button" class="btn btn-plain" data-close-sheet>取消</button><button type="submit" class="btn btn-filled">保存账户</button></div>
      </form>`,
    });
    bindSheetForm(
      "#finance-account-form",
      "/api/finance/accounts",
      (fd) => {
        const rawBal = String(fd.get("balance_cny") || "").trim();
        return {
          name: String(fd.get("name") || "").trim(),
          type: String(fd.get("type") || "debit"),
          institution: String(fd.get("institution") || "").trim(),
          as_of: String(fd.get("as_of") || todayIso).trim(),
          note: String(fd.get("note") || "").trim(),
          source: "web_ui",
          ...(rawBal !== "" ? { balance_cny: Number(rawBal) } : {}),
        };
      },
      (res) => {
        if (res.finance) state.financeOv = res.finance;
        if (res.state) adoptState(res.state);
        closeSheet();
        if (state.data && state.page === "finance") RENDER.finance(state.data, pageEl("finance"));
        toast(`已保存账户「${(res.account || {}).name || ""}」`);
      },
      "保存账户失败",
    );
  }

  function openBalanceCalibrationSheet(accountId) {
    const acc = _financeAccountsList().find((a) => a.account_id === accountId);
    if (!acc) return openAccountCreateSheet();
    const todayIso = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
    const curVal = isNum(acc.balance_cny) ? Number(acc.balance_cny) : "";
    openSheet({
      kicker: `校准余额 · ${acc.type_label || acc.type}`,
      title: acc.name,
      badges: [
        UI.badge(acc.type_label || acc.type, acc.is_liability ? "orange" : "blue"),
        acc.as_of ? UI.badge(`上次校准 ${acc.as_of}`, acc.is_stale ? "orange" : "gray") : UI.badge("首次校准", "gray"),
      ].join(""),
      body: `<form id="finance-balance-form" class="form-stack stack">
        <label class="field"><span>${acc.is_liability ? "当前待还 / 负债余额（¥ CNY）" : "当前余额（¥ CNY）"}</span><input id="fin-bal-input" name="balance_cny" type="number" step="0.01" min="0" required class="input" value="${esc(curVal)}" placeholder="输入当前金额" /></label>
        <div class="grid-2">
          <label class="field"><span>校准日期</span><input name="as_of" type="date" class="input" value="${todayIso}" /></label>
          <label class="field"><span>备注（可选）</span><input name="note" class="input" maxlength="160" placeholder="如：发薪后更新" /></label>
        </div>
        <p class="cap">每次校准均以不可变锚点追加记录，自动重算净资产与应急安全垫。</p>
        <div class="row-end"><button type="button" class="btn btn-plain" data-close-sheet>取消</button><button type="submit" class="btn btn-filled" id="fin-bal-submit">保存校准</button></div>
      </form>`,
    });
    setTimeout(() => { const inp = $("#fin-bal-input"); if (inp) { inp.focus(); inp.select(); } }, 40);
    bindSheetForm(
      "#finance-balance-form",
      "/api/finance/balance",
      (fd) => ({
        account_id: acc.account_id,
        balance_cny: Number(String(fd.get("balance_cny") || "").trim()),
        as_of: String(fd.get("as_of") || todayIso).trim(),
        note: String(fd.get("note") || "").trim(),
        source: "web_ui",
      }),
      (res) => {
        if (res.finance) state.financeOv = res.finance;
        if (res.state) adoptState(res.state);
        closeSheet();
        if (state.data && state.page === "finance") RENDER.finance(state.data, pageEl("finance"));
        toast(`已校准「${acc.name}」余额`);
      },
      "校准余额失败",
    );
  }

  async function refreshPortfolioMarket(btn) {
    if (btn) { btn.disabled = true; btn.textContent = "更新中…"; }
    try {
      const data = await apiPost("/api/portfolio/refresh", {});
      await Promise.all([loadPortfolioLive({ force: true }), loadFinanceLive({ force: true })]);
      await refresh({ manual: false });
      toast((data.errors || []).length ? `已更新，${data.errors.length} 项失败` : "行情与今日净值已更新");
    } catch (err) { toast(`更新行情失败：${err.message}`); }
    finally { if (btn) { btn.disabled = false; btn.textContent = "更新行情"; } }
  }

  async function portfolioLedgerAction(endpoint, payload, okMsg) {
    try {
      const data = await apiPost(`/api/portfolio${endpoint}`, payload);
      if (data.dashboard) state.portDash = data.dashboard;
      await Promise.all([loadPortfolioComparison(), loadFinanceLive({ force: true })]);
      if (state.data && state.page === "finance") RENDER.finance(state.data, pageEl("finance"));
      toast(okMsg);
    } catch (err) { toast(`操作失败：${err.message}`); }
  }

  function openPortfolioTradeSheet() {
    const holdings = ((state.portDash || {}).portfolio || {}).holdings || [];
    const todayIso = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
    const holdingOpts = holdings.map((h) => `<option value="${esc(h.securityId)}">${esc(h.name)} · ${esc(h.ticker)}</option>`).join("");
    const field = (lbl, ctrl, id = "", hidden = false) => `<label${id ? ` id="${id}"` : ""} class="field"${hidden ? " hidden" : ""}><span>${lbl}</span>${ctrl}</label>`;
    openSheet({
      kicker: "Portfolio 记账", title: "记录交易 / 权益",
      body: `<form id="port-trade-form" class="form-stack stack">
        <div class="row-flex">${[["add", "加仓", true], ["open", "建仓"], ["sell", "卖出"], ["grant", "授予"]].map(([v, l, c]) => `<label class="chip"><input type="radio" name="pt-mode" value="${v}"${c ? " checked" : ""} /> ${l}</label>`).join("")}</div>
        ${field("标的", `<select name="securityId" class="input">${holdingOpts}</select>`, "pt-holding-wrap")}
        <div id="pt-open-wrap" class="stack-sm" hidden>
          ${field("名称", '<input name="name" class="input" placeholder="如：腾讯控股" />')}
          ${field("代码", '<input name="ticker" class="input" placeholder="如：0700 / NVDA" />')}
          <div class="grid-3">
            ${field("类型", '<select name="assetType" class="input"><option value="stock">股票</option><option value="etf">ETF</option><option value="fund">基金</option><option value="private">未上市</option></select>')}
            ${field("市场", '<select name="exchange" class="input"><option value="us">US</option><option value="hk">HK</option><option value="cn">CN</option><option value="private">PRIVATE</option></select>')}
            ${field("币种", '<select name="currency" class="input"><option value="USD">USD</option><option value="HKD">HKD</option><option value="CNY">CNY</option></select>')}
          </div>
        </div>
        <div id="pt-buy-wrap" class="stack-sm">
          ${field("成交总额（原币种）", '<input name="amount" type="number" step="any" class="input" placeholder="如 10000" />', "pt-amount-wrap")}
          ${field("卖出股数", '<input name="sellQuantity" type="number" step="any" class="input" placeholder="如 100" />', "pt-sell-qty-wrap", true)}
          ${field("成交单价（原币种）", '<input name="price" type="number" step="any" class="input" placeholder="如 120.5" />')}
          ${field("成交日期", `<input name="occurredAt" type="date" class="input" value="${todayIso}" />`)}
        </div>
        <div id="pt-grant-wrap" class="stack-sm" hidden>
          ${field("归属数量", '<input name="grantQuantity" type="number" step="any" class="input" />')}
          ${field("单位公允价", '<input name="grantFairValue" type="number" step="any" class="input" />')}
          ${field("行权/单位成本（可选）", '<input name="grantUnitCost" type="number" step="any" class="input" />')}
          ${field("归属日期", `<input name="grantOccurredAt" type="date" class="input" value="${todayIso}" />`)}
        </div>
        <p id="pt-err" class="text-red" hidden></p>
        <div class="row-end"><button type="button" class="btn btn-plain" data-close-sheet>取消</button><button type="submit" class="btn btn-filled" id="pt-submit">保存成交</button></div>
      </form>`,
    });
    const form = $("#port-trade-form");
    if (!form) return;
    const sync = () => {
      const m = (form.querySelector('input[name="pt-mode"]:checked') || {}).value || "add";
      [["#pt-holding-wrap", m === "open"], ["#pt-open-wrap", m !== "open"], ["#pt-buy-wrap", m === "grant"], ["#pt-grant-wrap", m !== "grant"], ["#pt-amount-wrap", m === "sell"], ["#pt-sell-qty-wrap", m !== "sell"]].forEach(([s, h]) => { $(s).hidden = h; });
      $("#pt-submit").textContent = m === "grant" ? "保存授予" : m === "sell" ? "保存卖出" : "保存成交";
    };
    form.querySelectorAll('input[name="pt-mode"]').forEach((r) => r.addEventListener("change", sync));
    sync();
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const errEl = $("#pt-err"), subBtn = $("#pt-submit"), fd = new FormData(form), m = fd.get("pt-mode"), g = (k) => fd.get(k);
      const uid = crypto?.randomUUID ? crypto.randomUUID() : String(Date.now());
      errEl.hidden = true; subBtn.disabled = true;
      try {
        const url = m === "sell" ? "/api/portfolio/sells" : m === "grant" ? "/api/portfolio/grants" : "/api/portfolio/transactions";
        const payload = m === "sell" ? { transactionId: `sell-${uid}`, securityId: g("securityId"), quantity: Number(g("sellQuantity")), price: Number(g("price")), occurredAt: g("occurredAt") }
          : m === "grant" ? { transactionId: `grant-${uid}`, securityId: g("securityId"), quantity: Number(g("grantQuantity")), unitCost: g("grantUnitCost") === "" ? null : Number(g("grantUnitCost")), fairValuePerUnit: Number(g("grantFairValue")), occurredAt: g("grantOccurredAt") }
            : { transactionId: `txn-${uid}`, mode: m, securityId: m === "add" ? g("securityId") : null, name: m === "open" ? String(g("name") || "").trim() : null, assetType: m === "open" ? g("assetType") : null, shareClass: m === "open" ? "common" : null, ticker: m === "open" ? String(g("ticker") || "").trim() : null, exchange: m === "open" ? g("exchange") : null, currency: m === "open" ? g("currency") : null, amount: Number(g("amount")), price: Number(g("price")), occurredAt: g("occurredAt") };
        const body = await apiPost(url, payload);
        if (body.dashboard) state.portDash = body.dashboard;
        await Promise.all([loadPortfolioComparison(), loadFinanceLive({ force: true })]);
        closeSheet();
        if (state.data && state.page === "finance") RENDER.finance(state.data, pageEl("finance"));
        toast("交易已保存并重算净值");
      } catch (err) { errEl.textContent = err.message; errEl.hidden = false; }
      finally { subBtn.disabled = false; }
    });
  }

  function portfolioHoldingsInner(holdings, totalValue, companies) {
    const k = state.portSortKey || "weight", dir = state.portSortDir === "asc" ? 1 : -1;
    const valOf = (h) => (k === "pnl" ? (isNum(h.unrealizedPnlCny) ? Number(h.unrealizedPnlCny) : -Infinity)
      : k === "returnRate" ? (isNum(h.returnRate) ? Number(h.returnRate) : -Infinity)
      : k === "name" ? String(h.name || "")
      : isNum(h.weightPct) ? Number(h.weightPct) : (totalValue > 0 && isNum(h.marketValueCny) ? (Number(h.marketValueCny) / totalValue) * 100 : -Infinity));
    const sorted = [...holdings].sort((a, b) => {
      const va = valOf(a), vb = valOf(b);
      return k === "name" ? dir * String(va).localeCompare(String(vb), "zh-CN") : va === vb ? String(a.name || "").localeCompare(String(b.name || ""), "zh-CN") : dir * (va - vb);
    });
    const matchCompany = (h) => {
      const tk = String(h.ticker || "").toLowerCase(), nm = String(h.name || "").toLowerCase();
      return companies.find((c) => (nm && (String(c.company || "").toLowerCase().includes(nm) || (c.display_name && nm.includes(String(c.display_name).toLowerCase())))) || (tk && c.slug.includes(tk)));
    };
    const curSym = { USD: "$", HKD: "HK$", CNY: "¥", RMB: "¥" };
    return `<div class="list">${sorted.map((h) => {
      const wNum = isNum(h.weightPct) ? Number(h.weightPct) : (totalValue && isNum(h.marketValueCny) ? (Number(h.marketValueCny) / totalValue) * 100 : null);
      const wPct = wNum != null ? `${wNum.toFixed(1)}%` : "—", retTone = isNum(h.returnRate) ? (Number(h.returnRate) >= 0 ? "text-green" : "text-red") : "";
      const linked = matchCompany(h), sym = curSym[String(h.currency || "").toUpperCase()] || "";
      return `<div class="row${linked ? " clickable" : ""}"${linked ? ` data-company-slug="${esc(linked.slug)}"` : ""}>
        <div class="row-main holding-main">
          <div class="row-between">
            <div class="row-flex" style="min-width:0"><span class="row-title" style="font-weight:600">${esc(h.name || h.ticker || "—")}</span>${h.ticker ? `<span class="badge tone-gray num">${esc(h.ticker)}</span>` : ""}${linked ? '<span class="badge tone-blue">生意卡</span>' : ""}</div>
            <b class="num nowrap" style="font-size:16px">${isNum(h.marketValueCny) ? esc(portFmt(h.marketValueCny, "¥")) : esc(wPct)}</b>
          </div>
          <div class="row-between cap">
            <span class="muted num">${isNum(h.price) ? `现 ${sym}${Number(h.price).toLocaleString("zh-CN", { maximumFractionDigits: 2 })}` : ""}${isNum(h.averageCost) ? ` · 本 ${sym}${Number(h.averageCost).toLocaleString("zh-CN", { maximumFractionDigits: 2 })}` : ""}${isNum(h.shares) ? ` · ${esc(portFmt(h.shares, ""))} 股` : ""}</span>
            <span class="num nowrap ${retTone}" style="font-weight:600">${isNum(h.unrealizedPnlCny) ? `${esc(portFmt(h.unrealizedPnlCny, "¥", true))} · ` : ""}${UI.pct(h.returnRate)}</span>
          </div>
          ${wNum != null ? `<div class="row-flex">${UI.progress(Math.min(100, wNum), "blue", "持仓占比")}<span class="cap num nowrap">占比 ${wPct}</span></div>` : ""}
        </div>
      </div>`;
    }).join("")}</div>`;
  }

  function investingResearchInner(inv) {
    const companies = inv.companies || [], sectors = ["全部", ...(inv.sectors || [])];
    const activeSec = state.invSector || "全部", heldOnly = Boolean(state.invHeldOnly);
    const filtered = companies.filter((c) => (!heldOnly || c.is_held) && (activeSec === "全部" || c.sector === activeSec));
    const groups = [
      ["好生意", "green", filtered.filter((c) => c.verdict === "good_business")],
      ["看不懂", "orange", filtered.filter((c) => c.verdict === "cannot_judge")],
      ["不是好生意", "red", filtered.filter((c) => c.verdict === "not_good_business" || c.verdict === "bad_business")],
    ].filter((g) => g[2].length);
    return `
      <div class="row-flex-sm mb-sm">
        <button type="button" class="btn ${heldOnly ? "btn-filled" : "btn-plain"} btn-sm" data-action="inv-toggle-held">${heldOnly ? "仅看当前持仓" : `全部 ${companies.length} 家`}</button>
        <span class="v-sep"></span>
        ${sectors.map((sec) => `<button type="button" class="btn ${activeSec === sec ? "btn-tinted" : "btn-plain"} btn-sm" data-inv-sector="${esc(sec)}">${esc(sec)}</button>`).join("")}
      </div>
      ${groups.length ? groups.map(([lbl, tone, list]) => `<div class="mb-md"><div class="mb-sm">${UI.badge(`${lbl} · ${list.length}`, tone)}</div><div class="list">${list.map((c) => UI.row({ icon: "building", tone, titleHtml: `${esc(c.display_name || c.company)} ${c.is_held ? UI.badge("持仓", "blue") : ""} ${c.sector ? UI.badge(c.sector, "gray") : ""}`, sub: `${c.one_liner || ""}${isNum(c.exclusion_total_count) ? ` · 排除线 ${c.exclusion_pass_count}/${c.exclusion_total_count}` : ""}`, valueHtml: isNum(c.days_to_review) ? `<span class="${c.days_to_review <= 14 ? "text-orange" : "muted"} num">${esc(UI.daysUntilText(c.days_to_review))}</span>` : "", attrs: `data-company-slug="${esc(c.slug)}"` })).join("")}</div></div>`).join("") : '<div class="card"><div class="empty-inline">当前筛选下没有公司研究卡</div></div>'}`;
  }

  const metricPct = (label, v, valText = null) => UI.metric({ label, value: valText ?? UI.pct(v), cls: isNum(v) ? (v >= 0 ? "is-up" : "is-down") : "" });

  function portfolioCurveCardInner(dash, perf) {
    const bmOpts = ['<option value="">资产总值（不对比）</option>', ...(dash.benchmarks || []).map((b) => `<option value="${esc(b.benchmarkId)}"${b.benchmarkId === state.portBenchmark ? " selected" : ""}>对比：${esc(b.name)}</option>`)].join("");
    const cmpPort = (state.portCmp || []).find((s) => s.seriesId === "portfolio"), cmpBm = (state.portCmp || []).find((s) => s.seriesId === state.portBenchmark);
    const cmpHtml = cmpPort && cmpBm ? (() => {
      const pRet = (cmpPort.performance || {}).cumulativeReturn, bRet = (cmpBm.performance || {}).cumulativeReturn;
      return `<div class="metric-grid is-3 mb-sm">${metricPct(cmpPort.name || "我的资产", pRet)}${metricPct(cmpBm.name || "基准", bRet)}${metricPct(`相对${cmpBm.name || "基准"}`, isNum(pRet) && isNum(bRet) ? pRet - bRet : null)}</div>`;
    })() : "";
    return `<div class="chart-toolbar"><span class="cap">${state.portBenchmark ? "纵轴：相对表现（共同起点 = 100）" : "纵轴：资产总值（CNY）"} · ${UI.int(perf.calendarDays || (dash.history || []).length)} 天</span><select id="port-benchmark-select" class="input input-auto">${bmOpts}</select></div>${cmpHtml}<div class="chart" id="port-asset-chart"></div>`;
  }

  function drawPortfolioCurve() {
    const host = $("#port-asset-chart");
    if (!host || !state.portDash) return;
    mountChart(host, (el, C) => C.portfolioCurve(el, { history: state.portDash.history || [], comparison: state.portCmp || [], benchmarkId: state.portBenchmark || "", showExact: state.portShowExact }));
  }
  function renderPortfolioHoldings() {
    const host = $("#port-holdings"), d = state.data;
    if (!host || !d) return;
    const port = state.portDash ? state.portDash.portfolio || {} : null, fb = d.portfolio || {};
    const holdings = port ? (port.holdings || []) : (fb.holdings || []);
    const total = port && isNum(port.totalValueCny) ? Number(port.totalValueCny) : null;
    host.innerHTML = portfolioHoldingsInner(holdings, total, (d.investing || {}).companies || []);
    const dirBtn = $('[data-action="port-sort-dir"]');
    if (dirBtn) dirBtn.textContent = state.portSortDir === "desc" ? "↓" : "↑";
  }
  function renderInvestingResearch() {
    const host = $("#inv-research");
    if (host && state.data) host.innerHTML = investingResearchInner(state.data.investing || {});
  }
  function renderPortfolioCurveCard() {
    const host = $("#port-curve-card");
    if (!host || !state.portDash) return;
    host.innerHTML = portfolioCurveCardInner(state.portDash, state.portDash.performance || {});
    drawPortfolioCurve();
  }

  function drawFinanceOverviewTrend() {
    const host = $("#fin-trend-chart");
    if (!host) return;
    const pts = (((state.financeOv || {}).trend || {}).points) || [];
    const fallbackHist = ((state.portDash || {}).history || []).slice(-120);
    const history = pts.length ? pts.map((p) => ({ valuationDate: p.date, totalValueCny: p.value_cny })) : fallbackHist;
    if (!history.length) return;
    mountChart(host, (el, C) => C.portfolioCurve(el, { history, comparison: [], benchmarkId: "", showExact: state.portShowExact }));
  }

  function accountsSnapshotSectionHtml(ov, cf) {
    const accOv = (ov && ov.accounts_overview && Array.isArray(ov.accounts_overview.accounts))
      ? ov.accounts_overview
      : ((cf && cf.accounts_overview && Array.isArray(cf.accounts_overview.accounts)) ? cf.accounts_overview : {});
    const accounts = accOv.accounts || [];
    const groups = [
      ["流动现金与货基", ["debit", "mmf", "brokerage_cash"], "green"],
      ["信用卡待还", ["credit"], "orange"],
      ["公积金与房贷", ["housing_fund", "loan"], "blue"],
    ];
    const renderAccRow = (a) => {
      const syncLabel = a.is_auto
        ? `${a.source_label || "自动同步"}${a.as_of ? ` · ${a.as_of}` : ""}`
        : (a.as_of ? (a.stale_days === 0 ? "今天更新" : `${a.stale_days} 天前更新`) : "等待自动同步");
      const sub = [a.type_label || a.type, a.institution, syncLabel].filter(Boolean).join(" · ");
      const valStr = isNum(a.balance_cny) ? portFmt(a.balance_cny, "¥") : "—";
      return UI.row({
        icon: a.is_liability ? "card" : "wallet",
        tone: a.is_liability ? "orange" : (a.is_core_cash ? "green" : "blue"),
        titleHtml: `${esc(a.name)}${a.is_auto ? ` ${UI.badge("自动", "green")}` : ""}`,
        sub,
        valueHtml: `<b class="num${a.is_liability && isNum(a.balance_cny) && a.balance_cny > 0 ? " text-orange" : ""}">${esc(valStr)}</b>`,
        attrs: `data-balance-account="${esc(a.account_id)}"`,
      });
    };
    const groupedHtml = groups.map(([gTitle, types]) => {
      const list = accounts.filter((a) => types.includes(a.type));
      if (!list.length) return "";
      const sum = list.reduce((acc, item) => acc + (isNum(item.balance_cny) ? Number(item.balance_cny) : 0), 0);
      return `<div class="fin-acct-group"><div class="fin-acct-group-head"><span>${esc(gTitle)}</span><span class="num">${esc(portFmt(sum, "¥"))}</span></div><div class="list">${list.map(renderAccRow).join("")}</div></div>`;
    }).filter(Boolean).join("");
    const body = groupedHtml || `<div class="card"><div class="empty-inline">收到银行动账短信、公积金短信或招行账单邮件后自动归集余额，无需手动录入。</div></div>`;
    return UI.section("账户与负债快照", body, {
      sub: accounts.length ? "由银行短信、公积金短信与招行邮件自动同步" : "",
    });
  }

  async function dismissFinanceAttentionAction(alertId, rawAlertId = "", btnEl = null) {
    if (!alertId) return;
    if (btnEl) { btnEl.disabled = true; btnEl.setAttribute("aria-busy", "true"); }
    try {
      const res = await apiPost("/api/finance/attention/action", {
        id: alertId,
        action: "dismiss",
        extra_ids: rawAlertId ? [rawAlertId] : [],
      });
      if (res.ok === false) throw new Error(res.error || "操作失败");
      if (res.finance) state.financeOv = res.finance;
      if (res.state) adoptState(res.state);
      if (state.data) {
        if (state.page === "finance") RENDER.finance(state.data, pageEl("finance"));
        else if (state.page === "today") RENDER.today(state.data, pageEl("today"));
      }
      toast(res.message || "已标记处理");
    } catch (err) {
      toast(`处理失败：${err.message}`);
      if (btnEl) { btnEl.disabled = false; btnEl.removeAttribute("aria-busy"); }
    }
  }

  function financeOverviewSegmentHtml(d) {
    const ov = state.financeOv || d.finance || {};
    const portFb = d.portfolio || {}, cf = d.cashflow || {};
    const perf = ov.portfolio_performance || portFb.performance || {};
    const ms = ov.monthly_spend || {};
    const hasExact = ov.privacy_mode === "full" || isNum(ov.net_worth_cny);
    const alloc = ov.allocation || {}, allocItems = alloc.items || [];
    const attention = ov.attention_items || [];
    const focusMonth = ms.focus_month || (cf.summary || {}).focus_month || (cf.summary || {}).current_month;
    const focusSpend = isNum(ms.focus_month_spend_cny) ? ms.focus_month_spend_cny : ((cf.summary || {}).focus_month_spend_cny ?? (cf.summary || {}).current_month_spend_cny);
    const avgSpend6m = isNum(ms.avg_monthly_spend_6m_cny) ? ms.avg_monthly_spend_6m_cny : ((cf.analytics || {}).monthly_avg_cny ?? (cf.summary || {}).monthly_avg_cny);

    const netWorthBadge = ov.net_worth_complete ? UI.badge("全自动汇总", "green") : "";
    const heroCard = `<div class="card mb-md">
      <div class="row-between" style="align-items:flex-start;flex-wrap:wrap;gap:12px">
        <div>
          <div class="row-flex-sm"><span class="cap">净资产（点按切换缩写/精确）</span>${netWorthBadge}</div>
          ${isNum(ov.net_worth_cny)
            ? `<button type="button" class="btn btn-plain hero-val mt-sm" data-action="finance-toggle-exact"><span class="num">${esc(portFmt(ov.net_worth_cny, "¥"))}</span></button>`
            : `<div class="muted mt-sm" style="font-size:24px;font-weight:700">${state.financeLoading ? "正在汇总…" : "暂未汇总"}</div>`}
          <div class="fin-hero-meta num">
            <span>总资产 <b>${isNum(ov.total_assets_cny) ? esc(portFmt(ov.total_assets_cny, "¥")) : "—"}</b></span>
            <span>总负债 <b>${isNum(ov.total_liabilities_cny) ? esc(portFmt(ov.total_liabilities_cny, "¥")) : "—"}</b></span>
          </div>
          ${ov.net_worth_note ? `<div class="cap mt-sm">${esc(ov.net_worth_note)}</div>` : ""}
        </div>
      </div>
    </div>`;

    const secTile = UI.metric({
      label: "金融投资",
      value: isNum(ov.securities_cny) ? portFmt(ov.securities_cny, "¥") : "—",
      delta: isNum(perf.month) ? `本月 ${UI.pct(perf.month)}` : (isNum(ov.holding_pnl_cny) ? `盈亏 ${portFmt(ov.holding_pnl_cny, "¥", true)}` : "进入投资详情"),
      deltaTone: isNum(perf.month) ? (Number(perf.month) >= 0 ? "green" : "red") : "",
      attrs: 'data-finance-jump="investing"',
    });
    const cashTile = ov.has_cash_anchor
      ? UI.metric({
          label: "流动现金与安全垫",
          value: isNum(ov.liquid_cash_cny) ? portFmt(ov.liquid_cash_cny, "¥") : "—",
          delta: isNum(ov.runway_months) ? `安全垫 ${Number(ov.runway_months).toFixed(1)} 个月` : "已自动同步",
          deltaTone: isNum(ov.runway_months) ? (ov.runway_months >= 6 ? "green" : "orange") : "",
          attrs: 'data-finance-jump="cashflow"',
        })
      : UI.metric({
          label: "流动现金与安全垫",
          value: "暂未同步",
          delta: "随银行短信自动更新",
          attrs: 'data-finance-jump="cashflow"',
        });
    const spendTile = UI.metric({
      label: `${focusMonth || "本月"} 净消费`,
      value: isNum(focusSpend) ? portFmt(focusSpend, "¥") : "—",
      delta: isNum(avgSpend6m) ? `近 6 月均 ${portFmt(avgSpend6m, "¥")}` : "进入收支明细",
      attrs: 'data-finance-jump="cashflow"',
    });

    const toneColor = { indigo: "var(--indigo)", green: "var(--green)", blue: "var(--tint)" };
    const allocBars = allocItems.filter((it) => Number(it.pct) > 0);
    const allocHtml = `<div class="card">
      <div class="stackbar" role="img" aria-label="资产结构分布">
        ${allocBars.length ? allocBars.map((it) => `<i style="width:${it.pct}%;background:${toneColor[it.tone] || "var(--tint)"}"></i>`).join("") : '<i style="width:100%;background:var(--fill)"></i>'}
      </div>
      <div class="legend mt-sm">
        ${allocItems.map((it) => `<span class="legend-item"><i class="legend-swatch" style="--c:${toneColor[it.tone] || "var(--tint)"}"></i>${esc(it.label)} <b class="num">${Number(it.pct || 0).toFixed(1)}%</b>${it.calibrated && isNum(it.amount_cny) ? ` <span class="muted num">(${esc(portFmt(it.amount_cny, "¥"))})</span>` : ""}</span>`).join("")}
      </div>
    </div>`;

    const trendPts = ((ov.trend || {}).points) || ((state.portDash || {}).history || []);
    const trendSection = trendPts.length
      ? UI.section("资产趋势", '<div class="card chart-card"><div class="chart" id="fin-trend-chart"></div></div>', { sub: (ov.trend || {}).label || "金融投资市值趋势" })
      : "";

    const attentionSection = attention.length
      ? UI.section("财务待关注", `<div class="list">${attention.map((it) => UI.row({
          icon: it.severity === "high" ? "alert" : "warnCircle",
          tone: it.severity === "high" ? "red" : "orange",
          titleHtml: `${it.severity === "high" ? `${UI.badge("紧急", "red")} ` : ""}${esc(it.title)}`,
          sub: it.detail || "",
          trailing: `<div class="row-actions"><button type="button" class="btn btn-tinted btn-sm" data-finance-dismiss="${esc(it.id)}" data-finance-raw-id="${esc(it.raw_alert_id || "")}">${icon("check", "icon-inline")}已处理</button></div>`,
          attrs: it.account_id ? `data-balance-account="${esc(it.account_id)}"` : `data-finance-jump="${esc(it.target_segment || "cashflow")}"`,
        })).join("")}</div>`)
      : "";

    return `${heroCard}
      <div class="metric-grid is-3 fin-kpi-grid mb-md">${secTile}${cashTile}${spendTile}</div>
      ${UI.section("资产结构", allocHtml)}
      ${trendSection}
      ${attentionSection}`;
  }

  function financeInvestingSegmentHtml(d) {
    const fb = d.portfolio || {}, inv = d.investing || {}, companies = inv.companies || [];
    const dash = state.portDash, port = dash ? dash.portfolio || {} : null;
    const perf = dash ? dash.performance || {} : (fb.performance || {}), sync = dash ? dash.sync || {} : null;
    const holdings = port ? (port.holdings || []) : (fb.holdings || []);
    const totalValue = port && isNum(port.totalValueCny) ? Number(port.totalValueCny) : null;
    const pnl = port && port.holdingPnl ? port.holdingPnl : null;
    const bannerItems = [
      ...((sync && sync.staleReasons) || fb.stale_reasons || []).filter((r) => r !== "unresolved_conflicts").map((r) => `<li>${esc(PORT_STALE[r] || r)}</li>`),
      ...((sync && sync.ledger && sync.ledger.conflicts) || []).map((c) => `<li>冲突事件 ${esc(c.eventId)}：<div class="row-flex-sm mt-sm">${(c.variants || []).map((v) => `<button type="button" class="btn btn-tinted btn-sm" data-port-resolve="${esc(c.eventId)}|${esc(v.payloadHash)}">采用 ${esc((v.deviceIds || []).join("/"))}</button>`).join("")}</div></li>`),
      ...((sync && sync.ledger && sync.ledger.possibleDuplicates) || []).map((dp) => `<li>疑似重复成交 ${esc(dp.securityId)} (${esc(dp.occurredOn)})：<div class="row-flex-sm mt-sm">${(dp.eventIds || []).map((eid) => `<button type="button" class="btn btn-plain btn-sm text-red" data-port-void="${esc(eid)}">作废 ${esc(eid)}</button>`).join("")}</div></li>`),
    ];
    const annLabel = perf.annualizedStatus === "estimated" ? `推算年化 · ${perf.calendarDays || 0}天` : "年化 TWR";
    const annVal = isNum(perf.annualized) ? UI.pct(perf.annualized) : perf.annualizedStatus === "shortHistory" ? `观察中 ${perf.calendarDays || 0}/${perf.minimumAnnualizationDays || 90}天` : "—";
    const cov = port && port.coverage ? `已计值 ${port.coverage.pricedHoldings}/${port.coverage.totalHoldings} 项 · CNY 折算` : (fb.valuation ? `估值日 ${UI.dateLong(fb.valuation.valuationDate)}` : "");
    const overviewCard = (dash || fb.available) ? `
      ${bannerItems.length ? `<div class="banner tone-orange"><div>${icon("warnCircle", "icon-inline")}<b>账本提示</b><ul style="margin:6px 0 0 18px;padding:0">${bannerItems.join("")}</ul></div></div>` : ""}
      <div class="card mb-md">
        <div class="row-between mb-md" style="align-items:flex-end;flex-wrap:wrap">
          <div>
            <div class="cap">${totalValue != null ? "证券资产总值（点按切换缩写/精确）" : "证券资产总值"}</div>
            ${totalValue != null ? `<button type="button" class="btn btn-plain hero-val" data-action="finance-toggle-exact"><span class="num">${esc(portFmt(totalValue, "¥"))}</span></button>` : '<div class="muted" style="font-size:22px;font-weight:700">金额暂不可用</div>'}
            <div class="cap mt-sm">${esc(cov)}</div>
          </div>
          <div class="row-flex" style="align-items:flex-end">
            ${pnl && isNum(pnl.amountCny) ? `<div style="text-align:right;margin-right:8px"><div class="cap">持仓盈亏</div><button type="button" class="btn btn-plain hero-sub" data-action="finance-toggle-exact"><span class="num ${Number(pnl.amountCny) >= 0 ? "text-green" : "text-red"}">${esc(portFmt(pnl.amountCny, "¥", true))}</span></button><div class="cap">覆盖 ${pnl.coveredHoldings}/${pnl.totalHoldings} 项</div></div>` : ""}
            <button type="button" class="btn btn-tinted btn-sm" data-action="port-refresh">${icon("refresh", "icon-inline")}更新行情</button>
            ${dash && dash.canWrite ? '<button type="button" class="btn btn-filled btn-sm" data-action="port-trade">记一笔</button>' : ""}
          </div>
        </div>
        <div class="metric-grid">${metricPct(annLabel, perf.annualized, annVal)}${metricPct("近一年", perf.year)}${metricPct("本月", perf.month)}${metricPct("成立以来", perf.sinceInception)}</div>
      </div>` : UI.empty({ icon: "ledger", title: "Portfolio 数据暂不可用", hint: "刷新一次行情导出后再看" });
    const sortOpts = [["weight", "按持仓占比"], ["pnl", "按持仓盈亏"], ["returnRate", "按盈亏率"], ["name", "按标的名称"]].map(([v, l]) => `<option value="${v}"${state.portSortKey === v ? " selected" : ""}>${l}</option>`).join("");
    return `${overviewCard}
      ${dash && (dash.history || []).length ? UI.section("资产变化", `<div class="card chart-card" id="port-curve-card">${portfolioCurveCardInner(dash, perf)}</div>`) : ""}
      ${holdings.length ? UI.section("持仓明细", `<div id="port-holdings">${portfolioHoldingsInner(holdings, totalValue, companies)}</div>`, { trailing: `<div class="row-flex-sm"><select id="port-sort-select" class="input input-sm">${sortOpts}</select><button type="button" class="btn btn-plain btn-sm" data-action="port-sort-dir" title="切换升降序">${state.portSortDir === "desc" ? "↓" : "↑"}</button></div>` }) : ""}
      ${companies.length ? UI.section("公司研究（按结论分组 · 点击看重点卡片）", `<div id="inv-research">${investingResearchInner(inv)}</div>`) : ""}`;
  }

  /* ================= PAGE: 收支 helper & 财务总入口 ================= */
  async function fetchCashflowTxns() {
    const cf = (state.data || {}).cashflow || {}, q = state.cfQuery.trim();
    const hasFilter = Boolean(state.cfMonth || q);
    state.cfRemoteTxns = state.cfTxMeta = null;
    state.cfTxFallback = false;
    if (!hasFilter) { state.cfTxReqSeq += 1; const h = $("#cf-tx"); if (h) h.innerHTML = txHtml(cf); return; }
    const seq = ++state.cfTxReqSeq, params = new URLSearchParams({ limit: "100" });
    if (state.cfMonth) params.set("month", state.cfMonth);
    if (q) params.set("q", q);
    try {
      const data = await apiGet(`/api/cashflow/transactions?${params.toString()}`);
      if (seq !== state.cfTxReqSeq) return;
      if (data.ok) { state.cfRemoteTxns = data.transactions || []; state.cfTxMeta = { total: data.total_matched ?? state.cfRemoteTxns.length, net: data.net_spend_cny }; }
      else state.cfTxFallback = true;
    } catch { if (seq !== state.cfTxReqSeq) return; state.cfTxFallback = true; }
    const host = $("#cf-tx");
    if (host) host.innerHTML = txHtml((state.data || {}).cashflow || {});
  }

  async function rebuildCashflow(btn) {
    if (btn) btn.disabled = true;
    toast("正在重新分析全部账单…", { duration: 15000 });
    try {
      const data = await apiPost("/api/cashflow/rebuild", {});
      if (data.ok === false) throw new Error(data.error || "重算失败");
      if (data.state) adoptState(data.state);
      await loadFinanceLive({ force: true });
      state.cfRemoteTxns = state.cfTxMeta = null;
      if (state.data && state.page === "finance") RENDER.finance(state.data, pageEl("finance"));
      toast("账单分析已更新");
    } catch (err) { toast(`重算失败：${err.message}`); }
    finally { if (btn) btn.disabled = false; }
  }

  function txHtml(cf) {
    const q = state.cfQuery.trim().toLowerCase(), hasFilter = Boolean(state.cfMonth || q);
    const list = (hasFilter && Array.isArray(state.cfRemoteTxns)) ? state.cfRemoteTxns
      : (cf.recent_transactions || []).filter((t) => (!state.cfMonth || String(t.date || "").startsWith(state.cfMonth)) && (!q || `${t.merchant || ""} ${t.category || ""} ${t.date || ""}`.toLowerCase().includes(q)));
    const filters = [state.cfMonth, q ? `含「${state.cfQuery.trim()}」` : null].filter(Boolean);
    const meta = hasFilter && state.cfTxMeta ? ` · 共 ${UI.int(state.cfTxMeta.total)} 笔 · 净支出 ${UI.cny(state.cfTxMeta.net)}` : (hasFilter && state.cfTxFallback ? " · 本地回退（仅覆盖近期记录）" : "");
    const bar = filters.length ? `<div class="filter-note">已筛选：${esc(filters.join(" · "))}${esc(meta)}<button type="button" class="btn btn-plain btn-sm" data-action="cf-clear">清除</button></div>` : "";
    const rows = list.slice(0, 40).map((t) => {
      const isRef = Number(t.amount_cny) < 0 || t.direction === "refund";
      const src = TX_SOURCE[t.source] || (String(t.source || "").startsWith("csv:") ? "CSV 账单" : "");
      return UI.row({ icon: "card", tone: isRef ? "green" : t.large_flag ? "red" : "gray", titleHtml: `${esc(t.merchant)}${isRef ? ` ${UI.badge("退款", "green")}` : t.large_flag ? ` ${UI.badge("大额", "red")}` : ""}`, sub: [UI.relDay(t.date, new Date(), true), t.category || "未分类", src].filter(Boolean).join(" · "), valueHtml: `<b class="num${isRef ? " text-green" : ""}">${UI.cny(t.amount_cny)}</b>${t.currency && t.currency !== "CNY" ? `<span class="row-value-sub">${esc(t.amount)} ${esc(t.currency)}</span>` : ""}` });
    }).join("");
    return bar + (rows ? `<div class="list">${rows}</div>` : UI.empty({ icon: "search", title: "这个条件下没有流水" }));
  }

  function drawMonthly() {
    const host = $("#cf-monthly");
    if (!host || !state.data) return;
    const cf = state.data.cashflow || {}, months = cf.months_series || [], catTotals = (cf.analytics || {}).category_totals || [];
    const onSelect = (m) => { state.cfMonth = state.cfMonth === m ? null : m; drawMonthly(); fetchCashflowTxns(); };
    mountChart(host, (el, C) => (state.cfChartMode === "amount"
      ? C.monthlyBars(el, months, { selected: state.cfMonth, onSelect })
      : C.monthlyShareStacked(el, months, catTotals, { selected: state.cfMonth, onSelect })));
    const donutHost = $("#cf-history-donut");
    if (donutHost && catTotals.length) {
      const topSix = catTotals.slice(0, 6).map((c) => ({ label: c.category, weightPct: Number(c.share_pct || 0), color: UI.CAT_COLORS[c.category] || "#8e8e93" }));
      const tailPct = catTotals.slice(6).reduce((a, c) => a + Number(c.share_pct || 0), 0);
      if (tailPct > 0.1) topSix.push({ label: "其余类目", weightPct: Number(tailPct.toFixed(1)), color: "#a1a1aa" });
      mountChart(donutHost, (el, C) => C.donut(el, topSix, { title: UI.cny((cf.analytics || {}).period_total_cny), sub: `${UI.int((cf.analytics || {}).months_covered || months.length)} 个月总消费` }));
    }
  }

  function financeCashflowSegmentHtml(d) {
    const cf = d.cashflow || {}, ov = state.financeOv || d.finance || {};
    const acctSection = accountsSnapshotSectionHtml(ov, cf);
    if (!cf.available) {
      return `${acctSection}${UI.empty({ icon: "card", title: CASHFLOW_REASON[cf.reason] || "账单数据暂不可用", hint: "原始账单只留在本机。准备好后，这里会显示消费占比、月度趋势、固定订阅和资金往来。", action: `<button type="button" class="btn btn-tinted" ${docAttrs("cashflow", cf.readme_doc_path || "README.md", "账单接入指南")}>${icon("doc", "icon-inline")}查看接入指南</button>` })}`;
    }
    const s = cf.summary || {}, a = cf.analytics || {}, tr = cf.transfers || {}, months = cf.months_series || [], catTotals = a.category_totals || [];
    const focusMonth = a.focus_month || s.focus_month || (Number(s.current_month_spend_cny || 0) === 0 && months.length ? months[months.length - 1].month : s.current_month);
    const focusSpend = isNum(a.focus_month_total_cny) ? a.focus_month_total_cny : (isNum(s.focus_month_spend_cny) ? s.focus_month_spend_cny : s.current_month_spend_cny);
    const mom = isNum(a.focus_month_mom_pct) ? Number(a.focus_month_mom_pct) : null;
    const subAnnual = isNum(s.estimated_annual_subs_cny) ? s.estimated_annual_subs_cny : (isNum(a.annual_subs_cny) ? a.annual_subs_cny : Number(s.estimated_monthly_subs_cny || 0) * 12);
    const subs = (cf.subscriptions || []).slice().sort((x, y) => (x.status === "billing_problem" ? -1 : 1) - (y.status === "billing_problem" ? -1 : 1) || ((isNum(x.days_until) ? x.days_until : 1e9) - (isNum(y.days_until) ? y.days_until : 1e9)));
    const subRows = subs.map((x) => {
      const [stLabel, stTone] = UI.SUB_STATUS[x.status] || ["待核对", "gray"];
      return UI.row({ icon: "repeat", tone: stTone === "red" ? "red" : "orange", titleHtml: `${esc(x.service)} ${UI.badge(stLabel, stTone)}`, sub: `${UI.CYCLE[x.cycle] || "周期未知"} · ${x.amount ?? "—"} ${x.currency || ""}${isNum(x.amount_cny_est) ? `（约 ${UI.cny(x.amount_cny_est)}）` : ""}${x.note ? ` · ${x.note}` : ""}`, valueHtml: isNum(x.days_until) ? `<span class="${x.days_until <= 3 ? "text-orange" : ""}">${esc(x.days_until >= 0 ? `${UI.relDay(x.next_date, new Date(), true)}扣费` : `已过 ${Math.abs(x.days_until)} 天`)}</span>` : "" });
    }).join("");
    const trKind = { inflow: ["转入", "green"], outflow: ["转出", "red"], internal: ["互转", "blue"] };
    const transferRows = (tr.recent || []).slice(0, 8).map((it) => {
      const [kLbl, kTone] = trKind[it.transfer_kind] || ["往来", "gray"];
      return UI.row({ icon: "swap", tone: kTone, titleHtml: `${esc(it.label)} ${UI.badge(kLbl, kTone)}`, sub: esc(it.date || ""), valueHtml: `<b class="num">${UI.cny(it.amount_cny)}</b>` });
    }).join("");
    const catShareRows = catTotals.map((c) => {
      const p = Number(c.share_pct || 0);
      return `<div class="mb-sm"><div class="row-between" style="font-size:13px;margin-bottom:4px"><b>${esc(c.category)}</b><span class="num"><b>${p.toFixed(1)}%</b> · 累计 ${UI.cny(c.total_cny)} · 月均 ${UI.cny(c.monthly_avg_cny)}</span></div>${UI.progress(Math.min(100, p), c.category === "其他" && p > 35 ? "orange" : "blue", `${c.category}占比`)}</div>`;
    }).join("");
    return `${acctSection}
      ${UI.section("月度消费与订阅", `<div class="metric-grid is-3">
        ${UI.metric({ label: `${focusMonth || "最近账单月"} 净消费`, value: UI.cny(focusSpend), delta: mom != null ? `环比 ${mom >= 0 ? "+" : ""}${mom.toFixed(1)}%` : `已入账 ${UI.int(s.total_transactions)} 笔`, deltaTone: mom != null && mom < 0 ? "green" : (mom != null && mom > 15 ? "red" : "") })}
        ${UI.metric({ label: `近 ${UI.int(a.months_covered || months.length)} 月月均`, value: UI.cny(a.monthly_avg_cny ?? s.monthly_avg_cny), delta: `历史累计 ${UI.cny(a.period_total_cny ?? s.period_total_cny)}` })}
        ${UI.metric({ label: "固定订阅开销", value: `${UI.cny(s.estimated_monthly_subs_cny)}/月`, delta: `年化 ${UI.cny(subAnnual)} · ${UI.int(s.active_subscriptions_count)} 项在用${s.at_risk_subscriptions_count ? `（${s.at_risk_subscriptions_count} 异常）` : ""}`, deltaTone: s.at_risk_subscriptions_count ? "red" : "" })}
      </div>`, { trailing: `<button type="button" class="btn btn-plain btn-sm" data-action="cf-rebuild">${icon("refresh", "icon-inline")}重算分析</button>` })}
      <div class="two-col">
        <div>${UI.section("历史消费占比（全周期）", '<div class="card chart-card"><div class="chart" id="cf-history-donut"></div></div>')}</div>
        <div>${UI.section("各类目历史占比明细", `<div class="card">${catShareRows || '<div class="empty-inline">暂无分类数据</div>'}</div>`)}</div>
      </div>
      ${UI.section("每月消费占比变化", '<div class="card chart-card"><div class="chart" id="cf-monthly"></div></div>', { trailing: UI.seg("cf-chart-mode", [["share", "占比 %"], ["amount", "金额 ¥"]], state.cfChartMode || "share", "月度图表") })}
      <div class="two-col">
        <div>${UI.section(`固定订阅开销（年化 ${UI.cny(subAnnual)}）`, subRows ? `<div class="list">${subRows}</div>` : '<div class="card"><div class="empty-inline">暂无已识别订阅</div></div>')}</div>
        <div>${UI.section("转账与资金往来（与消费分开统计）", `<div class="card mb-sm"><div class="metric-grid is-3">${UI.metric({ label: "转入/工资", value: UI.cny(tr.total_inflow_cny || 0) })}${UI.metric({ label: "对外转出", value: UI.cny(tr.total_outflow_cny || 0) })}${UI.metric({ label: "账户互转/还款", value: UI.cny(tr.total_internal_cny || 0) })}</div><div class="cap mt-sm">自动抓取通道：Mac 自动读取 955xx 银行储蓄卡动账与还款短信，也支持 iOS 快捷指令自动推送动账。</div></div>${transferRows ? `<div class="list">${transferRows}</div>` : ""}`)}</div>
      </div>
      <details class="card fold-card mt-md"><summary>按需检索全部 ${UI.int(s.total_transactions)} 笔原始消费明细</summary><div class="mt-sm"><input type="search" id="cf-search" class="input mb-sm" style="width:100%" placeholder="按商户 / 分类 / 日期检索…" value="${esc(state.cfQuery)}" /><div id="cf-tx">${txHtml(cf)}</div></div></details>`;
  }

  RENDER.finance = (d, el) => {
    if (!state.financeOv && !state.financeLoading && !state.financeError) loadFinanceLive();
    if (!state.portDash && !state.portLoading && !state.portError) loadPortfolioLive();
    const scope = ["overview", "investing", "cashflow"].includes(state.financeScope) ? state.financeScope : "overview";
    state.financeScope = scope;
    const ov = state.financeOv || d.finance || {};
    const subParts = [];
    if (ov.portfolio_generated_at) subParts.push(`投资 ${UI.relSpan(ov.portfolio_generated_at)}更新`);
    if (ov.cashflow_generated_at) subParts.push(`收支 ${UI.relSpan(ov.cashflow_generated_at)}更新`);
    const subHtml = subParts.length ? subParts.join(" · ") : "净资产、投资组合与月度收支统一总账";
    const actionsHtml = `<div class="row-flex-sm">
      <button type="button" class="btn btn-plain btn-sm" data-action="finance-toggle-exact" aria-label="${state.portShowExact ? "切换缩写金额" : "显示精确金额"}" title="${state.portShowExact ? "切换缩写金额" : "显示精确金额"}">${icon(state.portShowExact ? "eyeOff" : "eye", "icon-inline")}${state.portShowExact ? "缩写" : "精确"}</button>
      <button type="button" class="btn btn-filled btn-sm" id="finance-add-btn" aria-haspopup="menu" aria-expanded="false" aria-controls="finance-add-menu" data-action="finance-add-menu">${icon("plus", "icon-inline")}记录</button>
    </div>`;
    const bodyHtml = scope === "investing"
      ? financeInvestingSegmentHtml(d)
      : scope === "cashflow"
        ? financeCashflowSegmentHtml(d)
        : financeOverviewSegmentHtml(d);
    el.innerHTML = `${UI.pageHead("财务", subHtml, actionsHtml)}
      <div class="finance-scope-bar">
        ${UI.seg("finance-scope", [["overview", "总览"], ["investing", "投资"], ["cashflow", "收支"]], scope, "财务板块")}
      </div>
      ${bodyHtml}`;
    UI.layoutAllSegs(el);
    if (scope === "overview") drawFinanceOverviewTrend();
    else if (scope === "investing") drawPortfolioCurve();
    else if (scope === "cashflow") drawMonthly();
  };

  /* ================= PAGE: 定时任务 ================= */
  async function runRoutine(id, opts = {}) {
    if (state.running) return;
    state.running = id;
    state.runningSync = opts.sync ? "1" : "0";
    renderRoutineButtons();
    toast(id === "__due__" ? "正在检查并补跑…" : "正在运行，通常需要几十秒…", { duration: 60000 });
    try {
      const payload = await apiPost("/api/routines/run", { id, sync: opts.sync ?? null, offline: opts.offline ?? false });
      state.running = null;
      if (payload.state) adoptState(payload.state);
      if (payload.ok === false) toast(`运行失败：${(payload.result && payload.result.summary) || payload.error || "未知错误"}`);
      else if (id === "__due__") { const n = (payload.result || {}).executed_count || 0; toast(n ? `已补跑 ${n} 项` : "现在没有需要补跑的任务"); }
      else { const r = payload.result || {}; toast(`已完成：${r.title || id}`); if (r.doc_path) openDoc("routines", r.doc_path, r.title || id, "定时任务报告"); }
    } catch (err) { toast(`请求失败：${err.message}`); }
    finally { state.running = null; renderRoutineButtons(); }
  }
  const renderRoutineButtons = () => $$("[data-run], [data-action='run-due']").forEach((b) => {
    const mine = b.dataset.run ? state.running === b.dataset.run && b.dataset.runSync === state.runningSync : state.running === "__due__";
    b.disabled = Boolean(state.running);
    b.setAttribute("aria-busy", String(mine));
  });

  async function skipRoutineAction(id, clear = false) {
    try {
      const res = await apiPost("/api/routines/skip", { id, clear });
      if (res.state) adoptState(res.state);
      if (state.data) RENDER.routines(state.data, pageEl("routines"));
      if (sheetOpen() && state.routineDetailId === id) openRoutineDetailSheet(id);
      toast(clear ? "已恢复下一次定时执行" : "已跳过下一次，之后按原排期自动恢复");
    } catch (err) { toast(`操作失败：${err.message}`); }
  }

  async function toggleRoutineEnabled(id, kind, nextEnabled, inputEl = null) {
    if (inputEl) inputEl.disabled = true;
    try {
      if (kind === "agent_prompt") {
        const res = await apiPost("/api/routines/prompt_task", { action: "toggle", id, enabled: nextEnabled });
        if (res.ok === false) throw new Error(res.error || "操作失败");
        if (res.state) adoptState(res.state);
      } else {
        const res = await apiPost("/api/routines/update", { id, enabled: nextEnabled });
        if (res.ok === false) throw new Error(res.error || "操作失败");
        if (state.data && res.routines) adoptState({ ...state.data, routines: res.routines });
      }
      if (state.data && state.page === "routines") RENDER.routines(state.data, pageEl("routines"));
      if (sheetOpen() && state.routineDetailId === id) openRoutineDetailSheet(id);
      toast(nextEnabled ? "已启用定时任务" : "已暂停定时任务");
    } catch (err) {
      if (inputEl) inputEl.checked = !nextEnabled;
      toast(`操作失败：${err.message}`);
    } finally {
      if (inputEl) inputEl.disabled = false;
    }
  }

  function findRoutineDraftByPath(docPath) {
    if (!docPath) return null;
    const list = (((state.data || {}).routines || {}).routines || []);
    for (const r of list) {
      if (r.id === "memory_dream") continue;
      if (r.latest_run && r.latest_run.doc_path === docPath) return { routine: r, run: r.latest_run };
    }
    return null;
  }

  function routineConfirmBannerHtml(r, lr, { inSheet = false } = {}) {
    if (!r || !lr || r.id === "memory_dream") return "";
    const conf = lr.confirmation || {};
    if (lr.awaiting_confirmation && lr.status === "ok") {
      const hasChanges = Boolean(conf.has_xunji_changes);
      const blocked = conf.proposal_status === "blocked";
      const changes = (conf.xunji_changes || []).slice(0, inSheet ? 6 : 3);
      const blockers = (conf.blockers || []).slice(0, 3);
      const btnLabel = conf.action_label || (hasChanges ? "确认并同步训记" : "确认计划");
      const statusNote = conf.status_note || (hasChanges ? "确认后将写回训记模版" : "确认本周计划定稿");
      const listHtml = changes.length
        ? `<ul class="confirm-diff-list">${changes.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>`
        : "";
      const blockerHtml = blockers.length
        ? `<ul class="confirm-diff-list is-blocked">${blockers.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>`
        : "";
      return `<div class="routine-confirm-bar${inSheet ? " is-sheet" : ""}${blocked ? " is-blocked" : ""}">
        <div class="routine-confirm-head">
          <div class="routine-confirm-info">
            ${UI.badge(blocked ? "存在阻塞项" : "待确认草稿", blocked ? "red" : "orange")}
            <span>${esc(statusNote)}</span>
          </div>
          <div class="row-flex">
            <button type="button" class="btn btn-filled btn-sm" data-routine-confirm="${esc(r.id)}" data-run-id="${esc(lr.run_id || "")}" data-confirm-action="confirm"${blocked ? " disabled" : ""}>${icon("check", "icon-inline")}${esc(btnLabel)}</button>
            <button type="button" class="btn btn-plain btn-sm" data-routine-confirm="${esc(r.id)}" data-run-id="${esc(lr.run_id || "")}" data-confirm-action="dismiss">忽略</button>
          </div>
        </div>
        ${listHtml}${blockerHtml}
      </div>`;
    }
    if (lr.confirmed_at) {
      const dismissed = lr.confirmation_status === "dismissed";
      const note = lr.confirmation_note || (dismissed ? "已忽略本次草稿" : "已确认");
      return `<div class="routine-confirm-bar is-done${inSheet ? " is-sheet" : ""}">
        <div class="routine-confirm-info">
          ${UI.badge(dismissed ? "已忽略" : "已确认", dismissed ? "gray" : "green")}
          <span>${esc(note)}</span>
        </div>
      </div>`;
    }
    return "";
  }

  async function confirmRoutineDraftAction(routineId, runId = "", action = "confirm", btnEl = null) {
    if (!routineId) return;
    const list = (((state.data || {}).routines || {}).routines || []);
    const routine = list.find((x) => x.id === routineId);
    const conf = (routine && routine.latest_run && routine.latest_run.confirmation) || {};
    if (action === "confirm" && conf.has_xunji_changes) {
      const changes = (conf.xunji_changes || []).slice(0, 8);
      const preview = changes.length ? `\n\n将同步以下训记模版改动：\n• ${changes.join("\n• ")}` : "\n\n确认后将按草稿同步更新训记模版。";
      if (!window.confirm(`确认并同步到训记？${preview}`)) return;
    } else if (action === "dismiss") {
      if (!window.confirm("确定忽略本次计划草稿？不会写回训记或外部平台。")) return;
    }
    if (btnEl) { btnEl.disabled = true; btnEl.setAttribute("aria-busy", "true"); }
    try {
      const res = await apiPost("/api/routines/confirm", { id: routineId, run_id: runId || null, action, apply_xunji: true });
      if (res.ok === false) throw new Error(res.error || "确认失败");
      if (res.state) adoptState(res.state);
      if (state.data) {
        if (state.page === "today") RENDER.today(state.data, pageEl("today"));
        else if (state.page === "routines") RENDER.routines(state.data, pageEl("routines"));
      }
      const shHost = $("#sheet-routine-confirm");
      if (shHost) {
        const matched = findRoutineDraftByPath(shHost.dataset.docPath || "");
        shHost.innerHTML = matched ? routineConfirmBannerHtml(matched.routine, matched.run, { inSheet: true }) : "";
      } else if (sheetOpen() && state.routineDetailId === routineId) {
        openRoutineDetailSheet(routineId);
      }
      toast(res.message || (action === "dismiss" ? "已忽略本次草稿" : "已确认计划"));
    } catch (err) {
      toast(`操作失败：${err.message}`);
      if (btnEl) { btnEl.disabled = false; btnEl.removeAttribute("aria-busy"); }
    }
  }

  function routineShortNextRun(iso) {
    const d = UI.toDate(iso);
    if (!d) return "仅手动运行";
    const now = new Date(), dd = UI.dayDiff(d, now), hmStr = UI.hm(d);
    if (dd === 0) return `今天 ${hmStr}`;
    if (dd === 1) return `明天 ${hmStr}`;
    if (dd > 1 && dd < 7) return `${UI.WD[d.getDay()]} ${hmStr}`;
    const m = String(d.getMonth() + 1).padStart(2, "0"), day = String(d.getDate()).padStart(2, "0");
    return `${m}-${day} ${hmStr}`;
  }

  function routineShortCadence(r) {
    const sched = r.schedule || {}, kind = String(sched.kind || sched.type || "").toLowerCase();
    if (kind === "daily") return "每天";
    if (kind === "weekdays") return "工作日";
    if (kind === "weekly") return "每周";
    if (kind === "once") return "仅一次";
    if (kind === "manual") return "手动";
    if (kind === "interval_hours" && sched.every_hours != null) return `每 ${sched.every_hours} 小时`;
    return r.schedule_label || "";
  }

  function routineRowSubtitle(r) {
    if (!r.enabled) return `已暂停 · ${r.schedule_label || "未设置"}`;
    if (r.skipped_next) {
      return r.next_trigger ? `已跳过本次 · 顺延至 ${routineShortNextRun(r.next_trigger)}` : "已跳过本次";
    }
    if (r.next_trigger) {
      const cad = routineShortCadence(r);
      return cad ? `${routineShortNextRun(r.next_trigger)} · ${cad}` : routineShortNextRun(r.next_trigger);
    }
    return r.schedule_label || "仅手动运行";
  }

  const routineIsAI = (r) => r.executor === "ai" || r.kind === "agent_prompt";
  const routineHasPendingDraft = (r) => Boolean(r && r.id !== "memory_dream" && r.latest_run && r.latest_run.awaiting_confirmation && r.latest_run.status === "ok");

  function routineIndicatorHtml(r) {
    const lr = r.latest_run || {};
    if (lr.status === "error") return '<span class="rt-row-hint is-red"><i class="rt-status-dot is-red" aria-hidden="true"></i>异常</span>';
    if (routineHasPendingDraft(r)) {
      const blocked = (lr.confirmation || {}).proposal_status === "blocked";
      return `<span class="rt-row-hint is-${blocked ? "red" : "orange"}"><i class="rt-status-dot is-${blocked ? "red" : "orange"}" aria-hidden="true"></i>${blocked ? "阻塞" : "待确认"}</span>`;
    }
    if (r.enabled && r.skipped_next) return '<span class="rt-row-hint is-orange"><i class="rt-status-dot is-orange" aria-hidden="true"></i>已跳过</span>';
    return "";
  }

  function routineListRowHtml(r) {
    const isAI = routineIsAI(r), enabled = Boolean(r.enabled);
    const iconTone = enabled ? (isAI ? "tone-blue" : "tone-purple") : "tone-gray";
    return `<div class="row has-icon rt-row${enabled ? "" : " is-paused"}" id="routine-row-${esc(r.id)}" data-routine="${esc(r.id)}">
      <button type="button" class="row-main rt-row-main" data-routine-detail="${esc(r.id)}">
        <span class="row-icon rt-row-icon ${iconTone}">${icon(isAI ? "sparkle" : "clock")}</span>
        <span class="row-text">
          <span class="row-title rt-row-title"><span>${esc(r.name)}</span>${routineIndicatorHtml(r)}</span>
          <span class="row-sub rt-row-sub num">${esc(routineRowSubtitle(r))}</span>
        </span>
      </button>
      <div class="rt-row-trailing">
        <input type="checkbox" class="switch rt-row-switch" data-routine-enabled-toggle="${esc(r.id)}" data-routine-kind="${esc(r.kind || "builtin")}" aria-label="开关 ${esc(r.name)}"${enabled ? " checked" : ""} />
        <button type="button" class="rt-row-chev" data-routine-detail="${esc(r.id)}" aria-label="查看 ${esc(r.name)} 详情">${icon("chevron", "row-chevron")}</button>
      </div>
    </div>`;
  }

  function routineAttentionCardHtml(routines) {
    const failed = routines.find((r) => (r.latest_run || {}).status === "error") || null;
    const draft = routines.find((r) => routineHasPendingDraft(r)) || null;
    if (!failed && !draft) return "";
    const blocks = [];
    if (failed) {
      const lr = failed.latest_run || {};
      blocks.push(`<div class="rt-attn-block">
        <div class="row-between">
          <span class="rt-attn-eyebrow is-red"><i class="rt-status-dot is-red" aria-hidden="true"></i>上次运行异常</span>
          ${lr.doc_path ? `<button type="button" class="btn btn-plain btn-sm" ${docAttrs("routines", lr.doc_path, lr.title || failed.name, "定时任务报告")}>查看报告</button>` : ""}
        </div>
        <div class="rt-attn-title">${esc(failed.name)}</div>
        ${lr.summary ? `<p class="rt-attn-sub">${UI.inlineMd(UI.plainText(lr.summary))}</p>` : ""}
        <div class="rt-attn-actions">
          <button type="button" class="btn btn-filled btn-sm" data-run="${esc(failed.id)}" data-run-sync="0"${state.running ? " disabled" : ""} aria-busy="${state.running === failed.id}">立即重试</button>
          <button type="button" class="btn btn-plain btn-sm" data-routine-detail="${esc(failed.id)}">查看详情</button>
        </div>
      </div>`);
    }
    if (draft) {
      const lr = draft.latest_run || {}, conf = lr.confirmation || {};
      const blocked = conf.proposal_status === "blocked";
      const blockers = (conf.blockers || []).slice(0, 2);
      const subText = conf.status_note || UI.plainText(lr.summary || "只读草稿，确认后再写回外部平台");
      blocks.push(`<div class="rt-attn-block">
        <div class="row-between">
          <span class="rt-attn-eyebrow is-${blocked ? "red" : "orange"}"><i class="rt-status-dot is-${blocked ? "red" : "orange"}" aria-hidden="true"></i>${blocked ? "存在阻塞项" : "待确认草稿"}</span>
          ${lr.doc_path ? `<button type="button" class="btn btn-plain btn-sm" ${docAttrs("routines", lr.doc_path, lr.title || draft.name, "定时任务报告")}>查看报告</button>` : ""}
        </div>
        <div class="rt-attn-title">${esc(lr.title || draft.name)}</div>
        <p class="rt-attn-sub${blocked ? " text-red" : ""}">${esc(subText)}</p>
        ${blockers.length ? `<ul class="confirm-diff-list is-blocked">${blockers.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>` : ""}
        <div class="rt-attn-actions">
          <button type="button" class="btn btn-filled btn-sm" data-routine-confirm="${esc(draft.id)}" data-run-id="${esc(lr.run_id || "")}" data-confirm-action="confirm"${blocked ? " disabled" : ""}>${icon("check", "icon-inline")}${esc(conf.action_label || "确认计划")}</button>
          <button type="button" class="btn btn-plain btn-sm" data-routine-confirm="${esc(draft.id)}" data-run-id="${esc(lr.run_id || "")}" data-confirm-action="dismiss">忽略</button>
        </div>
      </div>`);
    }
    return `<section class="card rt-attention-card mt-md">${blocks.join('<hr class="rt-attn-divider" />')}</section>`;
  }

  function openRoutineDetailSheet(routineId) {
    const list = (((state.data || {}).routines || {}).routines || []);
    const r = list.find((x) => x.id === routineId);
    if (!r) return;
    state.routineDetailId = r.id;
    const isCustom = r.kind === "agent_prompt", isAI = routineIsAI(r), enabled = Boolean(r.enabled);
    const sched = r.schedule || {}, schedKind = sched.kind || sched.type || "weekly";
    const canSkip = Boolean(enabled && schedKind !== "manual" && (r.next_trigger || r.due || r.skipped_next));
    const lr = r.latest_run || null;
    const goalText = r.goal || r.description || "";
    const aiPrompt = r.ask_ai_prompt || (lr && lr.coach_prompt) || `请帮我执行并汇报「${r.name || r.id}」：${goalText}`;
    const busy = Boolean(state.running);
    const pushLabel = UI.pushModeLabel(r.push_mode || (r.notify === false ? "silent" : "always"));
    const statusText = !enabled ? "已暂停" : r.skipped_next ? "已跳过下次" : "运行中";
    const nextValHtml = !enabled
      ? "已暂停"
      : r.skipped_next
        ? (r.next_trigger ? `顺延至 ${UI.nextRunSpan(r.next_trigger, "—", { compact: true })}` : "已跳过本次")
        : r.next_trigger
          ? UI.nextRunSpan(r.next_trigger)
          : "仅手动运行";
    const lastIso = (lr && (lr.finished_at || lr.started_at)) || r.last_success_at;
    const lastValHtml = lastIso
      ? `${UI.relSpan(lastIso)}${lr && lr.status === "error" ? ' · <span class="text-red">异常</span>' : ""}`
      : "尚未运行";
    const detailConfirmHtml = (() => {
      if (!lr || r.id === "memory_dream") return "";
      const conf = lr.confirmation || {};
      if (lr.awaiting_confirmation && lr.status === "ok") {
        const blocked = conf.proposal_status === "blocked";
        const changes = (conf.xunji_changes || []).slice(0, 4);
        const blockers = (conf.blockers || []).slice(0, 3);
        const note = conf.status_note || (conf.has_xunji_changes ? "确认后将写回训记模版" : "确认本周计划定稿");
        return `<div class="rt-detail-confirm">
          <p class="rt-attn-sub${blocked ? " text-red" : ""}">${esc(note)}</p>
          ${changes.length ? `<ul class="confirm-diff-list">${changes.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>` : ""}
          ${blockers.length ? `<ul class="confirm-diff-list is-blocked">${blockers.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>` : ""}
          <div class="rt-attn-actions">
            <button type="button" class="btn btn-filled btn-sm" data-routine-confirm="${esc(r.id)}" data-run-id="${esc(lr.run_id || "")}" data-confirm-action="confirm"${blocked ? " disabled" : ""}>${icon("check", "icon-inline")}${esc(conf.action_label || "确认计划")}</button>
            <button type="button" class="btn btn-plain btn-sm" data-routine-confirm="${esc(r.id)}" data-run-id="${esc(lr.run_id || "")}" data-confirm-action="dismiss">忽略</button>
          </div>
        </div>`;
      }
      if (lr.confirmed_at) {
        const dismissed = lr.confirmation_status === "dismissed";
        return `<p class="rt-detail-confirm-note">${esc(lr.confirmation_note || (dismissed ? "已忽略本次草稿" : "已确认"))}</p>`;
      }
      return "";
    })();

    const resultSection = lr && (lr.summary || lr.doc_path || routineHasPendingDraft(r))
      ? `<div class="rt-detail-sec">
          <div class="rt-detail-label">${lr.status === "error" ? "上次运行异常" : "最近结论"}</div>
          <div class="rt-detail-group">
            <div class="rt-detail-summary">
              ${lr.summary ? `<div>${UI.inlineMd(UI.plainText(lr.summary))}</div>` : ""}
              ${detailConfirmHtml}
            </div>
            ${lr.doc_path ? `<button type="button" class="rt-detail-action rt-detail-link" ${docAttrs("routines", lr.doc_path, lr.title || r.name, "定时任务报告")}><span>查看完整报告</span>${icon("chevron", "row-chevron")}</button>` : ""}
          </div>
        </div>`
      : "";

    openSheet({
      kicker: isAI ? "AI 定时任务" : "内置定时任务",
      title: r.name,
      badges: "",
      body: `<div class="rt-detail">
        ${goalText ? `<p class="rt-detail-desc">${esc(goalText)}</p>` : ""}
        <div class="rt-detail-sec">
          <div class="rt-detail-label">排期与方式</div>
          <div class="rt-detail-group">
            <div class="rt-kv-row"><span>状态</span><strong>${esc(statusText)}</strong></div>
            <div class="rt-kv-row"><span>排期</span><strong>${esc(r.schedule_label || "仅手动运行")}</strong></div>
            <div class="rt-kv-row"><span>下次执行</span><strong class="num">${nextValHtml}</strong></div>
            <div class="rt-kv-row"><span>上次运行</span><strong class="num">${lastValHtml}</strong></div>
            <div class="rt-kv-row"><span>执行方式</span><strong>${isAI ? "本机 AI" : "本机脚本"}</strong></div>
            <div class="rt-kv-row"><span>提醒策略</span><strong>${esc(pushLabel)}</strong></div>
          </div>
        </div>
        ${resultSection}
        <div class="rt-detail-sec">
          <div class="rt-detail-label">操作</div>
          <div class="rt-detail-group">
            <button type="button" class="rt-detail-action" data-run="${esc(r.id)}" data-run-sync="0"${busy ? " disabled" : ""} aria-busy="${state.running === r.id}">
              <span class="rt-detail-action-main">${icon("play", "icon-inline text-tint")}<span>${state.running === r.id ? "正在运行…" : "立即运行"}</span></span>
              ${icon("chevron", "row-chevron")}
            </button>
            ${canSkip ? `<button type="button" class="rt-detail-action" data-routine-skip="${esc(r.id)}" data-skip-clear="${r.skipped_next ? "1" : "0"}">
              <span class="rt-detail-action-main">${icon("clock", "icon-inline text-orange")}<span>${r.skipped_next ? "取消跳过" : "跳过下次"}</span></span>
              ${icon("chevron", "row-chevron")}
            </button>` : ""}
            ${isCustom
              ? `<button type="button" class="rt-detail-action" data-routine-edit="${esc(r.id)}"><span class="rt-detail-action-main">${icon("pencil", "icon-inline")}<span>编辑任务</span></span>${icon("chevron", "row-chevron")}</button>`
              : `<button type="button" class="rt-detail-action" data-routine-schedule-edit="${esc(r.id)}"><span class="rt-detail-action-main">${icon("calendar", "icon-inline")}<span>修改排期</span></span>${icon("chevron", "row-chevron")}</button>`}
            <button type="button" class="rt-detail-action" data-ask-ai="${esc(aiPrompt)}">
              <span class="rt-detail-action-main">${icon("sparkle", "icon-inline text-tint")}<span>跟 AI 聊</span></span>
              ${icon("chevron", "row-chevron")}
            </button>
          </div>
          ${isCustom ? `<div class="rt-detail-group mt-sm"><button type="button" class="rt-detail-action text-red" data-prompt-routine-delete="${esc(r.id)}"><span class="rt-detail-action-main">${icon("trash", "icon-inline text-red")}<span>删除定时任务</span></span></button></div>` : ""}
        </div>
      </div>`,
    });
  }

  function openBuiltinScheduleModal(r) {
    if (!r) return;
    const sched = r.schedule || {}, schedKind = sched.kind || sched.type || "weekly";
    const hh = String(sched.hour ?? 20).padStart(2, "0"), mm = String(sched.minute ?? 0).padStart(2, "0");
    openSheet({
      kicker: "修改排期",
      title: r.name,
      body: `<form id="builtin-schedule-form" class="stack">
        <div class="schedule-fields">
          ${schedKind === "weekly" ? `<label class="field"><span>哪天</span><select class="input" name="weekday">${[0, 1, 2, 3, 4, 5, 6].map((v) => `<option value="${v}"${Number(sched.weekday ?? 6) === v ? " selected" : ""}>每${UI.WD[(v + 1) % 7]}</option>`).join("")}</select></label>` : ""}
          <label class="field"><span>几点</span><input class="input" type="time" name="time" value="${hh}:${mm}" /></label>
          <label class="field"><span>补跑窗口（小时）</span><input class="input" type="number" name="catch_up_hours" min="0.5" max="168" step="0.5" value="${esc(sched.catch_up_hours ?? "")}" placeholder="默认" /></label>
        </div>
        <div class="switches">
          <label class="switch-row"><span>定时运行</span><input type="checkbox" class="switch" name="enabled"${r.enabled ? " checked" : ""} /></label>
          <label class="switch-row"><span>运行前先同步</span><input type="checkbox" class="switch" name="sync_before_run"${r.sync_before_run ? " checked" : ""} /></label>
          <label class="switch-row"><span>完成后通知</span><input type="checkbox" class="switch" name="notify"${r.notify ? " checked" : ""} /></label>
        </div>
        <div class="row-end">
          <button type="button" class="btn btn-plain" data-routine-detail="${esc(r.id)}">返回</button>
          <button type="submit" class="btn btn-filled">保存排期</button>
        </div>
      </form>`,
    });
    $("#builtin-schedule-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const form = ev.currentTarget, val = (n) => form.elements.namedItem(n);
      const [hStr, mStr] = String((val("time") || {}).value || "20:00").split(":");
      const catchRaw = String((val("catch_up_hours") || {}).value ?? "").trim(), catchUp = catchRaw === "" ? null : Number(catchRaw);
      if (catchUp !== null && (!Number.isFinite(catchUp) || catchUp < 0.5 || catchUp > 168)) return toast("补跑窗口要在 0.5–168 小时之间");
      const btn = $("button[type=submit]", form);
      btn.disabled = true; btn.setAttribute("aria-busy", "true");
      try {
        const payload = await apiPost("/api/routines/update", {
          id: r.id,
          enabled: Boolean((val("enabled") || {}).checked),
          notify: Boolean((val("notify") || {}).checked),
          sync_before_run: Boolean((val("sync_before_run") || {}).checked),
          ...(val("weekday") ? { weekday: Number(val("weekday").value) } : {}),
          hour: Number(hStr), minute: Number(mStr),
          ...(catchUp === null ? {} : { catch_up_hours: catchUp }),
        });
        if (!payload.ok) throw new Error(payload.error || "保存失败");
        if (state.data && payload.routines) { adoptState({ ...state.data, routines: payload.routines }); ensureRendered("routines", true); }
        toast("排期已保存，马上生效");
        openRoutineDetailSheet(r.id);
      } catch (err) {
        toast(`保存失败：${err.message}`);
        btn.disabled = false; btn.removeAttribute("aria-busy");
      }
    });
  }

  function _defaultLocalDateTimeValue(hoursAhead = 24) {
    const d = new Date(Date.now() + hoursAhead * 3600000);
    d.setMinutes(0, 0, 0);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function openNewPromptRoutineModal(existing = null) {
    const isEdit = Boolean(existing && existing.id);
    const sched = (existing && existing.schedule) || {};
    const curKind = sched.kind || sched.type || "daily";
    const curTime = sched.time || `${String(sched.hour ?? 9).padStart(2, "0")}:${String(sched.minute ?? 0).padStart(2, "0")}`;
    const curWd = Number(sched.weekday ?? 6);
    const curEvery = sched.every_hours ?? 6;
    const curRunAt = sched.run_at ? String(sched.run_at).slice(0, 16) : _defaultLocalDateTimeValue(24);
    const curPush = (existing && existing.push_mode) || "asked";
    openSheet({
      kicker: isEdit ? "编辑 AI 定时任务" : "新建 AI 定时任务",
      title: isEdit ? `修改「${existing.name}」` : "设定定时执行的 AI 任务",
      body: `<form id="new-prompt-routine-form" class="stack">
        ${isEdit ? `<input type="hidden" name="id" value="${esc(existing.id)}" />` : ""}
        <label class="field"><span>任务名称（一眼能看出做什么）</span><input class="input" name="name" required value="${esc((existing && existing.name) || "")}" placeholder="例如：工作日晨间训练与账单速览" /></label>
        <label class="field"><span>每次触发时让 AI 做什么</span><textarea class="input" name="prompt" rows="4" required placeholder="说明要看哪些数据、怎么判断、产出什么结果，例如：核对昨晚恢复状态与昨日招行账单异常，只在发现异常或需调课时给出 3 条建议。">${esc((existing && (existing.prompt || existing.goal)) || "")}</textarea></label>
        <div class="schedule-fields">
          <label class="field"><span>执行频率</span><select class="input" name="cadence" id="rt-cadence-select">
            <option value="daily"${curKind === "daily" ? " selected" : ""}>每天</option>
            <option value="weekdays"${curKind === "weekdays" ? " selected" : ""}>工作日（周一至周五）</option>
            <option value="weekly"${curKind === "weekly" ? " selected" : ""}>每周</option>
            <option value="once"${curKind === "once" ? " selected" : ""}>仅一次（定时提醒/调研）</option>
            <option value="interval_hours"${curKind === "interval_hours" ? " selected" : ""}>每隔 N 小时</option>
            <option value="manual"${curKind === "manual" ? " selected" : ""}>仅手动运行</option>
          </select></label>
          <label class="field" data-rt-field="weekly"${curKind === "weekly" ? "" : " hidden"}><span>周几</span><select class="input" name="weekday">${[0, 1, 2, 3, 4, 5, 6].map((v) => `<option value="${v}"${curWd === v ? " selected" : ""}>每${UI.WD[(v + 1) % 7]}</option>`).join("")}</select></label>
          <label class="field" data-rt-field="time"${["daily", "weekdays", "weekly"].includes(curKind) ? "" : " hidden"}><span>几点执行</span><input class="input" type="time" name="time" value="${esc(curTime)}" /></label>
          <label class="field" data-rt-field="once"${curKind === "once" ? "" : " hidden"}><span>执行日期与时间</span><input class="input" type="datetime-local" name="run_at" value="${esc(curRunAt)}" /></label>
          <label class="field" data-rt-field="interval_hours"${curKind === "interval_hours" ? "" : " hidden"}><span>间隔小时数</span><input class="input" type="number" name="every_hours" min="0.5" max="168" step="0.5" value="${esc(curEvery)}" /></label>
        </div>
        <label class="field"><span>提醒方式</span><select class="input" name="push_mode">
          <option value="asked"${curPush === "asked" ? " selected" : ""}>有变动或异常才提醒（推荐，不打扰）</option>
          <option value="always"${curPush === "always" ? " selected" : ""}>每次完成后提醒</option>
          <option value="silent"${curPush === "silent" ? " selected" : ""}>静默记录（只存入运行记录）</option>
        </select></label>
        <div class="row-end"><button type="button" class="btn btn-plain" data-close-sheet>取消</button><button type="submit" class="btn btn-filled">${isEdit ? "保存修改" : "创建定时任务"}</button></div>
      </form>`,
    });
    const formEl = $("#new-prompt-routine-form");
    const cadSel = $("#rt-cadence-select", formEl);
    const syncFields = () => {
      const k = cadSel ? cadSel.value : "daily";
      $$("[data-rt-field]", formEl).forEach((f) => {
        const ft = f.dataset.rtField;
        f.hidden = ft === "time" ? !["daily", "weekdays", "weekly"].includes(k) : ft !== k;
      });
    };
    cadSel?.addEventListener("change", syncFields);
    syncFields();
    bindSheetForm("#new-prompt-routine-form", "/api/routines/prompt_task", (fd) => {
      const k = String(fd.get("cadence") || "daily");
      const out = {
        action: "save",
        ...(fd.get("id") ? { id: String(fd.get("id")) } : {}),
        name: String(fd.get("name") || "").trim(),
        prompt: String(fd.get("prompt") || "").trim(),
        kind: k, cadence: k,
        push_mode: String(fd.get("push_mode") || "asked"),
        enabled: existing ? Boolean(existing.enabled) : true,
      };
      if (["daily", "weekdays", "weekly"].includes(k)) out.time = String(fd.get("time") || "09:00");
      if (k === "weekly") out.weekday = Number(fd.get("weekday") ?? 6);
      if (k === "interval_hours") out.every_hours = Number(fd.get("every_hours") || 6);
      if (k === "once") {
        const rawDt = String(fd.get("run_at") || "").trim();
        const parsed = rawDt ? new Date(rawDt) : null;
        out.run_at = parsed && !Number.isNaN(parsed.getTime()) ? parsed.toISOString() : rawDt;
      }
      return out;
    }, (res) => {
      closeSheet();
      if (res.state) adoptState(res.state);
      if (state.data) RENDER.routines(state.data, pageEl("routines"));
      toast(isEdit ? "定时任务已更新" : "已新建定时任务");
    });
  }

  function systemSchedulesHtml(rt) {
    const list = rt.system_schedules || [];
    if (!list.length) return "";
    return `<details class="rt-fold mt-sm" id="routines-sys-fold">
      <summary class="rt-fold-head">
        <span class="rt-fold-title">Mac 后台同步</span>
        <span class="rt-fold-meta num">${list.length} 项${icon("chevron", "rt-fold-chev")}</span>
      </summary>
      <div class="rt-fold-body">
        <div class="rt-sys-list">${list.map((s) => {
          const rightMeta = s.keep_alive ? "常驻" : (s.schedule_label || "");
          const subText = !s.keep_alive && s.next_trigger
            ? `下次 ${routineShortNextRun(s.next_trigger)} · ${s.what || ""}`
            : (s.what || "");
          return `<div class="rt-sys-row">
            <div class="rt-sys-top"><strong>${esc(s.name)}</strong><span class="num">${esc(rightMeta)}</span></div>
            ${subText ? `<p class="rt-sys-sub">${esc(subText)}</p>` : ""}
          </div>`;
        }).join("")}</div>
      </div>
    </details>`;
  }

  function runsHtml(rt) {
    const runs = (rt.recent_runs || []).filter((x) => state.routineFilter === "all" || x.routine_id === state.routineFilter);
    if (!runs.length) return UI.empty({ icon: "doc", title: "还没有运行记录" });
    return `<div class="list">${runs.map((run) => UI.row({ icon: run.status === "error" ? "alert" : "doc", tone: run.status === "error" ? "red" : run.grade === "caution" ? "orange" : "purple", title: run.title || run.routine_id, subHtml: `${run.trigger === "scheduled" ? "定时" : "手动"} · ${UI.relSpan(run.finished_at)}${run.summary ? ` · ${UI.inlineMd(UI.plainText(run.summary))}` : ""}`, attrs: run.doc_path ? docAttrs("routines", run.doc_path, run.title || run.routine_id, "定时任务报告") : "" })).join("")}</div>`;
  }

  RENDER.routines = (d, el) => {
    const rt = d.routines || {}, routines = rt.routines || [], recentRuns = rt.recent_runs || [];
    const nu = rt.next_upcoming;
    const dueCount = routines.filter((r) => r.enabled && r.due).length;
    const subHtml = nu && nu.next_trigger
      ? `下次执行：<span class="num">${esc(routineShortNextRun(nu.next_trigger))}</span> · ${esc(nu.name)}`
      : (nu ? `下次执行：${esc(nu.name)}` : "自动执行复盘、巡检与自定义 AI 任务");
    const actionsHtml = `<div class="row-flex">
      ${dueCount > 0 ? `<button type="button" class="btn btn-tinted btn-sm" data-action="run-due"${state.running ? " disabled" : ""} aria-busy="${state.running === "__due__"}">${icon("bolt", "icon-inline")}补跑到期</button>` : ""}
      <button type="button" class="btn btn-filled btn-sm" data-action="routine-new-prompt">+ 新建任务</button>
    </div>`;

    el.innerHTML = `${UI.pageHead("定时任务", subHtml, actionsHtml)}
      ${routineAttentionCardHtml(routines)}
      ${UI.section("定时任务", routines.length ? `<div class="list rt-list">${routines.map(routineListRowHtml).join("")}</div>` : UI.empty({ icon: "clock", title: "还没有定时任务", hint: "点右上角「+ 新建任务」，或在对话里直接说让 AI 定时帮你检查或复盘。" }))}
      <div class="rt-folds mt-md">
        <details class="rt-fold" id="routines-runs-fold">
          <summary class="rt-fold-head">
            <span class="rt-fold-title">最近运行记录</span>
            <span class="rt-fold-meta num">${recentRuns.length} 条${icon("chevron", "rt-fold-chev")}</span>
          </summary>
          <div class="rt-fold-body">
            ${routines.length > 1 ? `<div class="chart-toolbar">${UI.seg("routine-filter", [["all", "全部"], ...routines.map((r) => [r.id, r.name])], state.routineFilter, "筛选")}</div>` : ""}
            <div id="routine-runs">${runsHtml(rt)}</div>
          </div>
        </details>
        ${systemSchedulesHtml(rt)}
      </div>`;

    const runsFold = $("#routines-runs-fold", el);
    runsFold?.addEventListener("toggle", () => { if (runsFold.open) UI.layoutAllSegs(runsFold); });
  };

  /* ================= PAGE: 系统 ================= */
  let pairingPromise = null;
  const loadPairing = () => (pairingPromise ||= apiGet("/api/pairing").catch(() => { pairingPromise = null; return null; }));

  function pairingHtml(p) {
    if (!p) return UI.empty({ icon: "phone", title: "没能读取配对信息" });
    const masked = p.token ? `${p.token.slice(0, 6)}••••${p.token.slice(-4)}` : "—";
    const cp = (text, lbl) => `<button type="button" class="btn btn-plain btn-sm" data-copy="${esc(text)}" aria-label="${esc(lbl)}">${icon("copy", "icon-inline")}复制</button>`;
    return `<div class="list">
      ${UI.row({ icon: "phone", tone: p.lan_enabled ? "green" : "orange", title: "局域网访问", sub: p.lan_enabled ? "iPhone 可以在同一 Wi-Fi 下同步" : "只允许本机访问，iPhone 暂时连不上", chevron: false })}
      ${p.bonjour_url ? UI.row({ title: "主地址（局域网）", subHtml: `<code>${esc(p.bonjour_url)}</code>`, trailing: cp(p.bonjour_url, "复制主地址") }) : ""}
      ${p.tailscale_url ? UI.row({ title: "备用地址（Tailscale 远程）", subHtml: `<code>${esc(p.tailscale_url)}</code> · iPhone 同步一次自动填入`, trailing: cp(p.tailscale_url, "复制 Tailscale 地址") }) : ""}
      ${p.lan_ip_url ? UI.row({ title: "局域网 IP", subHtml: `<code>${esc(p.lan_ip_url)}</code>`, trailing: cp(p.lan_ip_url, "复制局域网 IP") }) : ""}
      ${UI.row({ title: "访问令牌", subHtml: `<code>${esc(masked)}</code> · 只在本机显示，iPhone 存进钥匙串`, trailing: p.token ? cp(p.token, "复制访问令牌") : "" })}
    </div>`;
  }

  function memorySectionHtml(mem) {
    const m = mem || {}, draft = m.pending_draft?.status === "pending" ? m.pending_draft : null, decs = (m.decisions || []).slice(0, 6);
    const domLbl = { body: "身体", investing: "投资", cashflow: "账单", general: "通用" };
    const stBadge = { active: ["进行中", "blue"], validated: ["已验证", "green"], falsified: ["已证伪", "red"], superseded: ["已替代", "gray"] };
    return `<div class="card memory-summary-card"><div class="memory-summary-top"><div class="memory-summary-stats"><span>已确认偏好 <strong>${Number(m.preferences_count) || 0}</strong> 条</span><span>进行中决策 <strong>${Number(m.active_decisions_count) || 0}</strong> 项${Number(m.due_decisions_count) ? `（到期 <strong>${Number(m.due_decisions_count)}</strong>）` : ""}</span><span>领域理论 <strong>${Number(m.theory_topics_count) || 0}</strong> 篇</span></div><div class="memory-summary-actions">${m.preferences_count ? `<button type="button" class="btn btn-plain btn-sm" ${docAttrs("memory", "preferences.md", "已确认的长期偏好", "长期记忆")}>查看偏好</button>` : ""}<button type="button" class="btn btn-tinted btn-sm" data-action="memory-dream-run">整理近期记忆</button></div></div>${draft ? `<div class="memory-draft-box"><div class="memory-draft-head"><strong>新提炼的偏好草稿待确认</strong><span class="chat-thread-meta">样本 ${Number(draft.evidence_count) || 0} 条 · 绝不改写 USER.md</span></div><pre class="memory-draft-pre">${esc(draft.proposed_body || "")}</pre><div class="memory-draft-actions"><button type="button" class="btn btn-filled btn-sm" data-memory-confirm="${esc(draft.draft_id)}">确认合并</button><button type="button" class="btn btn-plain btn-sm" data-memory-dismiss="${esc(draft.draft_id)}">忽略</button></div></div>` : ""}</div>
      ${decs.length ? `<div class="list">${decs.map((dec) => {
        const [sl, st] = stBadge[dec.status] || ["进行中", "gray"], crit = (dec.falsification_criteria || [])[0] || "";
        return `<div class="memory-dec-row"><div class="memory-dec-main"><div class="memory-dec-head"><strong>${esc(dec.title)}</strong><span class="chat-thread-meta">${esc(domLbl[dec.domain] || "通用")} · 复盘 ${esc(dec.review_date || "—")}</span>${dec.is_due ? UI.badge("待复盘", "orange") : UI.badge(sl, st)}</div><p class="memory-dec-text">${esc(dec.decision || "")}</p>${crit ? `<p class="memory-dec-crit">证伪条件：${esc(crit)}</p>` : ""}${dec.outcome_note ? `<p class="memory-dec-crit">复盘结论：${esc(dec.outcome_note)}</p>` : ""}</div>${dec.status === "active" ? `<div class="memory-dec-btns"><button type="button" class="btn btn-tinted btn-sm" data-dec-review="${esc(dec.id)}:validated">已验证</button><button type="button" class="btn btn-plain btn-sm" data-dec-review="${esc(dec.id)}:falsified">已证伪</button></div>` : ""}</div>`;
      }).join("")}</div>` : '<div class="card"><p class="footnote">暂无决策记录。在对话中敲定重要训练、投资或账单决策时，SuperAgent 会生成一键沉淀卡片。</p></div>'}`;
  }

  RENDER.system = (d, el) => {
    const sys = d.system || {}, inv = d.investing || {}, body = d.body || {}, err = Number(sys.error_count) || 0, warn = Number(sys.warning_count) || 0;
    const tone = err ? "red" : warn ? "orange" : "green", summary = err ? `有 ${err} 个错误需要处理` : warn ? `有 ${warn} 个提醒` : "一切正常";
    const LV = { ok: ["okCircle", "green"], warn: ["warnCircle", "orange"], error: ["xCircle", "red"], info: ["info", "gray"] };
    const checkRows = (sys.checks || []).map((c) => { const [ic, t] = LV[c.level] || LV.info; return UI.row({ icon: ic, tone: t, title: c.message, cls: "row-check" }); }).join("");
    const cmds = [["生成跨领域简报", "python3 hub/aggregate.py --markdown"], ["全面自检", "python3 hub/doctor.py"], ["查看定时任务排期", "python3 routines/runner.py --list"], ["注册定时任务调度器", "./scripts/install-macos.sh --routines"], ["个人 Mac：重绑全部服务", "./scripts/install-macos.sh --all --ios"], ["工作 Mac：重绑 Portfolio", "./scripts/install-macos.sh --portfolio"]];
    const resources = [
      UI.row({ icon: "repeat", tone: "purple", title: "定时任务与排期", sub: "管理定时任务排期、新建 AI 任务与 Mac 后台同步", attrs: 'data-go="routines"' }),
      UI.row({ icon: "bulb", tone: "yellow", title: "个人上下文", sub: "长期偏好、阶段重心与隐私边界", attrs: docAttrs("profile", "USER.md", "个人上下文") }),
      body.kb_doc_path ? UI.row({ icon: "doc", tone: "teal", title: "运动科学知识库", attrs: docAttrs("body", body.kb_doc_path, "运动科学知识库") }) : "",
      UI.row({ icon: "card", tone: "orange", title: "账单接入指南", attrs: docAttrs("cashflow", ((d.cashflow || {}).readme_doc_path) || "README.md", "账单接入指南") }),
      ...(inv.inbox_files || []).filter((f) => f.doc_path).map((f) => UI.row({ icon: "inbox", tone: "gray", title: f.name, sub: `知识收件箱 · ${f.lines ?? "—"} 行`, attrs: docAttrs("wiki", f.doc_path, f.name) })),
    ].join("");
    el.innerHTML = `${UI.pageHead("系统", `${esc(sys.host || d.host || "本机")} · 自检结果随数据刷新`)}
      <section class="card status-card tone-${tone} is-compact"><div class="status-top"><span class="status-chip tone-${tone}"><i class="dot" aria-hidden="true"></i>${esc(summary)}</span></div><dl class="stat-row"><div><dt>正常</dt><dd class="num">${Number(sys.ok_count) || 0}</dd></div><div><dt>提醒</dt><dd class="num">${warn}</dd></div><div><dt>错误</dt><dd class="num">${err}</dd></div></dl></section>
      ${UI.section("自检结果", checkRows ? `<div class="list">${checkRows}</div>` : UI.empty({ icon: "info", title: "暂无自检结果" }))}
      ${UI.section("本地 Harness", `<div id="harness-settings">${loadingBody("正在检测本机 CLI…")}</div>`)}
      ${UI.section("长期记忆与决策", `<div id="memory-section-body">${memorySectionHtml(d.memory)}</div>`, { sub: "自动从近期对话提炼长期偏好草稿（需一键确认，不改写 USER.md），并按复盘日跟踪可证伪决策。" })}
      ${UI.section("iPhone 配对", `<div id="pairing">${loadingBody("正在读取…")}</div>`)}
      ${UI.section("外观", `<div class="card">${UI.seg("appearance", [["auto", "跟随系统"], ["light", "浅色"], ["dark", "深色"]], currentAppearance(), "外观")}</div>`)}
      ${UI.section("资料", `<div class="list">${resources}</div>`)}
      ${UI.section("常用命令", `<div class="list">${cmds.map(([l, c]) => UI.row({ icon: "terminal", tone: "gray", title: l, subHtml: `<code>${esc(c)}</code>`, trailing: `<button type="button" class="btn btn-plain btn-sm" data-copy="${esc(c)}" aria-label="复制命令">${icon("copy", "icon-inline")}复制</button>` })).join("")}</div>`)}
      ${UI.section("快捷键", '<div class="card"><dl class="shortcuts"><div><dt><kbd>1</kbd>–<kbd>4</kbd></dt><dd>切换页面</dd></div><div><dt><kbd>C</kbd></dt><dd>打开对话</dd></div><div><dt><kbd>,</kbd></dt><dd>系统</dd></div><div><dt><kbd>⌘</kbd><kbd>K</kbd></dt><dd>搜索</dd></div><div><dt><kbd>R</kbd></dt><dd>刷新</dd></div><div><dt><kbd>T</kbd></dt><dd>切换外观</dd></div><div><dt><kbd>Esc</kbd></dt><dd>关闭详情</dd></div></dl></div>')}`;
    const hHost = $("#harness-settings", el);
    if (hHost && window.PersonOSChat) window.PersonOSChat.mountSystemSection(hHost);
    loadPairing().then((p) => { const h = $("#pairing", el); if (h) h.innerHTML = pairingHtml(p); });
  };

  /* ---------------- command palette (⌘K) ---------------- */
  function paletteCatalog() {
    const key = `${state.sig}|${currentAppearance()}`;
    if (state.palCache && state.palCacheKey === key) return state.palCache;
    const pIcons = { chat: "chat", today: "today", body: "heart", finance: "wallet", routines: "repeat", system: "gear" };
    const items = [
      ...PRIMARY_PAGES.map((p, i) => ({ icon: pIcons[p], title: PAGE_TITLE[p], sub: `页面 · 快捷键 ${i + 1}`, run: () => go(p) })),
      { icon: "pie", title: "财务 · 投资组合", sub: "净值曲线、持仓与生意卡", run: () => go("finance", { financeScope: "investing" }) },
      { icon: "card", title: "财务 · 收支与账户", sub: "消费占比、订阅与余额校准", run: () => go("finance", { financeScope: "cashflow" }) },
      { icon: "wallet", title: "校准 / 新增账户余额", sub: "财务 · 现金与负债快照", run: () => { go("finance", { financeScope: "cashflow" }); openAccountCreateSheet(); } },
      { icon: "repeat", title: "定时任务", sub: "自动化排期与报告", run: () => go("routines") },
      { icon: "gear", title: "系统", sub: "页面 · 快捷键 ,", run: () => go("system") },
      { icon: "refresh", title: "刷新数据", sub: "快捷键 R", run: () => refresh({ manual: true }) },
      { icon: "appearance", title: "切换外观", sub: `当前：${APPEARANCE_LABEL[currentAppearance()]} · 快捷键 T`, run: cycleAppearance },
      { icon: "bulb", title: "个人上下文", sub: "USER.md", run: () => openDoc("profile", "USER.md", "个人上下文") },
    ];
    const d = state.data;
    if (d) {
      ((d.investing || {}).companies || []).forEach((c) => items.push({ icon: "building", title: c.company, sub: `生意卡 · ${(UI.VERDICT[c.verdict] || [c.verdict_label])[0]}${isNum(c.days_to_review) ? ` · ${UI.daysUntilText(c.days_to_review)}复核` : ""}`, run: () => openDoc("wiki", c.doc_path, c.company) }));
      ((d.routines || {}).routines || []).forEach((r) => { if (r.latest_run && r.latest_run.doc_path) items.push({ icon: "doc", title: r.latest_run.title || r.name, sub: "定时任务报告", run: () => openDoc("routines", r.latest_run.doc_path, r.latest_run.title || r.name, "定时任务报告") }); });
      ((d.body || {}).research_briefs || []).forEach((b) => { if (b.doc_path) items.push({ icon: "doc", title: b.title, sub: `运动科学周报 · ${UI.dateLong(b.date)}`, run: () => openDoc("body", b.doc_path, b.title) }); });
      if ((d.body || {}).kb_doc_path) items.push({ icon: "doc", title: "运动科学知识库", sub: "资料", run: () => openDoc("body", d.body.kb_doc_path, "运动科学知识库") });
      METRICS.forEach(([k, l]) => items.push({ icon: "chart", title: `${l}趋势`, sub: "身体 · 图表", run: () => pickMetric(k) }));
    }
    state.palCacheKey = key;
    state.palCache = items;
    return items;
  }

  function renderPalette(q) {
    const query = (q || "").trim().toLowerCase(), all = paletteCatalog();
    state.palItems = query ? all.filter((it) => `${it.title} ${it.sub}`.toLowerCase().includes(query)).slice(0, 30) : all.slice(0, 10);
    state.palIdx = 0;
    $("#palette-results").innerHTML = state.palItems.length
      ? state.palItems.map((it, i) => `<button type="button" class="palette-item" role="option" id="pal-${i}" data-pal="${i}" aria-selected="${i === 0}"><span class="row-icon tone-gray">${icon(it.icon || "search")}</span><span class="palette-text"><span>${esc(it.title)}</span><span class="palette-sub">${esc(it.sub)}</span></span></button>`).join("")
      : `<p class="palette-empty">没有找到「${esc(q)}」</p>`;
    $("#palette-input").setAttribute("aria-activedescendant", state.palItems.length ? "pal-0" : "");
  }
  const paletteOpen = () => !$("#palette").hidden;
  function openPalette() {
    $("#palette").hidden = false;
    document.documentElement.classList.add("is-locked");
    setBackgroundInert(true);
    const inp = $("#palette-input");
    inp.value = "";
    renderPalette("");
    inp.focus();
  }
  function closePalette() {
    if (!paletteOpen()) return;
    $("#palette").hidden = true;
    document.documentElement.classList.remove("is-locked");
    if (!sheetOpen()) setBackgroundInert(false);
  }
  function movePalette(delta) {
    if (!state.palItems.length) return;
    state.palIdx = (state.palIdx + delta + state.palItems.length) % state.palItems.length;
    $$(".palette-item").forEach((b, i) => b.setAttribute("aria-selected", String(i === state.palIdx)));
    $(`#pal-${state.palIdx}`)?.scrollIntoView({ block: "nearest" });
    $("#palette-input").setAttribute("aria-activedescendant", `pal-${state.palIdx}`);
  }
  const runPalette = (i) => { const it = state.palItems[i]; closePalette(); if (it) it.run(); };

  function pickMetric(key) {
    state.metric = key;
    if (state.page === "body" && $("#body-trend")) {
      $$('[data-chips="metric"] .chip').forEach((c) => c.setAttribute("aria-checked", String(c.dataset.value === key)));
      drawTrend();
      $("#body-trend").scrollIntoView({ behavior: smoothBehavior(), block: "start" });
    } else go("body", { scrollTo: "#body-trend" });
  }

  /* ---------------- event wiring & shared delegates ---------------- */
  const SEG = {
    range: (v) => { state.range = Number(v); drawTrend(); },
    "pc-unit": (v) => { state.pcUnit = v; drawPowerCurve(); const h = $("#body-anchors"); if (h && state.data) h.innerHTML = anchorsHtml((state.data.body || {}).cycling || {}); },
    "finance-scope": (v) => {
      state.financeScope = ["overview", "investing", "cashflow"].includes(v) ? v : "overview";
      if (state.page === "finance") {
        const nextHash = state.financeScope === "overview" ? "#finance" : `#finance/${state.financeScope}`;
        if (location.hash !== nextHash) history.replaceState(null, "", nextHash);
        if (state.data) RENDER.finance(state.data, pageEl("finance"));
      }
    },
    "routine-filter": (v) => { state.routineFilter = v; const h = $("#routine-runs"); if (h) h.innerHTML = runsHtml((state.data || {}).routines || {}); },
    "cf-chart-mode": (v) => { state.cfChartMode = v === "amount" ? "amount" : "share"; drawMonthly(); },
    appearance: (v) => setAppearance(v),
  };
  const CHIPS = { metric: (v) => { state.metric = v; drawTrend(); } };

  function runMemoryAction(btn, url, body, okMsg, errPrefix) {
    btn.disabled = true;
    apiPost(url, body)
      .then((res) => { if (res.ok === false) throw new Error(res.error || "操作失败"); toast(typeof okMsg === "function" ? okMsg(res) : okMsg); return refresh(); })
      .catch((err) => { btn.disabled = false; toast(`${errPrefix}：${err.message}`); });
  }

  function handleSharedClick(e, inSheet = false) {
    const t = e.target, hit = (sel) => t.closest(sel);
    let el;
    if (inSheet && hit("[data-close-sheet]")) { closeSheet(); return true; }
    if ((el = hit("[data-copy]"))) { copyText(el.dataset.copy); return true; }
    if ((el = hit("[data-routine-confirm]"))) { e.stopPropagation(); confirmRoutineDraftAction(el.dataset.routineConfirm, el.dataset.runId || "", el.dataset.confirmAction || "confirm", el); return true; }
    if ((el = hit("[data-routine-detail]"))) { openRoutineDetailSheet(el.dataset.routineDetail); return true; }
    if ((el = hit("[data-routine-skip]"))) { skipRoutineAction(el.dataset.routineSkip, el.dataset.skipClear === "1"); return true; }
    if ((el = hit("[data-routine-edit]"))) {
      const item = (((state.data || {}).routines || {}).routines || []).find((x) => x.id === el.dataset.routineEdit);
      if (item) openNewPromptRoutineModal(item);
      return true;
    }
    if ((el = hit("[data-routine-schedule-edit]"))) {
      const item = (((state.data || {}).routines || {}).routines || []).find((x) => x.id === el.dataset.routineScheduleEdit);
      if (item) openBuiltinScheduleModal(item);
      return true;
    }
    if ((el = hit("[data-prompt-routine-delete]"))) {
      const delId = el.dataset.promptRoutineDelete;
      if (delId && window.confirm("确定删除该自定义定时任务？历史运行记录仍保留在本地。")) {
        apiPost("/api/routines/prompt_task", { action: "delete", id: delId }).then((r) => {
          if (r.state) adoptState(r.state);
          if (sheetOpen() && state.routineDetailId === delId) closeSheet();
          if (state.data && state.page === "routines") RENDER.routines(state.data, pageEl("routines"));
          toast("已删除定时任务");
        }).catch((err) => toast(`删除失败：${err.message}`));
      }
      return true;
    }
    if ((el = hit("[data-run]"))) { const sync = el.dataset.runSync === "1"; runRoutine(el.dataset.run, { sync, offline: !sync }); return true; }
    if ((el = hit("[data-ask-ai]"))) { sendPromptToChat(el.dataset.askAi); return true; }
    if ((el = hit("[data-doc]"))) { openDoc(el.dataset.doc, el.dataset.docPath, el.dataset.docTitle, el.dataset.docKicker); return true; }
    if ((el = hit("[data-feed-save]"))) { runFeedItemAction(el.dataset.feedSave, el.dataset.feedSaved === "1" ? "unsave" : "save", inSheet ? (state.feedSheetTopic || "all") : null); return true; }
    if ((el = hit("[data-feed-dismiss]"))) { runFeedItemAction(el.dataset.feedDismiss, "dismiss", inSheet ? (state.feedSheetTopic || "all") : null); return true; }
    return false;
  }

  const ACTIONS = {
    "run-due": () => runRoutine("__due__"),
    "routine-new-prompt": openNewPromptRoutineModal,
    retry: () => refresh(),
    "inbox-restore": () => {
      inboxItems().all.forEach((it) => { delete inbox[itemId(it)]; });
      saveInbox();
      apiPost("/api/triage/action", { id: "", action: "restore_all" }).then((r) => { if (r.state) adoptState(r.state); }).catch(() => {});
      renderInbox(); toast("已恢复显示全部待处理");
    },
    "inv-toggle-held": () => { state.invHeldOnly = !state.invHeldOnly; renderInvestingResearch(); },
    "cf-clear": () => {
      state.cfMonth = null; state.cfQuery = ""; state.cfRemoteTxns = state.cfTxMeta = null;
      const inp = $("#cf-search"); if (inp) inp.value = "";
      drawMonthly();
      const h = $("#cf-tx"); if (h && state.data) h.innerHTML = txHtml(state.data.cashflow || {});
    },
    "cf-rebuild": rebuildCashflow,
    "finance-toggle-exact": () => { state.portShowExact = !state.portShowExact; if (state.data && state.page === "finance") RENDER.finance(state.data, pageEl("finance")); },
    "finance-add-menu": (el, e) => { e?.stopPropagation?.(); toggleFinanceAddMenu(undefined, el); },
    "finance-add-account": openAccountCreateSheet,
    "finance-calibrate": () => {
      const accs = _financeAccountsList();
      if (!accs.length) openAccountCreateSheet();
      else { state.financeScope = "cashflow"; if (state.data) RENDER.finance(state.data, pageEl("finance")); openAccountCreateSheet(); }
    },
    "port-toggle-exact": () => { state.portShowExact = !state.portShowExact; if (state.data && state.page === "finance") RENDER.finance(state.data, pageEl("finance")); },
    "port-refresh": refreshPortfolioMarket,
    "port-trade": openPortfolioTradeSheet,
    "port-sort-dir": () => { state.portSortDir = state.portSortDir === "desc" ? "asc" : "desc"; renderPortfolioHoldings(); },
    "memory-dream-run": (el) => {
      el.disabled = true;
      apiPost("/api/memory/dream/run", { offline: false }).then((res) => {
        if (res.memory && state.data) { state.data.memory = res.memory; const h = $("#memory-section-body"); if (h) h.innerHTML = memorySectionHtml(res.memory); }
        toast(res.status === "draft_ready" ? "已生成新的个人偏好草稿，请审阅后确认" : res.status === "no_new_evidence" ? "近期没有新的对话记录可提炼" : "已完成整理，暂无新增长期偏好");
      }).catch((err) => toast(`记忆整理失败：${err.message}`)).finally(() => { el.disabled = false; });
    },
  };

  const STAGE_CLICKS = [
    ["[data-company-slug]", (el) => openCompanyCard(el.dataset.companySlug)],
    ["[data-inv-sector]", (el) => { state.invSector = el.dataset.invSector || "全部"; renderInvestingResearch(); }],
    ["[data-feed-topic]", (el) => { state.feedTopic = el.dataset.feedTopic || "highlights"; renderTodayFeed(); }],
    ["[data-feed-refresh]", () => triggerFeedRefresh()],
    ["[data-feed-all]", () => openFeedAllSheet(state.feedTopic)],
    ["[data-feed-sources]", () => openFeedSourcesSheet()],
    ["[data-inbox-snooze]", (el) => markInbox(el.dataset.inboxSnooze, { state: "snoozed", until: Date.now() + 3 * 86400000 }, "snooze", 3)],
    ["[data-inbox-done]", (el) => markInbox(el.dataset.inboxDone, { state: "done" }, "done")],
    ["[data-ride]", (el) => openRide(el.dataset.ride, el.dataset.rideTitle)],
    ["[data-balance-account]", (el) => openBalanceCalibrationSheet(el.dataset.balanceAccount)],
    ["[data-finance-dismiss]", (el, e) => { e?.stopPropagation?.(); dismissFinanceAttentionAction(el.dataset.financeDismiss, el.dataset.financeRawId || "", el); }],
    ["[data-finance-jump]", (el) => {
      const sc = el.dataset.financeJump;
      if (["overview", "investing", "cashflow"].includes(sc)) {
        state.financeScope = sc;
        if (state.page === "finance" && state.data) RENDER.finance(state.data, pageEl("finance"));
        else go("finance", { financeScope: sc });
      }
    }],
    ["[data-action]", (el, e) => ACTIONS[el.dataset.action]?.(el, e)],
    ["[data-memory-confirm]", (el) => runMemoryAction(el, "/api/memory/dream/confirm", { draft_id: el.dataset.memoryConfirm }, "已确认并合并入本机长期偏好", "合并失败")],
    ["[data-memory-dismiss]", (el) => runMemoryAction(el, "/api/memory/dream/dismiss", { draft_id: el.dataset.memoryDismiss }, "已忽略本次偏好草稿", "操作失败")],
    ["[data-dec-review]", (el) => { const [id, status] = el.dataset.decReview.split(":"); runMemoryAction(el, "/api/memory/decisions/review", { id, status, attach_snapshot: true }, status === "validated" ? "已标记为验证通过并保存实测快照" : "已标记为证伪并保存实测快照", "复盘更新失败"); }],
    ["[data-go-metric], [data-metric-pick]", (el) => pickMetric(el.dataset.goMetric || el.dataset.metricPick)],
    ["[data-go-section]", (el, e) => { e.preventDefault(); go("body", { scrollTo: `#${el.dataset.goSection}` }); }],
    ["[data-go]", (el) => go(el.dataset.go)],
    ["[data-day]", (el) => { state.dayIdx = Number(el.dataset.day); $$("[data-day]").forEach((b) => b.setAttribute("aria-pressed", String(b === el))); $("#day-detail").innerHTML = dayDetail((((state.data || {}).body || {}).this_week || [])[state.dayIdx]); }],
    ["[data-ride-row]", (el) => { const i = Number(el.dataset.rideRow); state.rideOpen = state.rideOpen === i ? null : i; $("#body-rides").innerHTML = ridesHtml(((state.data || {}).body || {}).cycling || {}); $(`[data-ride-row="${i}"]`)?.focus({ preventScroll: true }); }],
    ["[data-port-resolve]", (el) => { const [eventId, payloadHash] = String(el.dataset.portResolve || "").split("|"); if (eventId && payloadHash) portfolioLedgerAction("/conflicts/resolve", { eventId, payloadHash }, "冲突已裁决"); }],
    ["[data-port-void]", (el) => { const eventId = el.dataset.portVoid; if (eventId && window.confirm(`确认作废 ${eventId}？作废将写入一条不可修改的账本事件。`)) portfolioLedgerAction("/events/void", { eventId, reason: "voided from PersonOS Studio" }, "已作废"); }],
  ];

  function onStageClick(e) {
    const t = e.target, segItem = t.closest(".seg-item");
    if (segItem) {
      const group = segItem.closest("[data-seg]");
      $$(".seg-item", group).forEach((b) => b.setAttribute("aria-checked", String(b === segItem)));
      UI.layoutSeg(group, true);
      return SEG[group.dataset.seg]?.(segItem.dataset.value);
    }
    const chip = t.closest(".chip");
    if (chip && chip.closest("[data-chips]")) {
      const group = chip.closest("[data-chips]");
      $$(".chip", group).forEach((b) => b.setAttribute("aria-checked", String(b === chip)));
      return CHIPS[group.dataset.chips]?.(chip.dataset.value);
    }
    if (handleSharedClick(e, false)) return;
    for (const [sel, fn] of STAGE_CLICKS) { const el = t.closest(sel); if (el) return fn(el, e); }
  }

  let cfSearchTimer = null;
  function bind() {
    const stage = $("#stage");
    stage.addEventListener("click", onStageClick);
    stage.addEventListener("input", (e) => {
      if (e.target.id === "cf-search") { state.cfQuery = e.target.value; clearTimeout(cfSearchTimer); cfSearchTimer = setTimeout(fetchCashflowTxns, 180); return; }
    });
    stage.addEventListener("change", (e) => {
      if (e.target.id === "port-benchmark-select") { state.portBenchmark = e.target.value || ""; loadPortfolioComparison().then(renderPortfolioCurveCard); return; }
      if (e.target.id === "port-sort-select") { state.portSortKey = e.target.value || "weight"; state.portSortDir = state.portSortKey === "name" ? "asc" : "desc"; renderPortfolioHoldings(); return; }
      const rtToggle = e.target.closest("[data-routine-enabled-toggle]");
      if (rtToggle) { toggleRoutineEnabled(rtToggle.dataset.routineEnabledToggle, rtToggle.dataset.routineKind || "builtin", Boolean(rtToggle.checked), rtToggle); return; }
    });

    $("#refresh-btn").addEventListener("click", () => {
      if (state.page === "finance") { loadFinanceLive({ force: true }); loadPortfolioLive({ force: true }); }
      refresh({ manual: true });
    });
    $("#search-btn").addEventListener("click", openPalette);
    $("#appearance-btn").addEventListener("click", (e) => { e.stopPropagation(); toggleAppearanceMenu(); });
    $("#appearance-menu").addEventListener("click", (e) => { const b = e.target.closest("[data-appearance]"); if (b) { setAppearance(b.dataset.appearance); toggleAppearanceMenu(false); $("#appearance-btn").focus(); } });
    $("#finance-add-menu")?.addEventListener("click", (e) => {
      const b = e.target.closest("[data-finance-add]");
      if (!b) return;
      toggleFinanceAddMenu(false);
      if (b.dataset.financeAdd === "trade") openPortfolioTradeSheet();
      else openAccountCreateSheet();
    });
    document.addEventListener("click", (e) => {
      if (!$("#appearance-menu").hidden && !e.target.closest("#appearance-menu")) toggleAppearanceMenu(false);
      if ($("#finance-add-menu") && !$("#finance-add-menu").hidden && !e.target.closest("#finance-add-menu") && !e.target.closest("#finance-add-btn")) toggleFinanceAddMenu(false);
    });
    $("#sheet-close").addEventListener("click", closeSheet);
    $("#sheet-backdrop").addEventListener("click", closeSheet);
    $("#sheet").addEventListener("click", (e) => {
      if (handleSharedClick(e, true)) return;
      const shTopic = e.target.closest("[data-feed-sheet-topic]");
      if (shTopic) return openFeedAllSheet(shTopic.dataset.feedSheetTopic);
      const srcTog = e.target.closest("[data-feed-src-toggle]"), srcDel = e.target.closest("[data-feed-src-del]");
      if (srcTog || srcDel) {
        const nextOn = srcTog && srcTog.dataset.feedSrcNext === "1";
        apiPost("/api/feed/source", srcTog ? { action: "toggle", id: srcTog.dataset.feedSrcToggle, enabled: nextOn } : { action: "delete", id: srcDel.dataset.feedSrcDel })
          .then((res) => {
            if (!res.ok) throw new Error(res.error || "操作失败");
            if (res.state) adoptState(res.state);
            renderTodayFeed();
            openFeedSourcesSheet();
            toast(srcTog ? (nextOn ? "已开启该内容源" : "已关闭该内容源") : "已删除自定义内容源");
          }).catch((err) => toast(err.message || "更新内容源失败"));
      }
    });
    $("#palette").addEventListener("click", (e) => { if (e.target.id === "palette") return closePalette(); const item = e.target.closest("[data-pal]"); if (item) runPalette(Number(item.dataset.pal)); });
    $("#palette-input").addEventListener("input", (e) => renderPalette(e.target.value));
    $("#palette-input").addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); movePalette(e.key === "ArrowDown" ? 1 : -1); }
      else if (e.key === "Enter") { e.preventDefault(); runPalette(state.palIdx); }
    });
    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); return paletteOpen() ? closePalette() : openPalette(); }
      if (e.key === "Escape") { if (!$("#appearance-menu").hidden) return toggleAppearanceMenu(false); if ($("#finance-add-menu") && !$("#finance-add-menu").hidden) return toggleFinanceAddMenu(false); if (paletteOpen()) return closePalette(); if (sheetOpen()) return closeSheet(); return; }
      if (e.metaKey || e.ctrlKey || e.altKey || sheetOpen() || paletteOpen()) return;
      if (/^(INPUT|TEXTAREA|SELECT)$/.test((e.target.tagName || "").toUpperCase()) || e.target.isContentEditable) return;
      const idx = "1234".indexOf(e.key);
      if (idx >= 0) return go(PRIMARY_PAGES[idx]);
      if (e.key === ",") return go("system");
      if (e.key.toLowerCase() === "c") return go("chat");
      if (e.key.toLowerCase() === "r") return refresh({ manual: true });
      if (e.key.toLowerCase() === "t") return cycleAppearance();
    });
    window.addEventListener("hashchange", () => {
      const r = routeFromHash();
      if (r.canonicalHash && location.hash !== r.canonicalHash) {
        history.replaceState(null, "", r.canonicalHash);
      }
      const scopeChanged = Boolean(r.scope && r.scope !== state.financeScope);
      if (r.scope) state.financeScope = r.scope;
      showPage(r.page, true, scopeChanged);
    });
    window.addEventListener("resize", onResize);
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) stopPolling();
      else { startPolling(); if (state.page !== "chat" && Date.now() - state.lastFetchAt > 30000) refresh(); else UI.refreshRelTimes(pageEl(state.page)); }
    });
  }

  /* ---------------- polling & boot ---------------- */
  let pollTimer = null;
  function startPolling() {
    stopPolling();
    pollTimer = setInterval(() => {
      if (document.hidden || sheetOpen() || paletteOpen() || state.running) return;
      UI.refreshRelTimes(pageEl(state.page));
      if (state.page === "chat") return;
      const ae = document.activeElement;
      if (ae && /^(INPUT|SELECT|TEXTAREA)$/.test(ae.tagName)) return;
      refresh();
    }, 60000);
  }
  const stopPolling = () => { clearInterval(pollTimer); pollTimer = null; };

  window.PersonOSStudio = Object.freeze({ refresh: () => refresh(), go: (p) => go(p), version: 2 });

  function init() {
    if ("scrollRestoration" in history) history.scrollRestoration = "manual";
    $$("[data-icon]").forEach((el) => { el.innerHTML = icon(el.dataset.icon); });
    $$("#appearance-menu [data-appearance]").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.appearance === currentAppearance())));
    loadInbox();
    bind();
    if (window.PersonOSChat) window.PersonOSChat.init({ toast, refresh: () => refresh({ manual: true }) });
    const initial = routeFromHash();
    if (initial.canonicalHash && location.hash !== initial.canonicalHash) {
      history.replaceState(null, "", initial.canonicalHash);
    }
    if (initial.scope) state.financeScope = initial.scope;
    showPage(initial.page);
    if (initial.page === "chat") bootRefreshTimer = setTimeout(() => refresh(), 60);
    if (!document.hidden) startPolling();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
