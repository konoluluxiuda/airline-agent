# 第 6 章：并发任务、租约与安全恢复

本章按 2026-11-13 工作区源码编写。当前业务执行入口仍使用 Onyx 原 Agent 循环和显式替身模型；LangGraph 属于拟接入方案。下面说明已经存在的宿主工程约束，后续更换运行时也应保留这些约束。

## 6.1 学完本章能做什么

你应能沿源码解释一次任务如何入队、领取、执行、续租和结束，并回答一个关键问题：Worker 在请求发出后崩溃，系统凭什么决定能否重试？

本章关注并发、存储、分布式协调和异常兜底。这里的“分布式”指多个独立进程使用持久数据库协调；当前交付仍是单机部署，没有完成跨机器高可用验证。

课程框架可以负责组织模型节点与工具节点。业务宿主仍需决定谁可以执行、还能执行几次、哪个结果有权提交，以及执行结果未知时是否允许再发一次。

## 6.2 先找对文件

| 文件 | 先看哪些入口 | 本章要确认的事 |
|---|---|---|
| [tasks.py](../../src/support_workbench/tasks.py) | `TaskQueue`、`assert_claim`、`FencedLedger` | 队列限额、领取凭据和旧 Worker 拦截 |
| [worker.py](../../src/support_workbench/worker.py) | `run_once`、`_attempt_entry`、`stop_child` | 续租、子进程与有界终止 |
| [guard.py](../../src/support_workbench/guard.py) | `reserve`、`receipt`、`_active` | 派发前计数、未知回执和业务修订 |
| [postgres.py](../../src/support_workbench/postgres.py) | `transaction`、`lock_workspace` | 短事务、身份门和工作区锁 |
| [workflow.py](../../src/support_workbench/workflow.py) | `_start`、`publish`、`supplement` | run 与业务状态提交 |
| [workflow_runtime.py](../../src/support_workbench/workflow_runtime.py) | `execute_attempt` | 当前运行时、交付与快照收尾 |
| [002_tasks.sql](../../src/support_workbench/migrations/002_tasks.sql) | 任务、尝试、事件表及索引 | 数据库最终约束 |
| [test_queue.py](../../integration/queue_probe/test_queue.py) | 故障与并发用例 | 用行为复核设计，而非只看类名 |

阅读顺序建议是 `TaskQueue.create_and_enqueue → claim → worker.run_once → FencedLedger → publish`，最后再看恢复分支。这样能先建立正常路径，再分析异常。

## 6.3 为什么需要三层状态

假设一个请求已经得到“请补充代理配置”的追问。Agent 本轮执行成功完成了任务，但客户的问题还没有解决。此时不能把所有层都标成“成功并结束”。

| 层次 | 记录的事实 | 典型状态或字段 |
|---|---|---|
| 支持请求 | 客户问题推进到哪里 | `needs_info`、`draft`、`confirmed`、`revision` |
| 任务 task | 一次待调度工作是否完成 | `queued`、`running`、`succeeded`、`failed`、`cancelled` |
| 领取尝试 attempt / run | 哪个 Worker 执行了哪一轮 | `owner_version`、`run_id`、开始/结束时间、预算 |

`QueuedWorkflow._run_finished` 将 `completed` 和 `needs_info` 两种 run 终态都映射为任务 `succeeded`。业务是否已经产生草稿、是否等待补充、是否经过审核，要继续读取支持请求。

用户补充信息会提高 `revision`、取消旧活动执行并将请求置回 `open`；补充 API 本身不入队。用户再次点击“开始”才入队，Worker 领取时创建新 run。当前路径不是从旧模型会话的某条指令继续执行。

## 6.4 一次任务的完整路径

下图采用 `POST /queued-requests` 合并创建并入队的入口。当前页面则先 `POST /requests` 保存，再由用户显式提交 `/requests/{id}/tasks`；这两次页面操作各自持久化，不是同一个事务。

```mermaid
sequenceDiagram
    participant U as 授权 API
    participant D as PostgreSQL
    participant W as Worker 协调进程
    participant C as 执行子进程
    U->>D: 同一事务创建请求与 queued task
    W->>D: claim，递增 owner_version，创建 run/attempt
    W->>C: spawn 本轮执行
    C->>D: 核对领取凭据，reserve 派发预算
    C->>C: 模型或受限工具执行
    C->>D: 核对领取凭据，保存回执
    W->>D: 约每 2 秒 heartbeat
    C->>D: 核对修订/权限，提交业务结果与 task 终态
    C->>D: 最佳努力保存私有诊断快照
    W->>C: 有界等待并清理子进程
```

模型或工具运行期间不持有数据库长事务。否则一次慢模型响应就可能阻塞同工作区的取消、资料撤回和状态读取。

`TaskQueue.create_and_enqueue()` 的新增请求与入队在同一事务完成，避免合并接口中“请求成功但任务未投递”的双写窗口。页面的分步创建流程允许保存后暂不分析。这里用数据库任务表作为持久投递来源，没有另外依赖一次 Redis 或消息队列发送。

## 6.5 并发上限在哪里生效

源码中部署策略写在宿主，调用者和模型都不能通过参数修改：

```python
class TaskQueue:
    max_running, max_waiting, max_attempts, lease_seconds = 2, 20, 3, 10
```

这四个值依次表示：每 schema 最多 2 个逻辑执行中任务、20 个等待任务、每 task 最多 3 次领取、租约 10 秒。

入队和领取先取得短协调锁，再取得目标工作区锁。领取使用 `FOR UPDATE SKIP LOCKED`，数据库部分唯一索引还限制每个请求只能有一个活动任务。

`SKIP LOCKED` 并不自动提供公平调度。当前先挑选候选任务，再处理其工作区；头部工作区繁忙仍可能影响后续领取。工作区内保守串行事务也不是高吞吐队列设计。

| 情况 | 当前行为 |
|---|---|
| 同修订重复入队且已有活动 task | 返回原 task，避免重复活动任务 |
| 等待队列已满 | `queue_full`，API 映射为 429 |
| 已有两个 running task | `claim` 返回空，Worker 本轮不领取 |
| 仅在队列中等待 | 尚未创建 run，不消耗 run 的 60 秒期限 |

注意：新请求创建接口没有客户端幂等键。客户端看到响应超时，不能直接推断“没有创建”，更不能无条件重复创建。

## 6.6 领取凭据为什么需要版本

仅记录 `worker_id` 不够。Worker A 暂停，租约过期后 Worker B 接管；随后 A 恢复，仍可能携带旧上下文提交结果。

每次领取增加 `owner_version` 并创建新 run。`assert_claim` 核对 task、owner、owner_version、run、工作区、用户、状态和租约；`FencedLedger._active` 进一步复用业务账本的当前修订与 deadline 校验。

这种逐次校验称为 fencing：旧执行者即使还活着，也失去写入当前事实的资格。它应覆盖派发、回执和交付，不能只在 Worker 启动时检查一次。

| 防线 | 拦截的迟到动作 |
|---|---|
| `owner_version` / `run_id` | 旧领取尝试的继续执行 |
| `revision` | 用户补充信息后，旧事实产生的结果 |
| 租约与 run 终态 | 过期、已取消、已结束执行继续派发 |
| 实时成员与业务角色 | 身份已撤销或工作区已改变的操作 |

`QueueLedger` 还拒绝绕过领取的队列 run 操作。拿到一个 run ID 并不等于取得合法执行资格。

## 6.7 恢复先问“有没有派发过”

账本在实际派发前预占额度，并写入 `reserved_unknown`；收到有效回执后才改为 `completed`。没有收到回执时，计数不会退回。

| 租约过期时的事实 | 恢复决策 | 原因 |
|---|---|---|
| 无任何 dispatch，身份/修订仍有效，次数和队列允许 | 重新排队，新 owner、新 run | 尚无派发记录，可安全重新开始 |
| 已有模型 dispatch，回执未知 | 结束失败，保留计数，不自动重放 | 供应商可能已收到请求 |
| 已有完成的只读工具 dispatch | 同样不自动重放 | 当前实现采用“任何派发后停止”的保守规则 |
| 身份撤销或请求修订变化 | 取消，不接管 | 原执行上下文已经失效 |
| 没有派发但已领取 3 次，或等待队列已满 | 可见失败并记录原因 | 恢复也受资源上限约束 |

不能把“没有回执”理解为“没有执行”。即便本地进程已被杀，远端请求仍可能已经产生费用或副作用。当前测试使用替身，没有验证真实供应商的执行结果查询能力。

失败后用户显式重试也仍使用支持请求的累计预算：每 run 模型/工具上限 4/6，整个请求累计 12/18。新 task、重新打开页面或更换 Worker 不会清零账本。

导入任务的纯解析可以在限额内重做，见[第 7 章](07_permissions_and_parser.md)。不要把该规则套用到 Agent 的未知派发上。

## 6.8 Worker 如何真正停下来

`worker.run_once` 为每次领取启动 `spawn` 子进程。父进程负责约每 2 秒续租、检查任务状态与等待上限；失去所有权后停止子进程，收尾时不会覆盖新 owner 的状态。

| 限制 | 当前源码或部署位置 | 含义 |
|---|---|---|
| runtime 等待默认 55 秒 | `WorkflowRuntime.execute_attempt` | 给正常收尾留下空间 |
| 协调进程默认最多等 58 秒 | `worker.run_once` | 超时进入有界停止 |
| 先 terminate，再 kill | `stop_child` | 不信任子进程一定响应温和停止 |
| 父死子杀与启动竞态检查 | `_attempt_entry` | 避免协调进程死亡后遗留 Agent |
| CPU 60 秒、虚拟地址空间 4 GiB | 子进程 `resource.setrlimit` | 宿主模式进程限制，地址空间不等于 RSS |
| 每 Worker 768 MiB cgroup | 可选容器组合 | 覆盖其进程树；旧宿主演示不会自动获得 |

run 的 60 秒 deadline 仍由同机宿主生成，租约判断使用数据库时钟。不能由此宣称已经处理多机时钟偏差。

## 6.9 数据库失败时为什么不自动重试

`PostgresDatabase.transaction` 限制连接、SQL、锁等待和空闲事务时长。锁忙等错误转成 `storage_busy_no_automatic_retry`；连接故障转成 `storage_unavailable_outcome_may_be_unknown`。

第二种情况可能发生在提交已经到达数据库、客户端却没有收到确认的时候。立即重跑整个函数会冒着重复动作的风险。当前入口返回可识别错误，后续读取持久事实，再决定人工或业务重试。

已有迁移文件按 SHA256 校验，新增迁移追加到后面。不要修改旧 SQL 来“修好”已运行的库，这会触发 `migration_history_mismatch`。

## 6.10 checkpoint 的位置

当前 `runtime_audit.snapshot` 是私有诊断快照，收尾失败不会改变已提交业务结果。现有 needs_info → 用户补充路径创建新 run，没有实现从该快照自动恢复任务。

未来接入 LangGraph checkpoint 时，仍需保留请求修订、领取所有权、派发账本、草稿摘要与人工确认。框架图状态不能替代这些业务事实。

恢复节点可能重复进入节点函数，所以模型、外部写入和确认动作必须在真正调用边界控制幂等、计数和未知结果；“checkpoint 已保存”本身不是安全重放证明。

## 6.11 跟着源码做一次复核

以下只读搜索可以在项目根目录执行，不启动模型、容器或服务：

```sh
rg -n 'max_running|def claim|def recover_one|def heartbeat|assert_claim' src/support_workbench/tasks.py
rg -n 'reserved_unknown|already_reserved|limit,total' src/support_workbench/guard.py
rg -n 'spawn|prctl|setrlimit|stop_child' src/support_workbench/worker.py
```

可选的队列复验命令如下，**本轮文档编写没有执行它**：

```sh
.venv-onyx/bin/python scripts/run_postgres_probe.py evidence/tutorial-queue-NEW --suite queue
```

前置条件是现有独立依赖和固定 PG 镜像已缓存、Docker 可用、至少 4 GiB 可用内存，以及尚不存在的新证据目录。该命令会创建专属数据库容器、卷、配置和测试进程，包含故障注入与重启检查，结束清理自身资源；不应指向演示状态或第一项目。

## 6.12 故障案例与历史证据

历史 [19 项队列专项](../../evidence/queue-probe-final/queue-tests.log) 已覆盖双进程争领、旧 owner 派发/回执/发布拒绝、杀死协调进程和未知派发不重放；用例入口见 [test_queue.py](../../integration/queue_probe/test_queue.py)。这些是既有证据，本章只静态复核源码，没有重跑。

练习时先画出“预占前崩溃、预占后崩溃、收到结果后提交前崩溃”三个时间点，再分别写出 task、run、dispatch 的预期状态。检查答案时不要把进程退出码当成业务终态。

常见误解是“两个 Worker 就是多 Agent”“重试 3 次就能重放模型 3 次”“有租约就能阻止旧进程写入”。实际分别需要区分任务并发、派发安全条件和逐事务 fencing。

本章验收：能解释 2/20/3/10 的作用域；指出旧 Worker 的每个写入关口；证明已派发后不会自动恢复执行；说明 checkpoint、任务成功、业务确认三者的区别。扩展练习可先设计跨机时钟、数据库断连与公平调度方案，再决定是否增加队列组件，不能把方案写成当前交付。

继续阅读：[第 7 章：权限、原件与解析沙箱](07_permissions_and_parser.md)。阶段细节见[持久任务报告](../DURABLE_TASKS.md)和[容器部署报告](../CONTAINER_STACK.md)，阅读时保留其中历史阶段与后续更新的区分。
