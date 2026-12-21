# 航空售后 G02 至 G04 真实评测记录

2026 年 11 月 26 日，复核了 G01 两条实跑轨迹和已结算用量。余座变化和工具选路符合冻结判据。G02 至 G04 的计划已使用同一冻结样本、工具、规则和本地固定流程分别准备。三组均已通过模拟协议回放。[G01 证据复核](AIRLINE_AFTERSALES_G01_REVIEW.md) · [剩余批次离线报告](../evidence/airline-aftersales-live-remaining-preflight-20261126/report.json)

| 批次 | 用例 | 判定点 | 模拟请求 |
|---|---:|---|---:|
| G02 | 03、04 | 分别定位缺少的目标日期和取消原因，同时给出另一分支的可核验金额 | 6 |
| G03 | 05、06 | 区分自愿取消拒绝与航司取消声明待核实，后者读取取消政策 | 7 |
| G04 | 07、08 | 四航段超出自动改签范围，取消原因齐备时建议人工核验，缺原因时先补问 | 7 |

每组单独绑定计划摘要、两份 SQLite 快照和费用账本。每组授权上限为 **10 次实际请求、本地费用估算 1 美元**。前一组的真实报告须通过且结算一致，才会放行后一组。正常的业务拒绝按该样本的预期判定。

## G02 实跑与复核

2026 年 11 月 26 日，G02 在第 03 案首轮收到通过协议校验的结束动作。此时工具调用为 0，两项试算缺失，宿主以 `aftersales_invalid_delivery` 停止交付。持久记录无法进一步区分 `needs_info` 与 `answer`。固定对照在同一输入下追问目标出发日期，并交付 218.00 模拟元的原路退款试算。第 04 案未启动。G03、G04 仍受前置门禁阻挡，真实请求均为 0。[G02 正式报告](../runtime/airline-aftersales-live-g02/report.json) · [第 03 案结果](../runtime/airline-aftersales-live-g02/case-01-result.json)

第 03 案的唯一真实请求已结算，537 个输入 token 中命中缓存 384 个，输出 32 个 token，按计划费率重算为 **87 microUSD（0.000087 美元）**，未结算预占为 0。订单、库存和付款等受保护业务数据摘要一致。G02 的领取记录、计划、报告和账本保留。[G02 计划](../runtime/airline-aftersales-live-g02/plan.json) · [G03 计划](../runtime/airline-aftersales-live-g03/plan.json) · [G04 计划](../runtime/airline-aftersales-live-g04/plan.json)

离线回归分别模拟首轮直接 `needs_info` 与 `answer`，验证宿主拒绝交付、同工具对照仍能出具退款试算、没有发起第 04 案。[V1 离线回归](../tests/test_airline_aftersales_live_remaining.py)

## 新版协议的独立评测

新版 `aftersales-json-v2` 在发给供应商的报文中说明，空字段从工具参数里省略，两项只读试算都取得结果后，再决定补问或结束。模型可选择两项试算的顺序，并根据实际工具反馈调用适用的后续工具。宿主继续校验终态、参数、工具权限和预算。离线回归验证两种工具顺序、后续请求里的反馈，以及过早结束时宿主的拒绝行为。[新版协议](../src/support_workbench/airline/aftersales_protocol_v2.py) · [V2 离线回归](../tests/test_airline_aftersales_protocol_v2.py)

2026 年 11 月 26 日，使用一笔新的 PHL 至 CLT 模拟订单的两个独立快照验收。订单、旅客和有向航线与既有开发、演示及冻结评测用例隔离。两个用例在真实模型路径均通过，结构化结果与同工具固定对照逐项一致。[样本与标签](../experiments/airline_business/aftersales_protocol_v2_holdout.json) · [正式报告](../runtime/airline-aftersales-live-protocol-v2/report.json)

| 用例 | 真实工具轨迹 | 宿主交付 |
|---|---|---|
| 缺目标日期 | 改签工具返回缺日期，模型继续核验取消资格 | 追问日期，同时给出 **3,504.00 模拟元**原礼品卡退款试算 |
| 缺取消原因 | 改签工具返回可用，模型继续核验取消资格，得到缺原因反馈 | 追问取消原因，同时给出 **2,790.00 模拟元**改签退差，目标余座 2 席 |

两案各调用两项只读工具，各发出三次真实请求。全部 6 次请求已结算，本地费用估算 **708 microUSD（0.000708 美元）**，未结算预占为 0，受保护业务数据摘要一致。模拟传输另有 6 次请求，真实请求数为 0。[独立批次计划](../runtime/airline-aftersales-live-protocol-v2/plan.json) · [离线报告](../evidence/airline-aftersales-protocol-v2-preflight-20261126/report.json)

## V2 政策与多航段实跑

2026 年 11 月 26 日，沿用冻结的 05 至 08 用例和同工具固定对照，建立 V2-G03 与 V2-G04 的独立计划、SQLite 快照和费用账本。V2-G03 验证缺项批次的通过报告，V2-G04 在 V2-G03 通过且账本核对一致后放行。每组授权上限为 10 次真实请求、本地估算 1 美元。旧 V1 批次仍保留原始状态。[新版批次入口](../experiments/airline_business/run_aftersales_protocol_v2_coverage.py) · [G03 计划](../runtime/airline-aftersales-live-v2-g03/plan.json) · [G04 计划](../runtime/airline-aftersales-live-v2-g04/plan.json)

| 用例 | 改签 | 取消及工具选路 |
|---|---|---|
| G03 / 05 | 可试算，补差 47.00 模拟元 | 自愿取消不符合政策，按预期拒绝 |
| G03 / 06 | 可试算，补差 47.00 模拟元 | 旅客称航司取消，收到待核验反馈后读取取消政策，引用命中航司取消条款 |
| G04 / 07 | 四航段超出自动改签范围 | 取消原因齐备，收到待核验反馈后读取取消政策，引用命中取消原因条款 |
| G04 / 08 | 四航段超出自动改签范围 | 取消原因缺失，按工具反馈只追问取消原因 |

四案均通过，和固定对照的终态、试算与引用逐案一致。两条待核验用例均由工具反馈触发政策查询，其余两条结束前完成两项试算即可。受保护业务数据摘要保持一致。本批验收范围是只读分析，人工核验状态和引用用于支持后续操作。[G03 正式报告](../runtime/airline-aftersales-live-v2-g03/report.json) · [G04 正式报告](../runtime/airline-aftersales-live-v2-g04/report.json)

G03 和 G04 各 7 次真实请求，全部结算，本地估算分别为 740 和 668 microUSD，合计 **1,408 microUSD（0.001408 美元）**，未结算预占为 0。另有 14 次离线模拟请求。加入已有缺项组后，V2 实跑覆盖 **3 个订单组、6 条用例、20 次真实请求**，6 条均通过。项目负责人最终裁定待完成，V2 当前运行于独立评测入口。[G03 离线报告](../evidence/airline-aftersales-protocol-v2-g03-preflight-20261126/report.json) · [G04 离线报告](../evidence/airline-aftersales-protocol-v2-g04-preflight-20261126/report.json) · [批次门禁回归](../tests/test_airline_aftersales_protocol_v2_coverage.py)

## 读回与批次门禁

在项目根目录可读回 V1 的 G02 和 V2 各组。

```sh
.venv-airline-agent/bin/python experiments/airline_business/run_aftersales_live_remaining.py \
  status --group G02
.venv-airline-agent/bin/python experiments/airline_business/run_aftersales_protocol_v2.py \
  status --live
.venv-airline-agent/bin/python experiments/airline_business/run_aftersales_protocol_v2_coverage.py \
  status --group G03
.venv-airline-agent/bin/python experiments/airline_business/run_aftersales_protocol_v2_coverage.py \
  status --group G04
```
