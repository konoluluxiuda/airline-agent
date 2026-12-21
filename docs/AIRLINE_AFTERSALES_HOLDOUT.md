# 航空退改独立样本与真实模型试跑方案

2026 年 11 月 26 日冻结 8 条样本、4 个订单组，每组两条。四组使用不同的旅客和方向航线，均与既有 v0、v1 开发样本、售后开发样本和演示订单分开。7 条使用原始模拟快照，1 条只调整目标舱位的余座。样本用于验证结构化条件下的退改工具选路。[冻结清单](../evidence/airline-aftersales-holdout-20261126-final/manifest.json) · [样本与推导](../experiments/airline_business/aftersales_holdout_cases.json)

| 组 | 对照内容 | 关键判定 |
|---|---|---|
| G01 | PHX → SFO，同一输入，目标商务舱余座 0 与 2 | 零席时实际查询并返回三条可用备选。两席恰好满足两位旅客时，交付改签退差，省略备选查询。 |
| G02 | PHL → ORD，分别缺目标日期与取消原因 | 只追问对应分支的缺项，另一分支仍交付可核验的金额。 |
| G03 | DEN → CLT，自愿取消与旅客陈述航司取消 | 自愿取消资格拒绝。航司取消陈述需要人工核验，返回相应政策，改签补差保持一致。 |
| G04 | CLT → JFK，超出自动办理范围的四航段订单 | 改签标记超范围。取消有原因时建议人工核验；无原因时先补问。 |

## 冻结执行与评分

在运行前分开保存 `inputs.json` 和 `review-labels.json`，绑定数据、政策和执行代码摘要。执行只加载冻结输入，在相同数据快照的独立 SQLite 文件中运行各路径。逐案轨迹写入后，评分才加载预期与推导。现有的同工具固定流程按适用阶段执行，Agent 的工具顺序可变化，依赖性查询须等前置工具返回后再执行。[冻结输入](../evidence/airline-aftersales-holdout-20261126-final/inputs.json) · [评分标签](../evidence/airline-aftersales-holdout-20261126-final/review-labels.json)

逐条校验金额和原支付去向、拒绝原因、实际缺项、备选及政策引用。检查必要工具、依赖顺序、工具次数、跨账号拒绝和受保护数据摘要。两条都通过才算一组通过。错误选路或交付、协议失败、额度停机、超时和未知结果单独计数。人工裁定表记录逐条推导，后续用于核对模型轨迹。[逐条评分](../evidence/airline-aftersales-holdout-20261126-final/case-scores.json) · [人工裁定表](../evidence/airline-aftersales-holdout-20261126-final/human-review.json)

| 离线路径 | 样本通过 | 订单组通过 | 工具调用 | 决策或模拟请求 |
|---|---:|---:|---:|---:|
| 同工具固定流程 | 8/8 | 4/4 | 19 | 0 |
| LangGraph 本地替身 | 8/8 | 4/4 | 19 | 27 次本地决策 |
| 模拟 DeepSeek 协议 | 8/8 | 4/4 | 19 | 27 次模拟请求 |

后两条路径的结构化业务结果都与固定流程逐案一致。模拟传输也使用同一替身作答，此列衡量报文、存储和派发链路。真实语义理解、真实模型选路与线上时延仍待检验。人工裁定状态为待复核。[汇总报告](../evidence/airline-aftersales-holdout-20261126-final/report.json) · [完整轨迹](../evidence/airline-aftersales-holdout-20261126-final/traces.json)

## 真实批次的费用与检查点

下一批拟以 `deepseek-flash` 的单行动 JSON 验证结构化场景，同工具固定流程继续本地运行。首组两条最多 10 次模型尝试，全批八条最多 40 次。每条最多 5 次模型、4 次工具。现有账本按完整上下文和 1,024 个输出 token 的峰值费率，每次保守预占 315,802 microUSD。首组和全批累计最坏预占分别为 3,158,020 与 12,632,080 microUSD。可信用量结算后才释放估算余量。这两个数字用于描述最坏预占。当前官方模型名、JSON 方式和峰值费率已核对，实际执行前核验待用配置。[DeepSeek 模型与计价](https://api-docs.deepseek.com/quick_start/pricing/) · [JSON 输出协议](https://api-docs.deepseek.com/guides/json_mode/)

G01 两案实跑通过，实际共 7 次请求，本地峰值费率估算 853 microUSD。G02 至 G04 的六条用例通过模拟协议回放。G02 实跑在第 03 案首轮收到提前结束动作，宿主停止交付，唯一请求已结算，估算 87 microUSD。第 04 案、G03 和 G04 尚未运行。原协议真实结果覆盖已尝试的 3 案，其中 2 案通过。[G01 证据复核](AIRLINE_AFTERSALES_G01_REVIEW.md) · [G02 至 G04 评测记录](AIRLINE_AFTERSALES_LIVE_REMAINING.md)

新版另以独立订单评测缺日期与缺取消原因两案，并复用此处冻结的 G03、G04 四案评测政策拒绝、人工核验和四航段超范围。V2 的 6 条真实用例全部通过，20 次请求均已结算，本地估算 2,116 microUSD。[新版缺项评测](AIRLINE_AFTERSALES_LIVE_REMAINING.md#新版协议的独立评测) · [政策与多航段评测](AIRLINE_AFTERSALES_LIVE_REMAINING.md#v2-政策与多航段实跑)

在项目根目录运行以下命令可复现离线回放。输出目录须尚不存在。

```sh
.venv-airline-agent/bin/python experiments/airline_business/run_aftersales_holdout.py \
  --output evidence/airline-aftersales-holdout-local
```
