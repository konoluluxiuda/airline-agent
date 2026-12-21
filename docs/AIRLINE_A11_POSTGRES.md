# A11 PostgreSQL 存储与队列验证

本文保留 A11 后端验收时点。后续独立 PG 启动入口、角色分离及实际部署回放见 [A12 指南](AIRLINE_A12_POSTGRES_DEPLOYMENT.md)；本轮历史源码与数据不随后续实现改写。

本轮把航空工作台的预算账本和持久队列接入真实 PostgreSQL，并用原业务 Service、原 LangGraph 工具循环及本地模型替身验证。正式结果为 [run4 报告](../evidence/airline-a11-postgres-20261116-run4/report.json)：**45 项业务契约、16 项队列／图集成测试通过，0 跳过**，另外实际重启数据库，核对原 run、deadline、预算和未知派发保留。共 31.984 秒，新增真实模型调用 **0**。

完整航空回归 **441 项通过、0 跳过，52.597 秒**，包含新增 12 项适配器边界与 8 项探针边界，见 [最终回归日志](../evidence/airline-a11-postgres-20261116/full-airline-tests-final.log)。这与上面的真实 PG 专项按执行环境分别留证，不累加为业务成功率。

这是 PostgreSQL 适配和本机后端验收。既有 A9/A10 生产 CLI 仍使用 SQLite；本轮入口是独立测试探针，没有把旧演示迁移到 PostgreSQL，也没有交付 PG 图 checkpoint 或多机故障切换。A8 离线记录包及前序证据保持原样。

## 1. 新增内容与复用边界

| 文件 | 作用 |
|---|---|
| [airline_postgres.py](../src/support_workbench/airline_postgres.py) | `PostgresQueueStore`、PG Row／SQL 桥接、独立建表和结构验证、PG Controller 能力声明 |
| [airline_postgres_probe.py](../scripts/airline_postgres_probe.py) | 测试专用新集群、受限角色、真实测试与重启、采样及自有资源清理 |
| [test_business.py](../integration/airline_postgres/test_business.py) | 将现有 45 项业务契约放到真实 PG 事务；每项单独创建 schema |
| [test_queue.py](../integration/airline_postgres/test_queue.py) | 16 项 PG 队列、数据库时间、进程失联、权限和原图测试 |
| [test_airline_postgres.py](../tests/test_airline_postgres.py) | 不连接数据库的适配器入口、脱敏、未知提交与类型门禁测试 |
| [test_airline_postgres_probe.py](../tests/test_airline_postgres_probe.py) | 探针私有配置、部分启动失败、子进程和验收发现边界 |

业务使用原 `PostgresRepository`，本轮通过真实后端验证，无需修改它。队列继承 A9 `QueueStore` 的状态机，独立实现 PostgreSQL DDL、事务、数据库时钟和结构校验；继承原预算、取消、修订、租约 token／generation 和未知派发规则。原 `airline/`、A9 队列及 Worker 源码、原依赖锁均不改，前后摘要保存在阶段证据中。

Controller 继续使用原 `QueuedAgentController`／`run_once`：API 层只入队，Worker 调用实际 LangChain/LangGraph；每个模型及工具回调线程显式绑定领取信息。PG Controller 拒绝传入 SQLite／普通对象，并明确报告 `queue_backend=postgresql-schema-advisory-lock`，不凭类名宣称数据库已接通。

## 2. 事务与锁

运行、预算、dispatch、事件和队列位于同一个 PG schema。创建 run 与入队同事务；运行终态与队列终态同事务。运行时事务先取得 schema 级 `pg_advisory_xact_lock`，再检查 schema 结构，执行短记账操作，最后提交或回滚。

这是保守的**整个队列 schema 串行记账**方案；同 schema 的不同 workspace 也会相互等待。没有使用 `SKIP LOCKED`，没有测量吞吐优势或宣称细粒度并行。模型等待和整张图不持有这个事务锁；报价工具只在本地业务写入期间持有短 `effect_guard`。

队列锁使用独立命名空间。原业务 Repository 使用自己的 workspace advisory 锁，避免外层队列连接持锁、内层业务连接等待同一把锁的自锁问题。

即便业务和队列连接同一 PostgreSQL，它们仍是**两笔事务**。本轮专门构造“报价已提交，工具反馈未完成”的间隙：报价可按 ID 查询，运行进入 `unknown`，工具预算保留，不重跑整图；订单、余额和库存没有因此变更。这不是跨事务原子提交或 exactly-once 外部业务调用。

## 3. 时间、恢复和状态完整性

Agent 的 60 秒 deadline 与领取租约使用数据库 `clock_timestamp()`，在取得队列事务锁后读取。不能用固定于事务开始时刻的 `now()`：等锁期间租约可能已经过期。实际测试让 heartbeat 等锁超过 1 秒租约，释放锁后必须拒绝续期；另把宿主墙钟改为 1 秒，确认不能延长数据库租约。

业务报价的 `expires_at` 和原 Controller 的报价有效期检查仍沿用 `service.clock`。本轮只统一了队列／Agent 的时钟；尚未解决跨机器业务时钟偏差。

恢复规则沿用 A9：

| 失联时的已持久化事实 | 处理 |
|---|---|
| 零 dispatch，原 deadline 未到，领取未达 3 次 | 原 run 重新入队，新 token／generation；deadline 和累计预算不重置 |
| 有未完成预占 | `unknown`，预占仍计入预算，不自动调用模型或工具 |
| 所有派发已完成，但图未保存终态 | `failed`，没有图 checkpoint，不能重跑整个图 |
| 已取消、修订或到 deadline | 拒绝后续派发／交付；旧领取者不能恢复所有权 |
| 同申请同修订留有未知工具派发 | 新 start key 也不能绕过；显式新业务修订后才可继续，累计预算保留 |

创建新账本必须显式 `create=True` 且 schema 不存在；存在时拒绝覆盖。默认重开和运行时访问不创建／修复 schema。PG DDL 使用 identity、BIGINT 和 DOUBLE PRECISION，独立于 SQLite 的 AUTOINCREMENT／PRAGMA。

结构验证核对三张版本表和实际 catalog 指纹，覆盖列、约束、索引、触发器、序列配置、权限等，并绑定对象 OID。删索引、缺 schema、对象重建等不能被当作新预算账本。它用于发现结构漂移，不防御能同时改表和元数据的数据库所有者，也不是防篡改审计系统。

## 4. 实际执行证据

正式证据：[run4 源码摘要](../evidence/airline-a11-postgres-20261116-run4/source-snapshot.json)、[业务日志](../evidence/airline-a11-postgres-20261116-run4/test_business.py.log)、[队列日志](../evidence/airline-a11-postgres-20261116-run4/test_queue.py.log)。运行前归档所执行源码，运行后重新核对全部摘要，`sources_unchanged_during_execution=true`。

45 项业务契约覆盖权限、明确确认与 operator 提交、报价有效期、版本比较、幂等重放、故障回滚、提交结果查询、并发同 key 及最后余座争抢。这些测试会在本轮新数据库内创建、确认和提交**模拟订单**；与原演示状态和真实航司系统无关。

16 项队列／图测试覆盖：

- 幂等入队、容量失败时四类记录整体回滚、FIFO、workspace／owner 隔离。
- 两个独立 spawn 消费者在各自完成数据库准备后同时争抢，只有一个领取；使用 10 秒租约避免把合法到期重领误判为重复。
- 新子进程在领取后，或已提交 model／tool 预占后实际 `os._exit(17)`；按真实 1 秒租约等候后回收。预占发生在调用前，不把它写成外部模型／工具已执行。
- 旧 generation 无法 reserve、complete、finish、进入报价 guard 或终止新领取；过期 heartbeat 无法复活租约。
- 等锁后的数据库时间、宿主时钟偏差、跨修订累计模型／工具预算、取消后的迟到反馈丢弃。
- 未知工具禁止同修订重新启动；完成派发后无终态不重图；缺 schema／索引不自动修复。
- 数据库应用角色不能读服务器文件或创建超级角色；FastAPI TestClient 进程内 HTTP 的未认证、viewer 写入、跨 owner 和撤权门禁。本轮未启动 PG 模式 API 监听端口。
- 原图的政策 BM25→航班→报价反馈链：**4 次模型替身、4 次工具（含宿主订单准备）**；补差 4200 美分，方案未确认／未提交，七类受保护实体不变，只新增 `proposal_created` 审计。
- 两个事务间报价提交但反馈丢失的未知结果处理。

套件结束后，探针另执行真实 PostgreSQL 停止／启动，重开 PG store，确认原 run、deadline 和预占仍在；只回收零派发任务，未知工具不重放。重启本身已经消耗租约时间，run4 重启后额外等候为 **0.053 秒**，不能将它描述成额外等待了完整 1 秒。

首次尝试和失败均保留，不累计为独立成功样本：

| 记录 | 结果及用途 |
|---|---|
| [business-first](../evidence/airline-a11-postgres-20261116-business-first/report.json) | 先单独验证原 PG 业务适配器，45 项通过 |
| [run1](../evidence/airline-a11-postgres-20261116-run1/report.json) | 45 项业务通过，队列 15／16；撤权测试误期待 `failed`，原合同实际为 `cancelled`，修正测试 |
| [run2](../evidence/airline-a11-postgres-20261116-run2/report.json) | 45＋16 项通过；重启探针未重定向新 postmaster 日志，管道不关闭导致等待超时；自有集群已确认停机并删除 |
| [run3](../evidence/airline-a11-postgres-20261116-run3/report.json) | 45＋16 项及数据库重启通过；保留该版成功记录 |
| [run4](../evidence/airline-a11-postgres-20261116-run4/report.json) | 补上仅清理本次成功创建目录的门禁后，45＋16 项及重启全部重跑通过；正式代码与自有状态清理均核验 |

这批事实仍来自公开模拟源及既有契约；模型仍为 fixture。没有独立人工业务评分、模型质量分数或 RAG 优于全文的实验结论。固定 RAG／全文对照保留。

## 5. 本地资源与复现

本机 Docker 的 WSL 集成和 Windows 侧 Linux engine 均不可用，系统无 PG server。使用项目新目录 `tools/airline-a11-postgres16/` 下载并解包三个 Ubuntu noble/main **16.2-1ubuntu4** 软件包；未系统安装、未启动系统服务。旧 apt 索引指向 16.13 的首次下载返回 404，随后固定可获取的 16.2 包，版本和摘要见 [资源记录](../evidence/airline-a11-postgres-20261116/resource-preflight.json) 与 [包清单](../tools/airline-a11-postgres16/packages.json)。这些程序只用于本次隔离测试，不是生产数据库发行方案。

psycopg／psycopg-binary **3.2.13** 从第二项目 `.venv-onyx` 的静态包复制到该目录的 `python/`，与 CPython 3.13 航空环境一起运行；不修改两个既有 venv，也不读取其应用配置。[驱动复制摘要](../evidence/airline-a11-postgres-20261116/driver-copy-manifest.json) 可核对实际文件。

探针每次严格创建 `runtime/airline-a11-随机值`，目录 0700；SCRAM 新口令只保存在新私有文件／进程内，不进入证据。PG 禁止 TCP，仅在新私有 Unix socket 目录使用标识 18211。应用角色无 superuser／createdb／createrole 权限。数据库配置为 16 连接、32 MiB shared_buffers、2 MiB work_mem、关闭 JIT，保留 fsync 和 synchronous_commit。

run4 的数据库父进程及直接子进程按 100ms 采样，最大 **100,831,232 bytes，约 96.16 MiB RSS 求和，8 个进程**。共享页可能重复计入，不等于 PSS、容器配额或整机峰值。下载包、解包程序及驱动静态文件约 **71.41 MiB**，供后续本机复现保留；每次数据库状态在完成后删除。没有新增 OS／容器资源沙箱，没有用这个短测试外推生产并发成本。

本工作区的程序与驱动准备完成后：

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_postgres_probe.py \
  --output evidence/airline-a11-postgres-NEW

PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover \
  -s tests -p 'test_airline_*.py' -v
```

输出目录必须全新。探针不下载程序、不扫描旧数据库配置、不读取模型 key、不配置真实模型。它会新建并销毁自己拥有的 PG 集群，运行继承业务契约，消耗本机 CPU／磁盘约几十秒。测试进程独立 session，超时或退出时清理同组子进程；启动中断时也核对自有 postmaster，只有确认停止后才删除状态。无法确认停机时报告失败并保留状态，不把未知状态写成已清理。

当前程序目录、既有固定框架和驱动是本机准备资源；没有交付从空白机器自动下载安装的一键包。生产 API／Worker PG 配置、角色的迁移权限与运行权限拆分、备份恢复和部署说明仍需下一阶段实现。

## 6. 六类工程的增量

| 要求 | A11 实证与剩余范围 |
|---|---|
| 并发 | PG 上真实双进程单次领取、原业务库存竞争；账本仍 schema 级串行，无吞吐测试 |
| 存储 | 实际 PG 事务、CAS／幂等／回滚、schema 指纹、重启保留；未做迁移／备份演练 |
| 分布式 | 多个本机客户端共享 PG；没有跨机器、网络分区、复制切换或 PG graph checkpoint |
| 异常兜底 | 真硬退出、未知派发不重放、旧领取隔离、重启及报价反馈间隙；不承诺任意阻塞调用可强制取消 |
| 可观测性 | 原事件／计数、安全能力声明、源码绑定、实际测试日志和本地 RSS 采样；没有集中告警平台 |
| 权限沙箱 | 原业务实时身份门禁、PG 非超级用户角色、私有 socket／新凭据；尚未新增航空进程的 OS 出站沙箱 |

下一步适合把已通过验证的 PG 适配接入独立 API／Worker 启动配置，并用新状态重复部署回放。图 checkpoint 继续作为单独设计任务：未知模型／工具结果仍不能因有 checkpoint 就自动重放。
