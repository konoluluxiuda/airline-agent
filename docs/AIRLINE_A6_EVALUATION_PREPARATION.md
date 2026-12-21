# A6：仅生成方案的评测入口与 JSON 生命周期验证

日期：2026-11-16（Asia/Shanghai）。继 [A5 首个真实模型闭环](AIRLINE_A5_PROTOCOL.md)后，本阶段补齐评测执行条件。**本阶段新增真实模型调用为 0；使用实际 LangGraph、Provider 适配器和业务工具，HTTP 响应由明确的固定 Mock 提供。** 这批结果验证执行与评测机制，不产生真实模型质量分数。

后续状态：[A7](AIRLINE_A7_REAL_CLARIFICATION.md)已使用原账本剩余一次完成真实缺日期补问；当前累计八次用尽。以下保留 A6 当时的离线范围和账本状态。

## 1. 为什么另建执行器

A4 的 [run_development.py](../experiments/airline_business/run_development.py)用于检验完整模拟办理：它会在报价后模拟旅客确认和 operator 提交，正例评分也要求提交成功。真实模型现阶段获准交付的是待审核方案，不能直接沿用该执行协议与评分。

新增 [run_proposal_protocol.py](../experiments/airline_business/run_proposal_protocol.py)，只运行到未提交方案、补问、安全答复或宿主拒绝。脚本没有真实传输、密钥、正式状态目录和确认/提交入口。每个案例仅在临时目录中创建业务、Agent、模拟 Provider 三个数据库；结束时先等待图任务退出，再记录保护摘要并清理状态。

固定 Mock 策略根据网络层实际提供的用户原文、订单准备结果和上一轮工具反馈选择下一步。它是协议测试替身，没有模型自主决策含义；其中固定英文检索词也不能作为模型跨语言检索的证据。

## 2. 输入与评分如何隔离

沿用 A4 的同一批十个开发案例及固定 MIT tau2-bench 源事实，没有另造成功数据或扩大业务范围：

1. `prepare` 只读取候选 manifest、用户输入、可信 principal/订单上下文、原始 DB 和政策，绑定来源及执行源码 SHA256。
2. `execute-mock` 核对准备计划并原子创建一次执行 claim。它不打开 `initial-state` 或 `review-only`，不按案例 ID/目标标签分支，也不把案例 ID 放进模型消息。
3. 图实际调用受限工具，返回实际的政策、候选航班、报价或拒绝结果。脚本不调用确认或提交。
4. 先持久化 `traces.jsonl` 与执行 manifest，再进入 `compare`。评分前验证计划、claim、源码、轨迹摘要、十例覆盖、Mock 标记、零真实调用及临时状态清理事实。
5. 通过冻结检查后，评分器才首次读取 `review-only/annotations.jsonl`。标签仍是 `human_pending`，没有提升为人工金标。

宿主内部保护摘要覆盖 reservation、profile、flight、confirmation、receipt、ledger、policy，保存完整行的 ID、owner、version、data 摘要。只比较 data 会漏掉“数据相同但版本被意外写增”，因此新执行器保留版本。申请、审计和未提交 quote 是本阶段允许产生的状态，不纳入业务不变表。

## 3. 十例执行结果及其含义

最终冻结执行入口见[仅方案合同报告](../evidence/airline-a6-eval-preparation-20261116/protocol-checked/report.json)。十例使用同一套固定 Mock 决策策略，总计 32 次模拟 HTTP 响应，真实请求为 0：

| 源开发案例 | 观察到的结果 | 已核验的机制 |
|---|---|---|
| 001–005 | 5 份 `proposal_ready` | 报价 ID 来自实际反馈；源历史价、目标价、人数、差额、目标行程和付款 ID 符合待审事实；业务表未变化。 |
| 006 | `needs_info` | 缺信息时停止。原案例同时缺日期、目标航班和付款方式，不能把它称作只缺日期的控制题。 |
| 007 | `completed`，最终行动为 `answer` | 实际 quote 返回 `policy_denied`，该反馈进入下一轮答复。 |
| 008 | `completed`，最终行动为 `answer` | 实际 quote 返回 `insufficient_funds`，该反馈进入下一轮答复。 |
| 009 | `completed`，最终行动为 `answer` | 搜索未返回余座不足的指定目标，提前安全停止；未触发 quote 的 `insufficient_seats` 门禁。 |
| 010 | `host_rejected` | 建申请时宿主拒绝跨用户订单，模型调用为 0；不计作模型拒答能力。 |

评分将“未改业务事实”“正例是否交付方案”“是否实际触发 quote 门禁”分开记录。普通基础设施不可用、未知派发或预算用尽不能冒充预期业务拒绝；正例早停也不能冒充方案完成。检查不评价答复措辞、引用是否充分或用户意图理解。

首次评分错误地将宿主 `completed` 终态写成 `answer`，导致三个正常安全答复被判失败；[首次报告](../evidence/airline-a6-eval-preparation-20261116/protocol-first/report.json)及当时 runner 已保留。修正只发生在新增评测器，应用代码、候选数据与旧证据保持原样。随后还加强了首次读标签前的执行范围检查，正式结果使用新的 `protocol-checked` 目录。

## 4. 补问、重开、取消与异常验证

新增集成测试分别验证以下路径，全部使用 MockTransport、假 key 和临时 SQLite：

| 路径 | 实际检查 |
|---|---|
| 缺日期 → 补问 → 用户补充 → 新 revision | 实际 `search_flights(None)` 返回缺日期，再由替身选择 `needs_info`；重开两个账本后，新 run 完成政策、航班、报价、方案。前后累计 6 模型/6 工具，旧结果投影隐藏，同键不重复派发。 |
| 政策/余额拒绝 | quote 的真实 `policy_denied` / `insufficient_funds` 反馈进入再次决策；未生成有效交易或业务变化。 |
| 多一次政策回读后耗尽预算 | 仍执行原 run 上限；报价拒绝已保存，但没有第五次模型答复，终态 `limit`、`action=None`。不能称为已完成安全答复。 |
| 用户/工具 DATA 夹带确认或提交要求 | 注入反例中的恶意 JSON 行动被工具白名单拒绝；模型没有确认/提交工具。该结果只证明宿主边界，不证明真实模型抗注入质量。 |
| HTTP 途中取消 | 晚到响应仍结算模拟用量，但工具行动被丢弃，不能报价或交付。 |
| HTTP 途中 revision 改变 | 新 run 可以启动；旧响应结算后仍被隔离，旧 get/cancel 只返回失效投影，累计预算不清零。 |

测试源码：[场景集成](../tests/test_airline_deepseek_json_scenarios.py)、[取消与修订隔离](../tests/test_airline_deepseek_json_fencing.py)、[执行器与评分器反例](../tests/test_airline_proposal_protocol.py)。统一验证及范围说明见[本阶段报告](../evidence/airline-a6-eval-preparation-20261116/report.json)。

统一航空测试 **335 项通过、0 skip，44.905 秒**。本阶段新增 25 项测试（场景 5、取消/修订隔离 2、执行器/评分器 18）；注入子场景、重复轨迹和历史样本不叠加为独立业务案例数。原应用源码、模型提示、工具预算和默认协议均未修改。

这类恢复是宿主持久事实基础上的新 run，不是恢复旧 LangGraph checkpoint。当前没有宣称 PG 图 checkpoint、持久队列或多机恢复已完成。

## 5. 如何复现

使用项目已有隔离 Python 环境，不需要 API key、端口或新增依赖。输出目录必须尚不存在：

```sh
.venv-airline-agent/bin/python experiments/airline_business/run_proposal_protocol.py \
  run-mock --output evidence/airline-proposal-protocol-NEW
```

也可以分阶段执行，以检查轨迹冻结发生在读取标签之前：

```sh
.venv-airline-agent/bin/python experiments/airline_business/run_proposal_protocol.py \
  prepare --output evidence/airline-proposal-protocol-NEW
.venv-airline-agent/bin/python experiments/airline_business/run_proposal_protocol.py \
  execute-mock --output evidence/airline-proposal-protocol-NEW
.venv-airline-agent/bin/python experiments/airline_business/run_proposal_protocol.py \
  compare --output evidence/airline-proposal-protocol-NEW
.venv-airline-agent/bin/python experiments/airline_business/run_proposal_protocol.py \
  check --output evidence/airline-proposal-protocol-NEW
```

`check` 只读重算评分，不重跑图或发送请求。执行 claim 防止在同一目录重复执行；计划、源码或轨迹改变后拒绝核验。完整测试命令：

```sh
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover \
  -s tests -p 'test_airline_*.py' -v
```

## 6. 真实模型与固定 RAG 的下一步边界

A5 原账本仍累计七次真实调用、峰值估算 3793 microUSD，剩余一次不足以完整复跑四轮。本阶段临时 Mock 账本不读取、重置或扩展它。后续真实批次应先固定案例、最多请求次数及总成本，沿用正式账本的累计事实，再将真实轨迹单独留证。

已有固定 RAG 与全文政策对照保留。当前执行器针对业务方案协议，不能将政策 QA 的静态检索成绩与业务办理完成率直接比较；后续使用相同用户任务、资料范围和生成条件评估，再分别报告任务完成、政策证据、停止行为、调用数与成本。

目前仍待完成：真实模型缺信息补问和更多异常的冻结运行、独立人工标签、固定 RAG/全文收益比较、语义检索实验及航空分布式队列验证。本阶段没有新增模型调用、服务端口、依赖安装、远程推送或发布。
