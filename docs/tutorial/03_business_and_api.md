# 第 3 章：从支持问题到人工确认的业务与 API

更新日期：2026-11-13。本文按当前源码解释业务；示例不代表已经执行。

## 3.1 本章目标与场景

读完本章，应能从一次用户操作定位到 API、业务方法、数据库事实和拒绝条件。
重点掌握请求、修订、运行、任务、草稿五种标识，避免将页面上的一次聊天理解成一次不可追踪的函数调用。

设想支持人员收到问题：“FastAPI 0.123.2 的 TestClient 为什么没有触发生命周期？”
模型可以查资料、回读、提出相关追问或准备建议；审核人员确认后才能形成内部工单。
用户追加复现条件时，旧分析不能覆盖新信息；用户双击确认时，系统不能创建两张工单。

当前实际运行时是 Onyx，模型为显式 fixture。LangGraph 与真实模型接入均为拟实现，不能据课程资料认定已完成迁移。
本章的“工单”是本项目数据库内的 ticket，没有向外部工单平台提交。

## 3.2 先找业务入口

| 源码 | 先读的方法 | 要回答的问题 |
|---|---|---|
| [workflow_api.py](../../src/support_workbench/workflow_api.py) | `create_app`、请求体模型 | 路径、字段和 HTTP 拒绝如何定义？ |
| [workflow.py](../../src/support_workbench/workflow.py) | `create/supplement/start/publish/confirm/get` | 谁可以改变状态，何时结束运行？ |
| [tasks.py](../../src/support_workbench/tasks.py) | `create_and_enqueue/enqueue/get/cancel` | 哪些调用只是提交任务？ |
| [guard.py](../../src/support_workbench/guard.py) | `reserve/receipt/_active` | 预算、期限与旧修订如何阻断行动？ |
| [业务探针](../../integration/workflow_probe/test_workflow.py) | `test_full_http_clarify_resume_edit_confirm_and_refresh` | 一条完整路径如何验证？ |

业务规则由 Workflow 提供，PostgreSQL 版本复用相同规则。HTTP 层负责校验和错误映射，不是第二套业务状态机。

## 3.3 五种标识分别解决什么问题

| 标识 | 含义 | 变化时机 |
|---|---|---|
| `request_id` | 一件持续处理的支持问题 | 创建问题时产生 |
| `revision` | 已接受用户信息的代次 | 每次 supplement 增加 1 |
| `task_id` | 一次持久队列任务 | 显式入队时产生；同修订活动任务可复用 |
| `run_id` | 一次受预算和期限控制的执行 | Worker 领取或旧同步入口启动时产生 |
| `draft.number` | 建议正文的版本 | 模型保存或人工编辑草稿时递增 |

不要把软件版本 `version` 和请求修订 `revision` 混在一起。
例如 `version="0.123.2"` 约束可用资料；`revision=2` 表示第二代用户上下文。

```mermaid
flowchart LR
    A[创建 request revision 1] --> Q[排队 task]
    Q --> R[执行 run]
    R --> C[needs_info 结束旧 run]
    C --> S[补充信息 revision 2]
    S --> Q2[新 task 与新 run]
    Q2 --> D[draft 1]
    D --> E[人工编辑 draft 2]
    E --> F[reviewer 确认摘要]
    F --> T[唯一内部 ticket]
```

`needs_info` 不是保持 Worker 等待的原生检查点。补充后按持久消息重建上下文，并启动新 run。
业务状态与任务状态也不同：追问可以使任务 `succeeded`，而支持请求仍为 `needs_info`。

## 3.4 身份来自哪里

服务端将 Bearer token 的 SHA256 摘要映射到用户；客户端不能通过请求体指定可信用户、工作区或角色。
数据库里的有效成员关系决定工作区，业务角色与资料管理角色分别配置。

| 角色体系 | 取值 | 当前职责 |
|---|---|---|
| 业务角色 | `support`、`reviewer` | 有效角色可操作本工作区支持请求；只有 reviewer 可确认工单 |
| 资料角色 | `reader`、`editor` | 读取已授权资料；editor 管理资料，不自动获得确认工单权限 |

`provision_role` 是可信初始化方法，既不是 HTTP 接口，也不是模型工具。
当前规则按工作区共享请求，并不实现“每个工单仅创建人可见”。运行派发还会核对绑定用户。
给请求增加 `workspace` 或 `role` 字段会被严格请求体验证拒绝；`X-Role` 也不能改变身份。

## 3.5 持久队列接口与旧同步接口

下面路径来自当前 `workflow_api.py`。队列路径只在挂载 `task_queue` 时出现。

| 方法与路径 | 请求字段 | 行为 |
|---|---|---|
| `GET /session` | 无 | 返回可信身份、运行模式与执行模式 |
| `POST /queued-requests` | `text, version` | 同事务创建请求并入队，202 返回两个 ID |
| `POST /requests` | `text, version` | 只保存请求，不自动分析 |
| `POST /requests/{id}/tasks` | `revision` | 已有请求显式入队，202 返回任务详情 |
| `GET /tasks/{id}` | 无 | 读取任务、attempt_history、events |
| `POST /tasks/{id}/cancel` | 无 | 取消队列任务并返回任务详情 |
| `GET /requests` | 无 | 最新 50 条本工作区请求 |
| `GET /requests/{id}` | 无 | 恢复消息、运行、草稿和工单摘要 |
| `POST /requests/{id}/supplements` | `revision, text, version?` | 追加信息，取消活动执行，增加修订 |
| `PUT /requests/{id}/draft` | `revision, number, text, citations` | 基于当前草稿创建下一版 |
| `POST /requests/{id}/confirm` | `revision, number, digest, idempotency_key` | reviewer 幂等确认 |
| `GET /requests/{id}/evidence/{eid}` | 无 | 在请求版本与工作区内读取完整证据 |

旧入口 `POST /requests/{id}/runs` 接收 `revision`，在注入 inline runtime 时同步等待分析结果。
队列组合不注入 inline runtime，因此该旧入口返回 `503 model_transport_disabled`；应使用 `/tasks` 提交执行。
`POST /runs/{run_id}/cancel` 是旧运行取消入口，队列客户端应按 task_id 取消任务。
`GET /requests/{id}/trace` 和 `GET /observability/metrics` 在队列组合中提供授权观测信息，详见[可观测性说明](../OBSERVABILITY.md)。

## 3.6 一个可以核对字段的交互例子

以下是协议示意，所有 ID 和 token 都是占位符；端口只代表新建独立实例的预留位置。
不要直接向现有演示实例复制执行，也不要把真实凭据写进教程、共享日志或 shell 历史。

```http
POST /queued-requests HTTP/1.1
Host: 127.0.0.1:NEW_PORT
Authorization: Bearer <SUPPORT_TOKEN>
Content-Type: application/json

{"text":"TestClient 没有进入 lifespan","version":"0.123.2"}
```

```json
{"request_id":"<REQUEST_ID>","task_id":"<TASK_ID>"}
```

这是 202 的完整业务返回字段；它证明任务被接受，不证明已经生成答案。
客户端随后读取 `GET /tasks/<TASK_ID>` 和 `GET /requests/<REQUEST_ID>`，显示持久状态。
若模型澄清，补充请求为：

```json
{"revision":1,"text":"测试代码未使用 with TestClient(app)，需要启动和退出清理。"}
```

该 JSON 发往 `POST /requests/<REQUEST_ID>/supplements`，响应请求视图中 revision 变为 2。
再向 `/requests/<REQUEST_ID>/tasks` 提交 `{"revision":2}`。补充本身不会自动调用模型。
编辑草稿时提交的是当前草稿编号；例如当前 1，编辑后新版本是 2：

```json
{"revision":2,"number":1,"text":"经核对后的建议正文","citations":["<OBSERVED_EVIDENCE_ID>"]}
```

确认必须使用编辑响应里最新草稿的真实 digest，不能把下方占位符当作有效值：

```json
{"revision":2,"number":2,"digest":"<64_HEX_DIGEST_FROM_LATEST_DRAFT>","idempotency_key":"review-unique-001"}
```

以 reviewer 身份提交到 `/confirm`，成功返回 `ticket_id/request_id/draft_number/digest`。

## 3.7 为什么编辑、确认和重试不会互相覆盖

`_draft` 根据当前 revision、下一草稿编号和正文计算 SHA256；每一版草稿保留原记录。
`confirm` 在事务中同时核对 reviewer、工作区、revision、当前编号、digest 和证据可见性。
确认使用 `(workspace, idempotency_key)` 唯一键；相同键不同 payload 报 `idempotency_conflict`。
`ticket.request_id UNIQUE` 保证换一个确认键也不会创建第二张工单。

刷新只恢复持久事实，可能将过期运行关闭为失败，但不会重新执行模型。
新增请求的 `/queued-requests` 尚无客户端幂等键；响应未知时不能盲目重复创建。
同修订已有 queued/running task 时，`enqueue` 返回原活动任务，避免重复入队。

| 返回 | 常见原因 | 客户端应做什么 |
|---|---|---|
| 401 | 无有效 token | 重新取得本项目合法身份 |
| 403 | 成员失效、角色不足或跨工作区 | 停止操作，不换用客户端自报角色 |
| 409 | `stale_revision/stale_draft/evidence_unavailable` | 读取最新状态，人工确认变化 |
| 422 | 请求体多余字段、字段类型/长度错误 | 按当前 Schema 修正 |
| 429 | `queue_full` | 展示背压，不自动重复创建 |
| 503 | 模型关闭或存储不可用 | 显示状态，避免自行重放未知调用 |

`text` 单次最多 12,000 字符，补充时控制已存消息总量至 24,000；草稿最多 20,000，引用 1—10 条。
这些是字符限制，不代表真实供应商 token 或费用预算已实施。

## 3.8 一步步复核与本章验收

1. 只读打开请求体模型，核对 `extra='forbid'`、strict 和每个字段上限。
2. 顺序阅读 `supplement → _start → publish`，找出 revision、run_id 与累计预算的关系。
3. 阅读 `confirm`，标出角色检查、摘要校验、证据再检查和唯一约束的位置。
4. 阅读[业务探针](../../integration/workflow_probe/test_workflow.py)中的澄清、编辑竞争、撤回和幂等案例。
5. 阅读[队列探针](../../integration/queue_probe/test_queue.py)，确认任务终态和请求终态没有混用。

以上步骤无需启动服务或模型。需要重跑时应另开全新证据目录，参考[持久业务切片](../PERSISTENT_BUSINESS_SLICE.md)和[持久任务](../DURABLE_TASKS.md)的环境前提。

本章验收：能解释为什么追问后不是恢复旧 run、为何 support 不能确认、为何旧 digest 会失败，以及为什么 202 不等于分析成功。
练习：画出“生成 draft 1 → 用户补充 → 旧 reviewer 请求到达”的时间线，逐处指出应拒绝的 revision/run/draft 条件。

下一章：[Agent 循环与宿主网关](04_agent_and_gateway.md)。
