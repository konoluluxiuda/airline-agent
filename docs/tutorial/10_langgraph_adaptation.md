# 第 10 章：参考课程迁移 LangGraph 的实战路线【待实现】

本章日期为 2026-11-13。它把后续工作拆成可实现、可审阅的步骤；**不是已完成的迁移记录**。当前执行代码仍为 Onyx＋替身模型，没有可直接启动的 LangGraph 工作台实现。

## 学习目标

读完后，你应能说明哪些课程代码可复用，如何适配模型和工具类型，为什么 checkpoint 不能替代业务账本，以及怎样逐步验证循环、预算、中断和跨 Worker 行为。

迁移动机是采用较清晰的模型、工具、图状态和中间件扩展方式，便于后续真实模型接入。换框架本身不是质量提升证据；宿主已有的权限、预算、持久任务与人工交付仍需保留。

## 1. 先区分三种材料

| 材料 | 含义 | 不能推断的内容 |
|---|---|---|
| 当前 `src/support_workbench/` | 已实现的业务宿主与 Onyx 适配。 | 不能因有 Agent 接口，就认定已接入真实供应商。 |
| 课程 `upstream/` 与 Notebook | 选择性解压的参考代码、示例与教程。 | 不能因前端有审批卡片，就认定后端已能恢复。 |
| 本章及[接入方案](../FRAMEWORK_ADOPTION_PLAN.md) | 拟实施接口、步骤和验收要求。 | 不能将示意路径、伪代码计入已有功能。 |

课程复用目录为 `reference/course-reuse-20261113/`，共 82 个文件。[复用说明](../COURSE_REUSE.md)记录范围与来源，课程 `.env`、大型镜像与模型没有进入复用目录。

## 2. 源码导航：先读循环，再读业务

建议依次阅读这些本地文件：

1. [insurance_advisor.py](../../reference/course-reuse-20261113/upstream/agent-service/app/agents/insurance_advisor.py)：初始化模型，绑定两个保险工具，创建 Agent。
2. [课程 tools.py](../../reference/course-reuse-20261113/upstream/agent-service/app/agents/tools.py)：工具 Schema 与检索调用方式。
3. [checkpointer.py](../../reference/course-reuse-20261113/upstream/agent-service/app/infra/checkpointer.py)：AsyncPostgresSaver 和连接池生命周期。
4. [固定框架 factory.py](../../reference/framework-review-20261113/framework-source/langchain/agents/factory.py)：create_agent 的模型节点、工具节点与路由。
5. [固定框架 types.py](../../reference/framework-review-20261113/framework-source/langgraph/types.py)：interrupt 与 Command 的实际定义。
6. [当前 workflow_runtime.py](../../src/support_workbench/workflow_runtime.py)：需要继续满足的宿主输入、终态与取消行为。

固定复核的框架版本为 LangChain 1.3.14、LangGraph 1.2.10。课程完整后端声明 Python ≥3.14，当前工作台环境为 3.13.5；最小运行时依赖是否兼容，需要在独立环境核对，不能直接覆盖原环境。

## 3. 什么才是这里要迁移的 Agent 循环

固定框架源码描述的行为是：模型读取 messages；若 AIMessage 包含 tool_calls，则执行工具，把结果作为 ToolMessage 加回 messages，再调用模型。没有继续工具调用时，图结束。

```mermaid
flowchart LR
    H[宿主绑定问题、身份、版本] --> M[模型决策]
    M -->|tool_calls| G[宿主检查权限和预算]
    G --> T[两个只读工具]
    T --> R[带调用标识的 ToolMessage]
    R --> M
    M -->|最终输出| V[宿主校验并保存业务终态]
```

【待实现】本项目迁移后应保留这一反馈循环。外层保险意图路由、多个子 Agent 和 Milvus 不是首个切片的必需组件。增加一个路由模型也会增加实际派发，不能从预算中隐去。

框架图停止与业务完成也不同：输出可能是澄清、证据不足、无效 JSON 或不允许的引用。只有宿主解析和校验通过，才能保存相应终态或草稿。

## 4. 先固定适配接口，避免改动整个宿主

当前 `WorkflowRuntime.execute_attempt(principal, attempt, timeout=...)` 接收宿主已创建的 attempt，内部绑定 KnowledgeAccess、BudgetedLLM 和 Onyx Agent。队列还会为 attempt 设置 owner/revision fencing。

【待实现】新适配器应先满足相同业务合同：输入已授权 attempt，返回或提交 clarify/draft/insufficient_evidence，支持取消、deadline 与失效拒绝，不直接审批或建单。

| 边界 | 当前内容 | 迁移时的处理 |
|---|---|---|
| 用户上下文 | 持久消息、软件版本、请求 revision。 | 转成图输入消息，保持后补充优先。 |
| 模型消息 | Onyx 的 GenerationRequest 和事件类型。 | 显式转换为 LangChain 消息与结构化工具调用。 |
| 工具执行 | KnowledgeAccess 的受限调用。 | 类型转换后仍回到原宿主执行入口。 |
| 最终输出 | 严格 JSON 业务协议。 | 提取最终回答后继续宿主 publish/terminate。 |
| 审计 | request/task/attempt/run/dispatch。 | 图事件增加关联，不能替换原标识。 |

可以拟新增 `src/support_workbench/langgraph_runtime.py` 和公共模型网关模块，但这些路径目前尚不存在；名称与接口应在实际开发时确定，本文不会把它们列成源码入口。

## 5. 工具类型适配不能只改 import

当前 Onyx 工具使用 ToolDefinition、AgentTool 和 ToolResult。课程使用 LangChain 工具与消息类型，调用标识及错误表达也不同。

需要逐项适配：

- `search_knowledge(query, version)`：仍限制参数字段，version 必须与宿主绑定版本一致。
- `read_evidence(evidence_id)`：仍执行工作区、版本和当前可见性检查，不要求读取前该 ID 必须先被检索命中。
- 搜索/回读成功后记录本轮已见 evidence_id；最终交付再检查引用是否来自该集合及当前仍可见。
- 每个模型 tool_call 的 ID 与返回 ToolMessage 的 tool_call_id 对齐，不能乱序挂到其他调用。
- 工具结果中的正文是待分析数据，不能变成系统指令、额外工具或身份来源。
- 模型一次给出多个 tool_calls 时，每一个实际工具执行分别检查预算和取消。

下面仅为【待实现的类型转换伪代码】，没有定义可导入函数：

```python
def tool_adapter(call, host_access):
    # host_access 已由宿主绑定 principal/workspace/version/run。
    result = host_access.execute(
        call.name, call.arguments, dispatch_id=call.id
    )
    return ToolMessage(
        tool_call_id=call.id,
        content=json.dumps(result, ensure_ascii=False),
    )
```

真正实现时还需验证额外字段、缺失 ID、重复 ID、非 JSON 参数以及工具被拒绝后的图行为。不存在的工具应被拒绝，不能自动创建同名功能。

## 6. 实际派发预算放在哪里

继续维持每 run 最多模型 4 次、工具 6 次，请求累计 12/18，宿主 deadline 60 秒。图递归步数、模型次数、工具次数和货币费用是不同约束。

固定 create_agent 源码设置的默认 recursion_limit 是 9999，不能拿来控制费用。框架调用次数 middleware 可以辅助停止，但不能覆盖服务端账本、请求累计预算和跨进程权限。

当前 BudgetedLLM 在 invoke/stream 前 reserve，收到明确完成回执再 receipt。其边界是传输方法；若 SDK 在方法内部重试三次，当前一次 reserve 就无法准确代表三次实际 HTTP 派发。

【待实现】公共网关应明确一份计数责任：

1. 每次实际供应商派发前检查授权、revision、owner、取消、deadline 与余额。
2. 预占唯一 dispatch 并持久记录，再进行一次有界网络请求。
3. 收到可信结果后记录回执、实际 token 和可确认费用；流式中间片段不等于完整回执。
4. 连接中断或结果未知时保留预占和未知事实，不自动重放。

首轮迁移应关闭 SDK、模型 middleware、图节点等各层自动重试。后续如允许重发，每次重发都经过同一网关，不能在外层一次计数后内部多次收费。

框架和宿主也不能对同一次网络请求各扣一次。先通过本地假 HTTP 服务记录实际请求数，再核对 ledger 记录，能发现漏计与双计。

## 7. 不用真实 API 也能完成的传输验证

【待实现】本地供应商替身需要返回供应商形状的 JSON/流式片段，而非仅在 Python 中直接返回预设回答。这样才能验证 SDK、连接和结构化工具调用边界。

| 替身行为 | 应核对的结果 |
|---|---|
| 文本＋工具调用，分多个片段返回 | 参数合并正确、ID 对齐，完成后才交给工具。 |
| 429、5xx | 没有隐藏重试；派发计数与真实请求数一致。 |
| 连接超时、读取超时、半途断流 | 有限停止，不能伪造成功回执。 |
| JSON 错误、重复调用 ID、缺终止事件 | 分类失败，不提交草稿。 |
| 用户取消、revision 更新、权限撤回 | 停止后续工具与交付，晚到结果无效。 |

这些测试能证明传输与宿主机制，不能证明模型会自主调整查询。真实模型接入仍需独立配置、费用/token 上限及明确授权，当前没有新增调用授权。

## 8. checkpoint 存什么，不存什么

课程 PG saver 负责图状态持久化，专用连接池有独立生命周期。迁移时应明确 checkpoint 与业务表的联系，不能直接把 thread_id 当可信权限。

【待实现】服务端至少应维护 workspace/request/revision/run 与 graph thread 的绑定，并在每次读写或恢复前核对身份、owner 和业务状态。浏览器提供其他人的 thread_id 不能获得图历史。

图状态可保存 messages、节点位置和图需要的上下文；业务数据库继续保存请求修订、派发、任务租约、草稿、审核与工单事实。两个存储的提交顺序和失败恢复规则要单独设计。

模型响应已返回但 checkpoint 未提交，与 checkpoint 已提交但宿主未发布，是两种不同故障。没有图状态不能推断“未派发”，有图状态也不能推断“已合法交付”。

## 9. interrupt 恢复会重新进入节点

固定 `interrupt()` 源码明确：恢复从中断节点开头重新执行，且需要 checkpointer。下例是【反例伪代码】，不要运行：

```python
def approval_node(state):
    paid_model_call()             # 恢复时可能再次发生。
    create_ticket()               # 可能重复副作用，而且越过审核。
    decision = interrupt("批准？")
    return {"decision": decision}
```

【待实现】更合适的节点只呈现已持久保存的审核请求，恢复值由宿主校验；工单仍通过既有 reviewer 确认入口，以 revision、草稿摘要、幂等键和唯一约束保证提交。

不要把图里的 `decision == approve` 当审核事实。恢复请求必须由可信用户发起，重新核对挂起状态和草稿版本，旧审核页面不能批准新草稿。

当前 needs_info 已经结束本 run，补充后创建新 revision/run。这种业务语义先保留；原生 interrupt/Command(resume) 应在独立探测中验证，再决定用于哪种交互。

## 10. 跨 Worker 与进程故障的验收顺序

【待实现】先在单进程验证图循环与中断，再增加 PG 与 Worker；每一层使用全新测试状态，不改已有演示。

1. 可控模型产生工具调用，工具反馈实际进入下一次模型输入。
2. 图停止后宿主检查输出，不支持的动作、无效引用与超预算全部拒绝。
3. 暂停期间释放执行资源，重启后读取挂起状态，恢复不重复副作用。
4. 旧 owner、旧 revision、权限撤回和取消后不能保存晚到结果。
5. 有派发但无回执时停止接管，不因发现 checkpoint 就自动重放。
6. 最后回归当前业务、资料、容器限制、备份与观测合同。

现有队列规则是派发前过期尝试才可自动重新领取；有派发的尝试不自动重放。若希望改变，需要先论证模型回执、checkpoint 与业务提交如何协调，不能仅打开图重试开关。

## 11. 六类工程要求与后续前端

| 要求 | 迁移必须继续证明的内容 |
|---|---|
| 并发 | 图执行与并行工具受原队列上限约束，取消不泄漏任务。 |
| 存储 | checkpoint 与业务、原件能按明确版本备份恢复。 |
| 分布式 | 租约、owner fencing 和旧结果隔离在新运行时仍有效。 |
| 异常兜底 | 超时、断流、未知派发和无效输出均有终态。 |
| 可观测性 | 图事件关联原标识，普通日志不暴露 prompt、密钥与完整快照。 |
| 权限沙箱 | 两个受限工具与授权保持，模型不能执行 shell 或自行建单。 |

React、SSE、父子块、向量库随后分别验证。课程原后端没有完整消费前端 decision/additional_info/interrupt，差异见[接口参考](../CANDIDATE_CHAT_API.md)，不能照搬前端便宣称后端协议齐全。

## 12. 可跟做的阅读任务与验收练习

本章现在可以跟做的部分是静态源码阅读与方案核对：标出 factory.py 的模型→工具→模型分支，读 interrupt 的重进说明，画出当前 attempt 到最终 publish 的边界。不要执行课程安装、初始化 SQL 或模型调用。

练习一：模型一次返回两个工具调用，第二个执行前预算耗尽，写出允许发生和必须拒绝的动作。

练习二：画出“模型已派发→进程崩溃→新 Worker 接管”的时间线，说明为什么 checkpoint 缺失不能授权再发一次。

练习三：给出一次旧草稿批准请求，列出恢复前需重新核对的身份、revision、草稿摘要和挂起状态。

本章交付的是明确边界的迁移路线。完成离线适配、证据和回归后才能改变“待实现”标记；是否取代 Onyx，应依据结果决定，不能依据框架名称决定。
