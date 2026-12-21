# 第 8 章：可观测性与故障隔离

本章按 2026-11-13 工作区源码编写。当前已有本地关联查询、工作区计数和有界结构化日志出口；集中监控、OpenTelemetry 链路平台、告警与供应商 token/费用观测尚未交付。

## 8.1 从一个真实排障问题开始

用户说“页面没有出现答案”。可能是任务仍在等待、Worker 超时、权限撤销、模型回执未知、草稿已生成但页面未刷新，或者只丢了一条日志。

如果所有情况都显示成“Agent 失败”，排障会变成猜测；如果为了排障把正文、令牌和工具返回全部写进普通日志，又会扩大资料暴露范围。

本章目标是学会从持久事实判断执行结果，用最少的诊断字段连接 API、任务、尝试与派发，并确保观测出口自身故障不会触发重试或改变交付。

六类工程要求中，本章直接覆盖可观测性与异常兜底；查询权限依赖第 7 章的身份边界，状态解释依赖第 6 章的并发和恢复规则。

## 8.2 源码导航

| 文件 | 入口 | 阅读问题 |
|---|---|---|
| [observability.py](../../src/support_workbench/observability.py) | `clean`、`Observer`、`trace_id` | 哪些字段允许导出，出口如何有界 |
| [tasks.py](../../src/support_workbench/tasks.py) | `trace`、`metrics` | 诊断从哪些业务表投影 |
| [workflow_api.py](../../src/support_workbench/workflow_api.py) | trace/metrics 路由、`no_store` | 鉴权、HTTP 关联与返回头 |
| [worker.py](../../src/support_workbench/worker.py) | `run_once` | Worker 生命周期事件从哪里发出 |
| [workflow_runtime.py](../../src/support_workbench/workflow_runtime.py) | `execute_attempt` 的 `finally` | 私有快照失败如何隔离 |
| [test_observation.py](../../integration/observation_probe/test_observation.py) | 12 项专项 | 脱敏、未知派发和坏出口验证 |
| [fault_worker.py](../../integration/observation_probe/fault_worker.py) | 出口故障替身 | 抛错、阻塞和队列溢出如何注入 |

先看 `TaskQueue.trace` 的 SQL 选择列，再看 `clean` 的白名单。前者控制授权查询可见什么，后者控制普通日志可记录什么，两条路径不能互相替代。

## 8.3 让一次请求跨进程关联起来

```mermaid
flowchart LR
    H[HTTP 请求: http_id] --> R[支持请求: request_id / trace_id]
    R --> T1[task 1]
    R --> T2[task 2: 新修订或显式重试]
    T1 --> A1[attempt: owner_version 1]
    T1 --> A2[attempt: owner_version 2]
    A1 --> U1[host run 1]
    A2 --> U2[host run 2]
    U1 --> D1[dispatch_ref: models/tools]
    U2 --> D2[dispatch_ref: models/tools]
    U2 --> S[私有 snapshot 可用标记]
```

| 标识 | 生成方式与作用 | 不能被当作什么 |
|---|---|---|
| `http_id` | 服务端为每次 HTTP 生成随机值 | 客户端可指定的可信追踪头 |
| `trace_id` | 从宿主 request ID 派生摘要 | 认证凭据或匿名化保证 |
| `attempt_id` | task、owner_version、host run 的摘要 | 不变的请求标识 |
| `worker_ref` / 日志 `owner` | Worker 身份的摘要 | 可直接访问 Worker 的地址 |
| `dispatch_ref` | host run 与派发 ID 的摘要 | 原始模型 tool call ID 或重放许可 |

用户补充信息后请求关联仍在；安全接管产生新 attempt，新 `owner_version` 和新 run。这样可以区分“同一个客户问题”与“第二次执行尝试”。

这些是本项目诊断标识，没有实现 W3C trace/span 协议。哈希摘要能减少直接暴露，不能替代访问控制。

## 8.4 两个只读接口回答什么

| 接口 | 可回答的问题 | 关键边界 |
|---|---|---|
| `GET /requests/{request_id}/trace` | 哪些 task/attempt/run 发生过，预算多少，派发回执是否完成 | 当前成员、工作区与业务角色；最多最近 50 个 task |
| `GET /observability/metrics` | 本工作区各任务状态、completed/reserved_unknown 派发有多少 | 只汇总授权工作区，不是全系统 Worker 面板 |

trace 的每次尝试可见 run、开始/结束时间、派发种类/状态、快照是否存在及 idle 标记；超过任务上限返回 `truncated=true`。

查询代码不读取 prompt、工具结果、草稿正文或 `runtime_audit.snapshot` 正文。没有快照可能意味着尚未收尾、取消、失去所有权或存储故障，不能单凭缺失判定模型失败。

metrics 是数据库当前累计事实的投影，包含 `finished_attempts_without_snapshot`。它没有采集全局 CPU、RSS、所有进程队列长度或供应商 token，也不是持续抓取的 Prometheus 指标服务。

两个接口都只读，不会续租、领取、重新派发或“修复”未知状态。反复刷新 `reserved_unknown` 应得到同一个派发事实，而不是新增一次调用。

## 8.5 普通日志为什么采用白名单

`clean` 只接受已知事件，并逐项检查字段类型、值范围和格式。未知字段直接丢弃；未知 reason 变为 `other`；未知路由使用固定 `unmatched`。

```python
def reason(value):
    return value if value in REASONS else 'other'
```

| 可以记录 | 不进入普通结构化出口 |
|---|---|
| 已筛选的宿主请求/task/run ID | Authorization、token 与供应商配置 |
| owner_version、revision、退出码 | 请求正文、query string、工具参数/返回 |
| 固定路由模板、方法、状态码、延迟 | 原始 URL 路径、原始异常字符串 |
| 摘要关联标识、出口错误/丢弃计数 | 草稿正文、私有原运行时快照 |

合法 UUID 格式也不等于可以随意记录。HTTP 中间件只在成功响应时附加筛选后的业务路径 ID，拒绝响应不会回显调用者提供的 ID，避免把 UUID 形态的秘密混进日志。

Worker 子进程的 stdout/stderr 被定向到空设备，上游原始异常不会直接转发到共享 Worker 日志。排障应读分类原因与持久状态，而不是把该输出重新打开到普通日志。

私有 snapshot 仍可能包含上下文。当前只提供存在/idle 标记，没有快照加密、自动留存清理或公开下载能力；“普通日志脱敏”不等于所有私有存储都已经匿名化。

## 8.6 观测出口不能成为业务依赖

设想文件日志写入回调抛异常。如果异常传播进执行收尾，可能让已成功的任务对客户端表现为失败，诱发重复提交。

当前 `Observer` 使用每进程一个 daemon 线程和默认最多 64 条待导出记录。业务线程做白名单过滤后执行 `put_nowait`，不等待 sink 完成。

```mermaid
flowchart LR
    B[业务线程] --> F[白名单清理]
    F --> Q[有界队列: 默认 64]
    Q --> E[单个 daemon 导出线程]
    E --> S[日志 sink]
    F --> X[队列满: dropped + 1]
    S --> Y[抛错: errors + 1]
```

| 出口故障 | 当前行为 | 为什么这样处理 |
|---|---|---|
| sink 抛异常 | `export_errors` 增加，业务继续 | 诊断失败不应修改业务结果 |
| sink 永久阻塞 | 导出线程被占用，后续队列满则丢弃 | 避免无限线程和内存增长 |
| 瞬时日志量超过容量 | `export_dropped` 增加 | 出口明确采用有损、有界策略 |
| 进程即将退出 | Worker 最多等约 100 ms drain | 不为尾部日志无限阻塞停止 |

这里没有日志重试、可靠投递或 exactly-once 保证。出口错误/丢弃计数在进程内，进程死亡后不能保证保留；也没有另一个独立告警渠道保证 sink 坏掉时一定能通知操作员。

`attempt_exited.reason=child_exit` 仅说明子进程生命周期结束。业务是否成功必须查看持久 task/run 与支持请求，不能从单条日志或退出码推断。

## 8.7 快照失败为什么不能推翻草稿

`WorkflowRuntime.execute_attempt` 先提交业务结果，再在收尾尝试保存 `runtime_audit`。序列化或存储失败只增加 `audit_failures`，并释放内存中的运行句柄。

已提交草稿仍有效，之后相同幂等确认键只能产生原工单。快照缺失不会重放模型，也不会把业务成功改成客户端异常。

业务事务本身失败则沿原账本规则处理：派发回执未知继续计数，存储提交结果未知不盲目重试。可观测性只能帮助识别这些事实，不能绕过它们。

## 8.8 一套可复用的排障顺序

1. 先看 HTTP 状态与服务端 `X-Workbench-HTTP-ID`，确认是认证、排队、冲突还是存储错误。
2. 以授权请求 ID 查业务状态和 trace，确认当前 revision 与 task 是否 queued/running/terminal。
3. 查当前 attempt 的 owner_version、run 和派发状态；看到未知派发时先停止自动重放思路。
4. 业务终态已成功但快照缺失，按诊断损失处理；不要重新运行 Agent 来补一份快照。
5. 再用允许的关联 ID 查普通日志，检查出口是否丢弃或抛错，并记录证据版本。

举例：task 为 `failed`，事件是 `lease_expired_after_dispatch`，模型计数为 1，派发 `reserved_unknown`。合理结论是“本轮结果未知并停止自动恢复”，不能写成“模型没有执行”。

另一个例子：草稿已存在，metrics 显示一条 `finished_attempts_without_snapshot`。先确认审核与业务读写正常，再调查诊断存储，不应删除草稿或刷新预算。

## 8.9 跟着源码复核

以下命令只读源码，不读取访问令牌，也不会触发业务执行：

```sh
rg -n 'EVENTS|REASONS|ROUTES|def clean|def submit|queue.Full' src/support_workbench/observability.py
rg -n 'def trace|def metrics|snapshot_available|reserved_unknown' src/support_workbench/tasks.py
rg -n 'http_completed|X-Workbench-HTTP-ID|path_params' src/support_workbench/workflow_api.py
```

可选专项命令如下，**本轮文档编写没有执行**：

```sh
.venv-onyx/bin/python scripts/run_postgres_probe.py evidence/tutorial-observation-NEW --suite observation
```

前提是独立依赖与固定 PG 镜像已缓存、Docker 可用、至少 4 GiB 可用内存、使用新的证据目录。探针创建专属 PG/进程/配置并注入日志抛错、永久阻塞和快照失败，结束清理自身资源；不对现有演示出口注入故障。

不要把令牌直接写入复核命令、shell 历史或文档示例。需要访问接口时，使用既有本地界面的授权上下文或遵循[本地组合说明](../LOCAL_STACK.md)准备私有客户端。

## 8.10 历史证据、验收与练习

历史 [观测专项日志](../../evidence/observation-probe-release/observation-tests.log) 为 12/12，覆盖跨工作区拒绝、UUID 形态敏感值、未知派发反复查询不重放、坏出口与快照丢失。源码可见 [12 个测试入口](../../integration/observation_probe/test_observation.py)；本章进行了静态阅读，没有重新生成测试成绩。

历史性能报告使用固定延迟替身，并绑定当时的源码与镜像。后续增加查询逻辑或更换框架后，不能直接沿用其 P95；固定延迟替身数字也不能推算真实模型时延或费用。

常见误解是“有 trace_id 就完成全链路追踪”“日志越全越方便”“没有错误日志就没有失败”“metrics 能替代业务账本”。本实现分别受限于本地关联、有损白名单出口、出口自身可失败，以及授权数据库投影的范围。

本章验收：能从请求定位到一次派发；指出至少四类禁止写入普通日志的内容；解释 sink 永久阻塞时的资源上限；证明观察和查询不会新增模型调用；说明快照、日志与业务事实各自的可靠性边界。

练习一：为一个合成 token 设计 canary 测试，覆盖正文、Header、query、未知路径和 UUID 形态路径；使用专用测试字符串，不用真实密钥。练习二：设计集中监控接入，先明确字段契约、出口预算、留存和故障策略，再决定 exporter/collector，不能直接开放原始快照。

更完整的阶段说明见[观测专项报告](../OBSERVABILITY.md)。下一步框架接入时，应保持本章关联和出口契约，并用相同故障案例复核新适配器。
