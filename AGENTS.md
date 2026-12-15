# personos 工作约定

`personos` 是个人数据的统一顶层工作区，用来收口各现役数据域并提供统一的 AI 入口、只读跨领域聚合和双 Mac 运维脚本。保持轻量、说大白话、事实优先，不为了形式完备堆砌复杂流程。

## 0. 核心产品理念（最高准绳）

每次决定做什么、不做什么，以及如何设计和交互时，以以下三条为准：

1. **一个前台，终结多 App 跳转**：把关于“我”的数据、决策和思考收口到 PersonOS 这一个入口；外部专业 App（手表/Intervals.icu、训记、银行/邮箱、券商等）退居幕后，只承担底层采集与最终执行。
2. **反对无止尽的功能/界面适配**：不重造垂直 App，不为每个新字段无限堆页面和 Tab；界面只保留高频一眼看清和一键确认的操作，其余长尾查询、跨领域思考与执行由对话和后台任务承接。
3. **追求复利——持续学会“怎么用我的数据辅助我的决定”**：真正值得长期积累的三层底座是：
   - **个人数据（事实）**：新数据低成本接入，重点是让系统知道怎么读、怎么交叉印证；
   - **理论知识（方法论）**：持续沉淀经得起检验的领域理论与分析框架，避免临场泛泛而谈；
   - **决策与结果沉淀（个人经验）**：把重要决定、依据与前提记下来，事后拿真实回到系统里的数据复盘验证，让系统越用越懂你。

## 1. 先读什么（渐进式加载）

开始任务前，按需只读最小必要范围，不要全盘扫目录：

1. **确定路由**：阅读 `registry.json` 与精简热记忆 `profile/USER.md`，查看全部现役领域及其路径、入口文档与只读快照位置。
2. **跨领域问答 / 综合复盘 / 状态检查**：先运行或读取 `python3 hub/aggregate.py --markdown`（它会刷新本机单写者简报 `hub/data/brief--<hostname>.json`，并包含 `hub/goals.py` 算出的长期目标进度），再按需进入具体领域。
3. **单一领域任务**：直接进入对应 `domains/<domain>/` 并遵循该域的入口协议：
   - **身体 / 骑行 / 力量 / 睡眠恢复 / 饮水蛋白**：`domains/body-tracing/SKILL.md` + `DOSSIER.md` + `data/unified/snapshot.json`。
   - **资产持仓 / 净值 / 交易账本**：`domains/portfolio/README.md`；只读导出走 `domains/portfolio/devices/*/today.json`（选 `stale == false` 且 `generatedAt` 最新的一份）。
   - **公司研究 / 生意卡 / 买卖评估 / 投资待办**：`domains/llm-wiki/AGENTS.md`（纯公司经营研究保持价格盲，不读持仓、价格与决策日志）。
   - **账单 / 订阅 / 招商银行信用卡监控**：`domains/cashflow/README.md` + `data/snapshot.json`（原始账单与密码严格留在本地 `data/` 与钥匙串，不进 Git）。
   - **定时例行任务 / 周复盘 / 下周计划草稿**：`routines/README.md` + `routines/config.json` + `routines/data/runs/`（调度器只产出只读草稿，绝不自动写回训记或 Intervals.icu）。
   - **界面 / 交互改动（Web Studio 或 iOS App）**：先读 `DESIGN.md`，两端共用同一套信息架构、配色、文案和交互规则。

## 2. 边界与铁律

1. **单向只读聚合**：`hub/` 只能读取各域快照，绝不绕过领域代码直接修改 `domains/portfolio/ledger/`、`domains/body-tracing/data/`、`domains/cashflow/data/` 或 `domains/llm-wiki/20-wiki/`。
2. **隐私与 Git 隔离**：
   - 顶层 `personos` 只跟踪架构文档、`AGENTS.md`、`registry.json`、`profile/*.example.*`（个人真实的 `profile/USER.md` 与 `profile/goals.json` 已被 `.gitignore` 忽略，仅留本地/iCloud）、`hub/*.py`、`routines/`（代码与无隐私排期配置）与 `scripts/`；`domains/`、`hub/data/` 与 `routines/data/` 已被顶层 `.gitignore` 忽略。
   - `domains/` 下各现役项目保持独立 Git 仓与各自 `.gitignore`。
   - **绝不把精确持仓股数、成交价、成本、券商账号、敏感健康明细或密钥写入 `llm-wiki`、顶层 Markdown 或任何可能推送远端的 Git 提交中。**
3. **不读数据 = 不报数字**：引用任何训练指标、身体指标、净值状态或投资结论时，必须来自本次会话实际读取的本地文件，不凭记忆编造；数据存在滞后、冲突或 iCloud 未物化时直接说明。
4. **多 Mac 单写者原则**：顶层派生缓存按主机名写入 `hub/data/brief--<hostname>.json`，避免双 Mac 同时写入触发 iCloud 冲突副本；脚本与配置严禁硬编码 `/Users/<username>/...`。
5. **写入前确认**：涉及外部写回（如 Intervals.icu 课表、训记模版、Portfolio 交易录入、大范围修改生意卡或删除历史文件）必须先展示清晰摘要并获用户明确确认。

## 3. 接入新数据域

当出现新的个人数据域（如体检档案、个人文档、现金流等）并有首批真实数据时：

1. 在 `domains/<domain-id>/` 下建立该域目录与独立入口说明（`README.md` 或 `SKILL.md`）。
2. 提供一份稳定、可只读消费的摘要快照（JSON 或结构化 Markdown）。
3. 在 `registry.json` 追加登记；按需在 `hub/aggregate.py` 增加只读提取器。

## 4. 合入与发版前强制测试门禁（Harness + Web + iOS 截图验收）

**每次涉及 `hub/`、`hub/web/`、`ios/`、`tests/` 或 `scripts/` 的改动，在合入 Git、推送远端或无线安装到真机前，必须完整走完以下固定流程（不可跳过）**：

1. **执行全量门禁命令**：运行 `./scripts/check.sh --premerge`（已在 `.githooks/pre-push` 绑定）：
   - **后端 Harness 测试**（`tests/test_harness.py` 等）：覆盖 CLI 命令拼装、`<personos-context>` 增量快照、SSE `: open` / `: ping` 保活、同会话并发原子写与账单单测。
   - **Web Studio 前端 E2E 测试**（`scripts/test_web_ui.mjs`）：在隔离临时 Hub（`scripts/ui_test_hub.py`，不污染真实对话与个人数据）上用无头 Chrome 真实操作：校验输入框贴底位置、模型下拉切换、输入并回车发送、SSE 流式回复与代码块渲染、**执行中继续发送排队（待发送队列）**、**后台子 Agent 派发与详情查看**、**划选文字浮层引用回复**、遍历各域页面、校验桌面与移动端均无横向溢出和 JS/API 报错，输出 `web_*.png` 截图。
   - **iOS 模拟器 XCUITest 真实交互测试**（`scripts/test_ios_ui.sh` + `PersonOSUITests`）：在 iPhone 模拟器上真实点击模拟使用：校验顶栏模型胶囊（显示可读名称而非裸 ID）与底部输入框几何位置、真实输入并按键盘回车发送、校验 SSE 流式回复与饮食确认卡渲染、**执行中发送排队与待发送队列展示**、**派发/查看后台子 Agent 任务**、**选择片段引用回复与引用气泡渲染**、展开模型搜索面板与历史对话抽屉、遍历全部 5 个 Tab 与设置页，导出 `ios_*.png` 截图并写入 `hub/data/ui_test_runs/.ios_ui_verified.json` 验收戳（`resign_wifi.sh --force` 真机装机门禁强校验该验收戳，严禁 AI 传 `--skip-ui-check` 绕过）。
2. **强制人工 / Agent 肉眼核查截图**：
   - 测试脚本通过后，**必须逐张读取 `hub/data/ui_test_runs/latest/` 下的全部 `web_*.png` 和 `ios_*.png` 截图**（AI 用 `read_file` 看图，人直接打开预览），逐项核查：
     - 无半透明弹窗透色 / 背景按钮穿帮（Sheet 必须不透明分组底色）
     - 无 Toast / 浮层遮挡输入框或导航按钮
     - 无输入框飘顶、截断、异常滚动条或元素溢出
     - 无裸模型 ID、原始枚举（`red` / `poor` / `gmail_receipt`）或 `file:///` 路径泄漏
     - 新增交互（排队条、子任务卡片/面板、引用条/引用气泡）布局清晰可读
   - 确认全部截图无视觉缺陷后，**立即清理本次及历史测试截图目录**（删除 `hub/data/ui_test_runs/20*` 与 `latest` 软链，只保留 `.ios_ui_verified.json` 验收戳），再合入提交或执行 `ios/scripts/resign_wifi.sh --force` 安装到 iPhone。
   - `hub/data/ui_test_runs/` 已被 `.gitignore` 忽略，严禁将含个人数据视图的截图提交到 Git，也不要长期留在 iCloud 目录里占空间。

## 5. 默认 Worktree 开发与合入流程

**后续所有代码开发、重构与修复任务，默认在独立 Git Worktree 中完成，避免直接在主工作区主干上边改边试**：

1. **创建隔离 Worktree（放在 iCloud 目录之外）**：
   - 从主干分支（当前仓库默认分支为 `main`）切出独立任务分支与 worktree，目录统一放在 `~/Library/Caches/PersonOS/worktrees/<task-slug>`（避开 iCloud Drive 同步干扰与 Xcode 编译竞态）：
     `git worktree add -b feat/<task-slug> ~/Library/Caches/PersonOS/worktrees/<task-slug> main`
   - 若需在 worktree 中运行单测、Web/iOS E2E 或读取领域快照，建立软链指向主工作区 `domains/`（顶层 `.gitignore` 已忽略 `/domains`）：
     `ln -s "<main-repo>/domains" "<worktree>/domains"`
2. **在 Worktree 内开发与全量验证**：
   - 所有改动、单测、`./scripts/check.sh --premerge` 与截图肉眼核查均在 worktree 内完成，并按第 4 节清理临时截图目录。
   - 验证全部通过后，在任务分支精确暂存并提交。
3. **合入主干并立即销毁 Worktree**：
   - 回到主工作区主干（`main`），将任务分支快进或合入主干（优先先在 worktree 内 `git rebase main`，再在主工作区 `git merge --ff-only <branch>`）。
   - 若本次涉及 iOS 改动，将 worktree 刚通过门禁的 `hub/data/ui_test_runs/.ios_ui_verified.json` 同步到主工作区同路径，保证无线装机门禁直接通过。
   - 合入完成后，**立即销毁 worktree 并删除临时任务分支**：
     `git worktree remove <worktree-path> && git branch -d <branch> && git worktree prune`
