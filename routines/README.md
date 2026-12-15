# PersonOS Routines · 定时例行任务模块

轻量、零第三方 Python 依赖的周期任务调度与执行引擎，优先联动 `domains/body-tracing/`（公路骑行 Intervals.icu + 12 周力量课表/训记 + Apple 健康），支持后续扩展投资与账单周期任务。

## 内置任务

| ID | 名称 | 默认排期 | 做什么 | 写入安全边界 |
|---|---|---|---|---|
| `daily_morning_brief` | 每日晨报与饮食目标 | 每天 `08:05`（唤醒补跑 6h） | 只读汇总今日日程/未完成提醒/高优待处理项、训练准入与当日骑行×力量安排、蛋白/碳水/参考热量目标（不含饮水、不含敏感财务金额），幂等写入主对话并推送 Mac 通知与飞书机器人 | 纯只读聚合，报告归档到 `routines/data/runs/` |
| `weekly_training_review` | 每周运动表现复盘 | 每周日 `20:00`（唤醒补跑 36h） | 汇总周一–周日骑行负荷/功率/解耦、力量实绩与 RPE、Apple 健康恢复、下肢并发干扰与减脂护肌趋势，输出结构化复盘 + AI 教练深聊 Prompt | 纯只读，产出归档到 `routines/data/runs/` |
| `weekly_training_plan` | 下周联合训练计划 | 每周日 `20:30`（唤醒补跑 36h） | 评估当前疲劳/恢复准入，联动 `skills/strength-next-week/scripts/next_week.py propose --recovery auto`（离线时自动用 `plan.py` 回退推算）与骑行下周路线图，生成「骑行 × 力量 × 每日补给」联合课表与红黄灯预案 | 仅生成只读草稿，**绝不自动写回**训记或 Intervals.icu |

## 常用命令

```sh
# 查看所有例行任务、下次触发时间与最近结果
python3 routines/runner.py --list

# 检查排期并补跑所有到期任务（macOS LaunchAgent 每 15 分钟自动执行此命令）
python3 routines/runner.py --due

# 手动运行某一项任务（支持 --offline / --no-sync / --dry-run / --week-start YYYY-MM-DD）
python3 routines/runner.py --run weekly_training_review --offline
python3 routines/runner.py --run weekly_training_plan --offline

# 在当前 Mac 注册定时调度 LaunchAgent（每 15 分钟轮询 + 休眠唤醒补跑）
./scripts/install-macos.sh --routines
```

## 双 Mac 与隐私隔离约定

- `routines/config.json` 仅保存任务名、排期和开关（不含任何训练/健康/财务隐私数字），在 PersonOS Studio（`http://127.0.0.1:8790/` → `5 例行任务`）或本地编辑后**即时生效，无需重装 LaunchAgent**。
- `routines/data/` 已列入顶层 `.gitignore`，仅通过 iCloud 本地同步，不进入远端 Git。
- 状态游标按设备单写者写入 `routines/data/state--<host>.json`，报告文件采用 `<slot>--<utc_ts>--<host>.{md,json}` 追加写入并做跨设备槽位去重，避免双 Mac 冲突或重复触发。
- 跑前同步只在注册了 `com.body-tracing.sync` LaunchAgent 的 Mac（body 单写者）上执行；其它 Mac 直接用 iCloud 已同步的快照，避免两台机器同时写 `domains/body-tracing/data/`。
- 同一台 Mac 上 LaunchAgent 与 Studio 手动运行共用 `routines/data/.lock--<host>` 非阻塞锁，撞锁时本轮跳过（Studio 返回 409）。
- 手动运行不占用定时槽位的重试计数；补跑窗口 `catch_up_hours` 须在 0.5–168 小时之间（调度器每 15 分钟轮询一次）。
- 快照缺 FTP 或称重记录时，报告显示 `—` 并给出提示，不使用任何写死的兜底数值。
