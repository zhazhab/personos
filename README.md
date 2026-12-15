# personos

统一管理个人数据的顶层 iCloud 项目：以「统一入口与只读聚合 + 领域子系统独立演进」收口身体追踪、资产账本、投资知识库及未来新增个人数据域。

## 目录结构

```text
personos/
├── AGENTS.md           # 统一 AI 入口协议、路由规则与隐私红线
├── DESIGN.md           # Web Studio 与 iOS 共用的设计规范（iOS 设计哲学、信息架构、文案与交互）
├── registry.json       # 现役数据域注册清单（路径、快照契约、新鲜度阈值）
├── profile/            # 跨领域个人基线与周期复盘索引（Git 仅跟踪 *.example.* 模板，本地 USER.md/goals.json 已 .gitignore）
├── hub/                # 跨领域只读聚合器、巡检与本地统一指挥台（零第三方 Python 依赖）
│   ├── aggregate.py    # 汇总各域只读快照，生成本机简报 hub/data/brief--<host>.json
│   ├── body_service.py # 进程内身体域桥接服务（直接调用 domains/body-tracing 域模块，无需独立 :8785）
│   ├── doctor.py       # 巡检路径、同步健康度、新鲜度、LaunchAgent 指向与最近退出码、Skill 指向
│   ├── goals.py        # 长期目标进度引擎（功体比 / 体重趋势 / 睡眠 / 蛋白，目标参数见 profile/goals.json）
│   ├── server.py       # 唯一常驻统一后端服务（:8790，Web Studio 仅本机，--lan 开放 /api/v1/* 给 iOS）
│   ├── web/            # PersonOS Studio 交互前端（今日脉搏 / 身体实验室 / 投资星图 / 账单监控 / 例行任务 / 系统神经）
│   └── data/           # 本机派生缓存（.gitignore，可随时重建）
├── routines/           # 定时例行任务调度器与训练复盘/计划引擎（LaunchAgent 15m 轮询 + 休眠唤醒补跑）
│   ├── config.json     # 任务排期与开关（周日 20:00 运动复盘 / 20:30 下周联合训练计划，可直接在 Studio 修改）
│   ├── runner.py       # 统一 CLI 与后台调度入口（--due / --run / --list）
│   ├── tasks/          # 内置任务（骑行 × 力量 × Apple 健康联动复盘与只读计划草稿）
│   └── data/           # 本机单写者运行状态与 Markdown 报告归档（.gitignore）
├── scripts/
│   ├── install-macos.sh # 一键在本机注册/刷新各域 LaunchAgent（含 --routines）
│   └── check.sh        # 一键自检（只读）
└── domains/            # 现役业务域（顶层 .gitignore，各自独立 Git 仓）
    ├── body-tracing/   # 公路骑行 + 力量训练 + Apple 健康（读写与遥测已合并进 Hub :8790，仅留定时同步）
    ├── portfolio/      # Rust 资产账本（默认仅后台定时同步 refresh/cleanup；需要记账/对账时再按需起看板）
    └── llm-wiki/       # Obsidian 投资研究知识库（与 ../portfolio 只读衔接）
```

## 常用命令

```sh
# 启动 PersonOS 本地统一指挥台前端（http://127.0.0.1:8790/，仅本机只读）
python3 hub/server.py --open

# 生成并查看跨领域综合简报（只读，不修改任何域数据）
python3 hub/aggregate.py --markdown

# 体检全部数据域路径、新鲜度、同步状态与本机 LaunchAgent 指向
python3 hub/doctor.py

# 查看长期目标进度（数据不足时会直接说明缺什么）
python3 hub/goals.py

# 改完代码后一键自检（单测 + 编译 + 前端语法，加 --ios 再做 iOS 类型检查）
./scripts/check.sh

# 查看或手动触发定时例行任务（周复盘 / 下周联合训练计划）
python3 routines/runner.py --list
python3 routines/runner.py --run weekly_training_review --no-sync

# 当前 Mac 一键重绑后台服务（唯一常驻后端架构：仅个人 Mac 跑 :8790）
./scripts/install-macos.sh --portfolio      # 仅重绑 Portfolio 后台同步（工作 Mac 可加 --portfolio-ui）
./scripts/install-macos.sh --routines       # 仅注册定时例行任务调度器
./scripts/install-macos.sh --all            # 个人 Mac：唯一后端 Hub (:8790) + Routines + 域定时同步（自动退休 :8785/:8765）
./scripts/install-macos.sh --all --ios      # 同时包含 iOS 客户端 7 天无线自动续签
```

## 双 Mac 使用约定

- **单主后端原则**：PersonOS 后端（`com.personos.hub :8790`、`heartbeat`、`routines`、`body-tracing.sync`、`ios-resign`）**仅常驻在个人 Mac**；工作 Mac 只按需跑 `portfolio` 与开 Obsidian，不常驻第二套 Hub，避免聊天/记忆/通知状态分裂。
- **单写者防冲突**：`portfolio` 的账本/设备缓存与 `personos/hub/data/brief--<host>.json` 均按设备独立写入，避免 iCloud 冲突副本。
- **Git 隔离**：`personos/` 仅跟踪顶层规范与脚本；`domains/` 下各现役项目保持独立 Git 仓与远端配置，私密账本与健康明细始终仅通过 iCloud 同步，不进 Git。
- **Obsidian**：打开 `personos/domains/llm-wiki/` 作为 Vault。
