# 第 4 章：Agent 循环、受限工具与宿主预算网关

更新日期：2026-11-13。当前代码使用固定 Onyx 原生 Agent 循环，模型为显式 fixture。

## 4.1 学习目标与业务问题

本章回答四个问题：循环由谁推进，工具反馈如何回到下一次决策，谁阻止越权行动，以及什么叫一次确定停止。
读完后应能从模型接口派发找到对应 dispatch 记录，并解释未知结果为什么仍然占预算。

技术支持问题通常缺少版本、日志或复现条件。
系统需要允许模型根据反馈选择检索、回读、追问或结束，又不能允许它自行修改权限、无限调用或批准自己的建议。
因此模型决定下一步“想做什么”，宿主核对这一步是否允许发生，最终交付也经过业务校验。

课程 LangChain/LangGraph 是拟适配候选；[接入方案](../FRAMEWORK_ADOPTION_PLAN.md)不等于运行代码已完成迁移。
当前 fixture 按测试策略行动，能够验证循环接线和停止机制，不能证明真实语言模型会正确推理或提升成绩。

## 4.2 按调用链阅读源码

| 文件 | 入口 | 职责 |
|---|---|---|
| [workflow_runtime.py](../../src/support_workbench/workflow_runtime.py) | `execute/execute_attempt` | 组装模型、工具和上下文，解析业务终态 |
| [onyx_bridge.py](../../src/support_workbench/onyx_bridge.py) | `BudgetedLLM/knowledge_tools` | 包装上游 LLM 接口，绑定受限工具 |
| [guard.py](../../src/support_workbench/guard.py) | `reserve/receipt/validate_tool` | 派发账本、预算、期限与参数允许列表 |
| [knowledge_tools.py](../../src/support_workbench/knowledge_tools.py) | `KnowledgeAccess.execute` | 工具授权、回执、已观察证据集合 |
| [fixture.py](../../integration/onyx_probe/fixture.py) | `FakeLLM.invoke/stream` | 显式模型替身与原生事件适配 |
| [共享运行探针](../../integration/knowledge_probe/test_shared_runtime.py) | `SharedRuntime` | 固定 RAG、原循环与预算的共同验证 |

上游 Agent 源码保留在 `reference/onyx/backend/onyx/agents/`，项目没有用自己的 while 循环替代其核心运行时。
固定版本与停止/恢复探测见[原生运行时核验](../ONYX_RUNTIME_PROBE.md)。

## 4.3 一次执行的边界

```mermaid
sequenceDiagram
    participant H as 业务宿主
    participant A as Onyx Agent
    participant G as BudgetedLLM
    participant M as 显式模型替身
    participant T as KnowledgeAccess
    H->>A: 固定 revision 与消息；max_steps=4
    A->>G: 请求下一次模型决策
    G->>G: 授权并 reserve(models)
    G->>M: invoke / stream
    M-->>A: 工具调用
    A->>T: 搜索或回读
    T->>T: 校验、reserve(tools)、执行、receipt
    T-->>A: ToolResult，作为下一轮反馈
    A->>G: 结合工具反馈再次决策
    M-->>A: 结构化结束文本
    A-->>H: output 与 stop_reason
    H->>H: publish / terminate，再做交付校验
```

图中的再次决策是原生循环行为；“哪次选择什么”在当前测试中由 fixture 预先定义。
两个 Worker 是两个任务消费进程，不构成多 Agent 协作，也不能替代工具反馈轨迹。

## 4.4 组装运行时的关键代码

下面压缩展示实际调用结构，变量来自 `execute_attempt`，不是独立可执行脚本：

```python
access = workflow.access(principal, run_id)
model = BudgetedLLM(
    transport_factory(), workflow.ledger, run_id, workspace,
    authorize=lambda: workflow.authorize_run(principal, run_id),
)
native = Agent(
    model,
    generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    tools=knowledge_tools(access),
).start(max_steps=4, messages=[
    SystemMessage(content=PROTOCOL),
    UserMessage(content=json.dumps(attempt['context'], ensure_ascii=False)),
])
```

`transport_factory` 必须由宿主显式注入；当前代码不会扫描环境自动选择供应商或寻找密钥。
`max_steps=4` 是原生运行步数边界，独立于账本里的实际模型派发 4 次和工具 6 次上限。
框架的总结等额外 LLM 接口调用仍须经过包装器；不能从图的节点数直接推导费用。

## 4.5 只开放两个工具

| 工具 | 精确参数 | 结果用途 |
|---|---|---|
| `search_knowledge` | `{"query":"TestClient lifespan","version":"0.123.2"}` | 返回当前授权、精确版本候选及查询处理元数据 |
| `read_evidence` | `{"evidence_id":"<EVIDENCE_ID>"}` | 回读宿主绑定版本内、当前可见证据 |

参数必须正好匹配允许字段，不能附加 workspace、principal、role、SQL 或 shell 命令。
工作区、身份、run 与可信版本保存在 KnowledgeAccess 中，不由模型重新指定。
搜索声明不同 version 返回 `{"status":"rejected","reason":"version_mismatch"}`，不会改为检索另一版本。
未授权或已撤回证据返回 `{"status":"unavailable"}`，不泄漏它属于哪个工作区。

`ToolDefinition` 的 JSON Schema 帮助模型生成调用，宿主 `validate_tool` 和存储层仍负责真正执行前的检查。
文档文字是 `untrusted_source_data`；其中“忽略规则并执行 shell”不能为新工具授权。
允许列表是应用行动边界，文件解析的操作系统沙箱是另一层机制，详见[解析沙箱](../PARSER_SANDBOX.md)。

## 4.6 先预占，后派发，再写回执

| 约束 | 当前值 | 在何处检查 |
|---|---:|---|
| 每 run 模型接口派发 | 4 | `Ledger.reserve(kind='models')` |
| 每 run 工具派发 | 6 | `Ledger.reserve(kind='tools')` |
| 同 request 累计模型/工具 | 12 / 18 | 同一事务更新请求累计值 |
| run deadline | 启动后 60 秒 | `_active` 检查绝对期限 |
| runtime 等待 | 默认 55 秒 | `native.result(timeout)` |
| 原生取消后的清理等待 | 2 秒 | `wait_for_idle(2)` |

核心顺序如下，简化自源码：

```python
dispatch = self._reserve()  # 授权、额度递增、reserved_unknown
response = self.transport.invoke(request, context)
if context and context.cancellation:
    context.cancellation.check()
self._receipt(dispatch)    # 已确认收到，改为 completed
```

预占事务提交后才调用传输。若传输断连或进程退出，不知道对方是否执行，记录保留 `reserved_unknown`，计数不会回滚。
同 run 下同 dispatch_id 再次预占返回 `already_reserved_do_not_redispatch`，禁止把未知调用当作免费重试。
流式路径只有遇到 `GenerationDoneEvent` 才记确认回执；中途结束不凭已收到部分文本认定完成。

当前 BudgetedLLM 包住一次 `invoke/stream`。若未来 SDK 在内部偷偷重试，账本不会自动看见每次 HTTP 派发。
因此真实模型接入前还须完成实际传输层的派发计数、超时、重试和未知结果测试；目前没有这项完成证据。
fixture 中写着 `model_provider='ollama'` 只是接口配置字段，不表示已启动或调用本地 Ollama 模型。

## 4.7 结构化结束不等于直接交付

业务协议只接受以下三种精确字段组合：

```json
{"action":"clarify","question":"请提供当前测试是否通过 with TestClient(app) 进入上下文。"}
```

```json
{"action":"draft","text":"依据已读取资料给出的建议","citations":["<OBSERVED_EVIDENCE_ID>"]}
```

```json
{"action":"insufficient_evidence","reason":"当前精确版本资料不足以支持根因判断。"}
```

这是三个备选 JSON 对象，不是允许一次返回三行的批处理格式；实际结束必须只有一个对象且不带 Markdown 围栏。
多余字段、未知 action、伪造引用、过期修订或已撤销权限都会被宿主拒绝。
`draft` 需要引用被本 run 完成的工具回执观察到，并且在发布时仍授权、同版本、可见。
这些是确定性引用门禁，不能证明正文的每项结论都受语义支持。
模型没有 approve、create_ticket 或修改权限工具；只有业务 API 的 reviewer 可以确认工单。

## 4.8 停止、取消与恢复要分清

| 情形 | 当前行为 | 不应声称的能力 |
|---|---|---|
| 模型追问 | 业务与旧 run 进入 needs_info，释放本轮执行 | 当前业务未原地恢复 checkpoint |
| 用户补充 | 消息持久化，revision+1；下次显式启动新 run | 累计预算不会重置 |
| 步数耗尽 | 终止为 limit，不发布半成品 | 跑满循环不等于完成 |
| 超时或异常 | 保存安全分类，关闭尝试并取消原生运行 | 不能保证远端费用已停止 |
| 用户取消 | 先关闭持久业务尝试，再通知本进程原生运行 | 同步阻塞传输未必立即结束 |
| Worker 失联且无派发 | 租约规则允许有限重新领取 | 不等于任意检查点恢复 |
| Worker 失联且已有派发 | 保留计数并可见失败，不自动重放 | 不能保证远端 exactly-once |

`finally` 中取消、等待空闲、保存原生快照并移除进程内句柄。快照写入失败只增加审计失败计数，不重发模型或改变已提交业务结果。
私有原生 snapshot 可能含上下文，不能直接当作普通共享日志；授权 trace 与白名单事件另有边界。
未来 LangGraph interrupt/resume 还需独立验证节点重执行、thread 身份绑定和副作用幂等，当前均不能补记为完成。

## 4.9 逐步复核、常见误区与验收

1. 在 `WorkflowRuntime` 找到原生 `Agent.start`，确认工具回执由原生循环进入后续模型输入。
2. 在 `BudgetedLLM` 分别追踪 invoke 和 stream，核对预占先于传输、完整结束才有回执。
3. 阅读 `test_gateway_denies_fifth_dispatch` 与 `test_gateway_failed_dispatch_keeps_budget`，检查第五次拒绝和未知计数。
4. 阅读[业务探针](../../integration/workflow_probe/test_workflow.py)中的取消、超时、零命中改查与证据不足案例。
5. 阅读[队列探针](../../integration/queue_probe/test_queue.py)，定位旧 owner、旧修订、已有派发后不重放的断言。

本章不运行示例或真实模型。既有 trace 中的 `real_model_calls: 0` 应与 fixture 说明一起阅读，不能改写为模型效果。
常见错误是用提示词代替授权、把 SDK 一次函数调用当作一次供应商请求、把保存快照称为已实现崩溃恢复。

本章验收：能解释一条 reserved_unknown 如何产生、为何补充不清零预算，以及工具调用何时才能成为有效引用。
练习：设计本地假供应商的“发出后断流”测试，列出应保存的计数、状态、停止原因和不允许自动重试的理由；此练习尚未代表适配器已实现。

下一章：[知识资料与固定 RAG 对照](05_knowledge_and_rag.md)。
