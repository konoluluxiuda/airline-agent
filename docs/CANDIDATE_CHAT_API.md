# 候选保险项目的会话与聊天接口：源码参考

2026-11-13（Asia/Shanghai）。这是根据 `资料.zip/07.项目源码.rar` 中 Router、Schema、Service 及前端调用整理的本地参考，**不是课程官方接口文档，也不表示已经启动服务验收**。用户已说明官方未提供独立《智能客服接口文档》，接口复核直接以源码为依据。

源码路径相对于 `reference/framework-review-20261113/source/`；该目录保留原始字节，文件摘要另见 `reference/course-download-review-20261113/reupload-01/source-api-audit.json`。以下合同限定于这个源码快照，Day11 教程中的增强单列说明。

## 路由清单

六个接口均声明请求头 `x-user-id: <整数>`。当前保险应用源码直接接收这个客户端字段，再按用户 ID 查会话归属，未见后端 JWT 验证；这是当前实现的调用格式，不能当作可信身份已经建立。

| 方法与路径 | 请求 | 返回 | 源码位置 |
|---|---|---|---|
| `POST /api/v1/chat-threads` | JSON `{ "title": "保险咨询" }` | `ChatThreadResponse` | `modules/chat_thread/router.py:21` |
| `GET /api/v1/chat-threads` | 无请求体 | `ChatThreadResponse[]` | `modules/chat_thread/router.py:32` |
| `PATCH /api/v1/chat-threads/{thread_id}` | JSON `{ "title": "新标题" }` | `ChatThreadResponse` | `modules/chat_thread/router.py:53` |
| `DELETE /api/v1/chat-threads/{thread_id}` | 无请求体 | 显式声明 HTTP 204 | `modules/chat_thread/router.py:42` |
| `GET /api/v1/chat-threads/{thread_id}/messages` | 无请求体 | `ChatHistoryResponse` | `modules/chat_thread/router.py:64` |
| `POST /api/v1/chat` | JSON `{ "thread_id": "<UUID>", "message": "<问题>" }` | SSE，声明 `EventSourceResponse` | `modules/chat/router.py:26` |

源文件均位于 `app/` 下。除删除外，装饰器没有另外指定成功状态码。没有单独的 `/resume` 路由，也没有取消运行的路由。

## 会话与历史字段

`ChatThreadCreate` 用于创建和重命名：title 默认“新会话”，长度 1—200，提供的字符串先 strip。创建时用户 ID 来自请求头，会话 UUID 由 ORM 默认 `uuid4` 生成。列表按本用户过滤，更新时间、创建时间倒序。

`ChatThreadResponse` 字段：

```json
{
  "id": "<UUID>",
  "title": "保险咨询",
  "created_at": "<时间>",
  "updated_at": "<时间>"
}
```

`ChatHistoryResponse` 的当前声明只有 thread_id 和 messages；消息只有 role（user/assistant）与 content。Service 从指定 thread 的图状态读取 HumanMessage、AIMessage，并保留有文本的消息。这个版本没有返回工具行动审计、引用附加信息或挂起中断。

```json
{
  "thread_id": "<UUID>",
  "messages": [
    { "role": "user", "content": "问题" },
    { "role": "assistant", "content": "回复" }
  ]
}
```

重命名、删除、读取历史和聊天都会查 `(user_id, thread_id)` 归属。异常类 `ChatThreadNotFound` 当前声明 `status_code=400`、`code=CHAT_THREAD_NOT_FOUND`，不存在与不属于该用户合并处理；不是源码已实现 404。普通业务异常由 `main.py` 的 handler 返回 code/message。聊天在异步生成器中执行校验，流式响应开始后异常能否表现为预期 HTTP 状态及 JSON，仍需运行验证。

删除操作先调用 checkpointer 删除 thread，再删除业务会话。这两个存储动作不处于同一个应用事务里；当前源码不能单凭 `session.begin()` 就证明图状态与业务记录原子删除或删除期间禁止新聊天。

## 当前聊天与 SSE 行为

`modules/chat/schema.py:5` 的 `ChatRequest` 要求 thread_id 为 UUID，message 为长度至少 1 的字符串，没有 decision 字段。Service 把新 HumanMessage 交给图，config 带同一 thread_id，使用 `astream_events(version="v3")`。

`modules/chat/service.py:41` 只转发 messages 事件中的文本，结束时发送：

```text
event: message
data: <文本；线上具体字符串封装需运行核验>

event: done
data: END
```

上例只表达源码中的事件名与结束标识，不声称所有线上转义和分块字节已经验证。原 Service 没有转发 additional_info 或 interrupt，也没有将批准结果交给 `Command(resume=...)`。缺 message、只提交 decision 的请求不符合当前请求模型；同时带 message 时，当前模型声明及 Service 也没有消费 decision 的代码。

## 前端、当前后端、Day11 的对应关系

| 能力 | 当前前端 | 当前后端源码 | Day11 教程 |
|---|---|---|---|
| 普通消息 | POST 同一 chat 接口，传 message。 | 已有字段和执行路径。 | 保留。 |
| 人工批准/拒绝 | `AdvisorPage.tsx:267` 提交 decision，不带 message。 | 请求模型仍要求 message；未消费 decision。 | 第 1364 行起补可选 message/decision，第 1420 行用 `Command(resume=...)`。 |
| 挂起时展示确认框 | `api.ts:205` 处理 interrupt。 | 只发 message/done。 | 第 1459 行取 interrupts 并发送 SSE interrupt。 |
| 实时引用 | 前端处理 additional_info。 | 未见转发该事件的代码。 | 第 1133 行起说明 custom 事件转发及持久化。 |
| 刷新恢复引用 | 消息类型容纳 additional_info。 | 历史响应只有 role/content。 | 按 AI 消息 ID 保存引用到 State，历史查询回填。 |
| 刷新恢复待审批 | 历史类型声明 interrupt。 | 历史 Schema 未声明 interrupt，Service 未取挂起信息。 | 第 1476 行起查询 snapshot/task 的 interrupts。 |

本次 Day11 依据重新上传副本 `reference/course-download-review-20261113/reupload-01/day11-readable/Day11.优化保险顾问Agent.md`。教程还使用了 `schemas.py`、`find_owned`、`ChatThreadNotFoundError`、`session_scope` 等命名；原源码对应的是 `schema.py`、`required_owner`、`ChatThreadNotFound` 和 `AsyncSessionFactory`，部分所需方案模块也不在快照内。因此实现时需有针对性地适配，不能整段覆盖后宣称已经连通。

## 对后续工作的作用

已有路由、请求字段、事件、前端期望和教程增强足以明确当前协议。后续可直接进行独立运行时适配和必要的协议实现，无须再寻找一份用户已确认官方未提供的接口文档。现有技术支持工作台仍沿用自身可信身份、派发预算、修订、持久任务和审批约束；本参考不改动当前 API 或底座。

本轮只静态读取和整理源码，没有导入课程应用、运行它的安装/启动指令、使用其 `.env` 或调用真实模型。
