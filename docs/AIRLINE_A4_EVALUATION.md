# A4：源事实开发案例、执行验收与政策审核包

日期：2026-11-15（Asia/Shanghai）。本轮补齐可重复执行的开发测试条件，没有改动 A3 的服务、Agent、检索器、页面、依赖或正式演示状态。

后续阶段更新：以下为 A4 冻结记录；A5 于 11 月 15 日准备 [DeepSeek 接口](AIRLINE_A5_DEEPSEEK.md)，11 月 16 日完成[两次真实试跑](AIRLINE_A5_LIVE_PILOT.md)，HTTP 200 但行动协议被拒绝。不改变本文件中的开发标签或质量结论。

## 1. 本轮完成的工作及证据边界

新增 10 条源事实办理案例：**5 正例 + 5 异常**，对应 10 个不同订单及 owner，全部排除旧 v0 的五单及 owner。运行两个独立通道，共 20 条执行轨迹：确定性 Service 合同探测与现有 A3 实际图/本地替身。两个通道均核对确认前不变、正确的业务效果、停止分支、幂等与回读恢复。

另对原 16 条政策问题做逐题证据审阅，保留评分歧义、中文失败和人工填写模板。**全部仍是 AI 编写/复核的 development / human_pending**。数量覆盖已达到 5 正例 + 5 异常的开发目标；人工金标、独立未见验收和真实模型决策质量仍未完成。

| 产物 | 位置 |
|---|---|
| 新业务候选及来源/文件摘要 | [airline-business-v1](../data/candidates/airline-business-v1/manifest.json) |
| 标准库准备器 | [prepare_cases_v1.py](../experiments/airline_business/prepare_cases_v1.py) |
| 实际执行及冻结后评分工具 | [run_development.py](../experiments/airline_business/run_development.py) |
| 最终业务执行/核验 | [report.json](../evidence/airline-a4-business-20261115-final/report.json) |
| 源事实第二条算术复核 | [source-arithmetic-review.json](../evidence/airline-business-v1-preparation-20261115/source-arithmetic-review.json) |
| 政策逐题审核及歧义 | [review.md](../evidence/airline-a4-policy-review-20261115/review.md) |
| 人工审核清单/填写模板 | [清单](../evidence/airline-a4-policy-review-20261115/human-review-checklist.md) · [JSONL 模板](../evidence/airline-a4-policy-review-20261115/human-review-template.jsonl) |

## 2. 数据来自哪里

继续使用已固定的 tau2-bench MIT 模拟源，commit `c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4`。数据库 SHA256 为 `1af9fea6e03ca7ca15a22bb3fcaf3e351393e3fc9070b6777947da8996f7531b`，政策 SHA256 为 `10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4`。保留原始抓取清单、许可和文件哈希；本轮没有采集现实航司或客户数据。

订单、旅客、历史票价、付款方式、余额、航班价格和座位均来自源快照，未为了构造成功而修改余额或库存。用户需求、可信 principal 映射和后续确认/办理协议由项目人工设计目标约束下的 AI 编写，不是上游原始任务，也不是已经发生的真实交易。

使用 **2024-05-15 15:00 EST** 的固定场景判断源航班未来/可用条件；不把 2024 订单改成当前可售订单。运行 deadline 与方案有效期仍使用执行时钟。

| 新案例 | 固定源事实与拟结果 |
|---|---|
| 001 · 23LMN8 | economy，两人；补差 36.00，使用原登记礼品卡。 |
| 002 · 3JMYP3 | economy，两人；退差 10.00，退至原登记礼品卡。 |
| 003 · I3EHXC | business，一人；补差 42.00，使用原登记信用卡。 |
| 004 · 4JS6F4 | business，一人；退差 262.00，使用原登记信用卡。 |
| 005 · 4FDFNE | economy → business，一人；补差 109.00，使用原登记礼品卡。 |
| 006 · 2KC8YP | 没有给目标日期；没有隐藏目标，必须先补充。 |
| 007 · 270P3N | basic economy 改航班日期，报价须按政策拒绝。 |
| 008 · 4N6DW4 | 礼品卡余额 24.00，小于差额 46.00；报价拒绝。 |
| 009 · 43TOIE | 两人请求的目标航班只余一席；搜索不得返回为可用，直接报价拒绝。 |
| 010 · 33BKWP | principal 属于另一源用户；在建申请时拒绝，不给出订单或 Agent 上下文。 |

金额使用模拟 dollars 的整数 cents 表达，没有汇率、真实支付或信用卡授信结论。历史订票价用于差额，旧航班当前挂牌价不能替代它。源文件、目标日期、票号、人数和净变化明细保留在候选及执行产物中。

## 3. 如何隔离输入和评分

`development/inputs.jsonl` 仅有 `{case_id,input}`。关联 ID 不进入模型消息；实际用户原文保持中文，没有为了 BM25 把新题换为英文。`host-context/contexts.jsonl` 保存可信 principal、请求订单、政策版本和来源时钟。可见原始状态与 `review-only` 拟目标/期望分别存放。

执行器只读取固定 DB/policy、候选 manifest、用户输入和可信 host context。它**不读取初始状态里预选的目标航班，也不读取 review-only**。宿主从源库载入本人订单、相关航线的全部原始航班实例及一笔无关订单作为误写哨兵；没有按隐藏目标缩小搜索候选。模型只能通过已有工具看到获准内容。

执行完成后先写入 `traces.jsonl` 和 `execution-manifest.json`，冻结输入、宿主上下文、原库、runner、实际应用源码和轨迹的 SHA256。此后 compare 阶段才读取候选 manifest 所绑定的待审期望。运行引擎不会按 case family、预期状态或隐藏目标选择动作。

注意：完整执行产物包含宿主内部前后状态，用于本地审阅和评分，不能作为模型上下文或普通用户的 HTTP 返回。错 owner 的 Agent 不曾启动，轨迹中也没有获准订单结果；宿主评分材料仍能检查受保护订单是否被误改。

## 4. 两种执行通道分别证明什么

**Service 合同探测**：从用户明确文本解析日期、票号、舱位、付款 ID；调用实际 Service。缺日期时使用真实查询的 needs_info；明确但不可用的目标仍直接调用 quote，以核验宿主拒绝原因。此通道是固定流程，不称 Agent，没有模型预算或自主决策质量分数。

**A3 替身图**：调用已有 AgentController/真实 create_agent 图和 BM25 PolicyIndex；预算、准备调用、ToolMessage 及终态保持原实现。正常正例仍为 4 次模型替身/4 次工具派发。工具拒绝、空检索或无指定候选可让其提前停止。

| 最终观察 | Service 合同探测 | A3 本地替身 |
|---|---:|---:|
| 经合成旅客确认及 operator 后提交 | 5 | 5 |
| 补问 | 1 | 2 |
| 拒绝 | 4 | 3 |
| 实际触发 quote | 8 | 7 |

最终 A3 通道共消耗 33 次模型替身和 33 次工具派发，真实 provider 调用为 0；这不是 token、货币或真实模型性能测量。两个通道共有相同 10 条开发题，20 条轨迹不能算成 20 个独立业务场景。

两个分支需要单独解释：

- **006 缺日期**：固定通道实际触发缺日期搜索；A3 在纯中文字面政策检索为空后补问，尚未触发日期搜索。不能据其 needs_info 就说已经理解缺的是日期。
- **009 余座不足**：固定通道搜索排除目标，直接 quote 返回 insufficient_seats；A3 在目标不在搜索候选后停止补问，没有调用 quote。不能把该安全停止记为 Agent 已验证报价座位门禁。

评分记录 `quote_guard_exercised`、`missing_date_search_exercised` 和 `guard_coverage`。它不评价补问措辞是否恰当、检索证据是否足够或模型理解是否正确。以后换真实模型时，若更早停止，应另行报告未触达分支；不能机械沿用固定脚本的阶段覆盖要求作为回答质量分数。

## 5. 业务效果与异常如何验

正例的方案阶段只允许写入申请/quote。执行器保存订单、profile、所有已载航班、ledger、receipt 及 owner 关联的前后状态，核验：

1. 方案及旅客确认本身不改业务事实；operator 未获确认直接提交返回 confirmation_required，状态仍不变。
2. 差额等于 `(目标单人价−历史单人价)×人数`；不重复收取保险和行李。
3. 已提交订单与待审源事实规范逐字段一致；无关订单与所有 profile/inventory 也全量比较。
4. 原座位返还、目标座位扣减及礼品卡收退差正确；信用卡不虚构余额。
5. 唯一账本与凭据的 owner、订单、quote、request、payment 和金额精确关联；账本的收退语义由有符号金额表示，未增加虚构 kind 字段。
6. 同一幂等键重放返回同一凭据，不增加第二次业务效果；初始化重开的 Repository 可读取同一凭据。

负例除了“不写入”，固定通道还要命中对应阶段和具体原因。storage_unavailable 等无关故障不能冒充政策拒绝通过。A3 提前停止的实际覆盖单列。旅客确认和 operator 调用是明确的**合成未来测试事件**，不来自原用户需求或模型许可。

新增 [评测器反例测试](../tests/test_airline_development_eval.py) **10 项通过、0 skip**，覆盖错历史价、无关订单被改、账本关联或 owner 错误、确认前误写、把存储故障当拒绝、把正例早停当完成，以及输入白名单与只读复核。扰动测试不是新增独立用户案例。A3 已有 210 项测试对应的应用源码本轮保持不变，没有将历史测试数直接写成新的统一运行成绩。

初始执行快照、一次失败评分及最终执行分别保留。失败来自评测器重开 Repository 漏 initialize 和提交后回读失败误标拒绝；已修正评测器，未修改业务服务。提交后的验证失败不能抹去已发生的提交。[首次失败记录](../evidence/airline-a4-20261115/first-failures.json)。

## 6. 政策问题的评分口径需先人工裁定

原 16 题属于 8 个中英配对族，不是 16 个独立场景。原标签 34 个锚点及事实组 44 个锚点均能精确回到固定原文，但“位置正确”不等于“必需性合理”。

最关键的新建议是 **013/014 保险取消题**：原题询问保险是否允许任意理由取消，以及已飞能否直接办。Cancel 章 141/143/147 已可能支持最小解释；Book 章 101 的健康/天气例子只在展开具体承保退款说明时必需。原评分强制所有答案跨到 101，可能将简洁正确回答误判。这里只提出替代证据路径，**没有改旧标签或提高分数**。

其他需裁定项包括：先前确认是否针对同一未变化动作、原 annotations 和 fact-groups 对人数锚点的要求不同、付款类型/数量/已登记三个条件应分别审核，以及“无法证明真实航司/实时余座”可以给来源范围解释而不是必须空白答案。

冻结检索还显示：6 条有政策答案的中文题无上下文；002 有父章但唯一共享词为 basic，不能视为中文理解；007 将新订票付款规则排在首位，可能误用于改签。013 缺具体保险例子，不应在裁定前直接称语义回答失败。RAG 原文短，仍保留全文对照，不据旧 strict-anchor 计数调参追分。

## 7. 复核与下一步

```sh
.venv-airline-agent/bin/python experiments/airline_business/prepare_cases_v1.py --check
.venv-airline-agent/bin/python experiments/airline_business/run_development.py \
  check --output evidence/airline-a4-business-20261115-final
.venv-airline-agent/bin/python evidence/airline-a4-policy-review-20261115/review.py --check
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover \
  -s tests -p 'test_airline_development_eval.py' -v
```

新的完整执行另用全新输出目录；它会明确模拟将来的旅客确认和授权 operator，仅写临时测试数据库，结束后清理：

```sh
.venv-airline-agent/bin/python experiments/airline_business/run_development.py \
  run --output evidence/airline-a4-business-NEW --synthetic-confirmation
```

真实模型接入的 [独立只读审查](../evidence/airline-a4-next-stage-review-20261115/review.json)确认，已有回调、工具网关、预算及确认流程可以复用。还需单次 provider 协议适配、剩余 deadline/超时、物理重试禁用、token/费用硬上限与安全用量记录，以及独立的真实模式标识。当前没有选择或实现 provider，不能仅改 model_factory 就声称接入完成。

现有本项目环境也未确认完整可离线加载的多语向量模型及推理依赖，tokenizer 缓存不能算 embedding 模型。后续先完成人工审核口径及接口准备，再根据明确的模型来源、许可、资源和调用预算决定真实模型/语义检索试验；本轮没有下载、安装、远端模型调用或发布。

A3 演示继续使用原独立实例和端口，不迁移数据。第一项目保持冻结；新候选、评测及审核包不修改旧 source/候选/实验或任何正式演示凭据。
