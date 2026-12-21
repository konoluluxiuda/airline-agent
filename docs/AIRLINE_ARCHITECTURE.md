# 航空工作台架构：参考保险顾问 Agent

更新于 2026 年 11 月 19 日（Asia/Shanghai）。补充 A18 真实模型的决策证据和一次离线工具顺序对照。项目参考保险顾问代码及 Day11 教程，首版覆盖已有单程、单航段模拟订单的改签与政策核验。[业务方向和首版范围](AIRLINE_PROJECT_SCOPE.md)

**当前已实现实际 LangChain/LangGraph 单 Agent、固定政策 BM25、持久队列及独立 PostgreSQL API／Worker 入口。** A9 API 只入队、独立 Worker 执行图；A11 用真实 PostgreSQL 验证业务及队列，A12 分离初始化／运行角色并验证部署，A13 完成同机一致冷备与一次性离线迁移。SQLite 历史演示和固定 RAG／全文对照保留。见 [A12 部署](AIRLINE_A12_POSTGRES_DEPLOYMENT.md)、[A13 恢复与边界](AIRLINE_A13_BACKUP_RESTORE.md)。

当前 PostgreSQL 入口使用显式 fixture。真实 DeepSeek 有 A5／A7 历史 8 次请求，以及独立 A18 批次 19 次请求。A18 记录了补问、政策提前拒绝、成功报价和余额拒绝后的模型行动。模型质量分数仍待人工裁定。语义 RAG、多机故障切换、生产图 checkpoint 和 React 迁移列为后续扩展。[A18 验收工作单](AIRLINE_RELEASE_ACCEPTANCE.md) · [A14 语义探针](AIRLINE_A14_CHECKPOINT_FEASIBILITY.md)

## 模型决策与宿主流程

宿主先鉴权并读取与申请绑定的订单，随后进入同一个 LangGraph Agent。每轮模型输出一条工具指令及参数，或输出补问、答复、方案。工具网关执行经授权的动作，将实际结果写入 `ToolMessage`，模型下一轮会收到该反馈。源码没有为补差、退差、余额不足分别路由到预先编排的子流程。归属、预算、报价校验、旅客确认和办理提交由宿主控制。[模型适配与反馈循环](../src/support_workbench/airline/agent_graph.py#L223) · [宿主订单准备与交付校验](../src/support_workbench/airline/agent_runtime.py#L466)

| 可核对的真实执行 | 模型的下一步 | 证据 |
|---|---|---|
| 001 经济舱、007 基础经济舱。两者的政策检索返回相同顺序的父子片段。 | 001 读完政策后选择查航班；007 结合订单舱位和政策直接答复，未查询航班或请求报价。两个样本的订单和需求不同。 | [001](../evidence/airline-release-live-20261118-01/phase-02.json) · [007](../evidence/airline-release-live-20261118-01/phase-06.json) |
| 001 报价成功、008 报价返回 `insufficient_funds`。 | 001 引用具体报价 ID 返回待确认方案；008 说明拒绝原因并请用户给出另一种本人已登记的付款方式。 | [001](../evidence/airline-release-live-20261118-01/phase-02.json) · [008](../evidence/airline-release-live-20261118-01/phase-07.json) |
| 006 初始需求缺日期；模拟用户后续明确补充。 | 首轮模型看到宿主准备的订单后直接补问；用户保存修订 2 后另起运行，才选择检索、查航班和报价。 | [初次补问](../evidence/airline-release-live-20261118-01/phase-04.json) · [新修订报价](../evidence/airline-release-live-20261118-01/phase-05.json) |

真实记录中开头的 `read_reservation` 虽以工具消息表示，但由宿主执行并计数。默认真实模型提示为正常报价明确给出「政策→航班→报价」的顺序，已归档的成功路径都遵循它；这些轨迹证明了提前结束和根据反馈改变答复。错归属的 010 是在模型运行前拦截的权限测试。多个 Worker 并发领取任务，执行同一个 Agent 图。[真实模型提示](../src/support_workbench/airline/deepseek_runtime.py#L15) · [真实批次逐项结果](AIRLINE_RELEASE_ACCEPTANCE.md#3-已执行的真实批次)

离线探针用候选提示取消工具顺序指令，其余运行时沿用原模型协议、图、业务工具与预算。两次请求的文本、身份、订单、政策和脚本响应规则相同，只把指定航班的经济舱余座从 19 改为 0。脚本首轮都请求查航班，之后由收到的实际候选决定分支。有座时走「航班→政策→报价→方案」，无座时原目标从候选消失，下一轮补问，省略政策与报价。该试验验证运行时允许换序和反馈分支。响应由离线脚本生成，因此候选提示的真实模型选路表现尚未验收，也未切到主演示或付费入口。[离线对照报告](../evidence/airline-agent-routing-20261119/report.json) · [复现脚本](../experiments/airline_business/compare_agent_routing.py)

后续已冻结四组对照，将原提示与只替换一条顺序指令的候选提示分别用于有座、无座。四组均已通过离线结构核验，另用两次请求额度复现第三次模型派发被费用账本拦在 HTTP 之前。此时具备进一步验证真实模型选路的样本和评分口径，候选提示仅用于离线脚本。[选路对照与验收口径](AIRLINE_RELEASE_ACCEPTANCE.md#5-真实模型选路对照准备)

## 1. 参考源码与航空映射

中文手测页把会话输入、订单摘要与结构化方案放在同一视图。发送首条消息建立申请，发送补充保存新修订，随后运行同一个 Agent。右侧方案仍由宿主报价接口提供，确认和提交各有按钮。手工查询、政策原文、预算和运行事件从折叠区域打开。保险顾问的聊天与方案卡提供了交互参考，航空页使用本地 JavaScript 和申请修订接口实现。恢复时读取已保存的需求与最近一轮答复。[中文手测流程](AIRLINE_MANUAL_TEST_GUIDE.md#2-浏览器用例与可复制输入)

| 保险代码/教程 | 采用的组织方式 | 航空项目的对应内容 |
|---|---|---|
| [insurance_advisor.py](../reference/course-reuse-20261113/upstream/agent-service/app/agents/insurance_advisor.py) | `create_agent` 注册模型和工具，工具结果回到模型。 | 单个航空办理 Agent 根据订单、政策、候选和报价反馈，选择下一步、补问或结束。 |
| [agents/tools.py](../reference/course-reuse-20261113/upstream/agent-service/app/agents/tools.py) | `@tool → Service → Repository`，返回结构化数据。 | 读取本人订单、查询目标航班、核算方案、政策检索/回读；工具不直接拼 SQL 或授权交易。 |
| [rag/retriever.py](../reference/course-reuse-20261113/upstream/agent-service/app/rag/retriever.py) | 命中子块，按首次出现去重父块，保留相关顺序。 | 已有政策父子块与 BM25 实验继续沿用，补齐可信资料域、版本、原文位置和有界返回。 |
| [infra/checkpointer.py](../reference/course-reuse-20261113/upstream/agent-service/app/infra/checkpointer.py) | 独立 PG saver 连接池和显式启动/关闭。 | 仅作候选参考；生产尚无图 saver。A14 探查原生语义，订单、预算、租约和确认继续由业务／队列账本控制。 |
| [chat/service.py](../reference/course-reuse-20261113/upstream/agent-service/app/modules/chat/service.py) | 服务层校验会话归属、组织消息和事件。 | 可信身份绑定申请；事件绑定 request/revision/run/message，支持补问、状态查询与断线恢复。 |
| [additionalInfo.ts](../reference/course-reuse-20261113/upstream/frontend/src/additionalInfo.ts) 与 [AdvisorPage.tsx](../reference/course-reuse-20261113/upstream/frontend/src/AdvisorPage.tsx) | 结构化附加信息、来源、方案和确认界面。 | 政策引用、原订单/目标行程对照、差额、方案有效期、确认和办理结果。 |
| [Day11 教程](../reference/course-reuse-20261113/notes/day11/Day11.优化保险顾问Agent.md) | state/context、方案保存及 interrupt/resume 的设计。 | 用于状态隔离和待确认交互；原源码没有完整接齐这些路径，需要本项目实现和验收。 |

保留原文件和来源清单，航空工具、业务规则、授权、事务和事件协议独立编写。课程源码中的配置、身份头、服务端口和历史调用不迁入当前环境。

## 2. 已实现结构与历史层次

当前已实现的确定性业务路径：

```mermaid
flowchart LR
    UI[独立航空页面] --> API[FastAPI：本实例令牌与角色]
    API --> S[AirlineService：归属、报价、确认和提交]
    TOOLS[受限 AirlineTools：实际图] --> S
    S --> REP[Repository：短事务、CAS、幂等]
    REP --> DB[(独立 SQLite 参考实例或 PostgreSQL 业务 schema)]
    S --> E[固定政策原文锚点]
```

以下保留 A2 历史执行结构：API 进程内最多 2 个本地任务，展示实际循环与宿主派发边界；A9／A12 已另增独立队列 Worker：

```mermaid
flowchart TD
    API[可信 API：申请与修订] --> HOST[AgentController：最多 2 个本地任务]
    HOST --> GRAPH[实际 create_agent 图]
    GRAPH --> MG[模型回调：鉴权/修订/预算预占]
    MG --> ST[(独立 AgentStore：run/request/dispatch)]
    MG --> FIX[显式本地响应替身]
    FIX --> GRAPH
    GRAPH --> TG[串行工具回调：持久预占与门禁]
    TG --> ST
    TG --> TOOLS[AirlineTools → Service → Repository]
    TOOLS --> TM[原生 ToolMessage]
    TM --> GRAPH
    GRAPH --> FINAL[终态行动：宿主重验与持久交付]
    FINAL --> ST
```

A3 在同一工具网关内增加 `PolicyIndex`，固定加载一份政策的 6 父章/13 子块。一次 BM25 返回最多 3 个子块并展开有界完整父章；政策正文不参与报价事实运算。A3 的初始 `read_reservation` 仍走同一持久工具门禁，实际图再执行政策检索→航班→报价，正常共 4 次模型替身/4 次工具派发。宿主在严格模型输出之后附加本轮可回读证据，并在每次结果投影时复核来源。

手工 policy-search/read 使用独立、按 actor/request/revision 隔离的有界短期已见集合，显式操作不触发图。固定 RAG/全文比较为离线政策子任务，不作为线上全业务基线。详细协议和覆盖边界见 [RAG_CONTRACT.md](../src/support_workbench/airline/RAG_CONTRACT.md)。

以下为 A12／A13 已验收的 PostgreSQL 路径。业务和 Agent／队列使用不同 schema、独立短事务；没有生产图 checkpoint：

```mermaid
flowchart TD
    UI[航空页面：对话、引用、行程与方案] --> API[FastAPI：可信身份、申请和修订]
    API --> PG[(PostgreSQL 业务事实)]
    API --> Q[(PG Agent 账本与持久队列)]
    W[独立 Worker：claim、心跳、token/generation] --> Q
    W --> AG[实际 LangChain/LangGraph 单 Agent]
    AG --> GW[工具网关：权限、版本、次数和时限]
    GW --> KB[政策检索、回读与引用]
    GW --> BS[订单、航班与确定性报价 Service]
    KB --> AG
    BS --> AG
    BS --> PG
    AG --> MG[模型派发网关与账本]
    MG --> AG
    UI --> CONF[可信确认与授权提交 API]
    CONF --> TX[锁后重验、幂等、本地原子事务]
    TX --> PG
    API --> EV[持久状态、脱敏事件和可查询结果]
    EV --> UI
```

A11 的 Agent deadline／租约以队列事务加锁后的数据库时间为准；业务报价有效期仍沿用宿主 `service.clock`。零派发任务可在原 deadline 内重新领取；已有未知预占保持 unknown，已完成派发但无图终态则 failed，不重跑整图。多个 Worker 是队列消费者，不作为多 Agent 增强证据。

A13 备份完整停止的 PG 集群及四份私有应用文件，保留 OID／ACL、身份、修订、预算和原 deadline。恢复必须保有未推进的原始源目录，先核验并封存源，再发布新目标；不覆盖源盘丢失后的灾难恢复。

报价服务可以保存不可变方案，但不扣款或改订单。最终提交由宿主 API 完成，模型的工具列表没有无条件交易写入口。用户确认后若方案、订单、政策或价格已变化，重新核对并确认，不能让模型自行替换内容后提交。

## 3. 首版技术选择与状态

| 层 | 执行路线 | 当前状态 |
|---|---|---|
| Agent | 参考保险源码，使用 LangChain `create_agent` / LangGraph 单 Agent 工具循环。 | A2/A3 演示为显式 fixture；A18 的真实单行动 JSON 批次覆盖正常方案、补问后新修订、政策提前拒绝和余额拒绝。A5 的原生协议诊断保留。 |
| HTTP/业务层 | FastAPI 分层；航空 Service/Repository 与运行时解耦。 | 已实现航空接口、归属校验、核价、确认与提交。 |
| 业务存储与队列 | PostgreSQL，显式初始化、短事务、持久队列与 token/generation/revision fencing。 | A9 SQLite 队列、A11 PG 适配、A12 独立 PG API／Worker 已实测；初始化角色拥有 schema，运行角色不能 DDL、修改成员或重建预算。业务报价与队列反馈仍是两笔事务。 |
| RAG | 原文/元数据、父子块、BM25 基线；多语向量、融合和重排分别验证。 | A3 固定 v1 BM25 接入工具/页面，保留 A1/A2 片段分支；固定 RAG/全文为离线对照，真实模型/语义效果待验。 |
| 图状态 | 先核查原生暂停／恢复与宿主账本的一致边界。 | 生产未接 checkpointer／saver；A14 仅测试语义，不改变未知派发不重放、原预算／deadline 或租约规则。 |
| 备份恢复 | 完整冷备、校验、原源比对与一次性离线迁移。 | A13 已实测；需要原源仍在且未推进，不提供源丢失恢复、在线备份、PITR 或跨机唯一性。 |
| 页面 | 参考保险前端的引用/方案卡片与确认组织，先交付独立原生 JS 页面。 | 航空查询、核价、身份切换、确认/提交及凭据恢复已实际浏览器验收；React 迁移未实施。 |

原课程应用锁文件要求 Python >=3.14，本项目为 3.13.5。A2 在独立 `.venv-airline-agent` 安装已审查的 LangChain 1.3.14 / LangGraph 1.2.10 及必要依赖，47 包固定版本/哈希，约 230 MiB；没有安装课程整套锁文件、下载模型/浏览器或覆盖旧环境。[依赖锁](../requirements/airline-agent.lock)、[环境与上游扩展点](../evidence/airline-agent-graph-20261114/environment.json)。

现有 Onyx 作为回归资产保留。以下 A2／A3 为历史独立演示说明：A2 使用单独启动入口、新状态/凭据和 18198，不迁移 A1 18195 的状态；实际图通过反馈、计数、停止、持久结果与页面断线恢复检查。它调用同一套航空业务服务，没有第二套模型交易实现。

A3 使用 `airline_rag_web.py`、新的 `airline-a3-*` 状态、激活标记和 18201，不覆盖 A2。沿用同一隔离 Python 环境，无新依赖或模型下载。候选语料包保持不可变，运行时激活单独记录。

A5 历史通道使用 `DeepSeekController` 子类与 `airline_deepseek_web.py`，不修改原图、AgentStore 或 fixture 控制器。独立 `airline-a5-*` 目录分别保存业务、Agent 及 provider 费用库；发送前再次校验权限/修订/政策/取消/deadline，迟到响应先记费用再拦截行动。`--prepare/--check` 不读取 provider 密钥或发送请求，真实服务需显式 `--port --enable-live`。`native` 保留为默认，完成单例真实闭环的通道显式选 `--action-protocol single_action_json`：网络层只解析一个 JSON 行动，图内工具反馈、schema/权限和报价门禁仍用原实现。A5 时点累计7次，A7 后原额度累计8／8用尽、费用估算4011 microUSD；本轮不追加调用。详见 [协议与轨迹](AIRLINE_A5_PROTOCOL.md)、[A7 补问](AIRLINE_A7_REAL_CLARIFICATION.md)。真实质量及全业务对照仍未完成。

A9／A10 另增并联调独立 SQLite 队列入口；A11 使用项目缓存的 PG16.2 二进制和 psycopg3.2.13 在全新私有 Unix socket 集群完成45项业务＋16项队列／图测试。A12 专用 `airline_postgres_web.py init/api/worker` 使用新 `airline-a12-*` 目录，24项真实部署检查通过、当期全回归503项通过。A13 冷备迁移28项真实检查通过、全回归541项通过且0跳过。未依赖 Docker 部署，未保留后台测试服务；初始化配置移除后运行进程只读本实例受限配置。详见 [A9](AIRLINE_A9_QUEUE.md)、[A10](AIRLINE_A10_DEPLOYMENT_REPLAY.md)、[A11](AIRLINE_A11_POSTGRES.md)、[A12](AIRLINE_A12_POSTGRES_DEPLOYMENT.md)、[A13](AIRLINE_A13_BACKUP_RESTORE.md)。

## 4. 工具与业务合同

以下为已实现且已接入 A2 图的工具与独立宿主入口：

| 能力 | 模型可提供的参数 | 宿主强制绑定/检查 |
|---|---|---|
| `read_reservation` | 无参数。 | 订单由可信申请绑定；principal、owner、申请作用域与版本每次复查，不允许模型换单。 |
| `search_flights` | 目标日期、舱位等请求条件。 | 当前订单起终点、允许范围、查询上限；返回稳定候选 ID、余座/价格及版本。 |
| `quote_change` | 目标航班号/日期/舱位、已登记付款方式 ID。 | 独立复查路线、资格、历史票价、人数、目标价格、余座和付款约束；生成不可变方案摘要。 |
| `search_policy` / `read_policy` | 查询或已见证据 ID。 | 可信资料域、精确政策版本、可见性、返回大小和引用位置。 |
| 确认/提交 API | 由可信页面提交方案 ID/摘要及幂等键。 | 旅客确认、办理角色、修订与订单版本、报价期限、锁后事实和唯一提交；不以模型声称同意放行。 |

工具返回结构化 status、稳定对象 ID、数据版本、证据与拒绝/缺失原因；错误或空结果也作为下一轮反馈。身份、workspace、request/revision/run、预算入口由宿主注入，不放进模型可以改写的工具参数。

`AirlineTools` 的实例内 6 次计数和 call ID 去重继续保留。其外层持久 `AgentStore` 在模型/工具派发前原子预占，run 4/6、申请累计 12/18、60 秒；重建门面或新修订不重置总计，未知派发不自动重放。A1/A2 `search_policy` 在 Service 选定片段上字面筛选；A3 注入 PolicyIndex 后使用真正 BM25，并检查业务库当前政策、固定域/权威及内容一致性。所有 `read_policy` 都要求本门面已观察，quote 的业务规则引用独立处理。

## 5. State、Context 与业务事实

- **Graph State**：消息、已经看到的候选/证据 ID、待补条件、方案引用和最近工具反馈。图中写入一个 quote_id 不等于该方案仍有效或已确认。
- **可信 Context**：宿主提供的 principal、workspace、request/revision/run、政策范围与网关。恢复或重试时仍需重新校验，不能信任持久图状态里自报的身份。
- **PostgreSQL 业务事实**：订单、库存、方案摘要、确认、授权、预算派发、提交、账本、任务所有权和审计。checkpoint 不替代这些事务与约束。

A2 补问采用宿主语义：保存 `needs_info` 并结束 run，用户保存补充增加业务 revision、显式启动新 run，总预算保留，等待期间不占用本地执行任务。这一业务语义继续保留。A2 历史入口将遗留 running 标为 unknown/failed；当前 A9／A12 队列仅重新领取零派发且仍在原 deadline 内的 run，有派发的失联任务按原账本终结。生产未启用 checkpointer 或原生 `interrupt/Command(resume)`；A14 测试探针不改变这些规则。

## 6. 对保险参考方案补齐的工程约束

1. 航空首版直接进入单一办理 Agent，意图路由模型不作为默认步骤。工具按原 benchmark 规则串行，调用工具与对用户答复不同时发生。
2. 模型派发前预占预算，记录真实发送与回执；SDK、节点重试、路由、翻译、总结和重排不能隐藏调用。继续 run 4 模型/6 工具、请求 12/18、60 秒 deadline，超限明确停止。
3. checkpoint、SSE 或前端“批准”不等于可信交易授权。EOF 不当作成功；刷新读取持久状态，不自动重新提交。
4. 参考父子块检索，但过滤由宿主绑定资料域、身份和精确版本。源代码按 product_id 筛选与返回条款文本不足以承担这些门禁。
5. Milvus、Ollama、远端 reranker、MinerU 及模型清洗均不是首版前置依赖。保留原件，不能将模型整理后的文字当成无损原文，也不直接启动课程整套服务。
6. 保留固定 RAG、全文上下文及固定业务流程对照，使用同一资料、检索器、模型和权限；框架切换、更多 Worker 或更多调用不能单独证明 Agent 收益。

六类工程要求的当前范围见 [A12](AIRLINE_A12_POSTGRES_DEPLOYMENT.md)和[A13矩阵](AIRLINE_A13_BACKUP_RESTORE.md)；[A3 实现矩阵](AIRLINE_A3_IMPLEMENTATION.md)保留为历史时点，[原宿主工程状态](ENGINEERING_STATUS.md)只作参考。第一项目冻结，各阶段状态、凭据和端口隔离。真实模型调用按历史 8 次和 A18 的 19 次分别归档，本次离线对照没有使用付费模型。语义检索、真实模型质量、多机故障切换、生产图 checkpoint 及 OS 出站沙箱仍未完成。
