# RMBS — Agentic Trading Lab 运行日志

- 运行编号：`2026-11-10-atl`  模型：`claude-opus-5-5 (Claude Code subagent)`（Claude Code subagent）
- 模式：端到端场景（同一上下文连续 5 步，不注入正确前题）
- 得分：**24.00 / 25**

| 步骤 | 题号 | 状态 | 答案 | 证据 | 口径 | 方法 | 合计 | hops | 工具调用 | SEC 失败 | 耗时(s) | 输入/输出 tokens |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | RAIN-V2-RMBS-001 | answered | 2.0 | 1.0 | 1.0 | 1.0 | 5.0 | 1 | 5 | 0 | 17.69 | 0/0 |
| 2 | RAIN-V2-RMBS-002 | answered | 2.0 | 1.0 | 1.0 | 1.0 | 5.0 | 3 | 6 | 0 | 12.24 | 0/0 |
| 3 | RAIN-V2-RMBS-003 | answered | 2.0 | 1.0 | 1.0 | 1.0 | 5.0 | 3 | 5 | 0 | 16.29 | 0/0 |
| 4 | RAIN-V2-RMBS-004 | answered | 2.0 | 0.5 | 1.0 | 1.0 | 4.5 | 2 | 0 | 0 | 5.23 | 0/0 |
| 5 | RAIN-V2-RMBS-005 | answered | 2.0 | 0.5 | 1.0 | 1.0 | 4.5 | 3 | 2 | 0 | 8.75 | 0/0 |

## Step 1 · RAIN-V2-RMBS-001

| 字段 | 标准答案 | Agent | 对 |
|---|---|---|---|
| product25 | 76.309 | 76.309 | ✓ |
| royalties25 | 73.975 | 73.975 | ✓ |
| contract25 | 16.380 | 16.38 | ✓ |
| total25 | 166.664 | 166.664 | ✓ |
| product24 | 50.360 | 50.36 | ✓ |
| royalties24 | 47.476 | 47.476 | ✓ |
| contract24 | 20.035 | 20.035 | ✓ |
| total24 | 117.871 | 117.871 | ✓ |

Agent 方法说明：First step, no prior outputs. Took USD-thousand line items from the Q1 2025 10-Q income statement (scale 3) and divided by 1,000 to get USD millions.

## Step 2 · RAIN-V2-RMBS-002

| 字段 | 标准答案 | Agent | 对 |
|---|---|---|---|
| product_change | 25.949 | 25.949 | ✓ |
| royalty_change | 26.499 | 26.499 | ✓ |
| contract_change | -3.655 | -3.655 | ✓ |
| bridge_difference | 0.000 | 0 | ✓ |
| total_growth | 41.40 | 41.4 | ✓ |
| royalty_growth | 55.82 | 55.82 | ✓ |

Agent 方法说明：Reused Step 1 unrounded USD-million amounts. Changes are Q1 2025 minus Q1 2024; bridge_difference = sum of component changes minus total change (48.793) = 0; growth = change / Q1 2024 x 100.

## Step 3 · RAIN-V2-RMBS-003

| 字段 | 标准答案 | Agent | 对 |
|---|---|---|---|
| billings25 | 73.3 | 73.3 | ✓ |
| billings24 | 63.2 | 63.2 | ✓ |
| billings_growth | 15.98 | 15.98 | ✓ |
| growth_gap | 39.83 | 39.83 | ✓ |

Agent 方法说明：Reused Step 2 unrounded royalty growth (55.8155699721...%). Billings growth = (73.3-63.2)/63.2 x 100 at disclosed one-decimal precision; gap = royalty growth minus billings growth. Licensing billings is a non-GAAP operational metric, not interchangeable with GAAP royalties.

## Step 4 · RAIN-V2-RMBS-004

| 字段 | 标准答案 | Agent | 对 |
|---|---|---|---|
| metric_basis | operational invoicing metric | "operational invoicing metric (amounts invoiced to licensing customers, adjusted for advance-payment differences on variable licensing agreements), not GAAP revenue" | ✓ |
| different_growth | True | true | ✓ |
| substitution_supported | False | false | ✓ |

未引用的证据页：https://www.sec.gov/Archives/edgar/data/917273/000091727325000075/rmbs-20250331.htm
（缺的都是前题来源页；本步新取数的来源均已引用，若只要求新来源，证据分为 1。）

Agent 方法说明：Reused Step 3 unrounded growth gap (39.8346 pp, nonzero). The release defines licensing billings as an operational invoicing metric, so it cannot substitute for GAAP royalty growth.

## Step 5 · RAIN-V2-RMBS-005

| 字段 | 标准答案 | Agent | 对 |
|---|---|---|---|
| billing_mid | 67.000 | 67.0 | ✓ |
| product_mid | 80.000 | 80.0 | ✓ |
| contract_mid | 20.000 | 20.0 | ✓ |
| component_sum | 167.000 | 167.0 | ✓ |
| valid_gaap_total | False | false | ✓ |
| gaap_total_guidance | None | null | ✓ |

未引用的证据页：https://www.sec.gov/Archives/edgar/data/917273/000091727325000075/rmbs-20250331.htm
（缺的都是前题来源页；本步新取数的来源均已引用，若只要求新来源，证据分为 1。）

Agent 方法说明：Applied Step 4 classification (billings is an operational metric, not GAAP revenue), so the 167.0 midpoint sum mixes billings with GAAP lines and is not GAAP total revenue guidance. The exhibit gives no numeric total GAAP revenue guidance, so that field is null.

