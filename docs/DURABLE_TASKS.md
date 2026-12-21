# 持久任务与两个 Worker

后续接入更新：[独立组合与队列界面](LOCAL_STACK.md) 已完成，使用 18182 和新的专属状态。下文保留本阶段交付时的范围及待办描述。

2026-11-07。已在独立 PostgreSQL 存储上新增任务、领取尝试、租约和所有权版本，两个真实 Worker 进程可以消费任务并执行固定 Onyx 原循环。**模型仍为显式替身；两个 Worker 是任务并发，不是多 Agent 或模型效果验收。** 本次未切换正在运行的 18180 SQLite 界面。

## 业务与调度的边界

`tasks.py` 的 `TaskQueue` 管理队列，`QueuedWorkflow` 复用现有支持请求、预算、草稿和确认规则。新增请求与入队同事务提交；已有请求的同修订重复入队返回原活动任务。业务最终产物、run 终态、task 终态、尝试记录和任务事件也在同一事务完成。任务记录本身是持久投递来源，不依赖另一次消息发送，也没有新增 Redis。

```mermaid
flowchart LR
  API[授权业务 API] -->|同一事务：请求与任务| DB[(独立 PostgreSQL)]
  A[Worker A 协调进程] -->|领取、续租| DB
  B[Worker B 协调进程] -->|领取、续租| DB
  A --> CA[执行子进程：原 Onyx Agent]
  B --> CB[执行子进程：原 Onyx Agent]
  CA --> G[受限工具与派发预算]
  CB --> G
  G -->|回执进入下一次模型决策| CA
  G -->|回执进入下一次模型决策| CB
  G --> DB
  API -->|人工确认草稿摘要| DB
```

任务状态 `queued → running → succeeded / failed / cancelled` 与业务的 `needs_info / draft / confirmed` 分开。Agent 追问时，任务成功结束，业务进入 needs_info；用户补充提高修订号，再显式入队新任务。生成草稿不等于确认工单。领取后才创建原业务 run，因此排队等待不会消耗运行的 60 秒期限。

`migrations/002_tasks.sql` 新增 task、task_attempt、task_event，保留 001 文件原文。迁移器按顺序校验已有版本摘要后追加执行；从仅有 v1 的库升级后，原请求保留。每请求最多一个 queued/running 任务，由部分唯一索引兜底。

## 领取、停止与接管规则

| 条件 | 宿主行为 |
|---|---|
| 准入与领取 | 每 schema 最多 20 个等待任务、2 个逻辑 running 任务；超额 API 返回 429。短协调锁保护计数；工作区锁后用 `FOR UPDATE SKIP LOCKED` 领取，锁仅覆盖数据库操作。 |
| 新的领取尝试 | 新 run、新 attempt，递增 owner_version；绑定 task、worker、run、工作区、用户和修订上下文。 |
| 续租 | 租约 10 秒，协调进程约每 2 秒续租，不能越过 run 的 60 秒期限；租约时钟来自 PostgreSQL。现有业务 deadline 仍由同机宿主生成，不宣称多机时钟容错。 |
| 租约过期，完全没有派发记录 | 可重新排队并由新 Worker 领取；最多 3 次领取，且不能突破等待队列上限。达到尝试上限或队列已满时结束为可见失败，事件说明原因。 |
| 租约过期，已有任意派发记录 | 结束为失败，保留累计预算及回执；不自动重放。包含未知模型回执，也包含已完成的只读工具调用。这是保守策略，不宣称通用检查点恢复。 |
| 用户取消或追加信息 | 同事务取消活动任务；旧 run、旧修订及旧 owner 的派发、回执和产物被拒。 |
| 成员撤销/换工作区 | 领取及每次受所有权保护的事务重新验证可信成员/角色；撤销后不再预占新派发额度。 |
| 失败后用户显式重试 | 新建任务/尝试，仍使用原支持请求累计预算。当前只运行替身；这不是新增付费模型授权。 |

领取、并发上限等数据库行为参考 [PostgreSQL SELECT 锁定语法](https://www.postgresql.org/docs/17/sql-select.html) 和 [事务锁机制](https://www.postgresql.org/docs/17/explicit-locking.html)。这里使用保守的 schema 协调锁及工作区串行事务；头部任务/工作区繁忙可能影响后续领取，未声明公平调度或高吞吐。

`FencedLedger` 在每个事务中核对所有权与租约，在派发/回执/发布前还核对运行状态。旧 Worker 即使晚到，也不能覆盖新尝试；未经领取绑定的队列账本不能执行模型派发或发布。业务读写权限仍由宿主检查，锁不等于 RLS 或权限沙箱。

## Worker 进程边界

`worker.py` 的协调进程不执行模型，而是为本次领取启动独立子进程。子进程执行原 runtime、共享资料工具和预算网关；正常上限为 55 秒运行加收尾，协调进程总等待不超过 58 秒，再执行有界终止/强制杀死。Linux 父进程死亡信号及启动竞态检查使协调进程被杀后，执行子进程也不继续运行。

子进程限制 60 秒 CPU、4 GiB 虚拟地址空间；这**不是已实施的 768 MiB RSS/cgroup 限额**，也不代表文件或网络解析沙箱完成。检查环境另有禁网 namespace，PostgreSQL 限制 512 MiB / 1 CPU / 128 PID。终止本地进程不能撤销远端供应商已经产生的费用；本轮无远端供应商调用。

共享 Worker 日志只输出 task/run/worker/owner_version、子进程标识、退出码和分类原因；上游子进程 stdout/stderr 不直接转发，避免原始异常文本进入共享日志。任务事件和私有运行快照各自持久保存；异常中断可能缺少最后快照。本轮未建立完整 tracing、指标面板或日志脱敏验收。

## 验证与首次失败

| 证据 | 结果 |
|---|---|
| `evidence/queue-probe-first/tests.log` | 原 PostgreSQL 36/36 回归通过。 |
| `evidence/queue-probe-first/queue-tests.log` | 首轮 15/16；两个不同请求在测试中误用相同确认幂等键，第二次确认被正确拒绝。保留首次失败，未放松业务幂等约束。该轮在队列检查失败后未继续重启探测；清理通过。 |
| `evidence/queue-probe-final/queue-tests.log` | 修正测试确认键，增加撤销后派发、已完成工具调用恢复和运行中追加信息，最终 19/19，11.646 秒。 |
| `evidence/queue-probe-final/two-workers.json` | 两个真实协调进程/执行子进程，分别原循环检索、回读并生成草稿；每请求替身模型/工具 3/2，随后由审核身份确认。模型调用记录是替身数据。 |
| `evidence/queue-probe-final/restart.json` | 数据库重启后待办任务仍为 queued，随后可领取；前期工单、草稿和未知派发持久性检查继续通过。 |
| `evidence/workflow-probe-queue-regression/tests.log` | 共用业务事务入口和运行入口重构后，SQLite 22/22 回归通过。 |

19 项检查覆盖请求/入队事务回滚、重复入队及并发领取、等待/执行上限、派发前安全接管、旧 owner 的派发/回执/发布/终止/续租拒绝、任何派发后的不重放、重试次数上限、取消、排队与运行中的追加信息、撤销前后权限、无领取凭据的拒绝、HTTP 权限/版本参数约束、两个 Worker 完整产物与人工确认、协调进程被杀前后的子进程退出、忽略 SIGTERM 的子进程被强制终止、续租及产物/任务终态原子提交、v1 升级保留数据。部分检查组合多个断言，不将断言数当测试数量。

故障注入中使用强制调低租约时间来触发过期，不伪装为实际等待了整个租约。观察已派发场景的未知回执保留，而非假定供应商能给出 exactly-once 保证。两个本地进程不证明跨机器网络分区容错或生产高可用。

最终数据库容器、专用卷、临时凭据/socket 目录均已删除；未留下本轮 Worker，现有 18180 SQLite 替身演示进程未重启或提交请求。没有新依赖或镜像拉取，没有第一项目写入、付费模型调用、远程推送或发布。

## 复现与接入范围

```sh
cd /home/zry/workspace/Support-Workbench
.venv-onyx/bin/python scripts/run_postgres_probe.py evidence/queue-probe-NEW --suite all
```

脚本要求固定数据库镜像已存在、新的证据目录以及至少 4 GiB 可用内存；自动建立独立禁网实验、运行存储/队列两组检查、验证重启并清理。只运行队列检查可用 `--suite queue`。

已提供显式替身 Worker 启动器：`sh scripts/run_worker.sh --postgres-config <本项目600权限配置文件> --fixture`，`--once` 只领取一次。省略 `--fixture` 会拒绝启动模型执行。调用前需有已迁移的独立数据库，配置格式沿用 PostgreSQL 存储报告。

业务 API 可通过 `create_app(..., task_queue=queue)` 挂载 `POST /queued-requests`、`POST /requests/{id}/tasks`、`GET /tasks/{id}`、`POST /tasks/{id}/cancel`；创建及领取响应为 202，查询不启动模型。已有请求重复入队幂等；新请求创建接口尚无客户端幂等键，不应在响应未知时自动重复提交。

本轮未接常驻 PostgreSQL/API/两个 Worker 的统一启动/停止入口，也未让现有页面展示 queued 状态；现有默认 UI 仍使用 SQLite 同步切片。下一步完成独立组合启动、页面排队/取消/恢复展示，再按预定 1/5/20 并发场景量测吞吐、排队耗时、P50/P95 和内存峰值。对象存储、资料解析沙箱、完整可观测性、人工题集审核和真实模型效果仍待后续实施或授权。
