#!/usr/bin/env node
/**
 * Zero-dependency Web Studio E2E & visual screenshot test harness.
 * Drives headless Google Chrome via CDP over native Node WebSocket against an isolated `ui_test_hub.py`.
 *
 * Usage:
 *   node scripts/test_web_ui.mjs --out-dir <dir>
 */

import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");

function parseArgs(argv) {
  let outDir = path.join(ROOT, "hub", "data", "ui_test_runs", "latest");
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === "--out-dir" && argv[i + 1]) {
      outDir = path.resolve(argv[++i]);
    }
  }
  return { outDir };
}

function findChrome() {
  const candidates = [
    process.env.CHROME_BIN,
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
  ].filter(Boolean);
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  throw new Error("未找到 Google Chrome，可设置环境变量 CHROME_BIN 指定路径");
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

function startTestHub() {
  return new Promise((resolve, reject) => {
    const proc = spawn("python3", [path.join(ROOT, "scripts", "ui_test_hub.py")], {
      cwd: ROOT,
      stdio: ["ignore", "pipe", "pipe"],
    });
    let buf = "";
    let errBuf = "";
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        proc.kill("SIGTERM");
        reject(new Error(`ui_test_hub 启动超时: ${errBuf}`));
      }
    }, 15000);

    proc.stdout.on("data", (chunk) => {
      buf += chunk.toString("utf8");
      const nl = buf.indexOf("\n");
      if (nl !== -1 && !settled) {
        settled = true;
        clearTimeout(timer);
        try {
          const info = JSON.parse(buf.slice(0, nl).trim());
          resolve({ proc, info });
        } catch (e) {
          proc.kill("SIGTERM");
          reject(new Error(`ui_test_hub 输出解析失败: ${buf}`));
        }
      }
    });
    proc.stderr.on("data", (chunk) => {
      errBuf += chunk.toString("utf8");
    });
    proc.on("exit", (code) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error(`ui_test_hub 异常退出 (${code}): ${errBuf}`));
      }
    });
  });
}

function startHeadlessChrome(chromeBin) {
  return new Promise((resolve, reject) => {
    const profileDir = fs.mkdtempSync(path.join(os.tmpdir(), "personos-chrome-"));
    const args = [
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-extensions",
      "--disable-background-networking",
      "--window-size=1440,900",
      "--remote-debugging-port=0",
      `--user-data-dir=${profileDir}`,
      "about:blank",
    ];
    const proc = spawn(chromeBin, args, { stdio: ["ignore", "pipe", "pipe"] });
    let errBuf = "";
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        proc.kill("SIGTERM");
        reject(new Error(`Headless Chrome 启动超时: ${errBuf}`));
      }
    }, 15000);

    proc.stderr.on("data", (chunk) => {
      errBuf += chunk.toString("utf8");
      const m = errBuf.match(/DevTools listening on (ws:\/\/127\.0\.0\.1:(\d+)\/\S+)/);
      if (m && !settled) {
        settled = true;
        clearTimeout(timer);
        resolve({ proc, port: Number(m[2]), browserWsUrl: m[1], profileDir });
      }
    });
    proc.on("exit", (code) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error(`Headless Chrome 异常退出 (${code}): ${errBuf}`));
      }
    });
  });
}

class CDPClient {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
  }

  async connect() {
    this.ws = new WebSocket(this.wsUrl);
    await new Promise((resolve, reject) => {
      this.ws.addEventListener("open", () => resolve(), { once: true });
      this.ws.addEventListener("error", (e) => reject(e), { once: true });
    });
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(`CDP ${msg.error.code}: ${msg.error.message}`));
        else resolve(msg.result || {});
      } else if (msg.method) {
        const set = this.listeners.get(msg.method);
        if (set) for (const fn of set) fn(msg.params || {});
      }
    });
  }

  on(method, fn) {
    if (!this.listeners.has(method)) this.listeners.set(method, new Set());
    this.listeners.get(method).add(fn);
  }

  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async evalJS(expression) {
    const res = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (res.exceptionDetails) {
      throw new Error(`JS eval error: ${res.exceptionDetails.text || JSON.stringify(res.exceptionDetails)}`);
    }
    return res.result ? res.result.value : undefined;
  }

  async waitFor(predicateJS, { timeoutMs = 8000, intervalMs = 120, desc = predicateJS } = {}) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      const ok = await this.evalJS(`Boolean(${predicateJS})`);
      if (ok) return true;
      await sleep(intervalMs);
    }
    throw new Error(`等待超时 (${timeoutMs}ms): ${desc}`);
  }

  async screenshot(filePath) {
    const { data } = await this.send("Page.captureScreenshot", { format: "png" });
    fs.writeFileSync(filePath, Buffer.from(data, "base64"));
  }

  close() {
    try {
      this.ws?.close();
    } catch {}
  }
}

function assert(cond, msg) {
  if (!cond) throw new Error(`断言失败: ${msg}`);
}

async function run() {
  const { outDir } = parseArgs(process.argv);
  fs.mkdirSync(outDir, { recursive: true });

  const chromeBin = findChrome();
  const { proc: hubProc, info: hub } = await startTestHub();
  let chrome = null;
  let cdp = null;
  const screenshots = [];

  try {
    chrome = await startHeadlessChrome(chromeBin);
    // Get page target WebSocket URL
    const targetsResp = await fetch(`http://127.0.0.1:${chrome.port}/json/list`);
    const targets = await targetsResp.json();
    const pageTarget = targets.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
    if (!pageTarget) throw new Error("未找到可用的 Chrome Page Target");

    cdp = new CDPClient(pageTarget.webSocketDebuggerUrl);
    await cdp.connect();
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Network.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1440,
      height: 900,
      deviceScaleFactor: 2,
      mobile: false,
    });

    const jsErrors = [];
    const apiErrors = [];
    cdp.on("Runtime.exceptionThrown", (p) => {
      jsErrors.push(p.exceptionDetails?.text || JSON.stringify(p.exceptionDetails));
    });
    cdp.on("Runtime.consoleAPICalled", (p) => {
      if (p.type === "error") {
        jsErrors.push((p.args || []).map((a) => a.value || a.description || "").join(" "));
      }
    });
    cdp.on("Network.responseReceived", (p) => {
      const url = p.response?.url || "";
      const status = p.response?.status || 0;
      if (url.includes("/api/") && status >= 400) {
        apiErrors.push(`${status} ${url}`);
      }
    });

    // 1. Open Web Studio (#chat default)
    await cdp.send("Page.navigate", { url: `${hub.url}/#chat` });
    await cdp.waitFor('document.querySelector("#chat-input") && document.querySelectorAll("#chat-model-select option").length >= 2', {
      desc: "Chat 页面与模型下拉列表加载完成",
    });
    await sleep(300);

    // Verify single-main-session full-width layout (no persistent sidebar / new-thread button)
    const singleMainCheck = await cdp.evalJS(`(() => {
      const heading = document.querySelector("#chat-thread-heading")?.innerText?.trim() || "";
      return {
        hasSidebar: Boolean(document.querySelector(".chat-sidebar")),
        hasNewBtn: Boolean(document.querySelector("#chat-new-btn")),
        hasCompactBtn: Boolean(document.querySelector("#chat-compact-btn")),
        hasArchiveBtn: Boolean(document.querySelector("#chat-archive-drawer-btn")),
        heading,
      };
    })()`);
    assert(!singleMainCheck.hasSidebar, "单主会话模式不应渲染常驻左侧会话栏");
    assert(!singleMainCheck.hasNewBtn, "单主会话模式不应渲染新建对话按钮");
    assert(singleMainCheck.hasCompactBtn, "缺少整理上下文按钮 #chat-compact-btn");
    assert(singleMainCheck.hasArchiveBtn, "缺少历史归档按钮 #chat-archive-drawer-btn");
    assert(singleMainCheck.heading.includes("PersonOS 主对话"), `主会话标题异常: ${singleMainCheck.heading}`);

    // Verify composer geometry on Desktop (must sit in bottom half, never floating at top!)
    const desktopComposer = await cdp.evalJS(`(() => {
      const r = document.querySelector("#chat-input").getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, width: r.width, height: r.height, vh: window.innerHeight, overflow: document.documentElement.scrollWidth - window.innerWidth };
    })()`);
    assert(desktopComposer.top > desktopComposer.vh * 0.55, `Web 桌面输入框位置异常 (top=${desktopComposer.top}, vh=${desktopComposer.vh})`);
    assert(desktopComposer.overflow <= 2, `Web 桌面存在横向溢出 (${desktopComposer.overflow}px)`);

    // Select another model from dropdown to test model picker
    await cdp.evalJS(`(() => {
      const sel = document.querySelector("#chat-model-select");
      sel.value = "gemini-4-neon-high";
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    })()`);
    await sleep(250);

    // Simulate real user typing + Enter to send (including intake confirmation card trigger)
    await cdp.evalJS(`(() => {
      const ta = document.querySelector("#chat-input");
      ta.focus();
      ta.value = "帮我看下今天训练和补给";
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await cdp.send("Input.dispatchKeyEvent", {
      type: "keyDown",
      key: "Enter",
      code: "Enter",
      windowsVirtualKeyCode: 13,
      nativeVirtualKeyCode: 13,
    });
    await cdp.send("Input.dispatchKeyEvent", {
      type: "keyUp",
      key: "Enter",
      code: "Enter",
      windowsVirtualKeyCode: 13,
      nativeVirtualKeyCode: 13,
    });

    await cdp.waitFor(
      'document.querySelector("#chat-messages")?.innerText.includes("核心结论") && document.querySelector("#chat-messages")?.innerText.includes("已通过端到端测试")',
      { timeoutMs: 10000, desc: "Web SSE 流式回复渲染完成" }
    );
    await sleep(350);

    const chatCheck = await cdp.evalJS(`(() => {
      const text = document.querySelector("#chat-messages").innerText;
      const inputVal = document.querySelector("#chat-input").value;
      const hasCard = Boolean(document.querySelector(".chat-intake-card, [data-card-id]"));
      const hasCarbsCard = hasCard && text.includes("碳水") && text.includes("米饭");
      const hasCode = Boolean(document.querySelector("#chat-messages pre, #chat-messages code"));
      return { textLen: text.length, inputVal, hasCard, hasCarbsCard, hasCode, hasRawFileUrl: text.includes("file:///"), hasNaN: /\\bNaN\\b/.test(text) };
    })()`);
    assert(chatCheck.inputVal.trim() === "", `回车发送后输入框未清空: ${JSON.stringify(chatCheck.inputVal)}`);
    assert(chatCheck.hasCard, "饮食确认卡片未渲染");
    assert(chatCheck.hasCarbsCard, "饮食确认卡片未包含碳水项");
    assert(chatCheck.hasCode, "回复中的代码块未渲染");
    assert(!chatCheck.hasRawFileUrl, "回复文本泄漏了 file:/// 路径");
    assert(!chatCheck.hasNaN, "对话页出现 NaN");

    const sChatDesktop = path.join(outDir, "web_01_chat_desktop.png");
    await cdp.screenshot(sChatDesktop);
    screenshots.push(sChatDesktop);

    // 1b. Verify Quote-Reply via text selection popover -> composer quote tray -> sent user quote bubble
    await cdp.evalJS(`(() => {
      const li = document.querySelector("#chat-messages .chat-prose li");
      if (!li) throw new Error("找不到可划选的回复列表项");
      const range = document.createRange();
      range.selectNodeContents(li);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      document.querySelector("#chat-messages").dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    })()`);
    await cdp.waitFor('!document.querySelector("#chat-quote-popover").hidden', {
      timeoutMs: 4000,
      desc: "划选文字后出现引用回复浮层",
    });
    const popRect = await cdp.evalJS(`(() => {
      const el = document.querySelector("#chat-quote-popover");
      const r = el.getBoundingClientRect();
      const cx = r.left + r.width / 2;
      const cy = r.top + r.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      return { cx, cy, w: r.width, h: r.height, unoccluded: Boolean(hit && (hit === el || el.contains(hit))) };
    })()`);
    assert(popRect.w > 10 && popRect.h > 10 && popRect.unoccluded, `引用回复浮层被遮挡或不可点: ${JSON.stringify(popRect)}`);
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: popRect.cx, y: popRect.cy, button: "left", clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: popRect.cx, y: popRect.cy, button: "left", clickCount: 1 });
    await cdp.waitFor('!document.querySelector("#chat-quote-tray").hidden', {
      timeoutMs: 3000,
      desc: "输入框上方出现引用预览条",
    });
    await cdp.evalJS(`(() => {
      const ta = document.querySelector("#chat-input");
      ta.focus();
      ta.value = "针对这条细说一下";
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
    await cdp.waitFor(
      'document.querySelectorAll(".chat-user-quote").length >= 1 && document.querySelector("#chat-messages").innerText.includes("针对引用片段的补充")',
      { timeoutMs: 10000, desc: "引用回复渲染并收到回复" }
    );
    await sleep(250);

    // 1c. Verify Mid-Run Sending (Queue while streaming!) + auto-drain execution
    await cdp.evalJS(`(() => {
      const ta = document.querySelector("#chat-input");
      ta.focus();
      ta.value = "排队测试：先分析本周训练负荷";
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
    await cdp.waitFor('!document.querySelector("#chat-stop-btn").hidden', {
      timeoutMs: 5000,
      desc: "慢速回复进入流式执行状态",
    });
    // Send a second follow-up WHILE streaming!
    await cdp.evalJS(`(() => {
      const ta = document.querySelector("#chat-input");
      ta.focus();
      ta.value = "执行中追加一条提问";
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
    await cdp.waitFor('!document.querySelector("#chat-queue-tray").hidden && document.querySelector("#chat-queue-tray").innerText.includes("执行中追加一条提问")', {
      timeoutMs: 5000,
      desc: "执行中发送成功进入待发送队列",
    });
    const sChatQueue = path.join(outDir, "web_02_chat_queue_quote.png");
    await cdp.screenshot(sChatQueue);
    screenshots.push(sChatQueue);
    // Wait for BOTH the slow turn and the queued follow-up turn to finish automatically
    await cdp.waitFor(
      'document.querySelector("#chat-stop-btn").hidden && document.querySelector("#chat-messages").innerText.includes("已收到「执行中追加一条提问」")',
      { timeoutMs: 15000, desc: "排队消息在当前回复结束后自动执行完成" }
    );

    // 1d. Verify Autonomous Background Subagent Dispatch + Inspector Drawer
    await cdp.evalJS(`(() => {
      const ta = document.querySelector("#chat-input");
      ta.focus();
      ta.value = "派后台子任务分析近4周训练";
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
    await cdp.waitFor('document.querySelectorAll(".subagent-card").length >= 1', {
      timeoutMs: 8000,
      desc: "主会话立即返回后台子任务卡片（不阻塞）",
    });
    await cdp.evalJS(`document.querySelector("[data-open-subagent]").click()`);
    await cdp.waitFor('!document.querySelector("#chat-subagents-panel").hidden && document.querySelector("#chat-subagents-panel").innerText.includes("结论摘要")', {
      timeoutMs: 10000,
      desc: "后台子 Agent 独立执行完成并展示结论摘要",
    });
    await sleep(300);
    const sSubagents = path.join(outDir, "web_03_subagents.png");
    await cdp.screenshot(sSubagents);
    screenshots.push(sSubagents);
    await cdp.evalJS(`document.querySelector("#subagents-panel-close").click()`);
    await sleep(200);

    // 1e. Verify @ Session Picker button opens A2A session picker cleanly without layout issues
    await cdp.evalJS(`document.querySelector("#chat-mention-btn").click()`);
    await cdp.waitFor('!document.querySelector("#chat-session-picker").hidden', {
      timeoutMs: 4000,
      desc: "点击 @ 按钮展开 A2A 会话引用选择器",
    });
    await cdp.evalJS(`document.querySelector("#chat-session-picker-close").click()`);
    await sleep(150);

    // 1f. Verify Context Meter popover + Active Compaction (/compact button) + Rolling Summary + Archive Drawer
    await cdp.waitFor('!document.querySelector("#chat-context-meter").hidden && Boolean(document.querySelector("#chat-context-btn"))', {
      timeoutMs: 4000,
      desc: "上下文状态条显示当前窗口与水位",
    });
    await cdp.evalJS(`document.querySelector("#chat-compact-btn").click()`);
    await cdp.waitFor(
      'document.querySelectorAll(".chat-compaction-divider").length >= 1 && document.querySelector("#chat-messages").innerText.includes("开启第 2 窗口")',
      { timeoutMs: 8000, desc: "点击整理上下文后渲染第 2 窗口压缩分隔线" }
    );
    await cdp.evalJS(`document.querySelector("#chat-context-btn").click()`);
    await cdp.waitFor('Boolean(document.querySelector("#chat-insights-popover"))', {
      timeoutMs: 3000,
      desc: "展开主会话上下文统计浮层",
    });
    await cdp.evalJS(`document.querySelector("#chat-summary-toggle")?.click()`);
    await sleep(250);
    const insightsCheck = await cdp.evalJS(`(() => {
      const pop = document.querySelector("#chat-insights-popover");
      const text = pop ? pop.innerText : "";
      const epochBadge = document.querySelector("#chat-epoch-badge")?.innerText || "";
      return {
        text,
        epochBadge,
        hasEpoch2: text.includes("第 2 窗口"),
        hasWatermark: text.includes("估算水位"),
        hasSummaryBody: Boolean(document.querySelector(".chat-insights-summary-body")?.innerText?.trim()),
      };
    })()`);
    assert(insightsCheck.hasEpoch2, `压缩后统计浮层未显示第 2 窗口: ${insightsCheck.text}`);
    assert(insightsCheck.hasWatermark, `统计浮层缺少估算水位: ${insightsCheck.text}`);
    assert(insightsCheck.hasSummaryBody, "展开滚动记忆摘要后内容为空");
    assert(insightsCheck.epochBadge.includes("2"), `顶栏窗口徽章未更新: ${insightsCheck.epochBadge}`);
    const sCompacted = path.join(outDir, "web_03b_compacted_insights.png");
    await cdp.screenshot(sCompacted);
    screenshots.push(sCompacted);
    await cdp.evalJS(`document.querySelector("#chat-insights-close")?.click()`);
    await sleep(150);

    // Open & close History Archive Drawer
    await cdp.evalJS(`document.querySelector("#chat-archive-drawer-btn").click()`);
    await cdp.waitFor('!document.querySelector("#chat-archive-panel").hidden && document.querySelector("#chat-archive-panel").innerText.includes("PersonOS 主对话")', {
      timeoutMs: 4000,
      desc: "打开历史归档抽屉并展示唯一主会话与旧归档区",
    });
    await sleep(200);
    await cdp.evalJS(`document.querySelector("#archive-panel-close").click()`);
    await sleep(150);

    // 2. Verify 4-tab primary navigation (对话 | 今天 | 身体 | 财务) & navigate across every domain tab
    const navTabs = await cdp.evalJS(`Array.from(document.querySelectorAll("nav.tabs a.tab")).map((a) => ({ nav: a.dataset.nav, text: a.innerText.trim() }))`);
    assert(
      navTabs.length === 4 && navTabs.map((t) => t.nav).join(",") === "chat,today,body,finance",
      `顶部主导航应瘦身为 4 Tab (chat,today,body,finance)，实际: ${JSON.stringify(navTabs)}`
    );

    const tabChecks = [
      { nav: "today", page: "#page-today", file: "web_04_today.png", require: ["蛋白建议", "碳水建议", "为你精选", "打开原文", "财务", "定时任务"], forbid: ["饮水", "undefined", "NaN"] },
      { nav: "body", page: "#page-body", file: "web_05_body.png", require: ["蛋白建议", "碳水建议"], forbid: ["饮水", "undefined", "NaN"] },
      { nav: "finance", page: "#page-finance", file: "web_06_finance_overview.png", require: ["总览", "投资", "收支", "净资产", "资产结构", "流动现金"], forbid: ["undefined", "NaN"] },
    ];
    for (const tc of tabChecks) {
      await cdp.evalJS(`document.querySelector('a.tab[data-nav="${tc.nav}"]').click()`);
      await cdp.waitFor(`!document.querySelector("${tc.page}").hidden && document.querySelector("${tc.page}").innerText.trim().length > 20`, {
        desc: `Web ${tc.nav} 页面渲染`,
      });
      await sleep(350);
      const pageState = await cdp.evalJS(`(() => {
        const el = document.querySelector("${tc.page}");
        return {
          text: el.innerText,
          overflow: document.documentElement.scrollWidth - window.innerWidth,
        };
      })()`);
      assert(pageState.overflow <= 2, `Web ${tc.nav} 页存在横向溢出 (${pageState.overflow}px)`);
      for (const req of tc.require || []) {
        assert(
          pageState.text.includes(req),
          `Web ${tc.nav} 页缺少预期内容 "${req}"（实际文本前 240 字: ${JSON.stringify(pageState.text.slice(0, 240))}；jsErrors=${JSON.stringify(jsErrors)}；apiErrors=${JSON.stringify(apiErrors)}）`
        );
      }
      for (const bad of tc.forbid) {
        assert(!pageState.text.includes(bad), `Web ${tc.nav} 页出现非法字符串 "${bad}"`);
      }
      const p = path.join(outDir, tc.file);
      await cdp.screenshot(p);
      screenshots.push(p);

      if (tc.nav === "today") {
        // Verify curated feed mutations & sheets run against isolated feed_data with zero errors
        await cdp.evalJS(`document.querySelector('[data-feed-save="fd_e2e_1"]').click()`);
        await cdp.waitFor(`document.querySelector('[data-feed-save="fd_e2e_1"]')?.dataset.feedSaved === "1"`, {
          timeoutMs: 6000,
          desc: "精选条目点击收藏后状态更新为已收藏",
        });
        await cdp.evalJS(`document.querySelector('[data-feed-sources="1"]').click()`);
        await cdp.waitFor(`document.querySelector("#sheet").classList.contains("is-open") && document.querySelector("#sheet").innerText.includes("已配置")`, {
          timeoutMs: 4000,
          desc: "打开内容源管理弹窗",
        });
        await cdp.evalJS(`document.querySelector("#sheet-close").click()`);
        await sleep(200);
      }
    }

    // 2a. Finance 3-segment switcher (投资 + 收支) + Balance Calibration Sheet + legacy route redirects
    await cdp.evalJS(`document.querySelector('#page-finance [data-seg="finance-scope"] button[data-value="investing"]').click()`);
    await cdp.waitFor('document.querySelector("#page-finance").innerText.includes("公司研究")', {
      timeoutMs: 6000,
      desc: "财务 -> 投资分段渲染完成",
    });
    await sleep(350);
    const finInvCheck = await cdp.evalJS(`({ text: document.querySelector("#page-finance").innerText, overflow: document.documentElement.scrollWidth - window.innerWidth })`);
    assert(finInvCheck.overflow <= 2, `Web 财务/投资段存在横向溢出 (${finInvCheck.overflow}px)`);
    assert(!finInvCheck.text.includes("undefined") && !finInvCheck.text.includes("NaN"), "Web 财务/投资段出现非法字符");
    const sFinInv = path.join(outDir, "web_06b_finance_investing.png");
    await cdp.screenshot(sFinInv);
    screenshots.push(sFinInv);

    await cdp.evalJS(`document.querySelector('#page-finance [data-seg="finance-scope"] button[data-value="cashflow"]').click()`);
    await cdp.waitFor(
      'document.querySelector("#page-finance").innerText.includes("账户与负债快照") && document.querySelector("#page-finance").innerText.includes("历史消费占比")',
      { timeoutMs: 6000, desc: "财务 -> 收支分段渲染账户快照与消费占比" }
    );
    await sleep(350);
    const finCfCheck = await cdp.evalJS(`({ text: document.querySelector("#page-finance").innerText, overflow: document.documentElement.scrollWidth - window.innerWidth })`);
    assert(finCfCheck.overflow <= 2, `Web 财务/收支段存在横向溢出 (${finCfCheck.overflow}px)`);
    for (const req of ["账户与负债快照", "招行储蓄卡", "历史消费占比", "每月消费占比", "转账与资金往来"]) {
      assert(finCfCheck.text.includes(req), `Web 财务/收支段缺少预期内容 "${req}"`);
    }
    for (const bad of ["undefined", "NaN", "gmail_receipt", "cmb_chatdb_sms"]) {
      assert(!finCfCheck.text.includes(bad), `Web 财务/收支段出现非法字符串 "${bad}"`);
    }
    const sFinCf = path.join(outDir, "web_07_finance_cashflow.png");
    await cdp.screenshot(sFinCf);
    screenshots.push(sFinCf);

    // Tap account row -> open minimal balance calibration sheet -> submit updated balance -> verify live update
    await cdp.evalJS(`document.querySelector('[data-balance-account="cmb_debit"]').click()`);
    await cdp.waitFor('document.querySelector("#sheet").classList.contains("is-open") && Boolean(document.querySelector("#finance-balance-form"))', {
      timeoutMs: 4000,
      desc: "点击账户行打开极简余额校准弹窗",
    });
    await sleep(250);
    const sBalSheet = path.join(outDir, "web_07c_balance_sheet.png");
    await cdp.screenshot(sBalSheet);
    screenshots.push(sBalSheet);

    await cdp.evalJS(`(() => {
      const inp = document.querySelector('#finance-balance-form input[name="balance_cny"]');
      inp.value = "66000";
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      document.querySelector('#finance-balance-form button[type="submit"]').click();
    })()`);
    await cdp.waitFor('!document.querySelector("#sheet").classList.contains("is-open")', {
      timeoutMs: 8000,
      desc: "余额校准保存后弹窗自动关闭",
    });
    await sleep(350);
    const updatedCashText = await cdp.evalJS(`document.querySelector("#page-finance").innerText`);
    assert(updatedCashText.includes("66.0K") || updatedCashText.includes("66,000"), `余额校准后界面未刷新最新余额: ${updatedCashText.slice(0, 300)}`);

    // Verify legacy route redirects (#investing & #cashflow -> #finance/<segment>)
    await cdp.evalJS(`location.hash = "#investing"`);
    await cdp.waitFor('location.hash === "#finance/investing" && !document.querySelector("#page-finance").hidden', {
      timeoutMs: 4000,
      desc: "旧路由 #investing 平滑重定向至 #finance/investing",
    });
    await cdp.evalJS(`location.hash = "#cashflow"`);
    await cdp.waitFor('location.hash === "#finance/cashflow" && !document.querySelector("#page-finance").hidden', {
      timeoutMs: 4000,
      desc: "旧路由 #cashflow 平滑重定向至 #finance/cashflow",
    });

    // 2b. Navigate to Scheduled Tasks (#routines) and verify minimal grouped list + detail sheet + zero raw com.* IDs
    await cdp.evalJS(`location.hash = "#routines"`);
    await cdp.waitFor('!document.querySelector("#page-routines").hidden && document.querySelectorAll("#page-routines .rt-row").length >= 4', {
      timeoutMs: 6000,
      desc: "定时任务页渲染单层分组列表",
    });
    await sleep(350);
    const routinesState = await cdp.evalJS(`(() => {
      const page = document.querySelector("#page-routines");
      const sysFold = document.querySelector("#routines-sys-fold");
      let expandedSysText = "";
      if (sysFold) {
        sysFold.open = true;
        expandedSysText = sysFold.innerText || "";
        sysFold.open = false;
      }
      return {
        text: page.innerText,
        expandedSysText,
        rowCount: page.querySelectorAll(".rt-row").length,
        hasTimeline: Boolean(page.querySelector(".timeline-list")),
        overflow: document.documentElement.scrollWidth - window.innerWidth,
      };
    })()`);
    assert(routinesState.overflow <= 2, `Web 定时任务页存在横向溢出 (${routinesState.overflow}px)`);
    assert(!routinesState.hasTimeline && !routinesState.text.includes("即将执行"), "Web 定时任务页不应保留重复的「即将执行」区块");
    for (const req of ["定时任务", "下次执行", "+ 新建任务", "每日晨报与饮食目标", "周日训练复盘", "工作日晨间训练与账单速览", "待确认草稿", "确认计划", "最近运行记录"]) {
      assert(routinesState.text.includes(req), `Web 定时任务页缺少预期内容 "${req}"`);
    }
    for (const bad of ["undefined", "NaN", "本机脚本 · 0 token", "com.personos.", "com.body-tracing.", "com.local."]) {
      assert(!routinesState.text.includes(bad), `Web 定时任务页出现非法字符串 "${bad}"`);
      assert(!routinesState.expandedSysText.includes(bad), `Mac 后台同步展开区出现非法字符串 "${bad}"`);
    }
    await cdp.waitFor('!document.querySelector("#toast")?.classList.contains("is-visible")', {
      timeoutMs: 4500,
      desc: "等待上一操作提示消失后截取定时任务页",
    }).catch(() => {});
    const sRoutines = path.join(outDir, "web_07b_routines.png");
    await cdp.screenshot(sRoutines);
    screenshots.push(sRoutines);

    // 2c. Click routine row -> open Task Detail Sheet -> inspect -> open full report -> confirm draft
    await cdp.evalJS(`document.querySelector('[data-routine-detail="weekly_training_plan"]')?.click()`);
    await cdp.waitFor('document.querySelector("#sheet").classList.contains("is-open") && document.querySelector("#sheet").innerText.includes("排期与方式")', {
      timeoutMs: 5000,
      desc: "点击任务行打开右侧任务详情 Sheet 抽屉",
    });
    await sleep(300);
    const detailText = await cdp.evalJS(`document.querySelector("#sheet").innerText`);
    for (const req of ["下周训练课表草稿", "排期与方式", "下次执行", "执行方式", "提醒策略", "查看完整报告", "立即运行", "修改排期", "跟 AI 聊"]) {
      assert(detailText.includes(req), `任务详情抽屉缺少预期内容 "${req}"`);
    }
    const sRoutineDetail = path.join(outDir, "web_07d_routine_detail.png");
    await cdp.screenshot(sRoutineDetail);
    screenshots.push(sRoutineDetail);

    await cdp.evalJS(`document.querySelector('#sheet [data-doc]')?.click()`);
    await cdp.waitFor('document.querySelector("#sheet").classList.contains("is-open") && document.querySelector("#sheet-routine-confirm [data-routine-confirm]") !== null', {
      timeoutMs: 5000,
      desc: "从任务详情进入草稿全文 Sheet 并渲染确认操作条",
    });
    await sleep(250);
    await cdp.evalJS(`document.querySelector('#sheet-routine-confirm [data-routine-confirm][data-confirm-action="confirm"]')?.click()`);
    await cdp.waitFor('document.querySelector("#sheet-routine-confirm")?.innerText.includes("已确认")', {
      timeoutMs: 6000,
      desc: "点击草稿确认按钮后实时切换为已确认",
    });
    await cdp.evalJS(`document.querySelector("#sheet-close")?.click()`);
    await sleep(250);

    // 3. Mobile viewport check (390x844) on #routines & #chat
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 390,
      height: 844,
      deviceScaleFactor: 2,
      mobile: true,
    });
    await sleep(300);
    await cdp.waitFor('!document.querySelector("#toast")?.classList.contains("is-visible")', {
      timeoutMs: 4500,
      desc: "等待确认提示消失后截取移动端定时任务页",
    }).catch(() => {});
    const routinesMobileOverflow = await cdp.evalJS(`document.documentElement.scrollWidth - window.innerWidth`);
    assert(routinesMobileOverflow <= 2, `Web 移动端定时任务页存在横向溢出 (${routinesMobileOverflow}px)`);
    const sRoutinesMobile = path.join(outDir, "web_08b_routines_mobile.png");
    await cdp.screenshot(sRoutinesMobile);
    screenshots.push(sRoutinesMobile);
    await cdp.evalJS(`document.querySelector('a.tabbar-item[data-nav="chat"]').click()`);
    await sleep(350);
    const mobileGeom = await cdp.evalJS(`(() => {
      const r = document.querySelector("#chat-input").getBoundingClientRect();
      const sb = document.querySelector("#chat-send-btn").getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, width: r.width, sendRight: sb.right, vw: window.innerWidth, vh: window.innerHeight, overflow: document.documentElement.scrollWidth - window.innerWidth };
    })()`);
    assert(mobileGeom.top > mobileGeom.vh * 0.55 && mobileGeom.bottom <= mobileGeom.vh + 2, `Web 移动端输入框位置异常: ${JSON.stringify(mobileGeom)}`);
    assert(mobileGeom.sendRight <= mobileGeom.vw + 1 && mobileGeom.width >= 100, `Web 移动端发送按钮或输入框被裁切: ${JSON.stringify(mobileGeom)}`);
    assert(mobileGeom.overflow <= 2, `Web 移动端存在横向溢出 (${mobileGeom.overflow}px)`);
    const sChatMobile = path.join(outDir, "web_08_chat_mobile.png");
    await cdp.screenshot(sChatMobile);
    screenshots.push(sChatMobile);

    assert(jsErrors.length === 0, `Web 页面出现 JS 报错: ${jsErrors.join(" | ")}`);
    assert(apiErrors.length === 0, `Web 页面出现 API 报错: ${apiErrors.join(" | ")}`);

    const report = { ok: true, screenshots, checks: { desktopComposer, chatCheck, mobileGeom } };
    fs.writeFileSync(path.join(outDir, "web_report.json"), JSON.stringify(report, null, 2));
    console.log(`✓ Web Studio E2E 通过（${screenshots.length} 张截图已保存到 ${outDir}）`);
    for (const s of screenshots) console.log(`  - ${s}`);
  } finally {
    cdp?.close();
    if (chrome) {
      try {
        chrome.proc.kill("SIGTERM");
      } catch {}
      try {
        fs.rmSync(chrome.profileDir, { recursive: true, force: true });
      } catch {}
    }
    try {
      hubProc.kill("SIGTERM");
    } catch {}
  }
}

run().catch((err) => {
  console.error(`✗ Web Studio E2E 失败: ${err.message}`);
  process.exit(1);
});
