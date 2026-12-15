# 个人基线与域索引

本目录用于沉淀跨领域的轻量个人目标、年度复盘索引和长期原则；具体数字与实时状态不在此处重复手抄，统一以各领域快照为准。

> **本地隐私配置**：`profile/USER.md` 与 `profile/goals.json` 已被 `.gitignore` 忽略，不随仓库推送。首次克隆后可从模板复制并按个人情况修改：
> ```sh
> cp profile/USER.example.md profile/USER.md
> cp profile/goals.example.json profile/goals.json
> ```
> 若尚未创建本地文件，Hub 与目标引擎会自动回退读取 `*.example.*` 示例模板。

## 现役数据域

| 领域 | 目录 | 负责内容 | 权威读入口 |
| --- | --- | --- | --- |
| 身体与训练 | `domains/body-tracing/` | 公路骑行（Section 11 / Intervals.icu）、12 周力量课表与训记、Apple Watch / Apple 健康 | `data/unified/snapshot.json` · `DOSSIER.md` |
| 资产账本 | `domains/portfolio/` | 多 Mac 不可变投资交易账本、每日行情与净值/TWR 估值 | `devices/*/today.json`（最新非陈旧） |
| 投资知识库 | `domains/llm-wiki/` | 投资体系、公司生意卡、回本卡、财报复核与聊天决策沉淀 | `Home.md` · `20-wiki/investing/decisions/chat-conclusions.md` |

## 长期目标（`goals.json`）

`goals.json` 只放没有其它权威来源的目标参数：W/kg 目标、睡眠目标时长，以及趋势判断用的窗口。目标体重、蛋白系数以 `domains/body-tracing/config/policy.json` 为准，这里不重复。

`hub/goals.py` 读取这些目标，结合各域快照计算进度，算出的结果供 Studio、iOS、AI 简报和周复盘共用。数据不够时，它会说明缺什么，不会估一个数。

## 扩展原则

新增数据域（例如医疗体检、财务现金流、个人证件与文档库）时，在 `domains/<id>/` 落地真实数据并在根目录 `registry.json` 登记即可接入。
