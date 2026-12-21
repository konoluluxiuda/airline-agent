# 附录｜当前技术支持工作台 API 参考

日期：2026-11-13。本附录直接按当前 Router、请求模型和业务方法整理，是本项目接口说明；不是保险课程的接口文档。只列源码事实，不表示本次已经发送示例请求。

## A. 先确认调用的是哪个应用

| 应用 | 入口 | 路径与模式 |
|---|---|---|
| 当前持久队列工作台 | `scripts/queued_web.py` → `workflow_api.create_app` | 路径直接从 `/session`、`/requests`、`/tasks` 开始，没有 `/api/v1` 前缀。组合入口同时注册 imports。 |
| 旧同步业务切片 | `workflow_api.create_app` 注入 inline runtime | `/requests/{id}/runs` 同步执行；不是当前队列客户端的分析入口。 |
| 独立检索切片 | `knowledge_api.create_app` | 提供 `/search` 与 `/evidence/...`；没有自动挂入当前队列应用。 |

主工作台声明 22 个业务/导入方法路径组合，另有三条静态资源路径。队列专用路由依赖 task_queue，导入路由依赖 imports；不能看到一个源码函数就假定所有实例都注册了它。

源码：[workflow_api.py](../../src/support_workbench/workflow_api.py)、[import_api.py](../../src/support_workbench/import_api.py)、[knowledge_api.py](../../src/support_workbench/knowledge_api.py)。

## B. 身份与请求约定

业务接口使用：

```http
Authorization: Bearer <THIS_INSTANCE_TOKEN>
Content-Type: application/json
```

服务端把 token 的 SHA256 映射为用户，再查数据库中有效成员、工作区和角色。请求体不接受可信 workspace/role，`x-user-id` 不用于选择当前身份。示例 token 是占位符，不要把真实令牌写进文档或共享日志。

| 演示身份 | 业务角色 | 资料角色及典型用途 |
|---|---|---|
| demo-support | support | 资料 reader；请求、分析、澄清与草稿编辑。 |
| demo-reviewer | reviewer | 资料 reader；业务访问与确认工单。 |
| demo-editor | 无 workflow_role | 资料 editor；上传、取消导入、撤回。不能因可编辑资料就访问工单。 |

当前请求按工作区共享，不是“只有创建人能看见自己的请求”。确认另要求 reviewer，普通业务入口接受本工作区的 support/reviewer。更细的授权应以对应业务方法为准。

workflow 的请求体 `extra='forbid', strict=True`：多余字段和错误 JSON 类型会被拒绝；不能把 revision 的数字字符串当整数。导入请求也严格校验。以下字段中的字符串长度是字符数，原件大小限额则是解码后的字节数。

## C. 会话身份与业务查询

| 方法与路径 | 输入 | 主要返回/行为 |
|---|---|---|
| `GET /session` | Bearer | user_id、workspace、role、runtime_mode、execution_mode；带导入时还有 permissions。 |
| `GET /requests` | Bearer | `{items, limit:50}`，当前工作区最新请求列表。 |
| `GET /requests/{request_id}` | ID | 请求 revision/state/version、消息、runs、事件、当前 draft、ticket；队列适配还扩展相关任务视图。 |
| `GET /requests/{request_id}/evidence/{evidence_id}` | 两个 ID | 按请求绑定的工作区/软件版本读取当前可见证据，返回完整正文投影。 |
| `GET /requests/{request_id}/trace` | 队列实例 | 授权诊断投影，不返回私有 native snapshot。 |
| `GET /observability/metrics` | 队列实例 | 当前工作区指标和观测出口状态。 |

刷新这些业务视图不派发模型；请求读取可能通过 `_expire()` 将已超 deadline 的运行记录为终态，因此不能把它理解为所有 SQL 均只读。证据被撤回后，历史草稿视图可能只返回编号及 `available:false`，不能继续拿缓存正文确认。

## D. 创建请求、排队与取消

| 方法与路径 | JSON 输入 | 正常行为 |
|---|---|---|
| `POST /requests` | NewRequest | 只创建业务请求，返回请求视图，不自动分析。 |
| `POST /queued-requests` | NewRequest | 同事务创建并入队；HTTP 202，返回 request_id/task_id。 |
| `POST /requests/{request_id}/tasks` | Revision | HTTP 202，返回任务详情；已有同请求活动任务时复用该任务。 |
| `GET /tasks/{task_id}` | 无 | 任务字段、attempt_history、events；接受不等于已经完成。 |
| `POST /tasks/{task_id}/cancel` | 无 | 尝试取消任务，返回其当前详情。 |
| `POST /requests/{request_id}/runs` | Revision | 旧同步运行入口；当前队列组合 runtime=None，返回 503。 |
| `POST /runs/{run_id}/cancel` | 无 | 兼容运行取消；返回 cancelled_or_already_terminal。队列页面使用 task 取消。 |

`NewRequest`：text 长度 1—12,000；version 长度 1—64。业务层还拒绝空白正文。`Revision`：revision 为整数，至少 1，且必须等于当前请求修订。

```http
POST /queued-requests HTTP/1.1
Host: 127.0.0.1:18189
Authorization: Bearer <SUPPORT_TOKEN>
Content-Type: application/json

{"text":"TestClient 测试没有进入 lifespan","version":"0.123.2"}
```

该端口仅表示按第 02 章创建的新实例。HTTP 202 的业务返回如下，ID 需使用响应真实值：

```json
{"request_id":"<REQUEST_ID>","task_id":"<TASK_ID>"}
```

`POST /queued-requests` 本身没有客户端创建幂等键。响应丢失时，不要把相同正文无限重发并假设必定只有一个请求；先查询持久请求列表核对。任务入队的活动任务复用和工单确认幂等，是另外两层机制。

## E. 补充、草稿与审核

| 方法与路径 | 输入 | 返回及约束 |
|---|---|---|
| `POST /requests/{request_id}/supplements` | Supplement | 追加消息、revision+1、停止旧活动运行、业务回 open；不会自动分析。 |
| `PUT /requests/{request_id}/draft` | Edit | 核对当前草稿编号后保存下一版，返回更新请求视图。 |
| `POST /requests/{request_id}/confirm` | Confirmation | reviewer 确认；返回 ticket_id/request_id/draft_number/digest。 |

| 请求模型 | 字段及限制 |
|---|---|
| Supplement | revision；text 长度 1—12,000；version 可不传/null，提供时长度 1—64。持久消息总量另受业务 24,000 字符上限约束。 |
| Edit | revision；number≥1；text 长度 1—20,000；citations 为 1—10 个证据 ID。宿主继续检查引用和当前运行记录。 |
| Confirmation | revision；number≥1；digest 恰好 64 字符；idempotency_key 长度 1—128。真实摘要必须匹配当前草稿。 |

两段独立操作示意：

```json
{"revision":1,"text":"测试未使用 with TestClient(app) 上下文。"}
```

上例发往 supplements；保存后读取 revision=2，再用 `{"revision":2}` 提交 tasks。不能把“补充已保存”当作新分析已经启动。

```json
{
  "revision":2,
  "number":1,
  "digest":"<COPY_THE_ACTUAL_64_CHARACTER_DRAFT_DIGEST>",
  "idempotency_key":"tutorial-confirm-unique-key"
}
```

上例用于 confirm，摘要是必须替换的占位符。相同工作区幂等键但不同 payload 会冲突；旧草稿、旧 revision 或已失效证据也不能确认。模型没有调用本接口的权限。

## F. 资料导入、查看与撤回

| 方法与路径 | 输入 | 返回及权限 |
|---|---|---|
| `POST /imports` | Upload JSON | editor；HTTP 202，返回持久导入任务投影；不在 HTTP 中解析。 |
| `GET /imports` | 可选 before/source_job 查询字段，各≤64字符 | 当前工作区授权列表，支持游标及来源任务过滤。 |
| `GET /imports/{job_id}` | 任务 ID | 状态及授权投影。 |
| `POST /imports/{job_id}/cancel` | 无 | editor 取消导入，返回任务投影。 |
| `POST /imports/{job_id}/withdraw` | `{"generation":<整数≥1>}` | editor 撤回当前代次；返回 withdrawn 及递增代次。 |
| `GET /imports/{job_id}/original` | 任务 ID | 授权原件下载，按可见性再次核对；application/octet-stream、固定下载名 source.txt。 |

`Upload` 字段：

| 字段 | 限制 |
|---|---|
| filename | 1—200 字符；实际文件类型仍由导入逻辑限制。 |
| source_key | 1—200 字符；与工作区/版本构成资料身份。 |
| version | 1—64 字符。 |
| title | 1—300 字符。 |
| idempotency_key | 1—128 字符；不同内容复用会冲突。 |
| content_base64 | 1—341,336 字符；严格 Base64 解码，原始内容≤256,000字节。 |

上传仅支持 UTF-8 TXT/Markdown；Base64 是传输编码，不让 PDF 或无效 UTF-8 自动成为可用文档。HTTP 总输入上限 350,000 字节、接收期限 10 秒，两个接收槽；withdraw JSON 上限 256 字节。限制分布在请求接收、字段验证和业务导入三个阶段。

```json
{
  "filename":"guide.md",
  "source_key":"tutorial/guide",
  "version":"demo-1",
  "title":"独立演示资料",
  "idempotency_key":"tutorial-upload-unique-key",
  "content_base64":"SGVsbG8K"
}
```

这是会写入独立实例的请求示例，正文解码为 `Hello\n`；使用 demo-1 避免混入官方 FastAPI 评测。导入成功、发布可见和原件存在要分别核对，取消/撤回也不能理解成立即抹去历史审计。

## G. 常见 HTTP 状态

| 状态 | 当前含义与处理 |
|---|---|
| 200 | 普通成功响应；不是任务已执行或工单已确认的统一标志。 |
| 202 | 排队/导入已接收；随后读取任务和业务事实。 |
| 401 | Bearer 缺失或无法映射身份。 |
| 403 | 无有效成员/业务角色，或当前工作区无权读取该对象。 |
| 404 | 导入对象不可用，或独立检索切片的证据不可用。 |
| 408/413 | 导入接收超时/过大。 |
| 409 | stale_revision、stale_draft、幂等冲突、证据撤回等业务冲突；主工作台的 EvidenceUnavailable 也映射 409。 |
| 422 | 请求结构/类型/长度、Base64 或导入接收阶段校验无效等。 |
| 429 | 业务队列/导入额度或接收槽达到限制。 |
| 503 | 存储忙/不可用，或误用未启用的同步模型入口。 |

预期错误通常返回 `{"detail":"<脱敏原因>"}`。不是所有错误都允许重试：模型/工具未知派发保留账本，确认响应未知先查事实，过期 revision 重新读取后核对。

HTTP 202 之后才发现的无效 UTF-8 等解析问题会使导入任务失败，不会追溯改成上传响应 422；应继续读取导入任务状态。

## H. 独立检索与静态资源

以下三条属于独立 `knowledge_api.create_app`，不应直接向主组合地址调用并期待存在：

| 方法与路径 | 输入 | 结果 |
|---|---|---|
| `POST /search` | query 1—2,048字符；version 1—64字符 | 已授权精确版本候选及查询元数据。 |
| `GET /evidence/{evidence_id}` | 必需查询参数 version | 证据短投影。 |
| `GET /evidence/{evidence_id}/download` | 必需查询参数 version | 完整纯文本，固定下载名 evidence.txt。 |

独立检索的角色边界在 `knowledge_api.py` 的成员校验中，与主业务角色分开。它没有让客户端修改工作区的字段。

主工作台的 `/`、`/assets/app.js`、`/assets/app.css` 返回当前原生页面资源。FastAPI 默认文档入口 `/docs`、`/redoc`、`/openapi.json` 是框架生成的说明，不是业务身份授权；能打开说明不代表能匿名访问工单。

继续阅读：[03 业务状态与 API](03_business_and_api.md)、[05 检索与 RAG](05_knowledge_and_rag.md)、[09 页面与交付](09_ui_and_delivery.md)。
