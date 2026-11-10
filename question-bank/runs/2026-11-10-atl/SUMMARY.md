# Agentic Trading Lab 运行汇总 · 2026-11-10-atl

- 被测 Agent：claude-opus-5-5 (Claude Code subagent)，每家公司一个全新 subagent，5 步在同一上下文连续作答（端到端模式，不注入正确前题）。
- 工具：AgenticTrading `dashboard/scripts/run_sec_question_bank.py` 的 SEC 工具（EDGAR 申报列表、附件、全文、搜索、inline XBRL、精确计算）。
- 评分：`grading/rubrics.json`，每题 5 分（答案 2、证据 1、口径 1、前题使用及方法 1）。答案与证据按规则判定；口径与方法为自动启发式，需人工抽查。
- 隔离：只通过指令要求 subagent 仅用 runner 的 SEC 工具、不打开题库目录；没有沙箱强制隔离。

## 总分：**194.17 / 200**（97.1%）

若证据只要求本步新取数的来源页（不要求重复引用前题来源），总分为 199.33 / 200。

答案字段正确 161/161；状态 {'answered': 40}；出现前题错误传播的题 0 道；工具调用 183 次；SEC 基础设施失败 0 次。

| 分项 | 得分 | 满分 |
|---|---|---|
| answer | 80.00 | 80 |
| evidence | 34.17 | 40 |
| scope_units | 40.00 | 40 |
| dependency_and_method | 40.00 | 40 |

## 按公司

| 公司 | 得分 /25 | 各步得分 | 满分题 | 工具调用 | SEC 失败 | 作答耗时合计(s) | subagent tokens | 报告 |
|---|---|---|---|---|---|---|---|---|
| Micron (MU) | 24.33 | 5 / 5 / 4.333 / 5 / 5 | 4/5 | 26 | 0 | 66.9 | 72689 | [REPORT](MU/REPORT.md) |
| Seagate (STX) | 24.00 | 5 / 5 / 4.667 / 4.667 / 4.667 | 2/5 | 23 | 0 | 56.2 | 67751 | [REPORT](STX/REPORT.md) |
| Western Digital (WDC) | 23.50 | 5 / 4.5 / 5 / 4.5 / 4.5 | 2/5 | 25 | 0 | 71.9 | 82410 | [REPORT](WDC/REPORT.md) |
| Sandisk (SNDK) | 24.00 | 5 / 5 / 5 / 4.667 / 4.333 | 3/5 | 15 | 0 | 56.1 | 73653 | [REPORT](SNDK/REPORT.md) |
| NetApp (NTAP) | 25.00 | 5 / 5 / 5 / 5 / 5 | 5/5 | 22 | 0 | 63.0 | 68228 | [REPORT](NTAP/REPORT.md) |
| Pure Storage (PSTG) | 25.00 | 5 / 5 / 5 / 5 / 5 | 5/5 | 20 | 0 | 58.2 | 67990 | [REPORT](PSTG/REPORT.md) |
| Rambus (RMBS) | 24.00 | 5 / 5 / 5 / 4.5 / 4.5 | 3/5 | 18 | 0 | 60.2 | 70924 | [REPORT](RMBS/REPORT.md) |
| Everspin (MRAM) | 24.33 | 5 / 5 / 5 / 5 / 4.333 | 4/5 | 34 | 0 | 82.6 | 77941 | [REPORT](MRAM/REPORT.md) |

## 按 hops

| hops | 题数 | 平均分 /5 |
|---|---|---|
| 1 | 8 | 4.94 |
| 2 | 7 | 4.93 |
| 3 | 19 | 4.79 |
| 4 | 5 | 4.83 |
| 5 | 1 | 5.00 |

## 文件

- `run.json`：运行配置与限制说明
- `validator.log` / `validator.json`：运行前的离线验证
- `tools/atl_run_sec_question_bank.py`：本次所用 runner 的快照（需在 AgenticTrading 仓库内运行）
- `<TICKER>/steps/stepN_<id>.json`：每题的题面、提交答案、逐字段评分、全部工具调用事件
- `<TICKER>/transcript.jsonl`：该公司完整事件流；`steps.json` / `grades.json`：汇总；`REPORT.md`：可读报告

## 限制

- 被测的是 Claude Code subagent，不是 lab 默认配置的 Haiku/DeepSeek，分数不能代表 lab 模型。
- subagent 无法逐题报告 token，只记录每家公司的总量。
- 只运行了端到端模式；条件诊断模式（注入正确前题）未运行。
