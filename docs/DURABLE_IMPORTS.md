# 持久资料导入与本地原件存储

后续停止处理：导入纯解析遇到正常 SIGTERM/SystemExit 时释放尝试，按原 2/4 秒退避及三次上限恢复；不会触碰 Agent 模型派发。[容器入口](CONTAINER_STACK.md) 通过私有文本解析 RPC 调度可信代理，普通导入 Worker 不挂载 Docker socket。

后续恢复更新：[数据库与原件离线备份](BACKUP_RESTORE.md) 已实现，同次备份只保存未释放引用的原件，恢复后绑定新库并保持版本/撤回事实；孤儿与已释放原件不打包。恢复目标使用新凭据，不覆盖现有库。

后续页面更新：[资料管理与组合导入](LIBRARY_UI.md) 已交付上传/进度/历史/更新/撤回/下载页面，并接入 workflow_api 与全新组合状态。新增授权列表分页，导入专项现为 24/24，浏览器 15/15。新演示 18186 独立运行，原 18182 未迁移。下文“没有页面”是本后端切片首次交付时的状态。

2026-11-07。已交付 PostgreSQL 导入任务、独立解析 Worker、本地内容寻址原件、资料版本切换/撤回及授权 HTTP 接口。最终导入专项 23/23，原存储 38/38、Agent 队列 19/19、观测 12/12、共享检索 21/21 回归通过。

这些接口作为 `knowledge_api.create_app(..., imports=...)` 的可选模块提供；当前 18182 业务组合没有挂载它们，也没有资料管理页面。没有重启现有服务，未原地迁移现有演示库。

## 当前选择与业务链路

PostgreSQL 保存任务、幂等键摘要、资料代次及尝试记录；原件保存于本项目 `runtime/` 内独立 0700 目录。`LocalObjects` 是单机本地对象适配，**不是 S3/MinIO，也不支持跨机器共享 Worker**。本轮无需新增常驻存储服务、Python 依赖或镜像；以后接 S3 时还需重新验证读写一致性、回收和授权边界。

```mermaid
sequenceDiagram
    participant U as 资料管理员
    participant A as 导入 API
    participant O as 私有原件目录
    participant D as PostgreSQL
    participant W as 导入 Worker
    participant P as 受限解析容器
    U->>A: 原件、来源、版本、幂等键
    A->>D: 当前 editor 校验、限额与协调锁
    A->>O: 摘要寻址写入、fsync
    A->>D: 原件引用、代次、任务同事务提交
    A-->>U: 202 与任务 ID
    W->>D: 领取任务与所有权版本
    W->>O: 校验摘要并读取原件
    W->>P: 独立解析（不持数据库锁）
    P-->>W: 被动文本与来源摘要
    W->>D: 再次鉴权及所有权/代次检查
    W->>D: 正文、索引、可见指针、任务成功同事务提交
```

资料槽位由工作区、source_key、软件版本组成。每次新的内容/标题/解析配置提交都会增加 generation；较新的提交取消同槽位尚未完成的旧任务。原可见版本一直保留到新任务提交成功。新任务失败或取消不会覆盖旧资料。

幂等指纹包含工作区、source_key、软件版本、标题、原件摘要和解析配置。重复键/相同指纹返回原任务；重复键/不同指纹拒绝；新的键与当前有效任务相同内容则复用任务。仅改显示文件名不创建新任务。撤回后复用旧键仍返回历史结果，显式新键才能重新导入。

原件物理键是 `SHA256(workspace)-SHA256(raw_bytes)`，同工作区的多个资料可以复用原件，不跨工作区复用。键不是授权凭证，不作为外部下载地址。每次读取都校验大小及摘要，拒绝 symlink、非普通文件和损坏内容；不静默修复损坏对象。

## 持久性、恢复与撤回

新增 `003_imports.sql`：`import_document`、`import_job`、`import_submission`、`import_attempt`。001/002 迁移未修改；v1/v2 升级及既有请求/任务保留已测试。

| 边界 | 当前实现 |
|---|---|
| 文件与数据库提交 | 文件先写私有临时文件、fsync，再用不覆盖目标的链接提交并同步目录，然后提交数据库引用。文件系统和 PostgreSQL 不是一个原子事务；中途失败可能留下孤儿原件，由独立回收清理。 |
| 回收与提交竞争 | 提交、领取、完成、撤回、回收使用相同导入协调锁；回收不会删除正在提交引用的原件。原件目录绑定数据库 socket/库名/schema 的摘要，错用数据库拒绝启动。 |
| 队列/并发 | 每库最多 20 个 queued/running 导入；一个逻辑运行槽。解析器还保留项目单机 flock 槽，不占用 Agent 的两个 Worker。HTTP 上传有两个接收槽，超额立即 429。 |
| 输入与空间 | 原件 1–256,000 字节，TXT/Markdown；JSON 接收最多 350,000 字节、10 秒。元数据控制字符/非法编码在写原件前拒绝。每工作区按未释放任务计费式累计大小限 10 MiB（重复引用也计数），幂等提交记录最多 1,000。 |
| 领取与重试 | 数据库时钟、45 秒租约、owner + owner_version。最多 3 次尝试，重试延迟 2/4 秒；租约超时后由下一次 claim 对账。解析忙、解析基础设施/原件存储暂不可用可重试；输入错误、摘要损坏等直接失败。 |
| 重放边界 | 导入只进行被动解析和内部事务写入，可在上述限额内重做。Agent 派发记录及其未知结果规则完全独立，未放宽模型/工具重放限制。 |
| 旧 Worker | 完成时核对当前身份、工作区、所有者版本、租约、资料代次和 desired_job；过期、取消、被新版替代的 Worker 无法改变资料可见性。解析配置或原件摘要与任务不符也拒绝提交。 |
| 撤回 | editor 必须携带当前 document_generation；过时代次返回冲突。先在事务内取消活跃导入、清除可见指针和原件引用，再由维护操作物理回收。旧版本、已撤回版本不能下载。 |
| 审计保留 | 已完成/失败/取消任务及每次尝试保留；旧 evidence 正文保留供私有审计，不再检索/下载。逻辑撤回及原件回收不是彻底数据擦除。 |

查询和导入解析期间不共享长事务。原件下载的授权、当前可见性判断和有界读取处在同一短事务中；撤回在该读取结束后生效，之后的新请求拒绝。普通 reader 可以查看本工作区进度和下载当前原件；导入、取消、撤回要求 editor。

## 接口与本地运行

| 接口 | 行为 |
|---|---|
| `POST /imports` | editor 上传并入队，202；正文为 filename、source_key、version、title、idempotency_key、content_base64。 |
| `GET /imports/{id}` | 当前成员可看本工作区任务；包含 state、reason、generation、document_generation、current、attempt_history。无对象路径、原件正文、Worker 身份或凭据。 |
| `POST /imports/{id}/cancel` | 取消活跃任务，保留旧可见资料；不会重开终态任务。 |
| `POST /imports/{id}/withdraw` | 正文 `{"generation": 当前资料代次}`，撤回整个来源/软件版本槽位，取消其活跃任务。 |
| `GET /imports/{id}/original` | 仅当前成功且仍可见的原件；application/octet-stream、固定 attachment 文件名、no-store、nosniff、CSP。不能通过猜对象键绕过授权。 |

认证沿用独立宿主的 Bearer 摘要→用户映射，再实时查询数据库成员；没有接完整 Onyx 身份或 SSO。HTTP 校验失败返回固定错误；对象回收不提供 HTTP/模型工具入口。

验证脚本会自动建立全新数据库、凭据和对象目录，并在结束后清理：

```sh
cd /home/zry/workspace/Support-Workbench
.venv-onyx/bin/python scripts/run_postgres_probe.py evidence/import-NEW --suite imports
# 包含原业务、Agent 队列和观测回归：
.venv-onyx/bin/python scripts/run_postgres_probe.py evidence/import-all-NEW --suite all
```

运行入口是 `scripts/local_imports.py`，接受 `worker-once` / `worker` / `collect` / `serve`，均需显式传入 `--postgres-config` 和 `--objects`。配置必须位于本项目私有 runtime 中，数据库身份及 editor 需预先由操作员配置；入口会应用缺少的迁移。`serve` 另需 `--tokens`（0600 JSON：随机 token→宿主用户，token 至少 32 字符），仅绑定回环 18185–18189，默认 18185。不自动读取现有栈的 access.json，也不自动启动 API/Worker。不要把本轮验证说成已在当前 18182 发布这些接口。

## 验证记录

| 执行 | 结果与证据 |
|---|---|
| `import-probe-first` | 16/16，4.861 秒；首个独立 Worker 实际解析、原件下载、事务回滚/回收、版本/权限及 HTTP 链路通过；数据库重启后任务和原件恢复通过。 |
| `import-probe-final` | 原存储 38/38；队列 18/19。旧 v1 升级测试仅删除第 2 次迁移记录，留下第 3 次，正确触发 migration_history_mismatch。失败与清理记录保留，未运行后续专项。 |
| `import-probe-release` | 修正测试夹具使之真正回到 v1；存储 38/38（17.253 秒）、队列 19/19（11.178 秒）、观测 12/12（8.982 秒）、导入 22/22（7.002 秒）；重启恢复与清理通过。 |
| `import-probe-pinned` | 固定测试前后源码摘要，导入 22/22（6.917 秒），确认最后的直接撤回后重新导入行为；不累加为新独立测试数。 |
| `import-probe-delivery` | 再加非法元数据写原件前拒绝专项；最终 23/23（6.915 秒），执行前后源码摘要一致，重启恢复/清理通过。见[最终日志](../evidence/import-probe-delivery/imports-tests.log)、[结果](../evidence/import-probe-delivery/result.json)、[源码摘要](../evidence/import-probe-delivery/implementation-sha256.json)。 |
| `knowledge-import-regression` | 原共享检索 21/21（5.304 秒），未改变固定 RAG 对照；[日志](../evidence/knowledge-import-regression/tests.log)。 |

专项使用真实 PostgreSQL 和本地文件。真实独立 Worker、固定解析容器、数据库重启后的解析、两个进程争领、进程 SIGKILL 后接管都已验证。多数故障/版本提交测试用显式解析结果替身以集中验证事务；租约失效通过改测试库时间字段注入，不冒充完整等待 45 秒。全部模型调用为 0。

最终真实导入输入 252,000 字节。并行测量 23 次“知识搜索 + 导入状态读取”，其中 7 次发生在确认解析容器运行期间，最大 32.16 ms，低于事前写入测试的 500 ms 上限；[原始样本](../evidence/import-probe-delivery/real-query-during-import.json)。阻塞解析替身另验证五组读取共 73.48 ms（门槛 1 秒）。这不是大规模混合负载、持续吞吐或真实模型性能成绩；没有重算之前的 1/5/20 并发报告。

## 后续范围

下一步把资料管理页面和导入 Worker 接入独立组合启动器，补齐资料列表/版本查看、进度、取消/撤回及授权下载的浏览器闭环；在全新演示状态验证后，再由用户选择切换现有演示。

本轮未实现 S3/跨主机 Worker、PDF、后台定时回收、备份恢复策略、任务/幂等历史归档、导入集中监控或全部进程 cgroup 限额。原件与业务库需成套备份；对象目录丢失或损坏时会失败关闭，不能仅恢复数据库就声称原件可用。资料数量大于本轮限额时须先做归档/容量设计。样本人工审核及真实模型评测仍待完成。
