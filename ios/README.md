# PersonOS iOS 客户端

PersonOS 的原生 iOS 客户端（SwiftUI / iOS 17+），当前阶段通过家庭局域网直连 Mac 上的 `PersonOS Hub (:8790)`，使用版本化接口 `/api/v1/*` 与 Bearer Token 鉴权；传输层与本地离线队列已按未来接入远程云端服务端解耦。

## 核心能力

- **五个标签页 + 系统设置**（按根目录 `DESIGN.md` 的 iOS 设计规范）：
  - `今天`：日期与数据新鲜度 → 训练准入（服务端 `readiness` 文案）→ 今日安排与饮水 / 蛋白记录 → 待处理（左右滑动「完成 / 稍后」，只存本机）→ 目标（服务端 `body.goals`）→ 本周 → 例行任务摘要 → 概览。
  - `身体`：顶部完整目标卡；趋势图（HRV、体能、睡眠、静息心率、骑行负荷、体重，含目标线与 7 日均线）、骑行功率曲线、力量进度、课表与晨起打卡（自动用 Apple 健康预填体重 / 体脂）。
  - `投资`：复核到期（逾期标红）、隐私脱敏的占比与收益率（零金额 / 股数 / 成本）、数据截至时间与过期提示、生意卡全文阅读。
  - `账单`：扣款异常、订阅续费、月度分类预算与近期流水。
  - `例行`：周复盘与下周联合训练计划草稿状态、一键「立即运行 / 先同步再运行 / 补跑到期任务」、修改排期与开关、阅读历史报告与复制 AI 教练提示词。
  - `系统`（右上角齿轮）：局域网 / 远程切换、自动同步与待传队列、Apple 健康授权、Mac `doctor` 体检。
- **一步记录**：
  - 「今天」和「身体」共用同一个记录组件；长按按钮可选其他数量或自定义；结果以底部提示反馈，3 秒内可「撤销」。
  - 小组件中 / 大尺寸带「+300 ml」「+25 g」，点按经 `personos://log?kind=water&amount=300` 打开 App 立即记录；锁屏有饮水 / 蛋白圆形进度组件。
  - Siri / 快捷指令 / 操作按钮：「记录饮水」「记录蛋白」（App Intents，在 App 进程内执行，同样先写 Apple 健康再同步 Mac）。
  - 深链接：`personos://today`、`personos://body/vitals|cycling|strength|schedule`、`personos://investing`、`personos://cashflow`、`personos://routines`、`personos://system`。
- **后台无感同步 + 离线可用**：
  - Apple HealthKit 运动 `.immediate` 唤醒 + 睡眠/HRV/心率每小时后台静默同步；
  - 离开局域网时自动读取本地缓存快照，离线记录的饮水/蛋白/打卡会进入持久化 Outbox，回家连上 Wi-Fi 自动补传。
- **架构边界**：
  - 所有移动端请求统一经由唯一常驻后端 `hub/server.py`（`:8790`）的 `/api/v1/*` 网关；身体域写入与遥测通过进程内桥接 `hub/body_service.py` 调用 `domains/body-tracing` 领域模块完成，无需再常驻独立的 `:8785` HTTP 服务。
  - 统一使用 `com.personos.ios`（及 `.widget` / `.shared` / `.mac`）作为 Bundle ID 与钥匙串共享组，无线覆盖安装可保留 Apple 健康授权与配对 Token。

## 构建与 7 天无线自动续签

```bash
# 首次生成 Xcode 工程
zsh ios/scripts/bootstrap_xcode.sh

# 手动触发一次无线编译与覆盖安装
zsh ios/scripts/resign_wifi.sh --force

# 安装/重绑 macOS LaunchAgents（含 Hub --lan 与 iOS 自动续签）
./scripts/install-macos.sh --hub --body --ios
```
