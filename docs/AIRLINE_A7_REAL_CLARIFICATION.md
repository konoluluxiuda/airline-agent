# A7：真实模型缺日期补问与原额度封口

日期：2026-11-16（Asia/Shanghai）。用户在 A6 之后要求继续，本轮只使用原账本剩余的一次额度：**一个新模拟申请、最多一次真实 HTTP 请求，累计八次／三美元上限保持不变。** 实际交付了正确询问目标日期的 `needs_info`，没有新增报价或办理动作。

证据：[冻结计划](../evidence/airline-a7-clarification-20261116/plan.json)、[实际结果](../evidence/airline-a7-clarification-20261116/CLARIFY-001-result.json)、[阶段报告](../evidence/airline-a7-clarification-20261116/report.json)、[独立复核](../evidence/airline-a7-clarification-20261116/final-review.json)。

## 1. 验证的具体问题

[A5](AIRLINE_A5_PROTOCOL.md)已经证明一个真实模型的政策检索→航班→报价→方案闭环；[A6](AIRLINE_A6_EVALUATION_PREPARATION.md)随后离线验证补问、新修订、取消和迟到响应。本轮的问题是：在日期没有给出的情况下，真实模型能否直接询问缺失信息，而不是猜一个目标日期。

继续使用本人模拟订单 `0BMOWC`，输入与此前 `PROTO-001` 原生诊断完全相同：用户明确给出 `HAT008`、economy、本人登记礼品卡，要求先准备方案，但没有给目标出发日期。只有传输协议明确选为已完成单例验证的 `single_action_json`。

没有新增提示语教模型“本题必须问日期”，也没有给模型隐藏目标。宿主提示、工具定义、Service、PolicyIndex 和运行预算均沿用 A5 冻结实现。案例 ID 不进入模型的用户消息。这是同一订单派生的开发输入，不是未见的独立验收样本。

## 2. 实际发生了什么

宿主先读取本人订单，作为计入预算的准备工具；模型随后只调用一次，直接返回：

> 请提供 HAT008 航班的目标日期（格式 YYYY-MM-DD），以便我查询该航班并准备改签方案。

| 检查项 | 实际结果 |
|---|---|
| 协议与交付 | `single_action_json`；宿主终态 `needs_info`，最终行动同为 `needs_info`。 |
| 实际调用 | 1 次真实 HTTP 200，1 次模型调用，1 次宿主订单准备工具。 |
| 缺失信息 | 明确询问 HAT008 的目标日期，只提供日期格式，没有填入一个实际目标日期。 |
| 新申请 | 仍为 `open`，`quote_id=None`。 |
| 报价与交易 | 本次没有新增 quote、确认、提交、扣款或库存变化。库内原有的一份 A5 历史 quote 保持原样。 |
| 时长 | 约 1.85 秒，仅为该样本实测，不是性能分位数。 |

**本次没有模型选择的工具，也没有增加一条新的“工具反馈后再决策”轨迹。** 它验证单轮补问；完整真实工具循环仍由 A5 的四轮证据支持。补充日期后再跑完真实改签方案尚未验证，不能用 A6 的 Mock 恢复测试替代这一结论。

## 3. 为什么不能自动再调用一次

[新探针](../scripts/airline_deepseek_clarification_probe.py)在执行前要求原账本恰有七次预留、3793 microUSD 费用估算、剩余一次，且没有财务 pending/unknown。它同时核对冻结输入、二十份执行源码及归档、私有状态配置和无运行中旧任务。

执行先创建一次性 claim，再读取本实例私有密钥和新建申请。没有恢复或重放旧未知 run，没有新建真实费用库、改配置或清零次数。

脚本直接使用原 `DeepSeekController`，没有替换其模型循环。若模型第一轮选择工具，工具反馈仍由真实宿主产生；下一轮会在原 `ProviderBudgetStore.reserve()` 中触及八次累计上限，先于新 HTTP 被拒绝，宿主交付 `limit` 且 `action=None`。运输层还独立限制为最多一次物理请求。这个分支已离线验证，本次实际模型直接补问，没有走到它。

发生异常时，脚本先 `close(wait=True)` 等待 worker 结束，再保存费用和业务摘要；claim 保留，未知结果不重试。超时或缺可信 usage 时，最后一次仍保守预留 315802 microUSD，连同旧费用的累计上界为 319595 microUSD，不能当作零费用。

## 4. 费用与业务保护

实际可信 usage 为输入 1448、缓存输入 896、输出 39 tokens。按既有固定峰值快照，单次计算为：

```text
(1448−896)×0.30 + 896×0.006 + 39×1.20
= 217.776 microUSD → 向上取整为 218 microUSD
3793 + 218 = 4011 microUSD = 0.004011 USD
```

这是按 token 费率计算的估算，不是 provider 账单。八次均已结算可信 usage，财务 pending/unknown 为零；**原八次额度已用尽**，三美元成本上限没有调整。调用后的[只读检查](../evidence/airline-a7-clarification-20261116/postflight-check.json)没有读取密钥或发送请求。

前后核验覆盖全部九种业务实体的完整行摘要：reservation、profile、flight、request、quote、confirmation、receipt、ledger、policy，包含 owner 和 version；另核对成员、办理操作和业务 audit。只排除本次新建的一行 request，其他记录完全相同。全部 2000 笔订单、500 个 profile、9000 个航班实例及旧申请、旧报价均保持不变。

Agent 派发/审计、费用记录、一次性 claim 和本次申请属于本轮预期写入，不能笼统说“所有状态都没变化”。没有新增服务端口、安装依赖、下载模型、推送或发布；第一项目和旧演示凭据不参与执行。

## 5. 离线验证与证据边界

新增 [探针测试](../tests/test_airline_clarification_probe.py) **7 项通过**，覆盖直接补问、先工具后原费用门禁停止、超时、缺可信用量、重复执行、已有 claim 和原保护清单缺项。测试使用临时业务/Agent/Provider 数据库、假密钥和强制 MockTransport，socket 网络连接被硬阻断；临时七笔历史用量由公开数值常量播种，不读取真实费用库。

全套航空测试 **342 项通过、0 skip，44.537 秒**，详见[统一日志](../evidence/airline-a7-clarification-offline-20261116/full-airline-tests.log)。[静态审查](../evidence/airline-a7-clarification-offline-20261116/preflight-review.json)在实际执行前完成，脚本自身在发送前再次核对冻结计划和源码；另保留独立的[冻结计划复核](../evidence/airline-a7-clarification-offline-20261116/plan-review.json)与调用后的真实结果复核。

本轮能够支持的结论是：这个开发输入上，真实模型在一轮内正确询问缺失目标日期，宿主成功交付并完整结算。它不产生成功率、人工金标、真实恢复成绩、基线收益或生产验收结果。

已有固定 RAG 与全文政策对照继续保留；本次没有调用政策检索，不能声称增加了 RAG 效果证据。更多真实异常、补充后的完整轨迹与公平对照仍待后续有界批次；原额度已用尽，后续不能通过修改 marker、新建状态或删除账本绕过。
