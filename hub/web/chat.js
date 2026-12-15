/* PersonOS Studio · Primary Chat Page: Mid-Run Queue, Background Subagents, Quote-Reply & Local Harness Settings */
(function (global) {
  "use strict";

  const UI = global.PersonOSUI;
  const { esc, icon, apiGet, apiPost } = UI;
  const $ = (sel, root = document) => root.querySelector(sel);

  const PERM_LABEL = { workspace_write: "允许修改工作区", read_only: "严格只读" };
  const SUBAGENT_STATUS_LABEL = { queued: "排队中", running: "运行中", input_required: "待回复", completed: "已完成", failed: "失败", cancelled: "已取消" };
  const MAIN_THREAD_ID = "chat_main";
  const MAIN_THREAD_TITLE = "PersonOS 主对话";
  const SLASH_COMMANDS = [
    { cmd: "/diet", label: "记录饮食与卡路里", desc: "优先检索个人食物库，快速估算热量、蛋白与碳水", fill: "帮我记录一下刚吃的食物，优先查个人食物库估算卡路里、蛋白和碳水：" },
    { cmd: "/portfolio", label: "复盘投资持仓与净值", desc: "总结资产曲线、基准对比与持仓风险", send: "帮我复盘一下最近的资产净值走势、与基准对比，以及持仓集中度风险。" },
    { cmd: "/cashflow", label: "账单支出与订阅复核", desc: "查看本月净支出、异常扣款与即将续费项目", send: "帮我总结最近账单的支出结构、需要处理的异常扣款和即将续费的订阅。" },
    { cmd: "/review", label: "今日身体与待办简报", desc: "结合恢复状态、训练安排和今日待办给出行动建议", send: "结合今日恢复状态、训练安排和待处理事项，给我今天最该关注的三件事。" },
    { cmd: "/subagent", label: "派发后台长程任务", desc: "打开后台子 Agent 面板，独立执行不阻塞当前对话", action: "subagent" },
    { cmd: "/compact", label: "整理并压缩上下文", desc: "提炼滚动记忆摘要并开启干净新窗口，保留全部对话记录", action: "compact" },
    { cmd: "/new", label: "新开主对话（携带摘要）", desc: "无损归档当前消息并携带滚动摘要开启干净新窗口", action: "new_main" },
    { cmd: "/memory", label: "长期记忆与偏好", desc: "查看编辑 preferences.md、审阅记忆候选与任务经验", action: "memory" },
  ];
  const BUBBLE_FOLD_LINES = 10, BUBBLE_FOLD_CHARS = 420, QUEUE_FOLD_OVER = 4, QUEUE_FOLDED_ROWS = 3, NAV_RAIL_MIN_INPUTS = 3;

  let uidSeq = 0;
  const msgUid = (m) => {
    if (!m) return "";
    if (!m._uid) m._uid = m.id ? String(m.id) : `m_${++uidSeq}`;
    return m._uid;
  };

  const state = {
    config: null, threads: [], threadId: MAIN_THREAD_ID, threadTitle: MAIN_THREAD_TITLE, threadLoaded: false, userChangedModel: false,
    messages: [], archivedMessages: [], renderedMessages: [],
    archiveHasMore: false, archiveNextBeforeId: "", archiveLoading: false, archiveDrawerOpen: false,
    contextMeta: null, compacting: false, newMainStarting: false, rollingSummaryOpen: false,
    memoryOpen: false, memoryData: null, memoryDraftText: null, memoryLoading: false, memorySaving: false, dreamRunning: false,
    taskDockAnsweringId: "", taskDockDrafts: {}, pendingReceiptRefresh: false,
    pendingPhotos: [], queuedMessages: [], activeQuote: null,
    subagents: [], subagentsRunningCount: 0, lastSubagentsSig: "", subagentsOpen: false,
    selectedSubagentId: null, selectedSubagentDetail: null, subagentAbortCtrl: null, subagentPollTimer: null, subagentRafId: 0, subagentPatch: null,
    herdrStatus: null, a2aSessions: [], selectedPeerSession: null, selectedPeerTranscript: "", sessionPickerOpen: false,
    harness: "agy", model: "", effort: "", permissionMode: "workspace_write", lastModelSelectSig: "",
    streaming: false, runId: null, runReadyPromise: null, resolveRunReady: null, abortCtrl: null,
    streamGen: 0, navSeq: 0, sessionsReqSeq: 0, statusText: "", liveRafId: 0, livePatch: null, lastEventSeq: 0,
    serverReloading: false, reloadBootId: "", reloadSyncInFlight: false,
    testResults: {}, mainHost: null, systemContainer: null, mainMounted: false, quoteSelectionDraft: null,
    runStartedAt: null, runClockTimer: null, doneFlash: null, doneFlashTimer: null, doneFadeTimer: null, followBottom: true,
    expandedFolds: new Set(), openWorkKeys: new Set(), openThinkKeys: new Set(), openUsageKeys: new Set(),
    queueExpanded: false, slashOpen: false, slashQuery: "", slashIdx: 0, insightsOpen: false,
  };

  let notifyToast = () => {}, onDataRefresh = () => {};
  const isViewingLegacy = () => Boolean(state.threadId && state.threadId !== MAIN_THREAD_ID);
  const legacyThreadsList = () => (state.threads || []).filter((t) => t.id !== MAIN_THREAD_ID);
  const findMsg = (uid) => (state.renderedMessages || state.messages).find((m) => msgUid(m) === String(uid));
  const toggleSet = (set, key) => (set.has(key) ? set.delete(key) : set.add(key));

  function allTimelineMessages() {
    if (!state.archivedMessages.length) return state.messages;
    const seen = new Set(), merged = [];
    for (const src of [state.archivedMessages, state.messages]) {
      for (const m of src) {
        const k = m && m.id ? String(m.id) : "";
        if (k) { if (seen.has(k)) continue; seen.add(k); }
        merged.push(m);
      }
    }
    return merged;
  }

  function renderSlot(sel, show, htmlFn) {
    if (!state.mainHost) return null;
    const el = $(sel, state.mainHost);
    if (!el) return null;
    if (!show) { el.hidden = true; el.innerHTML = ""; return el; }
    el.hidden = false;
    el.innerHTML = htmlFn();
    return el;
  }

  const panelHead = (ic, title, rightHtml, closeId, closeLabel, extraTitle = "", sub = "") => `
    <header class="subagents-panel-head">
      <div>
        <div class="subagents-panel-title">${ic ? icon(ic) : ""}<span>${esc(title)}</span>${extraTitle}</div>
        ${sub ? `<span class="subagents-panel-sub">${esc(sub)}</span>` : ""}
      </div>
      <div class="chat-main-actions">${rightHtml}<button type="button" class="icon-btn" id="${closeId}" aria-label="${esc(closeLabel)}">${icon("close")}</button></div>
    </header>`;

  /* ---------------- timers, formatting & stream helpers ---------------- */
  const resolveCurrentRunReady = () => { if (state.resolveRunReady) { const fn = state.resolveRunReady; state.resolveRunReady = null; fn(); } };
  const resetRunReadyPromise = () => { resolveCurrentRunReady(); state.runReadyPromise = new Promise((r) => { state.resolveRunReady = r; }); };
  const clearDoneFlash = () => { clearTimeout(state.doneFlashTimer); clearTimeout(state.doneFadeTimer); state.doneFlashTimer = state.doneFadeTimer = state.doneFlash = null; };
  const formatClockDuration = (ms) => { const sec = Math.max(0, Math.floor(Number(ms || 0) / 1000)); return `${Math.floor(sec / 60)}m ${String(sec % 60).padStart(2, "0")}s`; };
  const formatShortDuration = (ms) => { const v = Number(ms || 0); return v <= 0 ? "" : v < 1000 ? `${Math.round(v)}ms` : v < 60000 ? `${(v / 1000).toFixed(1)}s` : `${Math.floor(v / 60000)}m ${Math.round((v % 60000) / 1000)}s`; };
  const formatTokensCompact = (n) => { const v = Number(n || 0); return v <= 0 ? "0" : v >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}k` : String(Math.round(v)); };

  function friendlyModelName(harnessId, modelId) {
    const mid = String(modelId || "").trim();
    if (!mid) return "";
    const h = ((state.config && state.config.harnesses) || []).find((x) => x.id === harnessId);
    return (h && (h.models || []).find((m) => m.id === mid)?.name) || mid;
  }

  function stopRunClock({ showDone = false, durationMs = 0 } = {}) {
    clearInterval(state.runClockTimer);
    state.runClockTimer = null;
    const elapsed = durationMs || (state.runStartedAt ? Math.max(0, Date.now() - state.runStartedAt) : 0);
    state.runStartedAt = null;
    clearDoneFlash();
    if (showDone) {
      state.doneFlash = { durationMs: elapsed, fading: false };
      renderRunningBar();
      state.doneFadeTimer = setTimeout(() => { if (state.doneFlash) { state.doneFlash.fading = true; renderRunningBar(); } }, 950);
      state.doneFlashTimer = setTimeout(() => { state.doneFlash = null; renderRunningBar(); }, 1350);
    } else renderRunningBar();
  }

  function startRunClock() {
    clearDoneFlash();
    state.runStartedAt = Date.now();
    clearInterval(state.runClockTimer);
    state.runClockTimer = setInterval(() => {
      if (!state.streaming || !state.mainHost) return;
      const el = $("#chat-run-clock", state.mainHost);
      if (el && state.runStartedAt) el.textContent = formatClockDuration(Date.now() - state.runStartedAt);
    }, 500);
  }

  function detachLocalStream() {
    state.streamGen += 1;
    resolveCurrentRunReady();
    if (state.abortCtrl) { try { state.abortCtrl.abort(); } catch {} state.abortCtrl = null; }
    state.streaming = false;
    state.runId = null;
    state.lastEventSeq = 0;
    state.statusText = "";
    stopRunClock({ showDone: false });
  }

  function detachSubagentStream() {
    if (state.subagentRafId) { cancelAnimationFrame(state.subagentRafId); state.subagentRafId = 0; state.subagentPatch = null; }
    if (state.subagentAbortCtrl) { try { state.subagentAbortCtrl.abort(); } catch {} state.subagentAbortCtrl = null; }
  }

  /* ---------------- shared SSE parser & incremental Markdown ---------------- */
  async function consumeSSE(resp, onEvent, shouldStop = () => false) {
    const reader = resp.body.getReader(), decoder = new TextDecoder("utf-8");
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done || shouldStop()) break;
      buf += decoder.decode(value, { stream: true });
      let sep;
      while ((sep = buf.indexOf("\n\n")) !== -1) {
        const block = buf.slice(0, sep);
        buf = buf.slice(sep + 2);
        let evName = "message", evSeq = 0;
        const dataLines = [];
        for (const line of block.split(/\r?\n/)) {
          if (!line || line.startsWith(":")) continue;
          if (line.startsWith("id:")) { const parsedSeq = Number(line.slice(3).trim()); if (Number.isFinite(parsedSeq) && parsedSeq > 0) evSeq = parsedSeq; }
          else if (line.startsWith("event:")) evName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
        }
        if (dataLines.length) onEvent(evName, dataLines.join("\n"), evSeq);
      }
    }
  }

  function advanceIncrementalLiveMarkdownWeb(obj, key = "content") {
    const s = String((obj && obj[key]) || "");
    if (typeof obj._liveFrozenPos !== "number" || s.length < obj._liveFrozenPos) {
      obj._liveFrozenPos = 0; obj._liveScanPos = 0; obj._liveInFence = false;
    }
    let pos = obj._liveScanPos, inFence = Boolean(obj._liveInFence), safeEnd = obj._liveFrozenPos;
    while (pos < s.length) {
      const nl = s.indexOf("\n", pos);
      if (nl === -1) break;
      const trimmed = s.slice(pos, nl).trim(), afterNL = nl + 1;
      if (trimmed.startsWith("```")) { inFence = !inFence; if (!inFence) safeEnd = afterNL; }
      else if (!inFence && trimmed === "") safeEnd = afterNL;
      pos = afterNL;
    }
    obj._liveScanPos = pos;
    obj._liveInFence = inFence;
    const prevFrozenPos = obj._liveFrozenPos;
    let newlyFrozen = "";
    if (safeEnd > prevFrozenPos) { newlyFrozen = s.slice(prevFrozenPos, safeEnd); obj._liveFrozenPos = safeEnd; }
    const tail = s.slice(obj._liveFrozenPos);
    return { frozenPos: obj._liveFrozenPos, prevFrozenPos, newlyFrozen, tail, inOpenLongFence: inFence && tail.length > 300 };
  }

  function liveMarkdownShellHtml(obj, key = "content", idAttr = "", dataAttr = "") {
    const inc = advanceIncrementalLiveMarkdownWeb(obj, key), s = String((obj && obj[key]) || "");
    const stable = inc.frozenPos > 0 ? s.slice(0, inc.frozenPos) : "";
    return `<div class="prose chat-prose chat-live-prose"${idAttr ? ` id="${idAttr}"` : ""}${dataAttr ? ` ${dataAttr}` : ""}><div class="chat-live-frozen" data-frozen-len="${inc.frozenPos}">${stable ? UI.renderMarkdown(stable) : ""}</div><div class="chat-live-tail">${inc.tail ? UI.renderMarkdown(inc.tail) : ""}</div></div>`;
  }

  function patchIncrementalMarkdown(proseHost, obj, key = "content") {
    if (!proseHost) return;
    const frozenEl = proseHost.querySelector(".chat-live-frozen"), tailEl = proseHost.querySelector(".chat-live-tail");
    const inc = advanceIncrementalLiveMarkdownWeb(obj, key);
    if (frozenEl) {
      const domLen = Number(frozenEl.dataset.frozenLen || 0);
      if (domLen === inc.prevFrozenPos && inc.newlyFrozen) {
        frozenEl.insertAdjacentHTML("beforeend", UI.renderMarkdown(inc.newlyFrozen));
        frozenEl.dataset.frozenLen = String(inc.frozenPos);
      } else if (domLen !== inc.frozenPos) {
        const fullFrozen = String((obj && obj[key]) || "").slice(0, inc.frozenPos);
        frozenEl.innerHTML = fullFrozen ? UI.renderMarkdown(fullFrozen) : "";
        frozenEl.dataset.frozenLen = String(inc.frozenPos);
      }
    }
    if (tailEl) {
      tailEl.innerHTML = !inc.tail ? "" : inc.inOpenLongFence ? `<pre class="chat-live-fence"><code>${esc(inc.tail)}</code></pre>` : UI.renderMarkdown(inc.tail);
    }
  }

  /* ---------------- data loaders ---------------- */
  function syncSubagentCardsFromList() {
    if (!state.subagents.length || !state.messages.length) return [];
    const byId = new Map(state.subagents.map((s) => [s.id, s])), touched = [];
    for (const m of state.messages) {
      let hit = false;
      for (const c of m.cards || []) {
        if (c.type !== "subagent" || !c.subagent_id || !byId.has(c.subagent_id)) continue;
        const s = byId.get(c.subagent_id);
        if (c.status !== s.status || c.status_text !== s.status_text || c.summary !== s.summary || c.error !== s.error ||
            c.pending_question !== s.pending_question || c.backend !== s.backend || c.herdr_pane_id !== s.herdr_pane_id || c.duration_ms !== s.duration_ms) {
          Object.assign(c, {
            status: s.status, status_text: s.status_text, summary: s.summary, error: s.error,
            pending_question: s.pending_question || "", a2a_task_id: s.a2a_task_id || c.a2a_task_id || "",
            backend: s.backend || c.backend || "subprocess", herdr_pane_id: s.herdr_pane_id || c.herdr_pane_id || "",
            duration_ms: s.duration_ms, steps_count: s.steps_count,
          });
          hit = true;
        }
      }
      if (hit) touched.push(m);
    }
    return touched;
  }

  function ensureSubagentPolling() {
    const anyRunning = state.subagentsRunningCount > 0 || state.subagents.some((s) => s.status === "queued" || s.status === "running");
    if (anyRunning && !state.subagentPollTimer) {
      state.subagentPollTimer = setInterval(() => { if (!document.hidden) loadSubagents({ silent: true }).catch(() => {}); }, 2800);
    } else if (!anyRunning && state.subagentPollTimer) {
      clearInterval(state.subagentPollTimer);
      state.subagentPollTimer = null;
    }
  }

  async function loadConfig(force = false) {
    const cfg = await apiGetWithReloadRetry(`/api/agent/config${force ? "?refresh=1" : ""}`);
    state.config = cfg;
    if (cfg.herdr) state.herdrStatus = cfg.herdr;
    if (!isViewingLegacy() && !state.userChangedModel) {
      if (!state.threadLoaded || state.messages.length === 0) {
        state.harness = cfg.default_harness || state.harness || "agy";
        state.permissionMode = cfg.permission_mode || state.permissionMode || "workspace_write";
      }
      const h = (cfg.harnesses || []).find((x) => x.id === state.harness);
      if (h && !state.model) state.model = h.model || "";
      if (h && !state.effort) state.effort = h.effort || "";
    }
    renderModelSelect();
    renderHeaderBadges();
    if (state.mainMounted && !state.messages.length && !state.streaming && !state.archiveHasMore) renderMessages();
    if (state.systemContainer) renderSystemSection(state.systemContainer);
    return cfg;
  }

  async function loadThreads() {
    const res = await apiGet("/api/agent/threads?limit=30");
    state.threads = res.threads || [];
    renderHeaderBadges();
    if (state.archiveDrawerOpen) renderArchiveDrawer();
    return state.threads;
  }

  async function loadA2ASessions() {
    const reqSeq = ++state.sessionsReqSeq, reqTid = state.threadId;
    const q = reqTid ? `?caller_session_id=${encodeURIComponent(reqTid)}&include_self=0` : "?include_self=1";
    const res = await apiGet(`/api/a2a/sessions${q}`);
    if (reqSeq !== state.sessionsReqSeq || reqTid !== state.threadId) return state.a2aSessions;
    state.a2aSessions = res.sessions || [];
    if (res.herdr) state.herdrStatus = res.herdr;
    if (state.sessionPickerOpen) renderSessionPicker();
    if (state.subagentsOpen) renderSubagentsPanel();
    return state.a2aSessions;
  }

  async function loadSubagents({ silent = false, force = false } = {}) {
    const res = await apiGet("/api/agent/subagents?limit=30");
    const list = res.subagents || [], runCnt = Number(res.running_count || 0);
    const sig = `${runCnt}|${res.herdr?.available ? 1 : 0}|${list.map((s) => `${s.id}:${s.status}:${s.status_text || ""}:${s.pending_question || ""}:${(s.summary || "").length}:${s.error || ""}:${s.duration_ms || 0}`).join(",")}`;
    const prevRunning = new Map(state.subagents.map((s) => [s.id, s.status]));
    state.subagents = list;
    state.subagentsRunningCount = runCnt;
    if (res.herdr) state.herdrStatus = res.herdr;

    if (!force && sig === state.lastSubagentsSig) { ensureSubagentPolling(); return state.subagents; }
    state.lastSubagentsSig = sig;

    let anyTerminal = false;
    if (silent) {
      for (const s of list) {
        const prev = prevRunning.get(s.id);
        if (prev !== "queued" && prev !== "running") continue;
        if (s.status === "completed") { anyTerminal = true; notifyToast(`后台子任务已完成：${s.title}`); }
        else if (s.status === "input_required") notifyToast(`后台任务需要补充输入：${s.title}`);
        else if (s.status === "failed" || s.status === "cancelled") { anyTerminal = true; notifyToast(`后台子任务${s.status === "cancelled" ? "已停止" : "失败"}：${s.title}`); }
      }
    }
    const touched = syncSubagentCardsFromList();
    renderHeaderBadges();
    renderTaskDock();
    touched.forEach((m) => patchMessageNode(m));
    if (anyTerminal) {
      if (state.streaming) state.pendingReceiptRefresh = true;
      else refreshMainThreadSilently().catch(() => {});
    }
    if (state.subagentsOpen && !state.subagentAbortCtrl) renderSubagentsPanel();
    ensureSubagentPolling();
    return state.subagents;
  }

  function applyLoadedThread(thread) {
    state.threadLoaded = true;
    state.threadId = thread.id || MAIN_THREAD_ID;
    state.threadTitle = thread.title || (state.threadId === MAIN_THREAD_ID ? MAIN_THREAD_TITLE : "历史归档");
    state.messages = thread.messages || [];
    state.archivedMessages = [];
    state.archiveNextBeforeId = "";
    const archCount = Number(thread.archived_count || (thread.context_meta && thread.context_meta.archived_count) || 0);
    state.archiveHasMore = Boolean(thread.has_archive || archCount > 0);
    state.archiveLoading = false;
    state.contextMeta = thread.context_meta || null;
    state.queuedMessages = thread.queued_messages || [];
    state.activeQuote = null;
    if (!state.userChangedModel || isViewingLegacy()) {
      state.harness = thread.harness || (state.config && state.config.default_harness) || "agy";
      const h = ((state.config && state.config.harnesses) || []).find((x) => x.id === state.harness);
      state.model = thread.model || (h && h.model) || "";
      state.effort = thread.effort || (h && h.effort) || "";
      state.permissionMode = thread.permission_mode || (state.config && state.config.permission_mode) || "workspace_write";
    }
    state.statusText = "";
    syncSubagentCardsFromList();
    renderAllChat();
  }

  async function apiGetWithReloadRetry(url, { maxWaitMs = 15000 } = {}) {
    try {
      return await apiGet(url);
    } catch (err) {
      if (!UI.isTransientHubError(err)) throw err;
      const probe = await UI.waitForHubReady({ maxWaitMs, previousBootId: state.reloadBootId });
      if (!probe.ready) throw err;
      state.serverReloading = false;
      state.reloadBootId = "";
      return apiGet(url);
    }
  }

  async function syncThreadPreservingDraft({ expectQueuedResume = false } = {}) {
    if (!state.mainMounted || state.streaming) return;
    const isMain = !isViewingLegacy();
    const tid = state.threadId || MAIN_THREAD_ID;
    const url = isMain ? "/api/agent/main" : `/api/agent/thread?id=${encodeURIComponent(tid)}`;
    const myNav = state.navSeq;
    try {
      const thread = await apiGet(url);
      if (myNav !== state.navSeq || state.streaming) return;
      state.threadLoaded = true;
      state.threadId = thread.id || MAIN_THREAD_ID;
      state.threadTitle = thread.title || (state.threadId === MAIN_THREAD_ID ? MAIN_THREAD_TITLE : "历史归档");
      state.messages = thread.messages || [];
      state.queuedMessages = thread.queued_messages || [];
      if (thread.context_meta) state.contextMeta = thread.context_meta;
      syncSubagentCardsFromList();
      renderAllChat();
      if (thread.active_run_id && myNav === state.navSeq) {
        attachToRunSession(thread.active_run_id);
      } else if (expectQueuedResume && (thread.queued_messages || []).length > 0 && myNav === state.navSeq) {
        setTimeout(() => { syncThreadPreservingDraft({ expectQueuedResume: false }).catch(() => {}); }, 450);
      }
      loadSubagents({ silent: true, force: true }).catch(() => {});
    } catch {}
  }

  function scheduleReloadReconnect({ previousBootId = "", expectQueuedResume = false } = {}) {
    if (state.reloadSyncInFlight) return;
    state.reloadSyncInFlight = true;
    UI.waitForHubReady({ maxWaitMs: 15000, previousBootId: previousBootId || state.reloadBootId })
      .then((probe) => {
        if (!probe.ready) return;
        state.serverReloading = false;
        state.reloadBootId = "";
        return syncThreadPreservingDraft({ expectQueuedResume });
      })
      .finally(() => { state.reloadSyncInFlight = false; });
  }

  async function loadThread(id = MAIN_THREAD_ID) {
    const isMain = !id || id === "main" || id === MAIN_THREAD_ID;
    const myNav = ++state.navSeq;
    detachLocalStream();
    hideQuotePopover();
    state.followBottom = true;
    state.expandedFolds.clear();
    state.openWorkKeys.clear();
    state.openThinkKeys.clear();
    state.openUsageKeys.clear();
    state.queueExpanded = state.slashOpen = state.insightsOpen = state.archiveDrawerOpen = false;
    const thread = await apiGetWithReloadRetry(isMain ? "/api/agent/main" : `/api/agent/thread?id=${encodeURIComponent(id)}`);
    if (myNav !== state.navSeq) return;
    applyLoadedThread(thread);
    if (thread.active_run_id && myNav === state.navSeq) attachToRunSession(thread.active_run_id);
  }
  const loadMainThread = () => loadThread(MAIN_THREAD_ID);

  async function loadEarlierArchive() {
    if (state.archiveLoading || !state.archiveHasMore) return;
    const tid = state.threadId || MAIN_THREAD_ID;
    const msgBox = state.mainHost ? $("#chat-messages", state.mainHost) : null;
    const inner = msgBox ? $(".chat-messages-inner", msgBox) : null;
    const btn = msgBox ? $("#chat-load-archive-btn", msgBox) : null;
    const prevScrollHeight = msgBox ? msgBox.scrollHeight : 0, prevScrollTop = msgBox ? msgBox.scrollTop : 0;
    state.archiveLoading = true;
    if (btn) { btn.disabled = true; btn.textContent = "正在加载归档…"; }
    try {
      const qs = new URLSearchParams({ id: tid, limit: "40" });
      if (state.archiveNextBeforeId) qs.set("before_id", state.archiveNextBeforeId);
      const res = await apiGet(`/api/agent/thread/archive?${qs.toString()}`);
      const batch = Array.isArray(res.messages) ? res.messages : [];
      const existingIds = new Set(state.archivedMessages.map((m) => m.id).filter(Boolean));
      const fresh = batch.filter((m) => !m.id || !existingIds.has(m.id));
      if (fresh.length) state.archivedMessages = [...fresh, ...state.archivedMessages];
      state.archiveHasMore = Boolean(res.has_more);
      state.archiveNextBeforeId = String(res.next_before_id || "");
      state.followBottom = false;
      state.renderedMessages = allTimelineMessages();
      if (inner && fresh.length) {
        const markersByAfter = buildMarkersMap();
        const freshHtml = fresh.map((m) => renderMessageWithMarkers(m, markersByAfter, "")).join("");
        const loadWrap = $(".chat-archive-load-wrap", inner);
        if (loadWrap) loadWrap.insertAdjacentHTML("afterend", freshHtml);
        else inner.insertAdjacentHTML("afterbegin", freshHtml);
        if (msgBox) msgBox.scrollTop = Math.max(0, prevScrollTop + (msgBox.scrollHeight - prevScrollHeight));
      } else if (!inner) renderMessages();
      if (!batch.length) notifyToast("已加载全部历史归档");
    } catch (e) { notifyToast(`加载归档失败：${e.message}`); }
    finally {
      state.archiveLoading = false;
      const loadWrap = msgBox && $(".chat-archive-load-wrap", msgBox);
      if (loadWrap) {
        if (!state.archiveHasMore) loadWrap.remove();
        else {
          const rem = Math.max(0, Number((state.contextMeta && state.contextMeta.archived_count) || 0) - state.archivedMessages.length);
          const b = $("#chat-load-archive-btn", loadWrap);
          if (b) { b.disabled = false; b.textContent = `加载更早归档记录${rem > 0 ? `（还有 ${rem} 条）` : ""}`; }
        }
      }
      renderNavRail();
      updateJumpBottomButton();
    }
  }

  async function compactCurrentContext({ force = false } = {}) {
    if (isViewingLegacy()) return notifyToast("请先返回唯一主对话后再整理上下文");
    if (state.streaming) return notifyToast("当前正在生成回复，请等待本轮完成后再整理上下文");
    if (state.compacting) return;
    state.compacting = true;
    renderHeaderBadges();
    renderContextMeter();
    try {
      const res = await apiPost("/api/agent/compact", { thread_id: MAIN_THREAD_ID, reason: "manual", force: Boolean(force) });
      if (res.context_meta) state.contextMeta = res.context_meta;
      if (res.thread && Array.isArray(res.thread.messages)) {
        state.messages = res.thread.messages;
        const archCount = Number(res.thread.archived_count || (res.context_meta && res.context_meta.archived_count) || 0);
        if (archCount > state.archivedMessages.length) state.archiveHasMore = true;
      }
      notifyToast(res.message || "已整理上下文，开启新窗口");
      renderAllChat();
      if (state.archiveDrawerOpen) loadThreads().catch(() => {});
    } catch (e) { notifyToast(`整理上下文失败：${e.message}`); }
    finally { state.compacting = false; renderHeaderBadges(); renderContextMeter(); }
  }

  async function refreshMainThreadSilently() {
    if (isViewingLegacy() || state.streaming) return;
    const myNav = state.navSeq, thread = await apiGet("/api/agent/main");
    if (myNav !== state.navSeq || isViewingLegacy() || state.streaming) return;
    const nextMsgs = thread.messages || [];
    const prevLast = state.messages.length ? String(state.messages[state.messages.length - 1].id || "") : "";
    const nextLast = nextMsgs.length ? String(nextMsgs[nextMsgs.length - 1].id || "") : "";
    if (nextMsgs.length !== state.messages.length || nextLast !== prevLast) {
      state.messages = nextMsgs;
      if (thread.context_meta) state.contextMeta = thread.context_meta;
      syncSubagentCardsFromList();
      renderMessages();
    }
  }

  async function startNewMainChat({ carrySummary = true } = {}) {
    if (state.streaming) return notifyToast("当前正在生成回复，请等待本轮完成后再开启新对话");
    if (state.newMainStarting) return;
    state.newMainStarting = true;
    renderContextMeter();
    try {
      const res = await apiPost("/api/agent/main/new", { thread_id: MAIN_THREAD_ID, carry_summary: Boolean(carrySummary) });
      if (res.thread) applyLoadedThread(res.thread);
      else await loadMainThread();
      notifyToast(res.message || "已开启新主对话");
      if (state.archiveDrawerOpen) loadThreads().catch(() => {});
    } catch (e) { notifyToast(`开启新主对话失败：${e.message}`); }
    finally { state.newMainStarting = false; renderContextMeter(); }
  }

  async function loadMemoryData() {
    state.memoryLoading = true;
    renderMemoryPanel();
    try { state.memoryData = await apiGet("/api/memory"); state.memoryDraftText = null; }
    catch (e) { notifyToast(`加载记忆失败：${e.message}`); }
    finally { state.memoryLoading = false; renderMemoryPanel(); }
  }

  function openDrawer(which) {
    const prevSub = state.subagentsOpen;
    state.subagentsOpen = which === "subagents";
    state.archiveDrawerOpen = which === "archive";
    state.memoryOpen = which === "memory";
    if (prevSub && !state.subagentsOpen) detachSubagentStream();
    renderSubagentsPanel();
    renderArchiveDrawer();
    renderMemoryPanel();
    if (which === "subagents") Promise.all([loadSubagents({ force: true }).catch(() => {}), loadA2ASessions().catch(() => {})]).then(() => renderSubagentsPanel());
    else if (which === "archive") loadThreads().catch(() => {});
    else if (which === "memory") loadMemoryData();
  }

  /* ---------------- Photo Scaling (1600px JPEG 0.75) ---------------- */
  function compressImageFile(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(new Error("读取图片失败"));
      reader.onload = () => {
        const img = new Image();
        img.onerror = () => reject(new Error("解析图片失败"));
        img.onload = () => {
          let { width, height } = img;
          const longest = Math.max(width, height);
          if (longest > 1600) { const r = 1600 / longest; width = Math.round(width * r); height = Math.round(height * r); }
          const cv = document.createElement("canvas");
          cv.width = width; cv.height = height;
          cv.getContext("2d").drawImage(img, 0, 0, width, height);
          const dataUrl = cv.toDataURL("image/jpeg", 0.75);
          resolve({ id: `p_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`, dataUrl, mime: "image/jpeg", base64: dataUrl.split(",")[1] || "" });
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  async function addImageFiles(fileList) {
    const files = Array.from(fileList || []).filter((f) => f && f.type && f.type.startsWith("image/"));
    if (!files.length) return;
    for (const f of files) {
      if (state.pendingPhotos.length >= 4) { notifyToast("单条消息最多附带 4 张照片"); break; }
      try { state.pendingPhotos.push(await compressImageFile(f)); } catch (e) { notifyToast(e.message); }
    }
    renderPendingPhotos();
  }

  /* ---------------- Main Page Mount & Controls ---------------- */
  function mountMainPage(el) {
    state.mainHost = el;
    if (state.mainMounted && $("#chat-workspace", el)) return;
    el.innerHTML = `<div class="chat-workspace" id="chat-workspace"><section class="chat-main">
      <header class="chat-main-head">
        <div class="chat-head-title-wrap"><span class="chat-live-dot" id="chat-head-live-dot" hidden></span><span class="chat-head-title" id="chat-thread-heading">${esc(MAIN_THREAD_TITLE)}</span><span class="chat-epoch-badge" id="chat-epoch-badge" hidden></span><button type="button" class="btn btn-tinted btn-sm" id="chat-back-main-btn" hidden>返回主对话</button></div>
        <div class="chat-main-actions">
          <button type="button" class="chat-subagents-btn chat-compact-btn" id="chat-compact-btn" title="提炼滚动摘要并开启干净新窗口（/compact）">${icon("repeat")}<span>整理上下文</span></button>
          <button type="button" class="chat-subagents-btn" id="chat-subagents-btn" title="后台子 Agent 长程任务">${icon("layers")}<span>后台任务</span></button>
          <button type="button" class="chat-subagents-btn chat-archive-btn" id="chat-archive-drawer-btn" title="查看主会话状态与旧多会话历史归档">${icon("clock")}<span>历史归档</span></button>
        </div>
      </header>
      <div class="chat-legacy-banner" id="chat-legacy-banner" hidden><span>正在只读回看旧历史对话，新提问请返回唯一主对话</span><button type="button" class="btn btn-tinted btn-sm" data-back-to-main>返回主对话</button></div>
      <div class="chat-messages-wrap"><div class="chat-messages" id="chat-messages" aria-live="polite"></div><button type="button" class="chat-jump-bottom" id="chat-jump-bottom" hidden>${icon("arrowDown")}<span>回到最新</span></button><nav class="chat-nav-rail" id="chat-nav-rail" aria-label="对话跳转导航" hidden></nav></div>
      <button type="button" class="chat-quote-popover" id="chat-quote-popover" hidden>${icon("quote")}<span>引用回复</span></button>
      <div class="chat-dock">
        <div class="chat-legacy-readonly-bar" id="chat-legacy-readonly-bar" hidden><span>历史多会话仅支持只读回看，回到唯一主对话即可继续连续交流。</span><button type="button" class="btn btn-filled btn-sm" data-back-to-main>回到主对话</button></div>
        <div class="chat-running-bar" id="chat-running-bar" hidden></div>
        <form class="chat-composer" id="chat-form">
          <div class="chat-slash-palette" id="chat-slash-palette" hidden></div><div class="chat-session-picker" id="chat-session-picker" hidden></div><div class="chat-task-dock" id="chat-task-dock" hidden></div>
          <div class="chat-queue-tray" id="chat-queue-tray" hidden></div><div class="chat-quote-tray" id="chat-quote-tray" hidden></div><div class="chat-photo-tray" id="chat-photo-tray" hidden></div>
          <div class="chat-input-area"><textarea id="chat-input" rows="1" placeholder="发消息，输入 / 呼出指令，或贴图…"></textarea></div>
          <div class="chat-composer-toolbar">
            <div class="chat-toolbar-left">
              <input type="file" id="chat-file-input" accept="image/*" multiple hidden />
              <button type="button" class="icon-btn chat-tool-btn chat-attach-btn" id="chat-attach-btn" title="上传/粘贴照片记营养" aria-label="添加照片">${icon("camera")}</button>
              <button type="button" class="icon-btn chat-tool-btn chat-mention-btn" id="chat-mention-btn" title="引用其他会话（@ Herdr / 对话）" aria-label="引用其他会话">@</button>
              <button type="button" class="icon-btn chat-tool-btn chat-slash-btn" id="chat-slash-btn" title="快捷指令（/）" aria-label="快捷指令">/</button>
              <button type="button" class="icon-btn chat-tool-btn chat-subagent-launch-btn" id="chat-spawn-subagent-btn" title="派发给后台子 Agent（不阻塞主会话）" aria-label="派发后台子 Agent">${icon("layers")}</button>
              <button type="button" class="chat-perm-pill" id="chat-perm-toggle"></button>
            </div>
            <div class="chat-toolbar-right">
              <div class="chat-harness-pills" id="chat-harness-pills" role="radiogroup" aria-label="本地 Harness"></div>
              <select class="chat-select chat-model-pill" id="chat-model-select" aria-label="选择模型"></select>
              <select class="chat-select is-compact" id="chat-effort-select" aria-label="思考档位" hidden></select>
              <button type="button" class="btn btn-danger btn-sm chat-stop-btn" id="chat-stop-btn" hidden>${icon("stop", "icon-inline")}停止</button>
              <button type="submit" class="btn btn-filled btn-sm chat-send-btn" id="chat-send-btn">发送</button>
            </div>
          </div>
        </form>
        <div class="chat-context-bar" id="chat-context-meter" hidden></div>
      </div>
      <div class="chat-subagents-panel" id="chat-subagents-panel" hidden></div><div class="chat-archive-panel" id="chat-archive-panel" hidden></div><div class="chat-memory-panel" id="chat-memory-panel" hidden></div>
    </section></div>`;
    bindMainEvents(el);
    state.mainMounted = true;
    renderHeaderBadges();
    renderModelSelect();
    Promise.all([loadConfig(false).catch(() => {}), loadMainThread().catch(() => {}), loadSubagents().catch(() => {})]);
  }

  function currentThreadTitle() {
    if (!isViewingLegacy()) return MAIN_THREAD_TITLE;
    if (state.threadTitle && state.threadTitle !== MAIN_THREAD_TITLE) return `归档只读 · ${state.threadTitle}`;
    const hit = state.threads.find((t) => t.id === state.threadId);
    return hit && hit.title ? `归档只读 · ${hit.title}` : "归档只读";
  }

  function renderModelSelect() {
    if (!state.mainHost) return;
    const harnesses = (state.config && state.config.harnesses) || [
      { id: "agy", name: "Antigravity", short_name: "agy", available: true, enabled: true, models: [] },
      { id: "claude", name: "Claude Code", short_name: "claude", available: true, enabled: true, models: [] },
      { id: "codex", name: "Codex", short_name: "codex", available: true, enabled: true, models: [] },
    ];
    const sig = `${state.harness}|${state.model}|${state.effort}|${harnesses.map((h) => `${h.id}:${h.available}:${h.enabled}:${(h.models || []).length}:${(h.effort_options || []).length}`).join(",")}`;
    if (sig === state.lastModelSelectSig) return;
    state.lastModelSelectSig = sig;
    const curH = harnesses.find((h) => h.id === state.harness) || harnesses[0];
    const pills = $("#chat-harness-pills", state.mainHost), modelSel = $("#chat-model-select", state.mainHost), effortSel = $("#chat-effort-select", state.mainHost);
    if (pills) {
      pills.innerHTML = harnesses.map((h) => {
        const active = h.id === state.harness, disabled = !h.available || h.enabled === false;
        const dotTone = h.available ? (h.enabled === false ? "gray" : "green") : "red";
        return `<button type="button" class="chat-pill${active ? " is-active" : ""}" role="radio" aria-checked="${active}" data-chat-harness="${esc(h.id)}"${disabled ? " disabled" : ""} title="${esc(h.version || h.id)}"><i class="dot tone-${dotTone}"></i>${esc(h.short_name || h.id)}</button>`;
      }).join("");
    }
    if (modelSel && curH) {
      const models = curH.models || [], curModel = state.model || "";
      const hasCurrent = !curModel || models.some((m) => m.id === curModel);
      modelSel.innerHTML = [
        `<option value=""${!curModel ? " selected" : ""}>默认模型</option>`,
        ...(!hasCurrent ? [`<option value="${esc(curModel)}" selected>${esc(curModel)}</option>`] : []),
        ...models.map((m) => `<option value="${esc(m.id)}"${m.id === curModel ? " selected" : ""}>${esc(m.name || m.id)}</option>`),
      ].join("");
    }
    if (effortSel && curH) {
      const efforts = curH.effort_options || [""], agyBaked = state.harness === "agy" && /-(low|medium|high|xhigh|max)$/i.test(state.model || "");
      effortSel.hidden = efforts.length <= 1 || agyBaked;
      if (!effortSel.hidden) effortSel.innerHTML = efforts.map((opt) => `<option value="${esc(opt)}"${opt === (state.effort || "") ? " selected" : ""}>${esc(opt ? opt.toUpperCase() : "默认档位")}</option>`).join("");
    }
  }

  function renderHeaderBadges() {
    if (!state.mainHost) return;
    const legacy = isViewingLegacy(), el = state.mainHost;
    const heading = $("#chat-thread-heading", el), epochBadge = $("#chat-epoch-badge", el), liveDot = $("#chat-head-live-dot", el);
    const permBtn = $("#chat-perm-toggle", el), compactBtn = $("#chat-compact-btn", el), archiveBtn = $("#chat-archive-drawer-btn", el);
    const sendBtn = $("#chat-send-btn", el), stopBtn = $("#chat-stop-btn", el), input = $("#chat-input", el), subBtn = $("#chat-subagents-btn", el);
    if (heading) heading.textContent = currentThreadTitle();
    if (liveDot) liveDot.hidden = !state.streaming;
    if (epochBadge) {
      const ep = Number((state.contextMeta && state.contextMeta.epoch) || 1), show = !legacy && (ep > 1 || state.messages.length > 0);
      epochBadge.hidden = !show;
      if (show) epochBadge.textContent = `窗口 #${ep}`;
    }
    ["#chat-back-main-btn", "#chat-legacy-banner", "#chat-legacy-readonly-bar"].forEach((s) => { const n = $(s, el); if (n) n.hidden = !legacy; });
    const formEl = $("#chat-form", el); if (formEl) formEl.hidden = legacy;
    if (permBtn) {
      const isW = state.permissionMode === "workspace_write";
      permBtn.textContent = isW ? "可修改" : "只读";
      permBtn.title = isW ? "当前允许写入工作区，点击切回严格只读" : "当前严格只读，点击允许写入工作区";
      permBtn.classList.toggle("is-write", isW);
    }
    if (compactBtn) {
      compactBtn.hidden = legacy;
      compactBtn.disabled = state.streaming || state.compacting;
      compactBtn.innerHTML = state.compacting ? '<span class="spinner is-xs" aria-hidden="true"></span><span>整理中…</span>' : `${icon("repeat")}<span>整理上下文</span>`;
    }
    if (archiveBtn) {
      const cnt = legacyThreadsList().length;
      archiveBtn.innerHTML = `${icon("clock")}<span>历史归档${cnt ? ` (${cnt})` : ""}</span>`;
    }
    if (stopBtn) stopBtn.hidden = !state.streaming;
    if (sendBtn) {
      sendBtn.textContent = state.streaming ? "排队" : "发送";
      sendBtn.title = state.streaming ? "当前会话执行中，点击加入待发送队列" : "发送消息（Enter）";
    }
    if (input) input.placeholder = state.streaming ? "执行中可继续输入，回车排队…" : "发消息，输入 / 呼出指令，或贴图…";
    if (subBtn) {
      const r = state.subagentsRunningCount;
      subBtn.classList.toggle("has-running", r > 0);
      subBtn.innerHTML = r > 0 ? `<span class="chat-live-dot"></span><span>后台 ${r} 运行中</span>` : `${icon("layers")}<span>后台${state.subagents.length ? ` (${state.subagents.length})` : ""}</span>`;
    }
  }

  /* ---------------- Running bar, Trays & Context Meter ---------------- */
  function deriveRunningPhase() {
    const last = state.messages[state.messages.length - 1];
    if (last && last.role === "assistant" && last.pending) {
      const running = [...(last.steps || [])].reverse().find((s) => s.state === "running");
      if (running) {
        const lbl = String(running.label || "");
        if (/读|看|查|read|grep|glob|search|list/i.test(lbl)) return "正在查阅数据与文件…";
        if (/写|改|edit|write|update|patch/i.test(lbl)) return "正在更新文件…";
        if (/命令|运行|bash|shell|exec|python|test/i.test(lbl)) return "正在运行命令…";
        if (/网页|联网|web|fetch|http/i.test(lbl)) return "正在检索信息…";
        return `正在${lbl}…`;
      }
      if (String(last.content || "").trim()) return "正在回复…";
      if (String(last.thinking || "").trim()) return "正在思考…";
    }
    return state.statusText || "正在思考…";
  }

  function renderRunningBar() {
    if (!state.mainHost) return;
    const bar = $("#chat-running-bar", state.mainHost);
    if (!bar) return;
    if (state.streaming) {
      const last = state.messages[state.messages.length - 1];
      const elapsed = state.runStartedAt ? Date.now() - state.runStartedAt : 0;
      const outChars = last && last.role === "assistant" ? String(last.content || "").length : 0;
      const stepCount = last && last.role === "assistant" ? (last.steps || []).length : 0;
      const meta = [stepCount > 0 ? `${stepCount} 步` : "", outChars >= 40 ? `~${formatTokensCompact(Math.round(outChars / 2.2))} tok` : ""].filter(Boolean).join(" · ");
      const phase = deriveRunningPhase(), clock = formatClockDuration(elapsed);
      bar.hidden = false;
      if (bar.dataset.mode === "working") {
        const pEl = $("#chat-run-phase", bar), mEl = $("#chat-run-meta", bar), cEl = $("#chat-run-clock", bar);
        if (pEl) pEl.textContent = phase;
        if (mEl) { mEl.textContent = meta; mEl.hidden = !meta; }
        if (cEl) cEl.textContent = clock;
        return;
      }
      bar.dataset.mode = "working";
      bar.className = "chat-running-bar is-working";
      bar.innerHTML = `<div class="chat-running-left"><span class="chat-breath-dot" aria-hidden="true"></span><span class="chat-shimmer" id="chat-run-phase">${esc(phase)}</span></div><div class="chat-running-right"><span class="chat-running-meta" id="chat-run-meta"${meta ? "" : " hidden"}>${esc(meta)}</span><span class="chat-run-clock num" id="chat-run-clock">${esc(clock)}</span></div>`;
      return;
    }
    if (state.doneFlash) {
      const dur = formatShortDuration(state.doneFlash.durationMs);
      bar.hidden = false;
      bar.className = `chat-running-bar is-done${state.doneFlash.fading ? " is-fading" : ""}`;
      if (bar.dataset.mode !== "done") {
        bar.dataset.mode = "done";
        bar.innerHTML = `<div class="chat-running-left">${icon("check", "icon-inline text-green")}<span>已完成${dur ? ` · ${esc(dur)}` : ""}</span></div>`;
      }
      return;
    }
    bar.hidden = true;
    bar.dataset.mode = "";
    bar.innerHTML = "";
  }

  function filteredSlashCommands() {
    const q = (state.slashQuery || "").trim().toLowerCase();
    return q ? SLASH_COMMANDS.filter((c) => c.cmd.toLowerCase().includes(q) || c.label.toLowerCase().includes(q) || c.desc.toLowerCase().includes(q)) : SLASH_COMMANDS;
  }

  function renderSlashPalette() {
    const items = state.slashOpen ? filteredSlashCommands() : [];
    if (state.slashIdx >= items.length) state.slashIdx = 0;
    renderSlot("#chat-slash-palette", items.length > 0, () => `
      <div class="chat-slash-head"><span>快捷指令</span><span class="chat-slash-hint">↑↓ 选择 · Enter 确认 · Esc 关闭</span></div>
      <div class="chat-slash-list">${items.map((item, i) => `<button type="button" class="chat-slash-item${i === state.slashIdx ? " is-active" : ""}" data-slash-cmd="${esc(item.cmd)}"><span class="chat-slash-cmd">${esc(item.cmd)}</span><span class="chat-slash-label">${esc(item.label)}</span><span class="chat-slash-desc">${esc(item.desc)}</span></button>`).join("")}</div>`);
  }

  function executeSlashCommand(cmdName) {
    const item = SLASH_COMMANDS.find((c) => c.cmd === cmdName);
    state.slashOpen = false; state.slashQuery = ""; state.slashIdx = 0;
    renderSlashPalette();
    if (!item) return;
    const input = $("#chat-input", state.mainHost);
    const clearInp = () => { if (input) { input.value = ""; autoResizeInput(input); } };
    if (item.action === "compact") { clearInp(); return compactCurrentContext(); }
    if (item.action === "new_main") { clearInp(); return startNewMainChat({ carrySummary: true }); }
    if (item.action === "memory") { clearInp(); return openDrawer("memory"); }
    if (item.action === "subagent") { clearInp(); state.selectedSubagentId = state.selectedSubagentDetail = state.selectedPeerSession = null; return openDrawer("subagents"); }
    if (item.fill && input) { input.value = item.fill; autoResizeInput(input); input.focus(); }
    else if (item.send) { clearInp(); sendPrompt(item.send); }
  }

  function renderTaskDock({ force = false } = {}) {
    if (!state.mainHost) return;
    const dock = $("#chat-task-dock", state.mainHost);
    if (!dock || (!force && document.activeElement && dock.contains(document.activeElement))) return;
    const active = isViewingLegacy() ? [] : (state.subagents || []).filter((s) => ["queued", "running", "input_required"].includes(s.status));
    renderSlot("#chat-task-dock", active.length > 0, () => {
      const needsYou = active.filter((s) => s.status === "input_required"), running = active.filter((s) => s.status !== "input_required");
      const headline = needsYou.length ? `需要你回复 · ${needsYou.length}${running.length ? ` · 进行中 ${running.length}` : ""}` : `后台进行中 · ${running.length} 项`;
      return `<div class="chat-task-dock-head"><span class="chat-task-dock-title">${esc(headline)}</span><button type="button" class="btn btn-plain btn-sm" id="chat-task-dock-all">全部任务</button></div>
        <div class="chat-task-dock-list">${[...needsYou, ...running].slice(0, 3).map((s) => {
          const isWait = s.status === "input_required", answering = state.taskDockAnsweringId === s.id;
          return `<div class="chat-task-dock-row${isWait ? " is-waiting" : ""}">
            <div class="chat-task-dock-main">
              <span class="chat-task-dock-dot${isWait ? " is-waiting" : ""}"></span>
              <div class="chat-task-dock-text"><div class="chat-task-dock-name">${esc(s.title || "后台任务")}</div><div class="chat-task-dock-sub">${esc(isWait ? (s.pending_question || "等待你的补充输入") : (s.status_text || "正在后台执行…"))}</div></div>
              <div class="chat-task-dock-actions">${isWait ? `<button type="button" class="btn btn-filled btn-sm" data-dock-toggle-answer="${esc(s.id)}">${answering ? "收起" : "答复"}</button>` : ""}<button type="button" class="btn btn-tinted btn-sm" data-open-subagent="${esc(s.id)}">详情</button></div>
            </div>
            ${isWait && answering ? `<div class="chat-task-dock-reply"><input type="text" class="chat-task-dock-input" id="dock-ans-${esc(s.id)}" data-dock-input-id="${esc(s.id)}" value="${esc((state.taskDockDrafts && state.taskDockDrafts[s.id]) || "")}" placeholder="输入回答以恢复该后台任务…" /><button type="button" class="btn btn-filled btn-sm" data-dock-answer-submit="${esc(s.id)}" data-a2a-task-id="${esc(s.a2a_task_id || "")}">提交</button></div>` : ""}
          </div>`;
        }).join("")}</div>`;
    });
  }

  function renderQueueTray() {
    const total = state.queuedMessages.length;
    if (!total) state.queueExpanded = false;
    renderSlot("#chat-queue-tray", total > 0, () => {
      const fold = total > QUEUE_FOLD_OVER && !state.queueExpanded;
      const shown = fold ? state.queuedMessages.slice(0, QUEUE_FOLDED_ROWS) : state.queuedMessages;
      const hiddenCount = total - shown.length;
      return `<div class="chat-queue-head"><span>待发送队列 · ${total} 条（当前回复结束后自动发送）</span>${total > QUEUE_FOLD_OVER ? `<button type="button" class="chat-queue-more-btn" data-queue-toggle-more>${state.queueExpanded ? "收起" : `展开全部 (${total})`}</button>` : ""}</div>
        ${shown.map((q) => `<div class="chat-queue-item" data-queue-id="${esc(q.id)}"><span class="chat-queue-dot" aria-hidden="true"></span><span class="chat-queue-text">${q.quote ? "❝ " : ""}${q.images_count ? "🖼 " : ""}${esc(q.prompt || "引用回复")}</span><span class="chat-queue-actions">${q.images_count ? `<button type="button" class="btn btn-plain btn-sm chat-queue-icon-btn" disabled title="含图片的排队消息暂不支持撤回编辑，请先取消后重发" aria-label="含图片暂不支持撤回编辑">${icon("pencil")}</button>` : `<button type="button" class="btn btn-plain btn-sm chat-queue-icon-btn" data-queue-edit="${esc(q.id)}" title="撤回到输入框编辑" aria-label="撤回到输入框编辑">${icon("pencil")}</button>`}<button type="button" class="btn btn-tinted btn-sm" data-queue-steer="${esc(q.id)}" title="打断当前生成并立即发送此条">插队</button><button type="button" class="btn btn-plain btn-sm" data-queue-cancel="${esc(q.id)}" aria-label="取消排队">×</button></span></div>`).join("")}
        ${hiddenCount > 0 ? `<button type="button" class="chat-queue-overflow" data-queue-toggle-more>还有 ${hiddenCount} 条待发送…</button>` : ""}`;
    });
  }

  const quoteSourceLabel = (q) => (!q ? "" : q.role === "user" ? "引用我的消息" : q.role === "subagent" ? `引用子任务「${q.source_title || "后台任务"}」` : q.role === "session" ? `引用会话「${q.source_title || q.session_id || "A2A 会话"}」` : "引用助手回复");
  const renderSessionPicker = () => renderSlot("#chat-session-picker", state.sessionPickerOpen, () => {
    const list = state.a2aSessions || [];
    return `<div class="chat-session-picker-head"><span>选择要引用的会话（A2A · 支持读取与协作）</span><button type="button" class="btn btn-plain btn-sm" id="chat-session-picker-close">关闭</button></div>
      ${list.length ? `<div class="chat-session-picker-list">${list.slice(0, 8).map((s) => `<button type="button" class="chat-session-picker-item" data-pick-session="${esc(s.session_id)}"><span class="chat-session-picker-tag">${s.kind === "herdr" ? "Herdr" : "对话"}</span><span class="chat-session-picker-title">${esc(s.title || s.session_id)}</span><span class="chat-session-picker-meta">${esc(s.harness || "")} · ${esc(s.state || "")}</span></button>`).join("")}</div>` : '<p class="chat-sidebar-empty" style="margin:6px 4px">暂无可引用的其他会话（可先在 Herdr 打开终端 Agent 或新建历史对话）</p>'}`;
  });
  const renderQuoteTray = () => renderSlot("#chat-quote-tray", Boolean(state.activeQuote && state.activeQuote.text), () => `
    <div class="chat-quote-tray-body"><span class="chat-quote-tray-label">${esc(quoteSourceLabel(state.activeQuote))}</span><span class="chat-quote-tray-text">${esc(state.activeQuote.text)}</span></div>
    <button type="button" class="icon-btn" id="chat-quote-clear" aria-label="取消引用" title="取消引用">${icon("close")}</button>`);
  const renderPendingPhotos = () => renderSlot("#chat-photo-tray", state.pendingPhotos.length > 0, () =>
    state.pendingPhotos.map((p) => `<div class="chat-photo-chip"><img src="${esc(p.dataUrl)}" alt="待上传照片" /><button type="button" class="chat-photo-rm" data-rm-photo="${esc(p.id)}" aria-label="移除照片">×</button></div>`).join(""));

  function computeSessionStats() {
    let turns = 0, inTok = 0, outTok = 0, thinkTok = 0, durSum = 0, durCnt = 0, lastModel = state.model || "";
    for (const m of state.messages) {
      if (m.role === "user") turns += 1;
      else if (m.role === "assistant") {
        if (m.model) lastModel = m.model;
        const u = m.usage || {};
        inTok += Number(u.input_tokens || 0); outTok += Number(u.output_tokens || 0); thinkTok += Number(u.thinking_tokens || 0);
        if (Number(m.duration_ms || 0) > 0) { durSum += Number(m.duration_ms); durCnt += 1; }
      }
    }
    const totalTok = inTok + outTok + thinkTok;
    const limit = Number((state.contextMeta && state.contextMeta.context_limit) || 400000);
    return { turns, totalTok, sharePct: totalTok > 0 ? Math.min(100, (totalTok / Math.max(1, limit)) * 100) : 0, avgDurMs: durCnt ? durSum / durCnt : 0, modelLabel: friendlyModelName(state.harness, lastModel) || "默认模型" };
  }

  function renderContextMeter() {
    const stats = computeSessionStats(), meta = state.contextMeta || {};
    const epochNum = Number(meta.epoch || 1), epochTurns = Number(meta.epoch_turns || 0);
    const usagePct = Number(meta.usage_pct != null ? meta.usage_pct : stats.sharePct), watermarkPct = Number(meta.watermark_pct || 75);
    const archivedCnt = Number(meta.archived_count || 0), compactionsCnt = Number(meta.compactions_count || 0);
    const intents = Array.isArray(meta.last_injected_intent_labels) ? meta.last_injected_intent_labels : [];
    const rolling = String(meta.rolling_summary || "").trim();
    const show = !isViewingLegacy() && Boolean(stats.turns || stats.totalTok || epochNum > 1 || rolling || archivedCnt > 0);
    renderSlot("#chat-context-meter", show, () => {
      const warn = usagePct >= watermarkPct * 0.85, barPct = Math.max(usagePct > 0 ? 4 : 0, Math.min(100, (usagePct / Math.max(1, watermarkPct)) * 100));
      const meterLabel = `窗口 #${epochNum} · 水位 ${usagePct.toFixed(1)}%${stats.totalTok > 0 ? ` · ${formatTokensCompact(stats.totalTok)} tok` : ""}`;
      const popover = state.insightsOpen ? `
        <div class="chat-insights-popover" id="chat-insights-popover">
          <div class="chat-insights-head"><strong>主会话上下文</strong><button type="button" class="icon-btn" id="chat-insights-close" aria-label="关闭统计">${icon("close")}</button></div>
          <dl class="chat-insights-grid">
            <div><dt>当前窗口</dt><dd class="num">第 ${epochNum} 窗口 · ${epochTurns} 轮</dd></div>
            <div><dt>估算水位</dt><dd class="num">${usagePct.toFixed(1)}% / 自动线 ${watermarkPct}%</dd></div>
            <div><dt>引擎 / 模型</dt><dd>${esc(state.harness)} · ${esc(stats.modelLabel)}</dd></div>
            <div><dt>历史归档</dt><dd class="num">${archivedCnt} 条${compactionsCnt > 0 ? ` · 整理 ${compactionsCnt} 次` : ""}</dd></div>
            <div><dt>累计 Token</dt><dd class="num">${stats.totalTok > 0 ? formatTokensCompact(stats.totalTok) : "—"}</dd></div>
            <div><dt>平均响应</dt><dd class="num">${stats.avgDurMs > 0 ? formatShortDuration(stats.avgDurMs) : "—"}</dd></div>
          </dl>
          <div class="chat-insights-intents"><span class="chat-insights-sub-label">最近按需挂载意图</span><div class="chat-intent-tags">${intents.length ? intents.map((l) => `<span class="chat-intent-tag">${esc(l)}</span>`).join("") : '<span class="chat-intent-tag is-idle">日常对话（零额外协议）</span>'}</div></div>
          <div class="chat-insights-summary">
            <button type="button" class="chat-insights-summary-toggle" id="chat-summary-toggle" aria-expanded="${state.rollingSummaryOpen}"><span>滚动记忆摘要${rolling ? "" : "（暂无）"}</span><span class="chat-insights-summary-chev">${icon("chevron")}</span></button>
            ${state.rollingSummaryOpen ? `<div class="chat-insights-summary-body">${rolling ? esc(rolling).replace(/\n/g, "<br>") : "达到自动水位、长时静默或点击整理上下文后，将在这里沉淀脱敏滚动记忆摘要。"}</div>` : ""}
          </div>
          <div class="chat-insights-foot">
            <button type="button" class="btn btn-plain btn-sm" id="chat-insights-memory-btn">长期记忆</button>
            <button type="button" class="btn btn-plain btn-sm" id="chat-insights-new-btn"${state.streaming || state.newMainStarting ? " disabled" : ""}>${state.newMainStarting ? "开启中…" : "新开主对话"}</button>
            <button type="button" class="btn btn-tinted btn-sm" id="chat-insights-compact-btn"${state.streaming || state.compacting ? " disabled" : ""}>${state.compacting ? "正在整理…" : "整理上下文"}</button>
          </div>
        </div>` : "";
      return `<span class="chat-context-hint">Enter 发送 · Shift+Enter 换行 · /compact 整理上下文</span><div class="chat-context-right"><button type="button" class="chat-context-btn${warn ? " is-warn" : ""}" id="chat-context-btn" aria-expanded="${state.insightsOpen}" title="查看窗口水位、滚动摘要与按需挂载意图"><span class="chat-ctx-bar" aria-hidden="true"><i style="width:${barPct.toFixed(1)}%"></i></span><span class="num">${esc(meterLabel)}</span></button>${popover}</div>`;
    });
  }

  function renderNavRail() {
    const timeline = state.renderedMessages || state.messages, turns = [];
    timeline.forEach((m) => { if (m.role === "user") turns.push({ uid: msgUid(m), preview: String(m.content || "").replace(/\s+/g, " ").trim().slice(0, 42) || "照片/引用消息" }); });
    renderSlot("#chat-nav-rail", turns.length >= NAV_RAIL_MIN_INPUTS, () =>
      turns.map((u, i) => `<button type="button" class="chat-nav-tick" data-jump-msg="${esc(u.uid)}" title="${esc(`${i + 1}. ${u.preview}`)}" aria-label="${esc(`跳到第 ${i + 1} 条提问：${u.preview}`)}"><span class="chat-nav-tick-bar"></span></button>`).join(""));
  }

  function updateJumpBottomButton() {
    if (!state.mainHost) return;
    const btn = $("#chat-jump-bottom", state.mainHost);
    if (btn) btn.hidden = state.followBottom || state.messages.length === 0;
  }

  /* ---------------- Messages, WorkSteps, Cards & Single-Node Patching ---------------- */
  function summarizeWorkSteps(steps) {
    let r = 0, e = 0, c = 0, q = 0, o = 0;
    for (const s of steps || []) {
      const l = String(s.label || "");
      if (/读|查看|read|cat|view/i.test(l)) r++;
      else if (/写|改|编辑|edit|write|patch/i.test(l)) e++;
      else if (/命令|运行|执行|bash|shell|exec|python|test|curl/i.test(l)) c++;
      else if (/搜|查|检索|grep|glob|search|fetch|web|catalog|food/i.test(l)) q++;
      else o++;
    }
    return [r && `查阅 ${r} 个文件`, q && `检索 ${q} 次`, e && `更新 ${e} 处`, c && `运行 ${c} 条命令`, o && `${o} 项操作`].filter(Boolean).join("、");
  }

  function stepsHtml(m) {
    const steps = m.steps || [], thinking = String(m.thinking || "").trim();
    const thinkTok = Number((m.usage && m.usage.thinking_tokens) || 0);
    if (!m.pending && !steps.length && !thinking && !thinkTok) return "";
    const workKey = msgUid(m), isOpen = m.pending ? (steps.length > 0 || Boolean(thinking) || state.openWorkKeys.has(workKey)) : state.openWorkKeys.has(workKey);
    const dur = formatShortDuration(m.duration_ms), stepSum = summarizeWorkSteps(steps);
    const running = [...steps].reverse().find((s) => s.state === "running");
    const headline = m.pending ? (running ? `正在${running.label}…` : (steps.length ? `${stepSum}…` : "正在思考…"))
      : `${stepSum || "已思考"}${dur ? ` · ${dur}` : ""}${thinkTok > 0 ? ` · 思考 ${formatTokensCompact(thinkTok)} tok` : ""}`;
    const thinkKey = `${workKey}:think`, thinkOpen = state.openThinkKeys.has(thinkKey);
    const thinkRow = thinking ? `<div class="p-think-row${thinkOpen ? " is-open" : ""}" data-toggle-think="${esc(thinkKey)}" data-msg-ref="${esc(workKey)}" role="button" tabindex="0" aria-expanded="${thinkOpen}"><span class="p-row-slot">${icon("sparkle")}</span><span class="p-think-text">${thinkOpen ? UI.inlineMd(thinking).replace(/\n/g, "<br>") : UI.inlineMd(thinking.replace(/\s+/g, " ").trim())}</span><span class="p-row-chev">${icon("chevron")}</span></div>` : "";
    const listHtml = steps.length ? `<div class="p-action-list">${steps.map((s) => {
      const mLab = /^([^:：]+)[:：]\s*(.+)$/.exec(String(s.label || "执行步骤").trim());
      const verb = mLab ? mLab[1].trim() : String(s.label || "执行步骤").trim(), subj = mLab ? mLab[2].trim() : "";
      const inP = String(s.input_preview || "").trim(), outP = String(s.output_preview || "").trim(), hasD = Boolean(inP || outP);
      const stEl = s.state === "running" ? '<span class="spinner is-xs" aria-hidden="true"></span>' : `<span class="step-dot tone-${s.state === "error" ? "red" : "green"}"></span>`;
      const head = `<span class="p-row-slot">${stEl}</span><span class="p-action-verb">${esc(verb)}</span>${subj ? `<span class="p-action-chip" title="${esc(subj)}">${esc(subj)}</span>` : ""}${s.duration_ms ? `<span class="step-dur num">${esc(formatShortDuration(s.duration_ms))}</span>` : ""}${hasD ? `<span class="p-row-chev">${icon("chevron")}</span>` : ""}`;
      return hasD ? `<details class="p-action-detail"><summary class="p-action-row is-clickable">${head}</summary><div class="chat-step-io">${inP ? `<div class="step-io-row"><span class="step-io-k">输入</span><code>${esc(inP)}</code></div>` : ""}${outP ? `<div class="step-io-row"><span class="step-io-k">输出</span><code>${esc(outP)}</code></div>` : ""}</div></details>` : `<div class="p-action-row">${head}</div>`;
    }).join("")}</div>` : "";
    const live = m.pending && !String(m.content || "").trim() ? `<div class="p-live-thinking"><span class="p-row-slot">${icon("sparkle")}</span><span class="chat-shimmer">${running ? "正在执行" : "正在思考"}</span><span class="p-dots" aria-hidden="true"><i></i><i></i><i></i></span></div>` : "";
    const hasBody = Boolean(thinkRow || listHtml || live);
    return `<div class="p-work-group${isOpen ? " is-open" : ""}${m.pending ? " is-live" : ""}"><button type="button" class="p-work-summary" data-toggle-work="${esc(workKey)}" aria-expanded="${isOpen}"${!hasBody ? " disabled" : ""}><span class="p-row-slot">${m.pending ? '<span class="spinner is-xs" aria-hidden="true"></span>' : icon("okCircle", "text-green")}</span><span class="p-work-title">${esc(headline)}</span>${hasBody ? `<span class="p-row-chev">${icon("chevron")}</span>` : ""}</button>${isOpen && hasBody ? `<div class="p-work-body">${thinkRow}${listHtml}${live}</div>` : ""}</div>`;
  }

  function cardsHtml(m) {
    const cards = m.cards || [], uid = esc(msgUid(m));
    if (!cards.length) return "";
    const kindMeta = { calories: { unit: "kcal", step: 50, name: "热量", icon: "flame", tone: "red" }, water: { unit: "ml", step: 50, name: "饮水", icon: "drop", tone: "teal" }, protein: { unit: "g", step: 5, name: "蛋白", icon: "flame", tone: "green" }, carbs: { unit: "g", step: 10, name: "碳水", icon: "fork", tone: "orange" } };
    return cards.map((card) => {
      if (card.type === "ask") {
        const opts = Array.isArray(card.options) ? card.options : [], picked = String(card.selected_option || "");
        return `<div class="intake-confirm-card ask-card p-choice-card${card.confirmed ? " is-done" : ""}" data-card-id="${esc(card.id)}">
          <div class="intake-card-head"><strong>${card.confirmed ? "✓ 已确认回复" : "需要你确认"}</strong>${picked ? `<span>已选：${esc(picked)}</span>` : ""}</div>
          <div class="ask-card-question">${esc(card.question || "")}</div>
          <div class="p-choice-list">${opts.map((opt, oi) => `<button type="button" class="p-choice-row${picked === opt ? " is-picked" : ""}" data-ask-pick="${uid}:${esc(card.id)}:${oi}"${card.confirmed ? " disabled" : ""}><span class="p-digit-hint">${oi + 1}</span><span class="p-radio-ring">${picked === opt ? '<span class="p-radio-dot"></span>' : ""}</span><span class="p-choice-label">${esc(opt)}</span></button>`).join("")}</div>
          ${card.allow_custom !== false && !card.confirmed ? `<form class="p-choice-custom" data-ask-custom="${uid}:${esc(card.id)}"><input type="text" name="custom_answer" placeholder="或者输入自定义回复…" autocomplete="off" /><button type="submit" class="btn btn-tinted btn-sm">发送</button></form>` : ""}
        </div>`;
      }
      if (card.type === "subagent") {
        const st = card.status || "queued", isLive = st === "queued" || st === "running", needsInput = st === "input_required";
        const body = needsInput ? (card.pending_question || card.summary || "该任务正在等待你的补充输入") : st === "completed" ? (card.summary || "已完成，点击查看完整报告") : (st === "failed" || st === "cancelled") ? (card.error || card.status_text || "已终止") : (card.status_text || card.goal || "正在后台独立执行…");
        const dur = card.duration_ms && card.duration_ms >= 1000 ? ` · ${(card.duration_ms / 1000).toFixed(1)}s` : "";
        return `<div class="subagent-card is-${esc(st)}" data-subagent-card="${esc(card.subagent_id || "")}">
          <div class="subagent-card-head"><div class="subagent-card-title">${isLive ? '<span class="spinner" aria-hidden="true"></span>' : icon("layers", "icon-inline")}<span>${esc(card.title || "后台子任务")}</span>${card.backend === "herdr" ? `<span class="subagent-backend-tag">Herdr${card.herdr_pane_id ? ` · ${esc(card.herdr_pane_id)}` : ""}</span>` : ""}</div><span class="subagent-badge st-${esc(st)}">${esc(SUBAGENT_STATUS_LABEL[st] || st)}${esc(dur)}</span></div>
          <p class="subagent-card-body">${esc(body)}</p>
          ${needsInput ? `<form class="subagent-answer-form" data-answer-subagent="${esc(card.subagent_id || "")}" data-answer-task="${esc(card.a2a_task_id || "")}"><input type="text" name="answer" placeholder="输入补充信息以继续任务…" autocomplete="off" /><button type="submit" class="btn btn-filled btn-sm">回复</button></form>` : ""}
          <div class="subagent-card-actions">
            <button type="button" class="btn btn-tinted btn-sm" data-open-subagent="${esc(card.subagent_id || "")}">查看详情</button>
            ${st === "completed" ? `<button type="button" class="btn btn-plain btn-sm" data-quote-subagent="${esc(card.subagent_id || "")}">${icon("quote", "icon-inline")}引用结论</button>` : ""}
            ${(isLive || needsInput) ? `<button type="button" class="btn btn-plain btn-sm" data-cancel-subagent="${esc(card.subagent_id || "")}">停止</button>` : ""}
          </div>
        </div>`;
      }
      if (card.type === "decision") {
        const dom = { body: "身体", investing: "投资", cashflow: "账单", general: "通用" }[card.domain] || "通用";
        const crit = (card.falsification_criteria || []).slice(0, 3);
        return `<div class="intake-confirm-card decision-confirm-card${card.confirmed ? " is-done" : ""}" data-card-id="${esc(card.id)}">
          <div class="intake-card-head"><strong>${card.confirmed ? "✓ 已记入决策账本" : `沉淀可证伪决策 · ${esc(dom)}`}</strong>${card.review_date ? `<span>复盘日 ${esc(card.review_date)}</span>` : ""}</div>
          <div class="decision-card-title">${esc(card.title || "决策记录")}</div>
          <p class="decision-card-body">${esc(card.decision || "")}</p>
          ${card.rationale ? `<p class="decision-card-meta">依据：${esc(card.rationale)}</p>` : ""}
          ${crit.length ? `<ul class="decision-card-crit">${crit.map((c) => `<li>证伪条件：${esc(c)}</li>`).join("")}</ul>` : ""}
          ${card.confirmed ? "" : `<button type="button" class="btn btn-filled btn-sm intake-card-btn" data-decision-confirm="${uid}:${esc(card.id)}">记入决策账本</button>`}
        </div>`;
      }
      if (card.type !== "intake") return "";
      const foods = Array.isArray(card.foods) ? card.foods : [];
      const foodsHtml = foods.length ? `<div class="intake-foods-chips">${foods.map((f) => `<span class="intake-food-chip">${esc([f.name, f.portion, Number(f.calories) > 0 ? `${Math.round(Number(f.calories))} kcal` : ""].filter(Boolean).join(" · "))}</span>`).join("")}</div>` : "";
      const itemsHtml = (card.items || []).map((it, i) => {
        const meta = kindMeta[it.kind] || kindMeta.protein;
        return `<div class="intake-card-row"><span class="intake-card-label">${icon(meta.icon, `icon-inline text-${meta.tone}`)}<span>${esc(it.label)}</span><span class="intake-kind-tag tone-${meta.tone}">${meta.name}</span></span><div class="intake-card-val">${card.confirmed ? "" : `<button type="button" class="btn btn-plain btn-sm" data-card-step="${uid}:${esc(card.id)}:${i}:${-meta.step}">-</button>`}<strong class="num">${esc(it.amount)} ${meta.unit}</strong>${card.confirmed ? "" : `<button type="button" class="btn btn-plain btn-sm" data-card-step="${uid}:${esc(card.id)}:${i}:${meta.step}">+</button>`}</div></div>`;
      }).join("");
      return `<div class="intake-confirm-card${card.confirmed ? " is-done" : ""}" data-card-id="${esc(card.id)}"><div class="intake-card-head"><strong>${card.confirmed ? (Number(card.foods_saved || 0) > 0 ? "✓ 已记入并同步食物库" : "✓ 已记入") : "确认饮食与补给摄入"}</strong>${card.note ? `<span>${esc(card.note)}</span>` : ""}</div>${foodsHtml}${itemsHtml}${card.confirmed ? "" : `<button type="button" class="btn btn-filled btn-sm intake-card-btn" data-card-confirm="${uid}:${esc(card.id)}">确认记入</button>`}</div>`;
    }).join("");
  }

  function replyBarHtml(m, isLatest) {
    if (m.pending || (!m.content && !m.error)) return "";
    const uid = msgUid(m), u = m.usage || null;
    const totalTok = u ? Number(u.input_tokens || 0) + Number(u.output_tokens || 0) + Number(u.thinking_tokens || 0) : 0;
    const durStr = formatShortDuration(m.duration_ms), usageParts = [totalTok > 0 && `${formatTokensCompact(totalTok)} tok`, durStr].filter(Boolean);
    const usageOpen = state.openUsageKeys.has(uid), modelName = m.model ? friendlyModelName(m.harness || state.harness, m.model) : "";
    const tsLabel = m.created_at ? UI.relTime(m.created_at) : "";
    const usageDetail = usageOpen && (u || modelName || durStr) ? `<div class="p-usage-card">${modelName ? `<span>模型 <b>${esc(modelName)}</b></span>` : ""}${u && u.input_tokens ? `<span>输入 <b class="num">${formatTokensCompact(u.input_tokens)}</b></span>` : ""}${u && u.output_tokens ? `<span>输出 <b class="num">${formatTokensCompact(u.output_tokens)}</b></span>` : ""}${u && u.thinking_tokens ? `<span>思考 <b class="num">${formatTokensCompact(u.thinking_tokens)}</b></span>` : ""}${durStr ? `<span>耗时 <b class="num">${esc(durStr)}</b></span>` : ""}</div>` : "";
    return `<div class="chat-msg-actions p-reply-bar${isLatest || usageOpen ? " is-pinned" : ""}">
      ${m.content ? `<button type="button" class="chat-msg-action" data-copy-msg="${esc(uid)}" title="复制回复">${icon("copy")}<span>复制</span></button><button type="button" class="chat-msg-action" data-quote-msg="${esc(uid)}" title="引用该条回复">${icon("quote")}<span>引用</span></button>` : ""}
      <button type="button" class="chat-msg-action" data-retry-msg="${esc(uid)}" title="重新发送上一条问题">${icon("refresh")}<span>重试</span></button>
      ${tsLabel ? `<span class="p-reply-time">${esc(tsLabel)}</span>` : ""}
      ${usageParts.length ? `<button type="button" class="p-usage-chip${usageOpen ? " is-open" : ""}" data-toggle-usage="${esc(uid)}" title="点击展开用量明细">${esc(usageParts.join(" · "))}</button>` : ""}
    </div>${usageDetail}`;
  }

  function renderMessageHtml(m, latestFinishedUid) {
    const uid = msgUid(m), uidAttr = `data-msg-uid="${esc(uid)}" data-msg-id="${esc(m.id || "")}"`;
    if (m.role === "user") {
      const imgs = m.localDataUrls && m.localDataUrls.length ? m.localDataUrls.map((u) => `<img class="chat-msg-img" src="${esc(u)}" alt="照片" />`).join("")
        : (m.images || []).map((r) => `<img class="chat-msg-img" src="/api/agent/upload?id=${encodeURIComponent(r.id)}" alt="照片" />`).join("");
      const raw = String(m.content || ""), lines = raw.split("\n").reduce((a, l) => a + Math.max(1, Math.ceil(l.length / 28)), 0);
      const needsFold = lines > BUBBLE_FOLD_LINES || raw.length > BUBBLE_FOLD_CHARS, exp = state.expandedFolds.has(uid);
      return `<div class="chat-msg is-user" ${uidAttr} data-msg-role="user"><div class="chat-user-stack">${imgs ? `<div class="chat-msg-imgs">${imgs}</div>` : ""}${m.quote && m.quote.text ? `<div class="chat-user-quote"><span class="chat-user-quote-text">${esc(m.quote.text)}</span></div>` : ""}<div class="chat-bubble${needsFold && !exp ? " is-folded" : ""}"><div class="chat-bubble-text">${esc(raw).replace(/\n/g, "<br>")}</div>${needsFold ? `<button type="button" class="chat-fold-toggle" data-toggle-fold="${esc(uid)}">${exp ? "收起" : "展开全文"}</button>` : ""}</div></div></div>`;
    }
    if (m.receipt && typeof m.receipt === "object") {
      const rc = m.receipt, st = String(rc.status || "done");
      const meta = { done: ["okCircle", "done", "已完成"], stopped: ["clock", "stopped", "已停止（未完成）"], failed: ["alert", "failed", "启动失败"], interrupted: ["alert", "failed", "已中断"] }[st] || ["okCircle", "done", "已结束"];
      const didList = Array.isArray(rc.did) ? rc.did.filter(Boolean) : [];
      const sum = String(rc.summary || (didList.length ? didList.join("\n") : m.content || "")).trim();
      const more = sum.length > 180 || sum.split("\n").length > 4, exp = state.expandedFolds.has(uid);
      const dur = rc.duration_ms && rc.duration_ms >= 1000 ? ` · ${(rc.duration_ms / 1000).toFixed(1)}s` : "";
      return `<div class="chat-msg is-receipt" ${uidAttr} data-msg-role="assistant"><div class="chat-receipt-card is-${meta[1]}"><div class="chat-receipt-head"><span class="chat-receipt-title">${icon(meta[0], "icon-inline")}<strong>${esc(rc.title || "后台任务")}</strong><span class="chat-receipt-state">${esc(meta[2])}${esc(dur)}</span></span></div>${sum ? `<div class="chat-receipt-summary${more && !exp ? " is-clamped" : ""}">${UI.renderMarkdown(sum)}</div>` : ""}${rc.verified ? `<div class="chat-receipt-meta">验证：${esc(rc.verified)}</div>` : ""}${rc.waiting ? `<div class="chat-receipt-meta is-warn">等待：${esc(rc.waiting)}</div>` : ""}${Array.isArray(rc.artifacts) && rc.artifacts.length ? `<div class="chat-receipt-artifacts">${rc.artifacts.slice(0, 4).map((a) => `<span class="chat-intent-tag">${esc(a)}</span>`).join("")}</div>` : ""}<div class="chat-receipt-actions">${rc.subagent_id ? `<button type="button" class="btn btn-tinted btn-sm" data-open-subagent="${esc(rc.subagent_id)}">查看详情</button>` : ""}${rc.subagent_id && sum ? `<button type="button" class="btn btn-plain btn-sm" data-quote-subagent="${esc(rc.subagent_id)}">${icon("quote", "icon-inline")}引用</button>` : ""}${rc.next_reply ? `<button type="button" class="btn btn-plain btn-sm" data-quick-prompt="${esc(rc.next_reply)}">继续：${esc(rc.next_reply.slice(0, 26))}</button>` : ""}${more ? `<button type="button" class="btn btn-plain btn-sm" data-toggle-fold="${esc(uid)}">${exp ? "收起" : "展开全部"}</button>` : ""}</div></div></div>`;
    }
    if (m.source && typeof m.source === "object" && m.source.kind) {
      const raw = String(m.content || ""), fold = raw.length > 240 || raw.split("\n").length > 3, exp = state.expandedFolds.has(uid);
      return `<div class="chat-msg is-source" ${uidAttr} data-msg-role="assistant"><div class="chat-source-box"><div class="chat-source-label">@${esc(m.source.label || m.source.title || m.source.kind)}</div><div class="prose chat-prose${fold && !exp ? " is-source-folded" : ""}">${UI.renderMarkdown(raw)}</div>${fold ? `<button type="button" class="chat-fold-toggle" data-toggle-fold="${esc(uid)}">${exp ? "收起" : "展开全文"}</button>` : ""}</div></div>`;
    }
    const contentHtml = m.pending ? liveMarkdownShellHtml(m, "content", "", 'data-live-prose="1"') : (m.content ? `<div class="prose chat-prose">${UI.renderMarkdown(m.content)}</div>` : "");
    return `<div class="chat-msg is-assistant${m.pending ? " is-live-turn" : ""}" ${uidAttr} data-msg-role="assistant"${m.pending ? ' data-live-turn="1"' : ""}><div class="chat-assistant-body">${m.pending ? `<div class="chat-live-steps" data-live-steps="1">${stepsHtml(m)}</div>` : stepsHtml(m)}${contentHtml}${cardsHtml(m)}${m.error ? `<div class="chat-error">${esc(m.error)}</div>` : ""}${replyBarHtml(m, uid === latestFinishedUid)}</div></div>`;
  }

  function buildMarkersMap() {
    const map = new Map(), raw = (state.contextMeta && Array.isArray(state.contextMeta.compaction_markers)) ? state.contextMeta.compaction_markers : [];
    for (const mk of raw) { const a = String((mk && mk.after_message_id) || ""); if (a) { if (!map.has(a)) map.set(a, []); map.get(a).push(mk); } }
    return map;
  }

  const compactionDividerHtml = (mk) => {
    const isInPlace = mk && mk.mode === "in_place";
    const text = isInPlace
      ? `已原地压缩上下文 · 保留第 ${Number(mk.epoch || 1)} 窗口（${esc(mk.reason_label || "自动原地压缩")}）`
      : `已整理上下文 · 开启第 ${Number(mk.epoch || 2)} 窗口（${esc(mk.reason_label || "整理上下文")}）`;
    return `<div class="chat-compaction-divider" data-compaction-epoch="${Number(mk.epoch || 2)}" data-compaction-mode="${esc(mk.mode || "epoch_rollover")}"><span class="chat-compaction-line"></span><span class="chat-compaction-pill">${icon("repeat", "icon-inline")}${text}</span><span class="chat-compaction-line"></span></div>`;
  };

  function renderMessageWithMarkers(m, markersByAfter, latestUid) {
    const attached = m.id ? markersByAfter.get(String(m.id)) : null;
    return renderMessageHtml(m, latestUid) + (attached && attached.length ? attached.map(compactionDividerHtml).join("") : "");
  }

  function latestFinishedMsgUid(timeline = state.renderedMessages || state.messages) {
    for (let i = timeline.length - 1; i >= 0; i--) if (timeline[i].role === "assistant" && !timeline[i].pending) return msgUid(timeline[i]);
    return "";
  }

  function patchMessageNode(m) {
    if (!m || !state.mainHost) return;
    const host = $("#chat-messages", state.mainHost), node = host && host.querySelector(`[data-msg-uid="${CSS.escape(msgUid(m))}"]`);
    if (node) node.outerHTML = renderMessageHtml(m, latestFinishedMsgUid());
  }

  function renderMessages() {
    if (!state.mainHost) return;
    const host = $("#chat-messages", state.mainHost);
    if (!host) return;
    const timeline = allTimelineMessages();
    state.renderedMessages = timeline;
    if (!timeline.length && !state.streaming && !state.archiveHasMore) {
      const prompts = (state.config && state.config.quick_prompts) || [];
      host.innerHTML = `<div class="chat-welcome"><div class="chat-welcome-icon">${icon("sparkle")}</div><h3>有什么需要处理？</h3><p class="chat-welcome-sub">唯一连续主会话，支持跨身体、投资、账单直接查数与执行，输入 <code>/</code> 呼出快捷指令</p><div class="chat-quick-list">${prompts.map((p) => `<button type="button" class="chat-quick-btn" data-quick-prompt="${esc(p.prompt)}">${esc(p.label)}</button>`).join("")}</div></div>`;
      renderNavRail(); renderContextMeter(); updateJumpBottomButton();
      return;
    }
    const markers = buildMarkersMap(), latestUid = latestFinishedMsgUid(timeline);
    const rem = Math.max(0, Number((state.contextMeta && state.contextMeta.archived_count) || 0) - state.archivedMessages.length);
    const loadMore = state.archiveHasMore ? `<div class="chat-archive-load-wrap"><button type="button" class="btn btn-tinted btn-sm" id="chat-load-archive-btn"${state.archiveLoading ? " disabled" : ""}>${state.archiveLoading ? "正在加载归档…" : `加载更早归档记录${rem > 0 ? `（还有 ${rem} 条）` : ""}`}</button></div>` : "";
    host.innerHTML = `<div class="chat-messages-inner">${loadMore}${timeline.map((m) => renderMessageWithMarkers(m, markers, latestUid)).join("")}</div>`;
    if (state.followBottom) host.scrollTop = host.scrollHeight;
    renderNavRail(); renderContextMeter(); renderRunningBar(); updateJumpBottomButton();
  }

  function renderAllChat() {
    renderHeaderBadges();
    renderModelSelect();
    renderRunningBar();
    renderSlashPalette();
    renderTaskDock();
    renderQueueTray();
    renderQuoteTray();
    renderPendingPhotos();
    renderMessages();
    if (state.subagentsOpen) renderSubagentsPanel();
    if (state.archiveDrawerOpen) renderArchiveDrawer();
    if (state.memoryOpen) renderMemoryPanel();
  }

  /* ---------------- Drawers: Archive, Memory, Subagents ---------------- */
  function renderArchiveDrawer() {
    renderSlot("#chat-archive-panel", state.archiveDrawerOpen, () => {
      const legacy = legacyThreadsList(), meta = state.contextMeta || {}, mainActive = !isViewingLegacy(), summary = String(meta.rolling_summary || "").trim();
      const legacyHtml = legacy.length ? legacy.map((t) => `<div class="archive-thread-row${t.id === state.threadId ? " is-active" : ""}"><button type="button" class="archive-thread-open" data-open-thread="${esc(t.id)}"><div class="chat-thread-top"><span class="chat-thread-title">${esc(t.title || "历史对话")}</span><span class="archive-readonly-tag">只读</span></div><span class="chat-thread-meta">${esc(t.harness || "")} · ${Number(t.message_count || 0)} 条 · ${esc(UI.relTime(t.updated_at))}</span>${t.preview ? `<span class="archive-thread-preview">${esc(t.preview)}</span>` : ""}</button><button type="button" class="icon-btn archive-thread-del" data-delete-legacy="${esc(t.id)}" title="删除该旧对话记录" aria-label="删除旧对话">${icon("trash")}</button></div>`).join("") : '<p class="chat-sidebar-empty">暂无旧多会话归档。后续所有对话都将在唯一主会话中按日无损归档。</p>';
      return `${panelHead("clock", "对话记录与历史归档", "", "archive-panel-close", "关闭历史归档")}<div class="archive-panel-body"><div class="archive-main-card${mainActive ? " is-active" : ""}"><div class="archive-main-top"><div><strong>${esc(MAIN_THREAD_TITLE)}</strong><p class="chat-thread-meta" style="margin:3px 0 0">第 ${Number(meta.epoch || 1)} 窗口 · 估算水位 ${Number(meta.usage_pct || 0).toFixed(1)}% · 归档 ${Number(meta.archived_count || 0)} 条</p></div>${mainActive ? '<span class="subagent-badge st-completed">当前所在</span>' : '<button type="button" class="btn btn-filled btn-sm" data-back-to-main>回到主对话</button>'}</div>${summary ? `<div class="archive-summary-preview">${esc(summary.slice(0, 260))}${summary.length > 260 ? "…" : ""}</div>` : ""}</div><div class="subagents-section-label">旧多会话归档（只读回看 · 共 ${legacy.length} 条）</div><div class="archive-thread-list">${legacyHtml}</div></div>`;
    });
  }

  function renderMemoryPanel() {
    renderSlot("#chat-memory-panel", state.memoryOpen, () => {
      const mem = state.memoryData || {}, draft = mem.pending_draft && mem.pending_draft.status === "pending" ? mem.pending_draft : null;
      const prefs = state.memoryDraftText !== null ? String(state.memoryDraftText) : String(mem.preferences_text || "");
      const outcomes = Array.isArray(mem.recent_outcomes) ? mem.recent_outcomes : [];
      const bytesUsed = new TextEncoder().encode(prefs).length;
      const stMap = { done: "已完成", stopped: "已停止", interrupted: "已中断", failed: "失败" };
      return `<div class="subagents-panel-backdrop" id="memory-panel-backdrop"></div>
        <div class="chat-memory-sheet" role="dialog" aria-label="长期记忆与偏好">
          ${panelHead("", "长期记忆与偏好", "", "memory-panel-close", "关闭", "", "主会话 One-Memory · 隐私护栏与任务经验复利")}
          <div class="chat-memory-body">
            ${state.memoryLoading ? '<p class="chat-sidebar-empty">正在读取记忆…</p>' : ""}
            <section class="chat-memory-sec">
              <div class="chat-memory-sec-head"><strong>自动记忆沉淀（Memory Dream）</strong>${!draft ? `<button type="button" class="btn btn-tinted btn-sm" id="memory-run-dream-btn"${state.dreamRunning ? " disabled" : ""}>${state.dreamRunning ? "正在整理…" : "立即整理记忆"}</button>` : ""}</div>
              ${draft ? `<div class="memory-draft-box"><div class="memory-draft-head"><strong>发现新的偏好候选</strong><span>${draft.evidence_count ? `基于 ${draft.evidence_count} 条近期对话` : ""}</span></div><pre class="memory-draft-pre">${esc(draft.diff_preview || draft.proposed_body || "")}</pre><div class="memory-draft-actions"><button type="button" class="btn btn-filled btn-sm" data-memory-confirm-draft="${esc(draft.draft_id)}"${state.memorySaving ? " disabled" : ""}>采纳写入</button><button type="button" class="btn btn-plain btn-sm" data-memory-discard-draft="${esc(draft.draft_id)}"${state.memorySaving ? " disabled" : ""}>忽略</button></div></div>` : '<p class="chat-memory-hint">主会话空闲时会自动从近期对话中提炼长期偏好候选，等待你一键确认。</p>'}
            </section>
            <section class="chat-memory-sec">
              <div class="chat-memory-sec-head"><strong>长期偏好（preferences.md）</strong><span class="num chat-memory-bytes">${bytesUsed} / 4000 B</span></div>
              <textarea class="chat-memory-textarea" id="memory-prefs-editor" rows="7" placeholder="例如：\n### 沟通与表达\n- 结论先行，少用宽表格">${esc(prefs)}</textarea>
              <div class="chat-memory-save-row"><span class="chat-memory-hint">严禁写入精确金额、持仓股数、成交价或密钥</span><button type="button" class="btn btn-filled btn-sm" id="memory-save-prefs-btn"${state.memorySaving ? " disabled" : ""}>${state.memorySaving ? "保存中…" : "保存偏好"}</button></div>
            </section>
            ${outcomes.length ? `<section class="chat-memory-sec"><div class="chat-memory-sec-head"><strong>近期后台任务经验（自动复用）</strong><span class="chat-memory-bytes">${outcomes.length} 条</span></div><div class="chat-memory-outcomes">${outcomes.slice(0, 6).map((o) => `<div class="chat-memory-outcome-item"><div class="chat-memory-outcome-head"><span class="chat-receipt-badge is-${esc(o.status || "done")}">${esc(stMap[o.status] || "已结束")}</span><strong>${esc(o.title || "后台任务")}</strong></div>${o.did ? `<p class="chat-memory-outcome-did">${esc(o.did)}</p>` : ""}${o.verified ? `<p class="chat-memory-outcome-meta">验证：${esc(o.verified)}</p>` : ""}</div>`).join("")}</div></section>` : ""}
          </div>
        </div>`;
    });
  }

  function subagentStepsHtml(detail) {
    const st = detail.status || "queued", isLive = st === "queued" || st === "running", steps = detail.steps || [];
    if (steps.length) {
      return `<details class="chat-work"${isLive ? " open" : ""}><summary>${isLive ? '<span class="spinner" aria-hidden="true"></span>' : icon("okCircle", "icon-inline text-green")}<span id="subagent-detail-status">${esc(isLive ? (detail.status_text || "正在后台执行…") : `共执行 ${steps.length} 步`)}</span></summary><ul class="chat-step-list">${steps.map((s) => `<li><span class="step-dot tone-${s.state === "error" ? "red" : s.state === "done" ? "green" : "blue"}"></span><span>${esc(s.label)}</span></li>`).join("")}</ul></details>`;
    }
    return isLive ? `<div class="sheet-loading"><span class="spinner"></span><span id="subagent-detail-status">${esc(detail.status_text || "正在后台执行…")}</span></div>` : "";
  }

  function renderSubagentsPanel() {
    renderSlot("#chat-subagents-panel", state.subagentsOpen, () => {
      const herdr = state.herdrStatus || (state.config && state.config.herdr) || null;
      const herdrBadge = herdr && herdr.available ? `<span class="subagent-badge st-completed">Herdr ${esc(herdr.server_version || "在线")}</span>` : '<span class="subagent-badge st-cancelled">子进程回退</span>';
      const subList = state.subagents.length ? state.subagents.map((s) => {
        const active = !state.selectedPeerSession && s.id === state.selectedSubagentId, st = s.status || "queued";
        const dur = s.duration_ms && s.duration_ms >= 1000 ? `${(s.duration_ms / 1000).toFixed(1)}s` : "";
        return `<button type="button" class="subagent-list-item${active ? " is-active" : ""}" data-select-subagent="${esc(s.id)}"><div class="subagent-card-head"><strong class="trunc" style="font-size:13.5px">${esc(s.title)}</strong><span class="subagent-badge st-${esc(st)}">${esc(SUBAGENT_STATUS_LABEL[st] || st)}</span></div><span class="chat-thread-meta">${esc(s.harness || "agy")}${s.backend === "herdr" ? " · Herdr" : ""}${dur ? ` · ${esc(dur)}` : ""} · ${esc(UI.relTime(s.updated_at || s.created_at))}</span></button>`;
      }).join("") : '<p class="chat-sidebar-empty">暂无后台子任务</p>';
      const peerList = (state.a2aSessions || []).length ? `<div class="subagents-section-label">可协作会话（Herdr / 对话）</div>${state.a2aSessions.slice(0, 10).map((s) => `<button type="button" class="subagent-list-item${state.selectedPeerSession && state.selectedPeerSession.session_id === s.session_id ? " is-active" : ""}" data-inspect-peer="${esc(s.session_id)}"><div class="subagent-card-head"><strong class="trunc" style="font-size:13px">${esc(s.title || s.session_id)}</strong><span class="subagent-backend-tag">${s.kind === "herdr" ? "Herdr" : "对话"}</span></div><span class="chat-thread-meta">${esc(s.harness || "")} · ${esc(s.state || "idle")}</span></button>`).join("")}` : "";

      const detail = state.selectedSubagentDetail, peer = state.selectedPeerSession;
      let detailHtml;
      if (peer) {
        detailHtml = `<div class="subagent-card-head"><div><h3 style="margin:0;font-size:17px">${esc(peer.title || peer.session_id)}</h3><p class="chat-thread-meta" style="margin:3px 0 0">${peer.kind === "herdr" ? "Herdr 终端会话" : "PersonOS 对话"} · ${esc(peer.harness || "")} · ${esc(peer.session_id)}</p></div><span class="subagent-badge st-${peer.state === "working" || peer.state === "running" ? "running" : "completed"}">${esc(peer.state || "idle")}</span></div>
          <div class="subagent-card-actions"><button type="button" class="btn btn-tinted btn-sm" data-quote-peer="${esc(peer.session_id)}">@ 引用到主对话</button><button type="button" class="btn btn-plain btn-sm" data-refresh-peer="${esc(peer.session_id)}">刷新上下文</button></div>
          <form class="subagent-spawn-form" id="a2a-peer-send-form" data-peer-session="${esc(peer.session_id)}"><strong style="font-size:13px">通过 A2A 发送协作任务到此会话</strong><textarea name="text" rows="2" placeholder="输入要发给该会话的指令或问题…"></textarea><div class="subagent-spawn-row"><span class="chat-thread-meta">遵循 Persona A2A FIFO 队列</span><button type="submit" class="btn btn-filled btn-sm">发送 A2A</button></div></form>
          <pre class="a2a-transcript-pre">${esc(state.selectedPeerTranscript || "正在读取最近上下文…")}</pre>`;
      } else if (detail) {
        const st = detail.status || "queued", isLive = st === "queued" || st === "running", needsInput = st === "input_required";
        detailHtml = `<div class="subagent-card-head"><div><h3 style="margin:0;font-size:17px">${esc(detail.title || "后台子任务")}</h3><p class="chat-thread-meta" style="margin:3px 0 0">${esc(detail.role || "后台研究助手")} · ${esc(detail.harness || "agy")}${detail.model ? ` · ${esc(friendlyModelName(detail.harness, detail.model))}` : ""}${detail.backend === "herdr" ? ` · Herdr (${esc(detail.herdr_pane_id || "")})` : ""}${detail.duration_ms ? ` · ${(detail.duration_ms / 1000).toFixed(1)}s` : ""}</p></div><span class="subagent-badge st-${esc(st)}">${esc(SUBAGENT_STATUS_LABEL[st] || st)}</span></div>
          <div class="subagent-card-actions">${(isLive || needsInput) ? `<button type="button" class="btn btn-danger btn-sm" data-cancel-subagent="${esc(detail.id)}">停止任务</button>` : ""}${detail.output ? `<button type="button" class="btn btn-tinted btn-sm" data-quote-subagent="${esc(detail.id)}">${icon("quote", "icon-inline")}引用结论回主对话</button>` : ""}${!(isLive || needsInput) ? `<button type="button" class="btn btn-plain btn-sm" data-delete-subagent="${esc(detail.id)}">删除记录</button>` : ""}<button type="button" class="btn btn-plain btn-sm" id="subagent-new-mode-btn">+ 派发新任务</button></div>
          <p class="sub-box" style="margin:0;color:var(--label-2)">${esc(detail.goal || "")}</p>
          ${needsInput ? `<div class="a2a-question-box"><strong>任务等待你的补充输入：</strong><p>${esc(detail.pending_question || detail.summary || "请补充更多信息后继续")}</p><form class="subagent-answer-form" data-answer-subagent="${esc(detail.id)}" data-answer-task="${esc(detail.a2a_task_id || "")}"><input type="text" name="answer" placeholder="输入回答，提交后立即恢复执行…" autocomplete="off" /><button type="submit" class="btn btn-filled btn-sm">提交回答</button></form></div>` : ""}
          <div id="subagent-detail-steps">${subagentStepsHtml(detail)}</div>
          ${isLive ? liveMarkdownShellHtml(detail, "output", "subagent-detail-output") : (detail.output ? `<div class="prose chat-prose" id="subagent-detail-output">${UI.renderMarkdown(detail.output)}</div>` : '<div class="prose chat-prose" id="subagent-detail-output"></div>')}
          ${detail.error ? `<div class="chat-error">${esc(detail.error)}</div>` : ""}`;
      } else {
        detailHtml = `<form class="subagent-spawn-form" id="subagent-spawn-form"><strong style="font-size:14px">派发新后台子 Agent（${herdr && herdr.available ? "优先使用 Herdr 独立面板" : "后台独立子进程"}）</strong><input type="text" name="title" placeholder="任务标题（可选，如：深度复盘近 4 周训练）" /><textarea name="goal" rows="3" placeholder="输入给子 Agent 的完整长程任务目标…"></textarea><div class="subagent-spawn-row"><select name="permission_mode" style="width:auto"><option value="read_only">严格只读（推荐）</option><option value="workspace_write">允许修改工作区</option></select><button type="submit" class="btn btn-filled btn-sm">立即后台派发</button></div></form>`;
      }
      return `${panelHead("layers", "后台子 Agent 与 A2A", `<button type="button" class="btn btn-tinted btn-sm" id="subagent-new-top-btn">${icon("plus", "icon-inline")}派发任务</button>`, "subagents-panel-close", "关闭后台任务面板", herdrBadge)}
        <div class="subagents-panel-body"><div class="subagents-list-col"><div class="subagents-section-label">后台子任务</div>${subList}${peerList}</div><div class="subagents-detail-col">${detailHtml}</div></div>`;
    });
  }

  /* ---------------- Quote Selection Popover ---------------- */
  function hideQuotePopover() {
    state.quoteSelectionDraft = null;
    const pop = state.mainHost && $("#chat-quote-popover", state.mainHost);
    if (pop) pop.hidden = true;
  }

  function checkSelectionForQuote() {
    if (!state.mainHost) return;
    const pop = $("#chat-quote-popover", state.mainHost), msgBox = $("#chat-messages", state.mainHost);
    const sel = window.getSelection();
    if (!pop || !msgBox || !sel || sel.isCollapsed || !sel.rangeCount) return hideQuotePopover();
    const text = sel.toString().trim();
    if (text.length < 2) return hideQuotePopover();
    const range = sel.getRangeAt(0), common = range.commonAncestorContainer;
    const el = common.nodeType === 1 ? common : common.parentElement, msgEl = el && msgBox.contains(el) ? el.closest(".chat-msg") : null;
    const rect = msgEl ? range.getBoundingClientRect() : null;
    if (!rect || (!rect.width && !rect.height)) return hideQuotePopover();
    state.quoteSelectionDraft = { text: text.slice(0, 1200), message_id: msgEl.dataset.msgId || "", role: msgEl.dataset.msgRole || "assistant" };
    pop.style.left = `${Math.max(80, Math.min(window.innerWidth - 80, rect.left + rect.width / 2))}px`;
    pop.style.top = `${Math.max(54, rect.top - 10)}px`;
    pop.hidden = false;
  }

  function setActiveQuote(q) {
    if (!q || (!String(q.text || "").trim() && !q.session_id)) return;
    state.activeQuote = {
      text: String(q.text || q.source_title || q.session_id || "").trim().slice(0, 1200),
      message_id: q.message_id || "", role: q.role || "assistant", source_title: q.source_title || "",
      session_id: q.session_id || "", machine_id: q.machine_id || "", harness: q.harness || "", cwd: q.cwd || "",
    };
    state.sessionPickerOpen = false;
    renderSessionPicker();
    hideQuotePopover();
    renderQuoteTray();
    $("#chat-input", state.mainHost)?.focus();
  }

  /* ---------------- Subagent Actions & rAF-Coalesced Subagent SSE ---------------- */
  async function inspectPeerSession(sessionId) {
    detachSubagentStream();
    const sess = (state.a2aSessions || []).find((s) => s.session_id === sessionId);
    if (!sess) return;
    state.selectedSubagentId = state.selectedSubagentDetail = null;
    state.selectedPeerSession = sess;
    state.selectedPeerTranscript = "正在读取最近上下文…";
    renderSubagentsPanel();
    try {
      const res = await apiGet(`/api/a2a/read?session_id=${encodeURIComponent(sessionId)}&turns=4`);
      if (state.selectedPeerSession?.session_id === sessionId) { state.selectedPeerTranscript = res.transcript || "（暂无输出）"; renderSubagentsPanel(); }
    } catch (e) {
      if (state.selectedPeerSession?.session_id === sessionId) { state.selectedPeerTranscript = `读取失败：${e.message}`; renderSubagentsPanel(); }
    }
  }

  async function answerWaitingSubagent(subId, taskId, answerText) {
    const clean = String(answerText || "").trim();
    if (!clean) return notifyToast("请输入回答内容");
    try {
      await apiPost("/api/agent/subagents/answer", { id: subId, task_id: taskId, answer: clean });
      notifyToast("已提交补充输入，子任务继续执行");
      await loadSubagents({ force: true });
      if (state.selectedSubagentId === subId) await openSubagentDetail(subId);
    } catch (e) { notifyToast(`回复失败：${e.message}`); }
  }

  async function openSubagentDetail(subId) {
    detachSubagentStream();
    state.subagentsOpen = true;
    state.archiveDrawerOpen = state.memoryOpen = false;
    state.selectedPeerSession = null;
    state.selectedSubagentId = subId;
    if (!subId) { state.selectedSubagentDetail = null; return renderSubagentsPanel(); }
    try {
      const detail = await apiGet(`/api/agent/subagent?id=${encodeURIComponent(subId)}`);
      state.selectedSubagentDetail = detail;
      renderSubagentsPanel();
      if (detail.live || detail.status === "queued" || detail.status === "running") streamSubagentEvents(subId);
    } catch (e) { notifyToast(`加载子任务失败：${e.message}`); }
  }

  function scheduleSubagentPatch(subId, opts) {
    if (!state.subagentPatch || state.subagentPatch.subId !== subId) state.subagentPatch = { subId, mdDirty: false, stepsDirty: false, statusDirty: false };
    if (opts.mdDirty) state.subagentPatch.mdDirty = true;
    if (opts.stepsDirty) state.subagentPatch.stepsDirty = true;
    if (opts.statusDirty) state.subagentPatch.statusDirty = true;
    if (state.subagentRafId) return;
    state.subagentRafId = requestAnimationFrame(() => {
      state.subagentRafId = 0;
      const p = state.subagentPatch; state.subagentPatch = null;
      if (!p || state.selectedSubagentId !== p.subId || !state.selectedSubagentDetail || !state.mainHost) return;
      const d = state.selectedSubagentDetail;
      if (p.stepsDirty) { const el = $("#subagent-detail-steps", state.mainHost); if (el) el.innerHTML = subagentStepsHtml(d); }
      else if (p.statusDirty) { const el = $("#subagent-detail-status", state.mainHost); if (el) el.textContent = d.status_text || "正在后台执行…"; }
      if (p.mdDirty) patchIncrementalMarkdown($("#subagent-detail-output", state.mainHost), d, "output");
    });
  }

  async function streamSubagentEvents(subId) {
    detachSubagentStream();
    const ctrl = new AbortController();
    state.subagentAbortCtrl = ctrl;
    let gotTerminal = false, sawReload = false, reloadBoot = "";
    try {
      const resp = await fetch(`/api/agent/subagent/events?id=${encodeURIComponent(subId)}&after=0`, { signal: ctrl.signal });
      if (!resp.ok || !resp.body) {
        if (resp.status === 502 || resp.status === 503 || resp.status === 504) sawReload = true;
        else return;
      } else {
        let liveOutput = "";
        const liveSteps = [];
        await consumeSSE(resp, (evName, raw) => {
          if (state.selectedSubagentId !== subId || !state.selectedSubagentDetail) return;
          let data; try { data = JSON.parse(raw); } catch { return; }
          const d = state.selectedSubagentDetail;
          if (evName === "server_reloading") {
            sawReload = true;
            reloadBoot = String(data.boot_id || "");
            return;
          }
          if (evName === "status") {
            if (data.status) d.status = data.status;
            if (data.text) d.status_text = data.text;
            if (data.pending_question) d.pending_question = data.pending_question;
            if (["input_required", "completed", "failed", "cancelled"].includes(d.status)) renderSubagentsPanel();
            else scheduleSubagentPatch(subId, { statusDirty: true });
          } else if (evName === "step") {
            const i = liveSteps.findIndex((s) => s.id === data.id);
            if (i >= 0) liveSteps[i] = data; else liveSteps.push(data);
            d.steps = liveSteps.slice();
            scheduleSubagentPatch(subId, { stepsDirty: true });
          } else if (evName === "delta" && data.text) {
            liveOutput += data.text;
            d.output = liveOutput;
            scheduleSubagentPatch(subId, { mdDirty: true });
          } else if (evName === "done" || evName === "error") {
            gotTerminal = true;
            if (state.subagentRafId) { cancelAnimationFrame(state.subagentRafId); state.subagentRafId = 0; state.subagentPatch = null; }
            d.live = false;
            if (evName === "done") {
              d.status = data.status || "completed";
              if (data.pending_question) d.pending_question = data.pending_question;
              if (data.output) d.output = data.output;
              if (data.summary) d.summary = data.summary;
              if (data.duration_ms) d.duration_ms = data.duration_ms;
            } else { d.status = data.status || "failed"; d.error = data.error || "执行失败"; }
            renderSubagentsPanel();
            loadSubagents({ force: true }).catch(() => {});
          }
        }, () => state.subagentAbortCtrl !== ctrl);
        if (!gotTerminal && !ctrl.signal.aborted) sawReload = true;
      }
    } catch (err) {
      if (err && err.name !== "AbortError" && UI.isTransientHubError(err)) sawReload = true;
    }
    finally { if (state.subagentAbortCtrl === ctrl) state.subagentAbortCtrl = null; }
    if (!gotTerminal && !ctrl.signal.aborted && sawReload && state.subagentsOpen && state.selectedSubagentId === subId) {
      const probe = await UI.waitForHubReady({ maxWaitMs: 15000, previousBootId: reloadBoot });
      if (probe.ready && state.subagentsOpen && state.selectedSubagentId === subId) {
        loadSubagents({ silent: true, force: true }).catch(() => {});
        openSubagentDetail(subId).catch(() => {});
      }
    }
  }

  async function spawnBackgroundSubagent({ title = "", goal, permissionMode = "read_only" }) {
    const cleanGoal = String(goal || "").trim();
    if (!cleanGoal) { notifyToast("请输入子任务目标"); return null; }
    const quote = state.activeQuote ? { ...state.activeQuote } : null;
    try {
      const res = await apiPost("/api/agent/subagents/spawn", {
        title: String(title || "").trim(), goal: cleanGoal, thread_id: state.threadId,
        harness: state.harness, model: state.model, effort: state.effort,
        permission_mode: permissionMode || "read_only", quote, attach_to_thread: true,
      });
      state.activeQuote = null;
      renderQuoteTray();
      notifyToast(`已派发后台子任务「${res.subagent.title}」，主会话不阻塞`);
      await loadSubagents({ force: true });
      if (res.thread_id && !state.streaming) await loadThread(res.thread_id);
      else if (state.archiveDrawerOpen) loadThreads().catch(() => {});
      return res.subagent;
    } catch (e) { notifyToast(`派发失败：${e.message}`); return null; }
  }

  /* ---------------- Main Streaming, Live Patching & Queue ---------------- */
  const stopStreaming = () => { if (state.streaming && state.runId) apiPost("/api/agent/cancel", { run_id: state.runId }).catch(() => {}); };

  function scheduleLiveTurnPatch(assistantMsg, opts = {}, gen = state.streamGen) {
    if (!state.livePatch || state.livePatch.gen !== gen) state.livePatch = { gen, msg: assistantMsg, mdDirty: false, stepsDirty: false, thinkDirty: false };
    else state.livePatch.msg = assistantMsg;
    if (opts.mdDirty) state.livePatch.mdDirty = true;
    if (opts.stepsDirty) state.livePatch.stepsDirty = true;
    if (opts.thinkDirty) state.livePatch.thinkDirty = true;
    if (state.liveRafId) return;
    state.liveRafId = requestAnimationFrame(() => {
      state.liveRafId = 0;
      const patch = state.livePatch; state.livePatch = null;
      if (!patch || !state.mainHost || patch.gen !== state.streamGen) return;
      const host = $("#chat-messages", state.mainHost), liveTurn = host && host.querySelector('[data-live-turn="1"]');
      if (!liveTurn) return renderMessages();
      const msg = patch.msg;
      if (patch.stepsDirty || patch.thinkDirty) {
        const stepsHost = liveTurn.querySelector('[data-live-steps="1"]');
        if (stepsHost) {
          const thinkEl = !patch.stepsDirty && stepsHost.querySelector(".p-think-row .p-think-text");
          if (thinkEl) {
            const raw = String(msg.thinking || "").trim(), open = state.openThinkKeys.has(`${msgUid(msg)}:think`);
            thinkEl.innerHTML = open ? UI.inlineMd(raw).replace(/\n/g, "<br>") : UI.inlineMd(raw.replace(/\s+/g, " ").trim());
          } else stepsHost.innerHTML = stepsHtml(msg);
        }
        renderRunningBar();
      }
      if (patch.mdDirty) {
        patchIncrementalMarkdown(liveTurn.querySelector('[data-live-prose="1"]'), msg, "content");
        renderRunningBar();
      }
      if (host && state.followBottom) host.scrollTop = host.scrollHeight;
    });
  }

  async function consumeRunStream(resp, assistantMsg, gen) {
    let chainedNext = null, terminalReceived = false, drainingDone = false;
    await consumeSSE(resp, (evName, raw, seq) => {
      if (gen !== state.streamGen) return;
      let data; try { data = JSON.parse(raw); } catch { return; }
      const sNum = Number(seq || data.seq || 0);
      if (sNum > state.lastEventSeq) state.lastEventSeq = sNum;
      if (evName === "server_reloading") {
        state.serverReloading = true;
        if (data.boot_id) state.reloadBootId = String(data.boot_id);
        return;
      }
      if (evName === "meta") {
        state.runId = data.run_id || state.runId;
        if (data.thread_id) state.threadId = data.thread_id;
        if (data.user_message_id) {
          const prevUser = state.messages.length >= 2 ? state.messages[state.messages.length - 2] : null;
          if (prevUser && prevUser.role === "user" && !prevUser.id) prevUser.id = data.user_message_id;
        }
        if (data.model) assistantMsg.model = data.model;
        if (data.context_meta) state.contextMeta = data.context_meta;
        if (data.compacted && data.context_meta) notifyToast(data.compaction_mode === "in_place" ? `已原地压缩上下文（保留第 ${data.context_meta.epoch || 1} 窗口）` : `已自动整理上下文，开启第 ${data.context_meta.epoch || 2} 窗口`);
        if (Array.isArray(data.queued_messages)) { state.queuedMessages = data.queued_messages; renderQueueTray(); }
        resolveCurrentRunReady();
        renderHeaderBadges();
        renderContextMeter();
      } else if (evName === "queue" && Array.isArray(data.queued_messages)) { state.queuedMessages = data.queued_messages; renderQueueTray(); }
      else if (evName === "queue_error" && data.error) notifyToast(`排队消息未启动：${data.error}`);
      else if (evName === "status") { state.statusText = data.text || "正在处理…"; scheduleLiveTurnPatch(assistantMsg, { stepsDirty: true }, gen); }
      else if (evName === "thinking" && data.text) { assistantMsg.thinking = (assistantMsg.thinking || "") + data.text; scheduleLiveTurnPatch(assistantMsg, { thinkDirty: true }, gen); }
      else if (evName === "step") {
        const i = assistantMsg.steps.findIndex((s) => s.id === data.id);
        if (i >= 0) assistantMsg.steps[i] = data; else assistantMsg.steps.push(data);
        scheduleLiveTurnPatch(assistantMsg, { stepsDirty: true }, gen);
      } else if (evName === "delta" && data.text) { assistantMsg.content += data.text; scheduleLiveTurnPatch(assistantMsg, { mdDirty: true }, gen); }
      else if (evName === "card") {
        if (!assistantMsg.cards.some((c) => c.id === data.id)) {
          assistantMsg.cards.push(data);
          patchMessageNode(assistantMsg);
          if (data.type === "subagent") loadSubagents({ force: true }).catch(() => {});
        }
      } else if (evName === "done") {
        terminalReceived = true;
        if (data.draining) drainingDone = true;
        assistantMsg.pending = false;
        if (data.message && data.message.id) assistantMsg.id = data.message.id;
        for (const k of ["content", "thinking", "usage", "model", "duration_ms"]) if (data[k]) assistantMsg[k] = data[k];
        if (Array.isArray(data.steps)) assistantMsg.steps = data.steps;
        if (Array.isArray(data.cards)) assistantMsg.cards = data.cards;
        if (data.thread_id) state.threadId = data.thread_id;
        if (data.context_meta) state.contextMeta = data.context_meta;
        if (Array.isArray(data.queued_messages)) state.queuedMessages = data.queued_messages;
        if (data.next_run_id) chainedNext = { runId: data.next_run_id, userMessage: data.next_user_message || null };
      } else if (evName === "error") {
        terminalReceived = true;
        if (data.draining) drainingDone = true;
        assistantMsg.pending = false;
        assistantMsg.error = data.error || "执行失败";
        if (Array.isArray(data.queued_messages)) state.queuedMessages = data.queued_messages;
        if (data.next_run_id) chainedNext = { runId: data.next_run_id, userMessage: data.next_user_message || null };
      }
    }, () => gen !== state.streamGen);
    return { chainedNext, terminalReceived, drainingDone };
  }

  async function runStreamSession({ gen, assistantMsg, fetchResp, retrySendResp = null, onAccepted = null, isSend = false }) {
    let nextChain = null, accepted = false, waitReloadQueue = false, reloadBootHint = "", didRetrySend = false, curFetch = fetchResp;
    const preSendMsgCount = isSend ? Math.max(0, state.messages.length - 2) : Math.max(0, state.messages.length - 1);
    try {
      while (gen === state.streamGen) {
        try {
          const resp = await curFetch();
          if (!resp.ok || !resp.body) {
            const errObj = await resp.json().catch(() => ({}));
            const httpErr = new Error(errObj.error || `HTTP ${resp.status}`);
            httpErr.status = resp.status;
            httpErr.data = errObj;
            httpErr.isTransient = resp.status === 502 || resp.status === 503 || resp.status === 504 || Boolean(errObj && errObj.draining) || (resp.status === 404 && (state.serverReloading || Boolean(state.runId)));
            throw httpErr;
          }
          accepted = true;
          if (onAccepted) { const fn = onAccepted; onAccepted = null; fn(); }
          if (isSend && (resp.headers.get("Content-Type") || "").includes("application/json")) {
            const data = await resp.json();
            if (data.queued) {
              state.messages.pop(); state.messages.pop();
              state.queuedMessages = data.queued_messages || [];
              if (data.draining) {
                state.serverReloading = true;
                if (data.boot_id) state.reloadBootId = String(data.boot_id);
                reloadBootHint = state.reloadBootId;
                waitReloadQueue = true;
              }
              renderAllChat();
              if (data.active_run_id) nextChain = { runId: data.active_run_id, userMessage: null };
              break;
            }
          }
          const streamRes = await consumeRunStream(resp, assistantMsg, gen);
          if (streamRes.terminalReceived || gen !== state.streamGen) {
            nextChain = streamRes.chainedNext;
            if ((streamRes.drainingDone || state.serverReloading) && !nextChain && state.queuedMessages.length > 0) {
              waitReloadQueue = true;
              reloadBootHint = state.reloadBootId;
            }
            assistantMsg.pending = false;
            break;
          }
          const eofErr = new Error("连接暂时中断");
          eofErr.isTransient = true;
          eofErr._reconnectStream = true;
          throw eofErr;
        } catch (err) {
          if (gen !== state.streamGen) return accepted;
          if (err && err.name === "AbortError") {
            assistantMsg.pending = false;
            if (isSend) assistantMsg.error = assistantMsg.content ? "已停止生成" : "已取消本次请求";
            break;
          }
          if (!UI.isTransientHubError(err)) {
            assistantMsg.pending = false;
            assistantMsg.error = (err && err.message) || (isSend ? "连接失败" : "连接中断");
            break;
          }
          state.statusText = "正在重连服务…";
          renderRunningBar();
          const prevBoot = state.reloadBootId || "";
          const probe = await UI.waitForHubReady({ maxWaitMs: 15000, previousBootId: prevBoot, signal: state.abortCtrl?.signal });
          if (gen !== state.streamGen || probe.aborted) return accepted;
          if (!probe.ready) {
            assistantMsg.pending = false;
            assistantMsg.error = (err && err.message) || "暂时连不上本机服务，请稍后重试";
            break;
          }
          const sameProcess = Boolean(state.runId && !state.serverReloading && err.status !== 404 && (!prevBoot || probe.health?.boot_id === prevBoot));
          if (sameProcess) {
            const rid = state.runId, after = state.lastEventSeq;
            curFetch = () => fetch(`/api/agent/events?run_id=${encodeURIComponent(rid)}&after=${after}`, { signal: state.abortCtrl.signal });
            continue;
          }
          state.serverReloading = false;
          state.reloadBootId = "";
          const tid = state.threadId || MAIN_THREAD_ID;
          const tUrl = tid === MAIN_THREAD_ID ? "/api/agent/main" : `/api/agent/thread?id=${encodeURIComponent(tid)}`;
          try {
            const latest = await apiGet(tUrl);
            if (gen !== state.streamGen) return accepted;
            const latestMsgs = latest.messages || [];
            const latestQueued = latest.queued_messages || [];
            if (latest.active_run_id) {
              state.messages = latestMsgs;
              state.queuedMessages = latestQueued;
              if (latest.context_meta) state.contextMeta = latest.context_meta;
              nextChain = { runId: latest.active_run_id, userMessage: null };
              assistantMsg.pending = false;
              break;
            }
            const lastSrv = latestMsgs.length ? latestMsgs[latestMsgs.length - 1] : null;
            if (accepted || (latestMsgs.length > preSendMsgCount && lastSrv && lastSrv.role === "assistant")) {
              state.messages = latestMsgs;
              state.queuedMessages = latestQueued;
              if (latest.context_meta) state.contextMeta = latest.context_meta;
              if (latestQueued.length > 0) waitReloadQueue = true;
              assistantMsg.pending = false;
              break;
            }
            if (isSend && !accepted && retrySendResp && !didRetrySend) {
              didRetrySend = true;
              curFetch = retrySendResp;
              continue;
            }
            state.messages = latestMsgs;
            state.queuedMessages = latestQueued;
            if (latest.context_meta) state.contextMeta = latest.context_meta;
            if (latestQueued.length > 0) waitReloadQueue = true;
            assistantMsg.pending = false;
            break;
          } catch (syncErr) {
            assistantMsg.pending = false;
            assistantMsg.error = (syncErr && syncErr.message) || "连接中断";
            break;
          }
        }
      }
    } finally {
      if (gen !== state.streamGen) return accepted;
      resolveCurrentRunReady();
      state.streaming = false; state.runId = null; state.lastEventSeq = 0; state.abortCtrl = null; state.statusText = "";
      stopRunClock({ showDone: !assistantMsg.error && Boolean(assistantMsg.content), durationMs: assistantMsg.duration_ms || 0 });
      renderAllChat();
      if (state.archiveDrawerOpen) loadThreads().catch(() => {});
      loadSubagents({ silent: true }).catch(() => {});
      if (state.pendingReceiptRefresh) { state.pendingReceiptRefresh = false; refreshMainThreadSilently().catch(() => {}); }
    }
    if (nextChain && nextChain.runId && gen === state.streamGen) await attachToRunSession(nextChain.runId, nextChain.userMessage);
    else if (waitReloadQueue && gen === state.streamGen) scheduleReloadReconnect({ previousBootId: reloadBootHint, expectQueuedResume: true });
    return accepted;
  }

  async function attachToRunSession(runId, userMessageToAppend = null) {
    const gen = ++state.streamGen;
    state.streaming = true; state.runId = runId; state.lastEventSeq = 0; state.statusText = "正在续接实时输出…"; state.abortCtrl = new AbortController();
    startRunClock();
    if (userMessageToAppend && !state.messages.some((m) => m.id && m.id === userMessageToAppend.id)) state.messages.push(userMessageToAppend);
    const assistantMsg = { role: "assistant", content: "", steps: [], cards: [], harness: state.harness, model: state.model, pending: true, error: "" };
    state.messages.push(assistantMsg);
    renderAllChat();
    return runStreamSession({ gen, assistantMsg, fetchResp: () => fetch(`/api/agent/events?run_id=${encodeURIComponent(runId)}&after=0`, { signal: state.abortCtrl.signal }) });
  }

  async function sendPrompt(text, opts = {}) {
    const prompt = String(text || "").trim(), ignoreDraft = Boolean(opts.ignoreDraftAttachments);
    const onAccepted = typeof opts.onAccepted === "function" ? opts.onAccepted : null;
    const attached = ignoreDraft ? [] : state.pendingPhotos.slice(), quote = ignoreDraft ? null : (state.activeQuote ? { ...state.activeQuote } : null);
    if (!prompt && !attached.length && !quote) return false;
    if (prompt.startsWith("/") && !attached.length && !quote && !ignoreDraft) {
      const exact = SLASH_COMMANDS.find((c) => c.cmd === prompt.toLowerCase());
      if (exact) { executeSlashCommand(exact.cmd); return true; }
    }
    state.slashOpen = false; state.slashQuery = ""; renderSlashPalette();
    state.followBottom = true;
    if (isViewingLegacy()) await loadMainThread();
    state.threadId = MAIN_THREAD_ID;
    const reqId = `web_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
    const restoreDraft = () => {
      if (ignoreDraft) return;
      const ta = $("#chat-input"); if (ta && !ta.value.trim() && prompt) ta.value = prompt;
      state.pendingPhotos = attached; state.activeQuote = quote;
      renderPendingPhotos(); renderQuoteTray();
    };
    const buildPayload = (extra = {}) => ({
      prompt, thread_id: state.threadId, harness: state.harness, model: state.model, effort: state.effort, permission_mode: state.permissionMode,
      client_request_id: reqId, ...(quote ? { quote } : {}), ...(attached.length ? { images: attached.map((p) => ({ mime: p.mime, data: p.base64 })) } : {}), ...extra,
    });

    if (state.streaming) {
      const originGen = state.streamGen, originNav = state.navSeq;
      if (!ignoreDraft) { state.pendingPhotos = []; state.activeQuote = null; renderPendingPhotos(); renderQuoteTray(); }
      if (!state.runId && state.runReadyPromise) await Promise.race([state.runReadyPromise, new Promise((r) => setTimeout(r, 2500))]);
      if (originNav !== state.navSeq || originGen !== state.streamGen) return false;
      if (state.streaming && !state.threadId) { restoreDraft(); notifyToast("首轮会话正在建立，请稍等 1 秒再发送"); return false; }
      if (state.streaming && state.threadId) {
        const postQueueOnce = () => apiPost("/api/agent/queue", buildPayload());
        try {
          let res;
          try {
            res = await postQueueOnce();
          } catch (firstErr) {
            if (!UI.isTransientHubError(firstErr)) throw firstErr;
            const probe = await UI.waitForHubReady({ maxWaitMs: 15000, previousBootId: state.reloadBootId });
            if (originNav !== state.navSeq) return false;
            if (!probe.ready) throw firstErr;
            res = await postQueueOnce();
          }
          if (originNav !== state.navSeq) return false;
          if (onAccepted) onAccepted();
          if (res.queued) {
            state.queuedMessages = res.queued_messages || state.queuedMessages;
            renderQueueTray();
            if (res.draining) {
              state.serverReloading = true;
              if (res.boot_id) state.reloadBootId = String(res.boot_id);
              if (!state.streaming) scheduleReloadReconnect({ previousBootId: state.reloadBootId, expectQueuedResume: true });
            } else {
              notifyToast(`已加入待发送队列（第 ${res.position || state.queuedMessages.length} 条）`);
            }
          } else if (res.run_id) await attachToRunSession(res.run_id);
          return true;
        } catch (e) { restoreDraft(); notifyToast(`入队失败：${e.message}`); return false; }
      }
      if (!ignoreDraft) { state.pendingPhotos = attached; state.activeQuote = quote; }
    }

    state.navSeq += 1;
    const gen = ++state.streamGen;
    resetRunReadyPromise();
    if (!ignoreDraft) { state.pendingPhotos = []; state.activeQuote = null; }
    state.streaming = true; state.runId = null; state.lastEventSeq = 0;
    state.statusText = attached.length ? "正在上传照片并识别…" : `正在连接 ${state.harness}…`;
    state.abortCtrl = new AbortController();
    startRunClock();
    const nowIso = new Date().toISOString();
    state.messages.push({ role: "user", content: prompt || (quote ? "针对引用内容继续追问" : "请识别照片中的食物或饮品并估算营养"), quote, localDataUrls: attached.map((p) => p.dataUrl), harness: state.harness, created_at: nowIso });
    const assistantMsg = { role: "assistant", content: "", steps: [], cards: [], harness: state.harness, model: "", pending: true, error: "", created_at: nowIso };
    state.messages.push(assistantMsg);
    renderAllChat();
    const doSendFetch = () => fetch("/api/agent/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(buildPayload({ mode: "queue", stream: true })), signal: state.abortCtrl.signal });
    return runStreamSession({
      gen, assistantMsg, onAccepted, isSend: true,
      fetchResp: doSendFetch,
      retrySendResp: doSendFetch,
    });
  }

  /* ---------------- Card Actions ---------------- */
  async function confirmDecisionCard(uid, cardId) {
    const msg = findMsg(uid), card = msg && (msg.cards || []).find((c) => c.id === cardId);
    if (!card || card.confirmed) return;
    try {
      await apiPost("/api/memory/decisions/create", { domain: card.domain || "general", title: card.title || "", decision: card.decision || "", rationale: card.rationale || "", assumptions: card.assumptions || [], falsification_criteria: card.falsification_criteria || [], review_date: card.review_date || "", linked_metrics: card.linked_metrics || [], price_blind_safe: card.price_blind_safe, source_card_id: card.id });
      if (state.threadId) await apiPost("/api/agent/card/confirm", { thread_id: state.threadId, card_id: cardId }).catch(() => {});
      card.confirmed = true;
      patchMessageNode(msg);
      notifyToast(`已记入决策账本：${card.title || "决策"}`);
      onDataRefresh();
    } catch (e) { notifyToast(`记入决策失败：${e.message}`); patchMessageNode(msg); }
  }

  async function confirmIntakeCard(uid, cardId) {
    const msg = findMsg(uid), card = msg && (msg.cards || []).find((c) => c.id === cardId);
    if (!card || card.confirmed) return;
    try {
      const foods = Array.isArray(card.foods) && card.foods.length ? card.foods : null;
      let foodsAttached = false, saved = 0;
      for (const it of card.items || []) {
        if ((it.amount || 0) <= 0) continue;
        const payload = { action: "log", kind: it.kind, amount: it.amount, note: card.note || it.label || "PersonOS Studio" };
        if (foods && !foodsAttached) { payload.foods = foods; foodsAttached = true; }
        const res = await apiPost("/api/body/intake", payload);
        if (res && Number(res.foods_saved || 0) > 0) saved += Number(res.foods_saved || 0);
      }
      card.confirmed = true; card.foods_saved = saved;
      if (state.threadId) apiPost("/api/agent/card/confirm", { thread_id: state.threadId, card_id: cardId }).catch(() => {});
      patchMessageNode(msg);
      notifyToast(saved > 0 ? "已记入饮食并更新个人食物库" : "已记入补水与营养");
      onDataRefresh();
    } catch (e) { notifyToast(`写入失败：${e.message}`); }
  }

  async function submitAskCard(uid, cardId, answer, btn) {
    const clean = String(answer || "").trim(), msg = findMsg(uid), card = msg && (msg.cards || []).find((c) => c.id === cardId);
    if (!clean || !card || card.confirmed || card._submitting) return;
    card._submitting = true;
    if (btn) btn.disabled = true;
    const originTid = state.threadId;
    const ok = await sendPrompt(clean, {
      ignoreDraftAttachments: true,
      onAccepted: () => {
        card.confirmed = true; card.selected_option = clean; delete card._submitting;
        patchMessageNode(msg);
        if (originTid) apiPost("/api/agent/card/confirm", { thread_id: originTid, card_id: cardId, selected_option: clean }).catch(() => {});
      },
    });
    if (!ok && !card.confirmed) { delete card._submitting; patchMessageNode(msg); }
  }

  function autoResizeInput(el) {
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 150)}px`;
    el.style.overflowY = el.scrollHeight > 150 ? "auto" : "hidden";
  }
  function submitComposer(input) {
    if (!input || !(input.value.trim() || state.pendingPhotos.length || state.activeQuote)) return false;
    const val = input.value;
    input.value = "";
    autoResizeInput(input);
    sendPrompt(val);
    return true;
  }

  const runAction = (url, body, okMsg, errPrefix, after) => apiPost(url, body)
    .then((res) => { if (okMsg) notifyToast(typeof okMsg === "function" ? okMsg(res) : okMsg); return after ? after(res) : res; })
    .catch((err) => notifyToast(`${errPrefix}：${err.message}`));

  /* ---------------- Declarative Event Binding ---------------- */
  function bindMainEvents(el) {
    const msgBox = $("#chat-messages", el);
    if (msgBox) {
      msgBox.addEventListener("mouseup", () => setTimeout(checkSelectionForQuote, 10));
      msgBox.addEventListener("keyup", () => setTimeout(checkSelectionForQuote, 10));
      msgBox.addEventListener("scroll", () => {
        hideQuotePopover();
        const nextFollow = msgBox.scrollHeight - msgBox.scrollTop - msgBox.clientHeight <= 64;
        if (nextFollow !== state.followBottom) { state.followBottom = nextFollow; updateJumpBottomButton(); }
      }, { passive: true });
    }
    $("#chat-quote-popover", el)?.addEventListener("mousedown", (e) => {
      e.preventDefault();
      if (state.quoteSelectionDraft) { setActiveQuote(state.quoteSelectionDraft); window.getSelection()?.removeAllRanges(); }
    });

    const closeDrawer = () => openDrawer(null);
    const resetSubagent = () => { detachSubagentStream(); state.selectedPeerSession = state.selectedSubagentId = state.selectedSubagentDetail = null; renderSubagentsPanel(); };
    const doCompact = () => { state.insightsOpen = false; compactCurrentContext(); };
    const backMain = () => loadMainThread().catch((err) => notifyToast(`返回主对话失败：${err.message}`));
    const ID_CLICKS = {
      "chat-jump-bottom": () => { state.followBottom = true; msgBox?.scrollTo({ top: msgBox.scrollHeight, behavior: "smooth" }); updateJumpBottomButton(); },
      "chat-context-btn": () => { state.insightsOpen = !state.insightsOpen; renderContextMeter(); },
      "chat-insights-close": () => { state.insightsOpen = false; renderContextMeter(); },
      "chat-summary-toggle": () => { state.rollingSummaryOpen = !state.rollingSummaryOpen; renderContextMeter(); },
      "chat-compact-btn": doCompact, "chat-insights-compact-btn": doCompact,
      "chat-insights-new-btn": () => { state.insightsOpen = false; renderContextMeter(); startNewMainChat({ carrySummary: true }); },
      "chat-insights-memory-btn": () => { state.insightsOpen = false; renderContextMeter(); openDrawer("memory"); },
      "memory-panel-close": closeDrawer, "memory-panel-backdrop": closeDrawer, "archive-panel-close": closeDrawer, "subagents-panel-close": closeDrawer,
      "subagent-new-top-btn": resetSubagent, "subagent-new-mode-btn": resetSubagent,
      "memory-run-dream-btn": () => {
        if (state.dreamRunning) return;
        state.dreamRunning = true; renderMemoryPanel();
        runAction("/api/memory/dream", { offline: true, force: false }, (r) => (r.status === "draft_ready" ? "已整理出新的偏好候选" : "近期对话暂无新增长期偏好"), "整理失败", (r) => { if (r.memory) state.memoryData = r.memory; }).finally(() => { state.dreamRunning = false; renderMemoryPanel(); });
      },
      "memory-save-prefs-btn": () => {
        const ta = $("#memory-prefs-editor", el);
        if (!ta || state.memorySaving) return;
        const attempted = ta.value, md = state.memoryData;
        state.memoryDraftText = attempted; state.memorySaving = true; renderMemoryPanel();
        apiPost("/api/memory/preferences", { body: attempted, ...(md?.preferences_version ? { expected_version: md.preferences_version } : md?.preferences_mtime != null ? { expected_mtime: md.preferences_mtime } : {}) })
          .then((r) => { if (r.memory) state.memoryData = r.memory; state.memoryDraftText = null; notifyToast("长期偏好已保存"); })
          .catch((err) => { state.memoryDraftText = attempted; notifyToast(`保存失败：${err.message}`); })
          .finally(() => { state.memorySaving = false; renderMemoryPanel(); });
      },
      "chat-slash-btn": () => { state.slashOpen = !state.slashOpen; state.slashQuery = ""; state.slashIdx = 0; if (state.slashOpen) { state.sessionPickerOpen = false; renderSessionPicker(); } renderSlashPalette(); $("#chat-input", el)?.focus(); },
      "chat-mention-btn": async () => { state.sessionPickerOpen = !state.sessionPickerOpen; if (state.sessionPickerOpen) { state.slashOpen = false; renderSlashPalette(); await loadA2ASessions().catch(() => {}); } renderSessionPicker(); },
      "chat-session-picker-close": () => { state.sessionPickerOpen = false; renderSessionPicker(); },
      "chat-task-dock-all": () => { state.selectedSubagentId = state.selectedSubagentDetail = state.selectedPeerSession = null; openDrawer("subagents"); },
      "chat-load-archive-btn": loadEarlierArchive, "chat-back-main-btn": backMain,
      "chat-archive-drawer-btn": () => openDrawer(state.archiveDrawerOpen ? null : "archive"),
      "chat-subagents-btn": () => openDrawer(state.subagentsOpen ? null : "subagents"),
      "chat-spawn-subagent-btn": async () => {
        const inp = $("#chat-input", el), draft = inp ? inp.value.trim() : "";
        if (draft) { inp.value = ""; autoResizeInput(inp); await spawnBackgroundSubagent({ goal: draft, permissionMode: state.permissionMode }); }
        else { state.selectedSubagentId = state.selectedSubagentDetail = state.selectedPeerSession = null; openDrawer("subagents"); }
      },
      "chat-stop-btn": stopStreaming,
      "chat-quote-clear": () => { state.activeQuote = null; renderQuoteTray(); },
      "chat-attach-btn": () => $("#chat-file-input", el)?.click(),
      "chat-perm-toggle": () => { state.permissionMode = state.permissionMode === "workspace_write" ? "read_only" : "workspace_write"; renderHeaderBadges(); },
    };

    const togglePatch = (set, key, msgKey = key) => { toggleSet(set, key); patchMessageNode(findMsg(msgKey)); };
    const DATA_CLICKS = [
      ["[data-back-to-main]", backMain],
      ["[data-jump-msg]", (b) => { const tg = msgBox?.querySelector(`[data-msg-uid="${CSS.escape(b.dataset.jumpMsg)}"]`); if (tg) { state.followBottom = false; tg.scrollIntoView({ behavior: "smooth", block: "start" }); updateJumpBottomButton(); } }],
      ["[data-slash-cmd]", (b) => executeSlashCommand(b.dataset.slashCmd)],
      ["[data-toggle-fold]", (b) => togglePatch(state.expandedFolds, b.dataset.toggleFold)],
      ["[data-toggle-work]", (b) => !b.disabled && togglePatch(state.openWorkKeys, b.dataset.toggleWork)],
      ["[data-toggle-think]", (b) => { const sel = window.getSelection(); if (!(sel && !sel.isCollapsed && sel.anchorNode && b.contains(sel.anchorNode))) togglePatch(state.openThinkKeys, b.dataset.toggleThink, b.dataset.msgRef); }],
      ["[data-toggle-usage]", (b) => togglePatch(state.openUsageKeys, b.dataset.toggleUsage)],
      ["[data-queue-toggle-more]", () => { state.queueExpanded = !state.queueExpanded; renderQueueTray(); }],
      ["[data-memory-confirm-draft]", (b) => { state.memorySaving = true; renderMemoryPanel(); runAction("/api/memory/dream/confirm", { draft_id: b.dataset.memoryConfirmDraft }, "已采纳并写入长期偏好", "采纳失败", (r) => { if (r.memory) state.memoryData = r.memory; }).finally(() => { state.memorySaving = false; renderMemoryPanel(); }); }],
      ["[data-memory-discard-draft]", (b) => runAction("/api/memory/dream/discard", { draft_id: b.dataset.memoryDiscardDraft }, "已忽略该候选记忆", "操作失败", (r) => { if (r.memory) state.memoryData = r.memory; renderMemoryPanel(); })],
      ["[data-dock-toggle-answer]", (b) => { const sid = b.dataset.dockToggleAnswer || ""; state.taskDockAnsweringId = state.taskDockAnsweringId === sid ? "" : sid; renderTaskDock({ force: true }); if (state.taskDockAnsweringId) $(`#dock-ans-${CSS.escape(sid)}`, el)?.focus(); }],
      ["[data-dock-answer-submit]", (b) => { const sid = b.dataset.dockAnswerSubmit || "", ans = ($(`#dock-ans-${CSS.escape(sid)}`, el)?.value || "").trim(); if (!ans) return; b.disabled = true; runAction("/api/agent/subagents/answer", { id: sid, task_id: b.dataset.a2aTaskId || undefined, answer: ans }, "已提交补充输入，子任务继续执行", "提交失败", () => { state.taskDockAnsweringId = ""; delete state.taskDockDrafts[sid]; return loadSubagents({ force: true }); }).finally(() => renderTaskDock({ force: true })); }],
      ["[data-delete-legacy]", (b) => { const tid = b.dataset.deleteLegacy; if (tid && tid !== MAIN_THREAD_ID) runAction("/api/agent/thread/delete", { id: tid }, "已删除该历史归档", "删除失败", () => loadThreads().then(() => (state.threadId === tid ? loadMainThread() : renderArchiveDrawer()))); }],
      ["[data-pick-session], [data-quote-peer]", (b) => { const found = (state.a2aSessions || []).find((s) => s.session_id === (b.dataset.pickSession || b.dataset.quotePeer)); if (!found) return; openDrawer(null); setActiveQuote({ role: "session", session_id: found.session_id, machine_id: found.machine_id || "", source_title: found.title || found.session_id, harness: found.harness || "", cwd: found.cwd || "", text: found.preview || `${found.kind === "herdr" ? "Herdr 终端" : "历史对话"} · ${found.harness || ""}` }); notifyToast(`已引用会话「${found.title || found.session_id}」`); }],
      ["[data-inspect-peer], [data-refresh-peer]", (b) => { const sid = b.dataset.inspectPeer || b.dataset.refreshPeer; if (sid) inspectPeerSession(sid); }],
      ["[data-open-subagent], [data-select-subagent]", (b) => { const sid = b.dataset.openSubagent || b.dataset.selectSubagent; if (sid) openSubagentDetail(sid); }],
      ["[data-cancel-subagent]", (b) => { const sid = b.dataset.cancelSubagent; runAction("/api/agent/subagents/cancel", { id: sid }, "已停止后台子任务", "停止失败", () => loadSubagents({ force: true }).then(() => { if (state.selectedSubagentId === sid) openSubagentDetail(sid); })); }],
      ["[data-delete-subagent]", (b) => { const sid = b.dataset.deleteSubagent; runAction("/api/agent/subagents/delete", { id: sid }, "已删除子任务记录", "删除失败", () => { if (state.selectedSubagentId === sid) state.selectedSubagentId = state.selectedSubagentDetail = null; return loadSubagents({ force: true }); }); }],
      ["[data-quote-subagent]", (b) => { const sid = b.dataset.quoteSubagent, found = state.selectedSubagentDetail?.id === sid ? state.selectedSubagentDetail : state.subagents.find((s) => s.id === sid), text = found && (found.summary || found.output); if (text) { openDrawer(null); setActiveQuote({ role: "subagent", source_title: found.title || "后台子任务", text: text.slice(0, 600) }); } }],
      ["[data-queue-edit]", (b) => {
        if (!state.threadId) return;
        const qid = b.dataset.queueEdit, item = state.queuedMessages.find((q) => q.id === qid);
        if (item && Number(item.images_count || 0) > 0) return notifyToast("含图片的排队消息暂不支持撤回编辑，请先取消后重新发送");
        const originTid = state.threadId, originNav = state.navSeq;
        runAction("/api/agent/queue/cancel", { thread_id: originTid, queue_id: qid }, "", "撤回编辑失败", (res) => {
          if (state.threadId !== originTid || state.navSeq !== originNav) return;
          state.queuedMessages = res.queued_messages || []; renderQueueTray();
          if (!res.ok) return notifyToast("该消息已开始执行，无法撤回编辑");
          const ta = $("#chat-input", el);
          if (item && ta && item.prompt) { ta.value = ta.value.trim() ? `${ta.value}\n${item.prompt}` : item.prompt; autoResizeInput(ta); ta.focus(); }
          if (item?.quote?.text) setActiveQuote(item.quote);
        });
      }],
      ["[data-queue-cancel]", (b) => state.threadId && runAction("/api/agent/queue/cancel", { thread_id: state.threadId, queue_id: b.dataset.queueCancel }, "", "取消失败", (res) => { state.queuedMessages = res.queued_messages || []; renderQueueTray(); })],
      ["[data-queue-steer]", (b) => state.threadId && runAction("/api/agent/queue/steer", { thread_id: state.threadId, queue_id: b.dataset.queueSteer }, "", "插队失败", (res) => { state.queuedMessages = res.queued_messages || []; renderQueueTray(); if (res.steering) notifyToast("已插队，正在切换为该消息…"); else if (res.run_id) attachToRunSession(res.run_id, res.user_message || null); })],
      ["[data-copy-msg]", (b) => { const msg = findMsg(b.dataset.copyMsg); if (!msg?.content) return; navigator.clipboard?.writeText(msg.content).catch(() => {}); b.classList.add("is-copied"); b.innerHTML = `${icon("check")}<span>已复制</span>`; clearTimeout(b._cpTimer); b._cpTimer = setTimeout(() => { if (b.isConnected) { b.classList.remove("is-copied"); b.innerHTML = `${icon("copy")}<span>复制</span>`; } }, 1500); }],
      ["[data-quote-msg]", (b) => { const msg = findMsg(b.dataset.quoteMsg); if (!msg?.content) return; const selText = (window.getSelection()?.toString() || "").trim(); setActiveQuote({ role: msg.role || "assistant", message_id: msg.id || "", text: selText.length >= 2 ? selText : msg.content.split(/\n{2,}/)[0].slice(0, 320) }); }],
      ["[data-retry-msg]", (b) => { const list = state.renderedMessages || state.messages, idx = list.findIndex((m) => msgUid(m) === b.dataset.retryMsg); for (let i = idx - 1; i >= 0; i--) if (list[i]?.role === "user" && list[i].content) { sendPrompt(list[i].content); break; } }],
      ["[data-rm-photo]", (b) => { state.pendingPhotos = state.pendingPhotos.filter((p) => p.id !== b.dataset.rmPhoto); renderPendingPhotos(); }],
      ["[data-open-thread]", (b) => loadThread(b.dataset.openThread).catch((err) => notifyToast(`打开失败：${err.message}`))],
      ["[data-chat-harness]", (b) => { if (b.disabled) return; state.userChangedModel = true; state.harness = b.dataset.chatHarness; const h = ((state.config && state.config.harnesses) || []).find((x) => x.id === state.harness); state.model = (h && h.model) || ""; state.effort = (h && h.effort) || ""; renderModelSelect(); }],
      ["[data-quick-prompt]", (b) => sendPrompt(b.dataset.quickPrompt, { ignoreDraftAttachments: true })],
      ["[data-card-step]", (b) => { const [uid, cid, iIdx, delta] = b.dataset.cardStep.split(":"), msg = findMsg(uid), card = msg?.cards?.find((c) => c.id === cid); if (card && !card.confirmed && card.items[Number(iIdx)]) { card.items[Number(iIdx)].amount = Math.max(0, Number(card.items[Number(iIdx)].amount || 0) + Number(delta)); patchMessageNode(msg); } }],
      ["[data-card-confirm]", (b) => { const [uid, cid] = b.dataset.cardConfirm.split(":"); b.disabled = true; confirmIntakeCard(uid, cid); }],
      ["[data-decision-confirm]", (b) => { const [uid, cid] = b.dataset.decisionConfirm.split(":"); b.disabled = true; confirmDecisionCard(uid, cid); }],
      ["[data-ask-pick]", (b) => { const [uid, cid, oi] = b.dataset.askPick.split(":"), card = findMsg(uid)?.cards?.find((c) => c.id === cid); if (card && Array.isArray(card.options)) submitAskCard(uid, cid, card.options[Number(oi)], b); }],
    ];

    el.addEventListener("click", (e) => {
      if (!e.target.closest("#chat-quote-popover") && !e.target.closest("#chat-messages")) hideQuotePopover();
      if (state.insightsOpen && !e.target.closest("#chat-context-meter")) { state.insightsOpen = false; renderContextMeter(); }
      let cur = e.target;
      while (cur && cur !== el) { if (cur.id && ID_CLICKS[cur.id]) return ID_CLICKS[cur.id](cur, e); cur = cur.parentElement; }
      for (const [sel, fn] of DATA_CLICKS) { const hit = e.target.closest(sel); if (hit) return fn(hit, e); }
    });

    el.addEventListener("submit", async (e) => {
      const f = e.target;
      if (f.matches("form[data-ask-custom]")) {
        e.preventDefault();
        const [uid, cid] = (f.dataset.askCustom || "").split(":");
        return submitAskCard(uid, cid, f.elements.namedItem("custom_answer")?.value);
      }
      if (f.matches("form[data-answer-subagent]")) {
        e.preventDefault();
        const inp = f.elements.namedItem("answer"), val = inp ? inp.value : "";
        if (inp) inp.value = "";
        return answerWaitingSubagent(f.dataset.answerSubagent || "", f.dataset.answerTask || "", val);
      }
      if (f.id === "a2a-peer-send-form") {
        e.preventDefault();
        const ta = f.elements.namedItem("text"), txt = ta ? ta.value.trim() : "";
        if (!txt) return notifyToast("请输入要发送的内容");
        return runAction("/api/a2a/send", { session_id: f.dataset.peerSession || "", text: txt, caller_session_id: state.threadId || "main", caller_permission_mode: state.permissionMode }, (r) => (r.queued ? "已加入目标会话 A2A 队列" : "已通过 A2A 投递到目标会话"), "A2A 发送失败", () => { if (ta) ta.value = ""; });
      }
      if (f.id === "subagent-spawn-form") {
        e.preventDefault();
        const spawned = await spawnBackgroundSubagent({ title: f.elements.namedItem("title")?.value || "", goal: f.elements.namedItem("goal")?.value || "", permissionMode: f.elements.namedItem("permission_mode")?.value || "read_only" });
        if (spawned) openSubagentDetail(spawned.id);
      }
    });

    $("#chat-file-input", el)?.addEventListener("change", (e) => { addImageFiles(e.target.files); e.target.value = ""; });
    $("#chat-model-select", el)?.addEventListener("change", (e) => {
      state.userChangedModel = true;
      state.model = e.target.value || "";
      renderModelSelect(); renderContextMeter();
      if (!isViewingLegacy()) saveGlobalField({ default_harness: state.harness, harnesses: { [state.harness]: { model: state.model } } }, "默认模型");
    });
    $("#chat-effort-select", el)?.addEventListener("change", (e) => {
      state.userChangedModel = true;
      state.effort = e.target.value || "";
      if (!isViewingLegacy()) saveGlobalField({ harnesses: { [state.harness]: { effort: state.effort } } }, "思考档位");
    });
    el.addEventListener("input", (e) => {
      const dockInp = e.target.closest?.("[data-dock-input-id]");
      if (dockInp) { const sid = dockInp.dataset.dockInputId; if (sid) state.taskDockDrafts[sid] = dockInp.value; return; }
      if (e.target?.id === "memory-prefs-editor") {
        state.memoryDraftText = e.target.value;
        const c = $(".chat-memory-bytes", el); if (c) c.textContent = `${new TextEncoder().encode(e.target.value).length} / 4000 B`;
      }
    });

    const input = $("#chat-input", el);
    if (input) {
      input.addEventListener("input", () => {
        autoResizeInput(input);
        const val = input.value;
        if (/^\/[^\s]*$/.test(val)) { state.slashOpen = true; state.slashQuery = val; state.slashIdx = 0; renderSlashPalette(); }
        else if (state.slashOpen) { state.slashOpen = false; state.slashQuery = ""; renderSlashPalette(); }
      });
      input.addEventListener("paste", (e) => { const items = e.clipboardData?.files; if (items && items.length) addImageFiles(items); });
      input.addEventListener("keydown", (e) => {
        if (state.slashOpen) {
          const items = filteredSlashCommands();
          if ((e.key === "ArrowDown" || e.key === "ArrowUp") && items.length) { e.preventDefault(); state.slashIdx = (state.slashIdx + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length; return renderSlashPalette(); }
          if (e.key === "Escape") { e.preventDefault(); state.slashOpen = false; return renderSlashPalette(); }
          if ((e.key === "Enter" || e.key === "Tab") && !e.shiftKey && !e.isComposing && items[state.slashIdx]) { e.preventDefault(); return executeSlashCommand(items[state.slashIdx].cmd); }
        }
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submitComposer(input); }
      });
    }
    $("#chat-form", el)?.addEventListener("submit", (e) => { e.preventDefault(); if (!submitComposer(input) && state.streaming) stopStreaming(); });
  }

  /* ---------------- System Page: Local Harness Settings ---------------- */
  function renderSystemSection(el) {
    const cfg = state.config;
    if (!cfg) { el.innerHTML = '<div class="card"><div class="sheet-loading"><span class="spinner"></span><span>正在检测本机 agy / claude / codex…</span></div></div>'; return; }
    const harnesses = cfg.harnesses || [];
    const rows = harnesses.map((h) => {
      const tone = h.available ? (h.enabled ? "green" : "gray") : "red", tr = state.testResults[h.id], curM = h.model || "";
      const modelOpts = [`<option value=""${!curM ? " selected" : ""}>默认模型</option>`, ...(h.models || []).map((m) => `<option value="${esc(m.id)}"${m.id === curM ? " selected" : ""}>${esc(m.name || m.id)}</option>`)].join("");
      const effOpts = (h.effort_options || [""]).map((o) => `<option value="${esc(o)}"${o === (h.effort || "") ? " selected" : ""}>${o ? o.toUpperCase() : "默认档位"}</option>`).join("");
      return `<form class="harness-item" data-harness-form="${esc(h.id)}">
        <div class="harness-item-head">
          <div class="harness-item-title"><span class="row-icon tone-${tone}">${icon("terminal")}</span><div><div class="harness-name">${esc(h.name)} <code>${esc(h.id)}</code>${h.is_default ? ' <span class="badge tone-blue">默认</span>' : ""}</div><div class="harness-sub">${esc(h.available ? `${h.version || "已安装"} · ${h.binary_resolved}` : "未在本机检测到可执行文件")}</div></div></div>
          <div class="harness-item-actions"><label class="switch-inline"><input type="checkbox" name="enabled"${h.enabled ? " checked" : ""} /><span>启用</span></label><button type="button" class="btn btn-tinted btn-sm" data-harness-test="${esc(h.id)}"${!h.available ? " disabled" : ""}>测试</button></div>
        </div>
        <div class="harness-fields">
          <label class="field"><span>模型</span><select name="model">${modelOpts}</select></label>
          ${(h.effort_options || []).length > 1 ? `<label class="field"><span>思考档位</span><select name="effort">${effOpts}</select></label>` : ""}
          <label class="field"><span>自定义路径</span><input type="text" name="binary" value="${esc(h.binary || "")}" placeholder="留空自动探测" /></label>
          <button type="submit" class="btn btn-plain btn-sm harness-save-btn">保存</button>
        </div>
        ${tr ? `<p class="harness-test-note ${tr.ok ? "text-green" : "text-red"}">${esc(tr.text)}</p>` : ""}
      </form>`;
    }).join("");
    el.innerHTML = `<div class="card harness-global">
      <div class="harness-global-row"><div><div class="harness-global-title">默认 Harness</div><div class="harness-sub">手机与 Web 默认调用的本机引擎${cfg.proxy_detected ? " · 已自动继承系统代理" : ""}${cfg.warm_ready ? " · agy 热进程就绪" : ""}${cfg.herdr?.available ? ` · Herdr ${esc(cfg.herdr.server_version || "")} 在线` : " · Herdr 未运行（后台任务自动回退子进程）"}</div></div>${UI.seg("harness-default", harnesses.map((h) => [h.id, h.short_name || h.id]), cfg.default_harness, "默认本地 Harness")}</div>
      <div class="harness-global-row"><div><div class="harness-global-title">默认执行权限</div><div class="harness-sub">支持直接指挥改笔记与跑脚本，可在对话页单次切回只读</div></div>${UI.seg("harness-perm", [["workspace_write", "允许修改工作区"], ["read_only", "严格只读"]], cfg.permission_mode, "默认执行权限")}</div>
    </div><div class="list harness-list">${rows}</div>`;
    UI.layoutAllSegs(el, false);
  }

  function mountSystemSection(containerEl) {
    state.systemContainer = containerEl;
    renderSystemSection(containerEl);
    loadConfig(true).catch((e) => { if (state.systemContainer === containerEl) containerEl.innerHTML = UI.empty({ icon: "terminal", title: "读取 Harness 设置失败", hint: e.message }); });
  }

  async function saveGlobalField(patch, label) {
    try {
      const updated = await apiPost("/api/agent/config", patch);
      state.config = updated;
      if (!isViewingLegacy()) { state.harness = updated.default_harness; state.permissionMode = updated.permission_mode; }
      renderHeaderBadges(); renderModelSelect();
      if (state.systemContainer) renderSystemSection(state.systemContainer);
      notifyToast(`已更新${label}`);
    } catch (e) { notifyToast(`保存失败：${e.message}`); }
  }

  function bindSystemDelegates() {
    const stage = $("#stage");
    stage?.addEventListener("click", async (e) => {
      const segBtn = e.target.closest('[data-seg="harness-default"] .seg-item, [data-seg="harness-perm"] .seg-item');
      if (segBtn) {
        const val = segBtn.dataset.value;
        return segBtn.closest(".seg").dataset.seg === "harness-default"
          ? saveGlobalField({ default_harness: val }, `默认 Harness 为 ${val}`)
          : saveGlobalField({ permission_mode: val }, `默认权限为${PERM_LABEL[val] || val}`);
      }
      const testBtn = e.target.closest("[data-harness-test]");
      if (!testBtn) return;
      const hid = testBtn.dataset.harnessTest, model = (testBtn.closest("form")?.elements.namedItem("model")?.value || "").trim();
      testBtn.disabled = true;
      state.testResults[hid] = { ok: true, text: `正在测试 ${hid}…` };
      if (state.systemContainer) renderSystemSection(state.systemContainer);
      try {
        const res = await apiPost("/api/agent/test", { harness: hid, model });
        state.testResults[hid] = { ok: true, text: `测试通过 · ${(res.duration_ms / 1000).toFixed(1)}s · 回复「${res.reply || "OK"}」` };
        notifyToast(`${hid} 测试通过`);
      } catch (err) {
        state.testResults[hid] = { ok: false, text: `测试失败：${err.message}` };
        notifyToast(`${hid} 测试失败`);
      }
      if (state.systemContainer) renderSystemSection(state.systemContainer);
    });
    stage?.addEventListener("submit", async (e) => {
      const form = e.target.closest("form[data-harness-form]");
      if (!form) return;
      e.preventDefault();
      const hid = form.dataset.harnessForm, effEl = form.elements.namedItem("effort");
      await saveGlobalField({ harnesses: { [hid]: { enabled: Boolean(form.elements.namedItem("enabled")?.checked), model: (form.elements.namedItem("model")?.value || "").trim(), binary: (form.elements.namedItem("binary")?.value || "").trim(), ...(effEl ? { effort: effEl.value || "" } : {}) } } }, `${hid} 配置`);
    });
  }

  function init({ toast, refresh } = {}) {
    if (typeof toast === "function") notifyToast = toast;
    if (typeof refresh === "function") onDataRefresh = refresh;
    bindSystemDelegates();
  }

  global.PersonOSChat = {
    init, mountMainPage, mountSystemSection, loadConfig,
    ensureMainThread: () => (isViewingLegacy() ? loadMainThread() : Promise.resolve()),
    onHubReconnected: () => { if (state.mainMounted && !state.streaming) syncThreadPreservingDraft({ expectQueuedResume: false }).catch(() => {}); },
  };
})(window);
