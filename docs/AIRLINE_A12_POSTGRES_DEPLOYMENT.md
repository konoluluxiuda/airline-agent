# A12 PostgreSQL API／Worker 独立部署

本文保留A12时点的部署与限制。后续已完成[A13同机冷备恢复演练](AIRLINE_A13_BACKUP_RESTORE.md)，其结果与边界单独留证。

本轮新增 PostgreSQL 专用 `init`、API 和 Worker 入口，使用完整公开模拟种子、受限运行账号和原 LangChain/LangGraph 工具循环。正式 [run3 回放](../evidence/airline-a12-postgres-deployment-20261117-run3/report.json) **24 项检查通过，28.653 秒**；两个 Worker 各处理 2 个并行批次任务，另完成 API／数据库重启、撤权与进程故障验证。模型全部为本地 fixture，新增真实模型调用 **0**。

完整航空回归 **503 项通过、0 跳过，50.121 秒**，包含新增 20 项状态、14 项 CLI、17 项故障辅助及 11 项回放边界测试，见 [完整日志](../evidence/airline-a12-postgres-deployment-20261117/full-airline-tests.log)。不同阶段／后端测试分别留证，不累加为模型或业务成功率。

原 SQLite 入口、A11 适配器、固定 RAG／全文对照和 A8 查看包保留。本轮没有把已有演示迁移到 PG，也没有保留后台测试服务；成功回放的自有进程、私有状态和监听端口均已清理。

## 1. 新入口与文件

| 文件 | 职责 |
|---|---|
| [airline_postgres_state.py](../src/support_workbench/airline_postgres_state.py) | 新私有状态、显式配置、初始化角色与运行角色分离、完整种子、目录／catalog 绑定、只验证的业务 Repository |
| [airline_postgres_web.py](../scripts/airline_postgres_web.py) | `init`／`api`／`worker --once或--loop`，只启用 fixture 和政策索引 |
| [airline_postgres_replay.py](../scripts/airline_postgres_replay.py) | 测试专用：独立新 PG、真实生产 CLI 子进程、loopback HTTP、双 Worker、故障和清理 |
| [airline_postgres_fault_worker.py](../scripts/airline_postgres_fault_worker.py) | 测试专用：领取／预占后硬退出、进入实际 fixture 回调后等待 |

四组新增离线边界测试分别验证 [状态](../tests/test_airline_postgres_state.py)、[CLI](../tests/test_airline_postgres_web.py)、[故障辅助脚本](../tests/test_airline_postgres_fault_worker.py) 和 [回放探针](../tests/test_airline_postgres_replay.py)。它们使用临时文件和必要的 Mock，不作为真实 PG 验收；真实后端和进程证据单独保存在 run3。

业务、Agent 与 RAG 继续复用原 Service／图／BM25。`PostgresQueueStore` 和 `PostgresQueuedAgentController` 使用 A11 已验证版本；API 只入队，独立 Worker 执行图，模型反馈重新进入下一轮决策。两个 Worker 是队列消费者，不作为多 Agent 增强或模型质量证据。

## 2. 初始化与运行权限分开

初始化需要两个不同账号的私有配置。两者必须指向同一个新数据库，角色不能相同：

| 身份 | 使用时间和权限 |
|---|---|
| Bootstrap | 由测试资源准备器创建新集群、两个角色和数据库；不进入 API／Worker 配置 |
| Provision | 仅 `init --provision-config` 使用；拥有新业务／队列 schema，导入种子、分配权限与写入初始 catalog 绑定 |
| Runtime app | API／Worker 只使用此账号；无 superuser、createdb、createrole、replication、bypassrls、角色继承、数据库 CREATE／TEMP 或 schema CREATE 权限 |

运行账号对普通业务／队列表仅有 SELECT／INSERT／UPDATE，对成员表、业务迁移表及队列三张版本表仅有 SELECT；序列仅 USAGE／SELECT。没有 DELETE、TRUNCATE、REFERENCES 或 TRIGGER 权限。数据库账号是宿主身份，旅客／operator 的当前业务权限仍由 Service 检查，不等于数据库为每位旅客建立独立角色或 RLS。

运行时 `RuntimePostgresRepository.initialize()` 只检查业务 catalog 和迁移摘要，没有建表、迁移或 seed 路径。缺表、权限变化或结构不匹配直接拒绝；API／Worker 不会自动刷新 catalog、重建预算或借用初始化账号。

### 成员表只读权限与行锁

原业务写事务用 `SELECT ... FOR UPDATE` 读取成员，以便权限检查与并发撤权串行。PostgreSQL 的这类查询还要求 UPDATE 权限，参见 [PG 16 SELECT 文档](https://www.postgresql.org/docs/16/sql-select.html)。

本轮没有向 app 开放修改成员字段。Provision 创建一个固定 SQL 函数 `airline_member_for_update(TEXT,TEXT)`：仅按 workspace／actor 返回 role、owner_id、active 并锁住该行。它由 schema owner 持有，以 SECURITY DEFINER 执行；表名完全限定，`search_path=pg_catalog`，PUBLIC EXECUTE 撤销，只向 app 授予 EXECUTE；app 也没有 TEMP 权限。函数不拼接动态 SQL，不授予成员写入或其他 owner 操作。相关取舍遵循 [PG 16 SECURITY DEFINER 文档](https://www.postgresql.org/docs/16/sql-createfunction.html)。

新 Repository 只把原来那一条精确的成员锁查询映射到此函数，其余 SQL 仍使用原 executor。函数的 body／owner／ACL／配置进入业务 catalog 指纹。真实回放同时验证 app 不能 UPDATE 成员或 ALTER 此函数，并观察 setup 的并发撤权确实在数据库中等待 app 持有的行锁，直到 app 提交。

## 3. 私有状态与配置协议

应用状态必须是本项目 `runtime/airline-a12-*` 下的新目录，0700；文件为 0600，防 symlink、hardlink、覆盖和父路径跳转。拒绝旧 A1／A9／A11 状态及部分初始化的自动重用。

Runtime 配置严格包含以下四个字段，示例值需替换为本次新数据库和账号：

```json
{
  "format_version": 1,
  "dsn": "host=/home/zry/workspace/Support-Workbench/runtime/airline-a12-db-NEW/socket port=18212 dbname=airline_a12_demo user=airline_runtime_demo password='NEW_RUNTIME_SECRET'",
  "business_schema": "airline_a12_demo_new",
  "queue_schema": "airline_q_a12_demo_new"
}
```

Provision 配置严格为 `format_version` 和 `dsn`，同 endpoint／dbname，使用不同 provision user 和新口令。DSN 只接受显式 host／port／dbname／user／非空 password 五字段，不接受 URI、多 host、service、passfile、options 或默认连接。host 仅为 `127.0.0.1` 或本项目新 A12 私有 socket 目录；不连接远程数据库。进程存在任何 `PG*` 环境设置时拒绝启动，避免读其他实例的 libpq 配置。

初始化过程：固定源 SHA／许可证验证→严格创建新私有目录→严格创建两个新 schema→全量 seed→按白名单授予 app 权限→以 owner 身份绑定最终 catalog→以 app 身份实际重开并验证两库→最后写 ready marker。任何失败均保留隔离的部分状态，不自动补建或覆盖。

应用目录只包含 runtime 配置、credentials、许可证和 `postgres-agent-state.json`，不复制 provision 配置或它的路径。marker 绑定 runtime 配置字节、随机 instance／workspace、两个 schema 的 catalog、固定框架和政策版本。凭据只在该实例本地读取，不打印到 CLI 或回放报告。

`load_state` 验证配置、身份元数据、来源、结构、运行权限和政策；它不要求数据库成员仍保持最初 active／role／owner 值。撤权后的 Worker 仍应能启动，然后由实时业务门禁取消或拒绝该旅客任务。

## 4. 操作方式

已有缓存 PG 程序和固定航空环境时，直接执行实际部署回放：

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_postgres_replay.py \
  --output evidence/airline-a12-deployment-NEW
```

输出目录必须全新，API 固定 127.0.0.1:18213；PG 仅使用新私有 Unix socket，标识 18212，不监听 TCP。回放结束清理集群和应用状态。脚本不下载、不安装系统服务、不读取旧实例或模型 key。

持续运行一个新实例时，先在独立本地 PG 集群准备数据库及两个账号：provision 可以是数据库 owner；runtime 无特权／角色 membership。数据库应撤销 PUBLIC 的 CREATE／TEMP／CONNECT，向 runtime 单独授予 CONNECT，public schema 撤销 PUBLIC CREATE；本阶段不提供自动操作已有 PG 服务的命令。把两份新配置保存在同属本用户、无组／其他用户写权限的目录内，文件 0600。

以下命令使用本工作区复制的静态 psycopg 驱动，不修改旧 venv：

```sh
PYTHONPATH=src:tools/airline-a11-postgres16/python \
  .venv-airline-agent/bin/python scripts/airline_postgres_web.py init \
  --postgres --agent-fixture --policy-index \
  --state runtime/airline-a12-demo-NEW \
  --config /absolute/private/runtime.json \
  --provision-config /absolute/private/provision.json

PYTHONPATH=src:tools/airline-a11-postgres16/python \
  .venv-airline-agent/bin/python scripts/airline_postgres_web.py api \
  --postgres --agent-fixture --policy-index \
  --state runtime/airline-a12-demo-NEW --port 18213

PYTHONPATH=src:tools/airline-a11-postgres16/python \
  .venv-airline-agent/bin/python scripts/airline_postgres_web.py worker \
  --postgres --agent-fixture --policy-index \
  --state runtime/airline-a12-demo-NEW --loop --worker-id worker-1
```

第二个终端／进程可用 `worker-2`。`--once` 只输出一行任务摘要；`--loop` 在启动验证完成、首次领取前输出 `worker-ready`。API／Worker 禁止传入外部 `--config` 或 `--provision-config`，只读显式 state 内的 runtime 配置。API 还持有该实例独立文件锁，防止同实例重复启动；所有监听限定 loopback。

原页面和 API 复用，本轮实际验证 HTTP／CLI，没有新增浏览器验收。没有交付从空白机器自动下载安装的发行包。旧演示不使用这些新账号、schema 或端口。

## 5. 实际回放与证据边界

正式 [run3 源码摘要](../evidence/airline-a12-postgres-deployment-20261117-run3/source-snapshot.json) 与逐份 `executed-source/` 归档绑定所执行版本，运行后重新核对摘要一致。24 项检查包括：

- 全量 500 profile、2000 reservation、9000 flight instance、5 member、1 policy；无 SQLite 数据文件。
- 重复 init 拒绝且保护数据；删除外部 app／provision 配置后才启动 API 和所有 Worker。
- 15 条实际权限拒绝：CREATE schema／table／TEMP、ALTER／DROP／TRUNCATE、DELETE、版本表／成员修改、ALTER 函数、SET ROLE provision、读取服务器文件；另核对窄函数 ACL 与真实撤权等待锁。
- 真实未认证／错误 token、viewer 写入、跨 owner 申请与 run 读取拒绝；API 只排队，预算仍为 0／0。
- API 重启保留原 queued run 和 deadline；PG 真实重启后，仍存活的 API 可继续读取，Worker 按原 run 处理。
- 两个真实生产 Worker 先 ready 后入队，批次 4 个任务各只领取一次；run3 两个进程各处理 2 个，不宣称公平调度保证。
- 实际图使用每次工具反馈完成政策→航班→报价链：4 次模型替身／4 次工具含准备，补差 4200 美分，报价等待确认；补问后新修订、新 run 与申请累计预算保留。
- queued 取消不派发；撤权后新 Worker 成功启动、任务 0 次模型／0 次工具取消，接口拒绝交付。
- 测试辅助进程真实 `os._exit(17)`：领取后退出，或 model／tool 预占提交后退出。预占后尚未调用 provider／tool，不能把这两个用例描述为真实外部调用后崩溃。
- 进入实际 fixture 回调后取消并释放迟到结果；另一个进入回调的进程 SIGKILL，租约到期并重启 PG 后保留 unknown，不重跑整图。
- 七类受保护实体、members、operations 与初始摘要相同；新增 7 条唯一 `proposal_created` 审计逐项绑定已核对 quote／request／revision，无确认或办理审计。
- 最后只对本轮新测试 DB 删除 queue schema；新 Worker 拒绝启动，没有自动重建预算账本。

实际租约均为 2 秒，run3 从观察点到到期的等待分别为 2.019、1.956、1.985 秒；已进入 fixture 后被杀的进程等待 1.458 秒。辅助进程启动／心跳与观察本身会消耗时间，不能把剩余等待误写成完整租约长度。

| 尝试 | 结果 |
|---|---|
| [run1](../evidence/airline-a12-postgres-deployment-20261117-run1/report.json) | 探针在配置复制驱动前过早 import psycopg，0 项检查失败退出；未启动数据库，修复 import 顺序 |
| [run2](../evidence/airline-a12-postgres-deployment-20261117-run2/report.json) | 22 项完整部署检查通过，保留早期成功代码与记录 |
| [run3](../evidence/airline-a12-postgres-deployment-20261117-run3/report.json) | 补充端口探测 SO_REUSEADDR、窄函数权限和实际并发撤权锁证据后，24 项正式通过 |

三个输出目录独立，失败／旧成功均不覆盖，不累加成模型成功率。本轮没有真实模型质量、独立人工标签或 RAG 优于全文的结论；既有 `human_pending` 标签和 `model_quality_score=null` 保留。

## 6. 资源、异常与剩余范围

回放复用 A11 项目本地解包的 PG 16.2 和 psycopg 3.2.13，没有新增下载。新 PG 为 20 连接、32 MiB shared_buffers、2 MiB work_mem、关闭 JIT，fsync／synchronous_commit 开启。run3 采样 260 次，PG 父进程及直接子进程 RSS 求和最大 **107,642,880 bytes，约 102.66 MiB**；共享页可能重复计入，且不包含 Python API／Worker，不是整栈峰值、PSS 或资源配额。

21 个自有应用子进程均已停止，两类私有目录删除，API 端口已释放。清理逐项尝试，即使某个子进程停止失败也继续清理其他子进程和 PG；只删除已明确属于本次且确认应用停止的目录。无法确认时报告失败并保留状态。所有错误输出为固定文案，不复制 stderr、DSN、token 或工具原文。

| 工程要求 | 本轮新增与限制 |
|---|---|
| 并发 | 实际 PG 双 Worker 与成员行锁／并发撤权；账本仍 schema 级短事务锁，无吞吐提升数据 |
| 存储 | 完整新 PG 业务与预算账本、权限／catalog 绑定、API／DB 重启；尚无备份恢复演练 |
| 分布式 | API／Worker 独立进程共享 PG；未跨机器、未测网络分区或复制故障切换 |
| 异常兜底 | 硬退出、过期领取、未知派发不重放、取消迟到结果、缺 ledger 不修复；未承诺任意外部请求可强制中断 |
| 可观测性 | 原事件与计数、安全 readiness／任务摘要、源码归档、实际回放与 RSS；无集中监控告警 |
| 权限沙箱 | 运行账号限制、初始化账号隔离、成员锁函数、私有目录／socket与实时业务授权；尚无航空 OS 出站沙箱 |

业务报价和队列反馈仍是两个事务，未知结果不能因共用 PG 就安全重放。队列 lease／Agent deadline 使用 DB 时间，业务报价有效期仍用宿主 Service 时钟。没有持久图 checkpoint。

Catalog 指纹包含对象 OID、owner 和 ACL；正常重启保持有效，迁移、授权变化和备份还原到新对象后需要独立受控处理，运行入口不会自动认可变化。后续适合先做业务库／预算账本及状态文件的一致备份恢复演练，再单独设计 checkpoint；未知 dispatch 的不重放约束继续保留。
