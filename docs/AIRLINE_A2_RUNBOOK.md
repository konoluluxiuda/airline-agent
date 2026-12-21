# 航空 A2：本地替身 Agent 操作与恢复

日期：2026-11-14（Asia/Shanghai）。本手册对应[独立 A2 启动器](../scripts/airline_agent_web.py)、[控制器与规则替身](../src/support_workbench/airline/agent_runtime.py)、[真实框架适配器](../src/support_workbench/airline/agent_graph.py)和[持久 AgentStore](../src/support_workbench/airline/agent_store.py)。人工报价、旅客确认及 operator 办理步骤见[A1 操作手册](AIRLINE_LOCAL_RUNBOOK.md)。

**A2 使用实际 LangChain `create_agent` / LangGraph 执行模型回调 → 受限工具 → 结构化反馈 → 再次决策的循环；模型回调目前是明确的规则替身 `FeedbackFixture`。** 它能验证框架接线、反馈传递、权限、预算、停止和持久状态，不能证明真实模型的语言理解、自主规划、效果或成本。没有配置真实模型提供商，没有新增付费调用。

## 1. 三个边界

| 层 | 当前职责 | 对应实现 |
|---|---|---|
| 图执行 | 实际 `create_agent`、单工具串行、原生 AIMessage/ToolMessage、工具反馈回到下一次模型回调、终止动作与有界轨迹。每轮只允许一个工具动作或一个最终动作。 | [agent_graph.py](../src/support_workbench/airline/agent_graph.py)；没有 checkpointer、自动图恢复或提供商重试。 |
| 可信宿主与 Agent 账本 | 绑定 traveler/申请/revision；调用前持久预占预算；单活跃运行、幂等、截止、取消、未知结果与交付前复核。 | [agent_runtime.py](../src/support_workbench/airline/agent_runtime.py)、[agent_store.py](../src/support_workbench/airline/agent_store.py)。 |
| 航空业务与交易 | 订单 owner、历史票价/人数、价格/余座/付款约束、不可变方案、旅客明确确认、operator 提交及本地原子事务、唯一 receipt。 | [service.py](../src/support_workbench/airline/service.py)、[repository.py](../src/support_workbench/airline/repository.py)。 |

图中的 `quote_id` 不能直接授权交易。工具可以准备并保存受限报价草稿，但工具列表没有 `confirm`、`submit`、任意 SQL、文件或命令执行入口。最终确认和办理继续走可信人工 API。

业务数据库与 Agent 数据库是两个独立本地文件，并不存在覆盖两者的原子事务。若报价已经写入业务库而 Agent 回执尚未保存就崩溃，Agent 记录可能是 `unknown`；此时应查询申请/方案事实，不能假定工具从未执行再自动重放。

## 2. 独立环境、状态与端口

只使用已准备的独立 `.venv-airline-agent` 环境。图适配器核对固定版本：LangChain `1.3.14`、LangGraph `1.2.10`、langchain-core `1.8.0`、langgraph-prebuilt `1.1.2`、LangSmith `0.14.17`。来源与环境记录见[环境报告](../evidence/airline-agent-graph-20261114/environment.json)和[适配器核验](../evidence/airline-agent-graph-20261114/adapter-validation.json)。不整份启动课程服务，也不加载保险项目配置或模型密钥。

在项目根目录，选择未使用的新状态名：

```bash
cd /home/zry/workspace/Support-Workbench
./.venv-airline-agent/bin/python scripts/airline_agent_web.py --help

./.venv-airline-agent/bin/python scripts/airline_agent_web.py \
  --sqlite-reference --agent-fixture \
  --state runtime/airline-a2-NEW --init
```

`--sqlite-reference` 与 `--agent-fixture` 均为必选显式开关。`--init` 只初始化并退出，不能同时传 `--port`。状态必须是本项目 `runtime` 下直接一级的新 `airline-a2-*` 目录；已有目录拒绝覆盖。干净副本尚无 `runtime` 时，在来源核验后以 `0700` 创建，拒绝符号链接父目录。固定航空 DB/policy/MIT 的 commit、字节数和 SHA 校验沿用 A1，全部用户、订单和航班仍是公开 benchmark 模拟快照。

本实例创建全新 workspace、actor 和访问令牌，不使用 A1 现有演示状态。主要文件如下，目录为 `0700`，私有文件为 `0600`：

| 文件 | 用途 |
|---|---|
| `state.json`、`airline.sqlite3` | 本实例的航空业务来源、身份绑定与业务事实。 |
| `credentials.json` | 本实例随机身份令牌；别名为 traveler-charge / traveler-refund / traveler-basic / operator / viewer。 |
| `LICENSE.tau2-bench` | 源数据 MIT 原文。 |
| `agent-state.json` | A2 实例、workspace、Agent DB 文件名、固定框架版本与替身模式标记。 |
| `airline-agent.sqlite3` | 独立运行、累计预算、派发、反馈与终止状态账本。 |
| `agent-host.lock` | 正常启动时使用的本机独占文件锁；文件存在不等于进程仍持锁。 |

正常启动需要另选独立空闲端口。下例 `18198` 只是命令示例，是否空闲以本次实际绑定为准：

```bash
./.venv-airline-agent/bin/python scripts/airline_agent_web.py \
  --sqlite-reference --agent-fixture \
  --state runtime/airline-a2-NEW --port 18198
```

入口仅绑定 `127.0.0.1`，拒绝 A1 演示端口 `18195` 及既有保留端口。它先核对业务来源、A2 marker 及 Agent 数据库存在性/私有属性，获取独占实例锁后再打开并核对 Agent schema、整理恢复状态；同一 A2 状态的第二个启动进程会被拒绝，不能抢先恢复或重新派发原运行。已有 A1 状态即使改成 `airline-a2-*` 名字，也缺少合法 A2 marker/账本，不会在正常启动时被自动迁移。

启动输出只显示路径、地址、模式和恢复计数，不输出令牌。使用本地编辑器查看**这个新实例**的 `credentials.json`，将所选 token 输入页面。令牌只保留在当前页面内存；刷新后需要重新连接。不要从旧实例拷贝令牌。

本启动器没有 `--check` 子命令。正常启动会校验 A2 的账本/marker；A1 的 `--check` 只检查其覆盖的业务状态，不能单独证明 A2 Agent 账本健康。发现缺失、空白、删表、缺少唯一索引、schema/version 不符的 Agent 文件时拒绝启动，不静默补表或重置预算。

## 3. 页面操作与替身输入

连接 traveler 后，在上方选择本人订单、填写“变更需求”并“建立改签申请”，取得申请 ID。下方“替身 Agent 工程验证”会读取实例能力。A2 应显示 `fixture · langchain-langgraph`；A1 或未启用实例只显示未启用，人工操作仍可用。

点击“手动启动替身 Agent”才会创建运行。页面加载、连接身份、查询能力、按申请找回运行、GET 轮询都不启动新图。operator/viewer 不能为旅客启动或取消 Agent。

`FeedbackFixture` 只从**服务端已保存的申请文本**解析显式字段，并消费实际工具反馈：

| 字段 | 当前规则接受的形式 |
|---|---|
| 目标日期 | `YYYY-MM-DD`，例如 `2024-05-16`。不会理解“明天”等相对日期。 |
| 航班号 | `HAT` 加三位数字，例如 `HAT008`。 |
| 舱位 | `economy` / `business`，或“经济舱”/“商务舱”；未给出时参考原订单舱位。 |
| 本人已登记付款方式 | `gift_card_数字` / `credit_card_数字` 的 ID。归属和可用性仍由业务服务核验。 |

替身取保存文本中最后出现的对应显式字段。修改页面的目标日期、舱位或付款输入框，**不会自动更新申请文本**。纠正条件时，必须在“补充条件”中填写并点击“保存补充”。

### 3.1 补问后准备补差方案

1. 用 `traveler-charge` 连接，选择 `0BMOWC`，先保存需求“我想调整出发日期，请核对本人订单”。
2. 点“手动启动替身 Agent”。它读取订单、查询时得到 `needs_info`，下一次模型回调返回补日期提示。本次 run 结束并释放执行位置，不等待用户时持续调用。
3. 保存申请 ID 和 run ID，查看本次/申请累计调用数。然后在上方补充并保存：

   ```text
   改到 2024-05-16，HAT008，economy，gift_card_1617909
   ```

4. 保存补充后 revision 增加，再手动启动。新 run 使用已保存的完整文本，预算继续归入同一申请。它经读取订单、查询目标候选、调用报价工具，再根据报价反馈给出 `proposal_ready`。
5. 上方会读取并显示可信方案。新快照中的正常示例是 MIA → LAX、2 人、历史每人 159、目标每人 180，总补差 `+42.00` 模拟元。以本实例当前事实为准，不能重复套用已办理前的数值。
6. 旅客核对方案并明确确认，然后由本实例 `operator` 用方案 ID 读取、检查并提交。Agent 运行完成本身不会执行这一步。

当前规则下，缺日期路径是三次替身模型回调、两次工具；上述完整条件路径是四次模型回调、三次工具。它们是固定规则和实际反馈组成的工程路径，不是模型推理能力或未见任务成功率；实际计数以持久账本为准。

### 3.2 直接准备退差方案

用 `traveler-refund` 选择 `00GMVN`，保存以下完整需求后手动启动：

```text
改到 2024-05-16，HAT204，business，credit_card_3029145
```

初始快照的正常报价差额为 `−643.00` 模拟元。仍需旅客确认与 operator 提交；信用卡只记录本地模拟支付历史和账本，不产生真实退款或人为信用卡余额。

### 3.3 拒绝不会等同于办理成功

用 `traveler-basic` 选择 `1KUOX2`，保存以下需求：

```text
改到 2024-05-16，HAT036，economy，credit_card_1697462
```

报价服务拒绝基础经济舱改日期，替身会消费拒绝反馈并结束。此时 run 的 `completed` 表示已返回最终答复，应阅读其中的拒绝说明；**不能把 completed 当成订单已办理**。办理成功以业务 receipt 的 `status=committed` 为准。

## 4. 工具范围与政策限制

允许的五个工具是：

- `read_reservation`：读取宿主已绑定的本人订单。
- `search_flights`：在该订单固定起终点下查询，缺日期返回缺少条件。
- `quote_change`：核算并保存不可变方案，不确认、不提交、不改订单库存或资金。
- `search_policy`：在服务选定的固定政策片段中做字面 AND 匹配。
- `read_policy`：回读本次工具门面已经见过的证据 ID，重新校验版本和内容。

默认 `FeedbackFixture` 的正常路径只调用前面三个业务工具；报价附带固定原文证据。政策工具已可由适配器调用，但不能据此宣称默认替身已经自主检索政策。当前 `search_policy` 不是完整政策库检索、BM25、跨语向量或重排；零命中也不能证明规则不存在。[离线 RAG 实验](AIRLINE_RAG_ITERATION_V1.md)仍须单独完成应用接入与对照。

身份、workspace、request/revision、计数和派发 ID 由宿主绑定，模型不能在工具参数里改写。工具严格校验字段、调用 ID、已见证据与活跃申请；业务角色和 revision 在每次调用前后重新核对。

## 5. 预算、并发与状态

| 约束 | 当前执行方式 |
|---|---|
| 单次 run | 最多 4 次替身模型回调、6 次工具预占；从 start 开始 60 秒。 |
| 单个申请累计 | 最多 12 次模型、18 次工具；跨 run、补充修订、取消、重启均不重置。 |
| 调用记账 | 派发前在 Agent DB 同一事务中增加 run/request 计数并保存 `reserved_unknown`；未知、失败或取消不退还预占。 |
| 单个申请 | 跨 Store 实例只允许一个 `running`；同一 actor/workspace 的 start_key 只能绑定相同申请/revision。 |
| 本地执行 | 控制器最多两个活跃任务，满载时拒绝新工作；没有持久分布式 Worker 队列。 |
| 反馈与轨迹 | 图和 Store 分别执行 JSON/大小上限；没有无界工具 fanout 或隐藏自动重试。 |

同键重复启动返回原 run，`created=false` 不再次调度。新修订会阻断旧运行交付，旧 run 的历史计数保留。取消/截止之后收到的响应只能记为丢弃元数据，不能替换终态或成为成功结果。

页面显示的状态含义如下：

| 状态 | 操作含义 |
|---|---|
| `running` | 已创建运行，使用 GET 查询持久状态。 |
| `needs_info` | 本次运行结束；保存补充形成新修订，再显式启动，累计预算继续。 |
| `proposal_ready` | 当前方案已通过宿主交付复核；仍需人工确认与办理。 |
| `completed` | 已有最终答复，可能是政策拒绝；查看消息，不能当作交易凭据。 |
| `limit` | 达到预算或无未知派发时的截止；已用计数保留。 |
| `cancelled` | 取消已保存，后续结果被阻断。不会撤销已经产生的报价草稿。 |
| `failed` | 本次执行终止，先检查持久状态，不自动重放。 |
| `unknown` | 存在未确认派发或工具结果未知；计数保留，禁止自动重新执行。 |

## 6. 页面刷新、响应丢失与取消

**刷新优先找回已有运行。** 重新连接同一实例身份后，用申请 ID“恢复申请”，再点“按当前申请查询运行”；有 run ID 时可直接“按 ID 恢复”。当前申请查询只返回同一 live revision 的最新 run；旧修订只保留历史元数据，不交付旧答复或旧方案。

启动 POST 响应未知时，保留本次 start_key，先用当前申请或 run ID 查询。页面不自动重发或换 start_key。页面内存中的 start_key 可能在刷新后丢失，所以不要通过刷新后直接重新点击启动来代替结果核对。

取消也是一次显式写操作。点“取消当前运行”后若响应未知，先按 run ID 查询，不自动重复取消。取消会阻断后续派发与迟到交付，不回退累计计数；之前完成的受限工具可能已保存报价草稿，应另查申请/方案事实。工具没有最终办理入口，因此查到方案后也仍需可信旅客确认和 operator 提交。

关键接口由[HTTP 边界](../src/support_workbench/airline/api.py)提供：

| 接口 | 用途 |
|---|---|
| `GET /agent-capabilities` | 公开非用户数据的模式/预算能力信息，不调用图。 |
| `POST /requests/{id}/agent-runs` | 当前 traveler 显式提交 revision/start_key。 |
| `GET /requests/{id}/agent-runs/current` | 找回当前申请修订的最新 run，不创建工作。 |
| `GET /agent-runs/{id}` | 查询本人持久状态，必要时终结过期运行。 |
| `POST /agent-runs/{id}/cancel` | 当前 traveler 显式取消，正文为空对象。 |

不存在模型、提供商、任意脚本或角色选择 HTTP 字段。对象归属和当前业务修订由控制器/业务服务决定，不能依靠客户端自报。

## 7. 停止与进程重启

正常停止使用该实例启动终端的 `Ctrl+C`。控制器尝试取消活跃工作并保存终态；关闭后保留目录，下次使用相同 A2 启动命令，不再添加 `--init`。

重启获得独占锁后，对该 workspace 执行一次恢复：

- 原 `running` 且有 `reserved_unknown`：终结为 `unknown`。
- 原 `running` 但没有待回执派发：终结为 `failed`。
- 已有 `proposal_ready/needs_info/completed/failed/limit/cancelled/unknown`：保持原终态和计数。

**恢复只整理派发事实和终态，不恢复执行图。** `create_agent` 使用 `checkpointer=None`，没有 `Command(resume)` 或从持久轨迹继续图节点。未知调用不会被自动重新派发；同 start_key 仍返回原 run。确认业务事实后如确需继续，应保存新的需求修订并手动启动，继续使用同一申请累计预算。

不要删除 `agent-host.lock` 来“解锁”。正常退出或进程退出会释放操作系统锁；锁文件可以保留。若仍提示 `agent_instance_already_running`，先确认是否另有该实例进程，不能绕过锁启动第二个恢复者。

不要删除 `airline-agent.sqlite3`、删表、替换为空文件或改 marker 来重置预算。缺失/损坏会拒绝正常启动。若业务 DB 检查返回 `storage_state_busy`，先正常停止该实例、等待当前操作完成再重查，不删除 WAL。所有异常都先核对这一实例的业务申请、方案、receipt 与 Agent 账本，避免把未知交易结果当成未执行。

## 8. 本地验证和未覆盖范围

可在独立环境运行本地航空回归，具体数量与结果以当次完整输出为准：

```bash
./.venv-airline-agent/bin/python -m unittest discover -s tests -p 'test_airline_*.py' -v
```

相关测试包括[AgentStore](../tests/test_airline_agent_store.py)、[图适配器](../tests/test_airline_agent_graph.py)及[业务测试](../tests/test_airline_business.py)。它们验证实际框架与受控替身/故障条件，不能代替真实模型决策质量、未见业务任务或生产系统验收。

启动器另经独立新建 `airline-a2-check-*` 状态核对：初始化拒覆盖、双显式开关、拒 A1 端口与状态、跨进程实例锁，以及模拟两次启动后的未知派发与累计预算。缺少 `runtime` 的干净副本也在临时项目根下验证受控创建。正常启动阶段用替身 socket/Uvicorn 验证，没有启动 HTTP、执行图或模型；检查目录随后只清理其自身。浏览器实际操作以[本轮回放记录](../evidence/airline-a2-20261114/report.json)单独说明，不能由 CLI mock 推断通过。

当前业务与 Agent 账本均运行在 SQLite 本地参考模式。A1 业务 Repository 虽有 PostgreSQL 适配代码，尚未完成真实 PG 后端验收；A2 AgentStore 目前只有 SQLite，没有 PG 图 checkpoint、共享队列租约、多机接管或跨服务事务。单机两个线程、跨 Store 实例预算竞争、文件锁和真实框架接线均不能单独作为分布式部署或 Agent 自主能力证据。
