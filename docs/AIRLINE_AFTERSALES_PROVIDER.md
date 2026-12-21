# 退改 Agent 模型协议与离线验收

2026 年 11 月 26 日，用 `httpx.MockTransport` 将退改 Agent 的真实宿主工具循环接到 DeepSeek 单行动 JSON 的模拟报文。模拟端根据实际工具响应返回下一条动作。一轮核验与备选查询共发出 5 次模拟请求，运行 4 个只读工具。浏览器手测仍使用现有的本地替身。真实提供商调用和费用均为零。[离线回放报告](../evidence/airline-aftersales-provider-20261126-final/report.json)

| 流程 | 如何执行 |
|---|---|
| 发送请求 | 宿主绑定本人订单、运行 ID 与当前步骤，持久化派发意图。独立预算账本按尝试次数和费用上限预占，发送前再次核对身份、依赖版本与截止时间。 |
| 工具反馈 | 模型侧可见旅客提交的结构化日期、目标航班、舱位、原因，以及工具返回的状态、原因、缺项和数量。订单号、旅客资料、支付标识、金额、候选航班明细和政策原文用于宿主交付。 |
| 授权与交付 | 模型只能请求核对取消资格、改签试算、查备选和读取消政策。宿主校验参数、调用次序适用性、可交付结果与截止时间，依据实际反馈生成提示和卡片。确认、提交和建人工待办均由现有授权入口处理。 |
| 费用和恢复 | 有可信用量的模拟响应结算到估算账本。用量未知、超时或中断时保留预算占用。读取运行和同键提交使用已有结果和派发记录。超过时限的业务结果停止交付，已结算的用量仍可核对。 |

## 已验收的场景

| 情况 | 结果 |
|---|---|
| 航司取消陈述与目标不存在同时出现 | 四项实际工具反馈依次进入下一轮，宿主显示 HAT204 备选、试算差额和人工核验建议。 |
| 次数与费用封顶 | 到达任一上限后，在传输前拒绝下一次派发。 |
| 超时或中断 | 模拟超时保持未知预占。注入首次派发中断并重新打开数据库后，原键和 GET 都返回已有状态。 |
| 非法办理指令 | 提议执行 `submit` 的报文被拒绝，工具调用次数为零。有可信用量的模拟响应保留估算记录。 |
| 预占后订单变化或交付前超时 | 拦截过期发送或结果交付，保留可核对的预算记录。 |

运行回放使用临时 SQLite 文件，比较订单、库存、报价、付款、待办和账本前后摘要。报告保存脱敏后的反馈、派发 ID 与估算用量。[逐步回放](../evidence/airline-aftersales-provider-20261126-final/traces.json) · [宿主集成测试](../tests/test_airline_aftersales_provider_host.py)

在项目根目录执行以下命令，指定尚不存在的输出目录。

```sh
.venv-airline-agent/bin/python experiments/airline_business/run_aftersales_provider_probe.py \
  --output evidence/airline-aftersales-provider-local

PYTHONPATH=src:scripts .venv-airline-agent/bin/python -m unittest discover \
  -s tests -p 'test_airline_aftersales_provider_host.py' -v
```

这批证据覆盖本地协议、权限、模拟预算和恢复。独立样本上的真实模型选路质量、线上时延与账单需要另行验收。真实模型试跑需使用单独的实例、测试批次和费用范围。[本地成对基线](AIRLINE_AFTERSALES_PAIR_EVAL.md) · [独立样本与试跑方案](AIRLINE_AFTERSALES_HOLDOUT.md)
