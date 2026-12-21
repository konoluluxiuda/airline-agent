# A3：政策父子检索接入与固定对照

日期：2026-11-14（Asia/Shanghai）。本阶段在 A1 业务服务和 A2 实际 LangChain/LangGraph 循环上接入固定版本 BM25 政策索引。模型仍是明确标注的本地响应替身；本阶段验证工程机制，不报告模型质量或 RAG 增益。

## 1. 数据与激活边界

生产索引读取固定 v1 资料的五个白名单文件：`manifest.json`、`source/policy.md`、`source/LICENSE`、`corpus/parents.jsonl`、`corpus/children.jsonl`。只涉及 **一份 7,676 字符的 MIT benchmark 政策、6 个父章和 13 个子块**。分块不是更多独立文档，没有抓取现实航司条款、加载业务标签或读取开发题参考答案。

`PolicyIndex.load()` 对白名单文件逐个校验大小、固定 SHA256、来源 commit、域/权威、版本、原文区间、内容摘要、连续覆盖及父子归属。原件的字符位置、UTF-8 字节位置和行号保留。没有递归导入、动态指定路径、向量模型或远端服务。

候选包的 `candidate_only=true, activated=false` 保持原样，表示该不可变资料包的准备阶段来源。真正的 A3 激活另记在新实例的 `rag-agent-state.json`：绑定实例、workspace、独立派发账本和全部索引元数据。A1/A2 不读取此标记，也不能通过 A3 参数迁移为新实例。

来源版本：`tau-airline-c06b07dd7c4d-10dc05254215`。场景时钟仍为 **2024-05-15 15:00 EST**；运行 deadline 和方案有效期使用执行时钟，不将源快照平移到当前日期。

## 2. 检索实现及其限制

实现位于 [policy_index.py](../src/support_workbench/airline/policy_index.py)。复制并注明固定离线实验中的纯分词/评分实现，应用不导入实验 runner 或标签。

| 项目 | 实际行为 |
|---|---|
| 评分 | Okapi BM25，`k1=1.2, b=0.75`，正值 log1p IDF；查询词去重。 |
| 输入 | Unicode NFKC/casefold 字面词，正文索引；不加入标题、翻译、同义词或 stemming。 |
| 返回 | 最多 3 个正分子块；同分按 evidence ID；按首次命中顺序去重父章。 |
| 父章 | 最多 6,000 字符，返回完整父章，超预算的父 ID 显式列入 omitted；不静默截断。 |
| 完整性字段 | `complete_for_selected_parents` 表示已返回父章完整；`all_hit_parents_included` 表示所有命中所关联父章都已纳入，两者含义不同。 |
| 回读 | 仅固定 child/parent ID；全文比较记录不作为可随意回读的命中。 |
| 防御 | 返回深拷贝；安全错误码不携带路径、原始 JSON 或内部异常。 |

语料为英文。汉字保留为连续 Unicode 字面 token，**没有中文分词或跨语言语义映射**。含 `economy` 的中文请求可能因英文词命中，但这不表示其中文条件被理解。空命中不证明规则不存在；有命中也不证明必要条件全部覆盖。

索引只能证明证据来自指定原文。引用是否支持最终结论、遗漏了哪些条件，需要独立语义评测；当前替身不能提供此类质量证据。

## 3. 受限工具与实际循环

`AirlineTools(..., policy_index=index)` 启用索引。`None` 保留 A1/A2 的选定规则片段定位。索引模式的 search/read 在读取前后检查业务库当前政策、来源摘要、域/权威和申请权限/修订；成功交付后才登记已观察 ID。回读必须同时满足本门面已见、当前来源可用、内容完全一致。

`quote_change` 的 `policy:...` 引用仍是业务服务选择的确定性规则锚点，单独回读。它与检索产生的 child/parent ID 并存，不伪装成检索命中。能否改签、差额、付款约束及最终提交始终由 Service 和事务决定。

默认 A3 工程轨迹如下：

```text
宿主准备 read_reservation  → 计入工具派发账本（工具 1）
模型 1 → search_policy    → 真实子块/父章反馈（工具 2）
模型 2 → search_flights   → 真实航班反馈（工具 3）
模型 3 → quote_change     → 真实方案反馈（工具 4）
模型 4 → proposal         → 宿主再次核验引用、方案、修订及有效期
```

订单准备使用与图内调用相同的持久预算门禁，并在初始图消息中保存完整 assistant tool call + ToolMessage 对。框架接收的是已经发生的工具反馈，恢复时不会再次执行准备。正常轨迹共 **4 次模型替身调用、4 次工具派发**，仍受每 run 4/6、申请累计 12/18 和 60 秒限制；没有增加预算或隐藏准备成本。

`RagFeedbackFixture` 使用保存后的用户原文作为查询，不读取参考动作或标签，不自动翻译或截断。超过 2,048 字符时要求保存简短需求；空检索停止补问，不继续报价。真实模型尚未配置，此轨迹是显式工程替身协议，不能冒充上游原配置 benchmark 成绩。

模型输出仍只允许一个工具行动或一个终态行动。`proposal` 经严格校验后，宿主再附 `host_policy_evidence`，内容来自本轮真实检索并逐 ID 回读核验。模型不能自行增加引用字段或发明 quote ID。附加证据表示“本轮已检索的上下文”，不声称该上下文已被语义判定充分。

## 4. 手工检索与交付门禁

A3 独有的认证接口：

```text
POST /requests/{request_id}/policy-search {revision, query, limit<=3}
POST /requests/{request_id}/policy-read   {revision, evidence_id}
```

页面需要先显式查询，再选择已返回的子块或父章回读。这两种手工操作不会启动图或模型，也不增加模型或工具派发计数，也不创建 run。可信服务端缓存按 actor/request/revision 隔离，最多 64 个上下文、300 秒 TTL，每个上下文只含固定索引里已交付的证据；缓存不持久，重启后需重新搜索。该缓存不是长期任务存储或 Agent checkpoint。

图内已观察集合与手工集合分开。手工看过证据不会自动给模型注入上下文，Agent 预算也不会因页面刷新重置。UI 在身份、申请或修订变化时清理结果，并丢弃旧请求的迟到响应。

持久结果的 GET、同键 start、current 和 cancel 返回仍需通过实时身份/修订门禁。政策撤回、版本变化或引用内容改变时，宿主保留原派发记录和计数，移除交付行动及 transcript，返回 `delivery_blocked / policy_stale`。取消和状态观察仍可进行；不会从失效证据自动恢复旧图。

## 5. 固定 RAG 与全文政策对照

[policy_baseline.py](../src/support_workbench/airline/policy_baseline.py) 提供一个明确的**离线政策子任务对照**：

| 对照 | 上下文准备 | 生成协议 |
|---|---|---|
| 固定 RAG | 一次相同索引检索，使用完整父章。 | 一次 `generate(query, context)`。 |
| 全文 | 原件全部 7,676 字符，无检索。 | 同一个 generator 和引用检查。 |

默认 generator 为透明的原文拼接替身，不声称回答了问题。引用必须属于给定上下文且同源同版本；编造、跨上下文、过期或全文/片段混用引用均拒绝。空检索必须给出无证据结果，不能产生无来源答案。失败不自动重试。

调用计数仅表示本地函数调用，不等于持久 Agent 预算或真实 provider 计费。此对照不是部署中的全流程业务基线 API，也不是固定流程与 Agent 质量对比。完整业务的确定性流程仍由 A1 保留。

新 [online parity runner](../experiments/airline_rag/run_online_parity.py) 先按原始 16 个开发输入冻结生产检索结果和 SHA256，再读取旧 v1 结果比较 ID、分数、同分顺序及父章；不改旧实验与结果。原题均为 AI 起草且 human_pending，排序一致性不等于 Recall、人工准确率或 Agent 增益。

## 6. 六类工程要求的实际落点

| 要求 | 本阶段有证据的范围 | 尚未证明 |
|---|---|---|
| 并发 | 沿用最多 2 个本地执行任务；单 run 串行工具；手工缓存加锁、有界。 | 航空负载性能、跨机并行。 |
| 存储 | 独立业务 SQLite + 派发/预算 SQLite；固定哈希原件/索引；新激活标记。 | PostgreSQL 实机验收和分布式事务。 |
| 分布式 | HTTP 断线后读取同一持久 run；同键去重，未知派发不重放，重启保留累计预算。 | 持久任务队列、Worker 租约、PG graph checkpoint 和多机容错。 |
| 异常兜底 | 空检索/超长需求补问、来源失效阻断、过期、取消、未知调用、预算截止。 | 真实模型或供应商的故障行为。 |
| 可观测性 | 实际 ToolMessage、dispatch、计数、来源/版本/位置、初次失败和新回放证据。 | 外部追踪平台与集中告警。 |
| 权限沙箱 | 可信身份绑定、无任意文件/网络/SQL工具、已见引用、来源白名单、取消/迟到结果门禁。 | OS 级执行沙箱、真实企业 SSO；本地 Python 进程不冒称容器沙箱。 |

## 7. 验证与后续边界

| 验证 | 实际结果 |
|---|---|
| 航空统一测试 | **210 通过、0 skip**，27.557 秒：原 A1/A2 141 项，加 index 16、policy tools 14、baseline 15、A3 runtime 16、A3 bootstrap 8。 |
| A3 页面回放 | **30 项通过**，含手工检索零图派发、中文空结果、丢启动响应 GET 恢复、补问 2/2 后新修订 4/4 且累计 6/6、重启不重派及旅客/operator 办理。 |
| 旧页面回归 | A1 旧环境 **25 项**、A2 **20 项**通过，确认未启用索引时的原分支与页面仍可用。 |
| 原题排序一致性 | **16/16** 的 child ID 顺序、精确分数、父章及上下文字符数与冻结 v1 一致；未读取 review-only。 |
| 对照机制 | 固定 RAG 9 非空/7 空，全文 16 条均 7,676 字符；同 fixture 共 32 次本地 generator 调用，真实模型 0。不表示答案正确率。 |
| UI 迟到/失效 | 补充离线检查 source-blocked 响应、跨修订 search 和跨身份 read 的迟到数据不渲染旧结果。 |
| 隔离 | 旧支持宿主 115 个冻结文件 SHA256 一致；原离线实验与候选包保持不变；回放仅清理自己的临时状态，A3 正式演示未建 run。 |

证据：[统一日志](../evidence/airline-a3-integration-20261114/unittest.log)、[A3 回放](../evidence/airline-a3-replay-20261114-checked/report.json)、[UI 专项](../evidence/airline-a3-replay-20261114-checked/ui-static-checks.json)、[A1 回归](../evidence/airline-a1-a3-regression-20261114/report.json)、[A2 回归](../evidence/airline-a2-a3-regression-20261114/report.json)、[排序与对照](../evidence/airline-rag-a3-parity-20261114/validation.json)。这些测试存在共同流程，不累加为独立业务样本或成功率。

新启动测试的首次失败与修复保留在集成证据 `first-failure.json`。A3 首轮浏览器回放因对 disabled fieldset 的 Playwright 断言失败，页面实际已禁用；修正回放为检查按钮禁用，未改 UI，再用全新输出完成 30 项。原 [失败记录](../evidence/airline-a3-replay-20261114/report.json)和失败信息保留，两轮临时状态均已清理。

后续应先完成开发问题和业务案例的人工审核，整理中文/跨章失败，再选择有来源、许可和资源依据的语义检索实验。当前一份短政策必须继续保留全文对照。真实模型决策、向量/融合/重排收益、航空队列与 PG 均按各自条件验证；不再更换业务方向，也不以新增组件充当质量证据。

运行步骤见 [A3 操作指南](AIRLINE_A3_RUNBOOK.md)。第一项目冻结，A1/A2 和旧支持宿主保持独立；本轮没有安装新依赖、调用真实/付费模型、下载模型、推送或发布。
