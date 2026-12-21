# A13 PostgreSQL 业务与 Agent 账本冷备恢复

本阶段为 A12 新增离线物理备份、校验和同机一次性恢复入口。正式 [run3](../evidence/airline-a13-postgres-backup-20261117-run3/report.json) **28项实际检查通过，43.780秒**；完整航空回归 **541项通过、0跳过，52.606秒**，包含新增38项边界测试，见[完整日志](../evidence/airline-a13-backup-restore-20261117/full-airline-tests.log)。

整个 PostgreSQL 集群与四份应用私有文件作为同一份快照保存；恢复保留原 workspace、actor、业务修订、累计预算、dispatch、queue generation、原始截止时间和 catalog 绑定，仅调整新端点及配置字节摘要。模型仍为本地 fixture，没有新增真实模型请求。

这是一套本地停机迁移与恢复演练，不能用于把已经继续使用的源实例回滚到旧预算。恢复之前必须保有原停机源目录并通过完整字节比对；源已推进、源缺失或校验不通过均拒绝。它还不是源盘丢失后的灾难恢复、在线备份、PITR、跨版本恢复或多机高可用。

## 1. 为什么选择物理备份

A11／A12 的 catalog 指纹包含 PostgreSQL OID、owner、ACL、约束与固定成员锁函数。`pg_dump` 后重建对象会改变 OID，需要另行设计受控迁移。A13 不重算或重新接受 catalog；完整物理副本保留系统目录及业务／账本对象身份。

PostgreSQL 的[文件系统备份说明](https://www.postgresql.org/docs/16/backup-file.html)要求这类普通文件复制在服务停止后执行，并备份整个集群。单独拷贝业务表、某个数据库目录或预算表不能得到有效的一致备份。本阶段包含 `pg_wal`、`pg_xact`、全局角色／口令校验值、序列及所有集群文件；不支持外置表空间或指向外部的 WAL symlink。[pg_controldata](https://www.postgresql.org/docs/16/app-pgcontroldata.html)用于确认控制信息和干净停机状态。

## 2. 文件与边界

| 文件 | 用途 |
|---|---|
| [airline_postgres_backup.py 模块](../src/support_workbench/airline_postgres_backup.py) | 私有文件／目录、停止校验、精确清单、冷备和一次性离线恢复 |
| [备份 CLI](../scripts/airline_postgres_backup.py) | `backup`、`verify`、`restore`，不启动数据库／API／Worker |
| [实际恢复回放](../scripts/airline_postgres_backup_replay.py) | 测试专用：全新 PG、真实生产 API／Worker、停机备份、恢复和故障检查 |
| [离线边界测试](../tests/test_airline_postgres_backup.py) | 临时文件、异常输入、碰撞保护、恢复中断与有限错误响应 |

原 A11 适配器、A12 状态／部署入口、SQLite 演示及固定 RAG／全文对照均不通过此入口自动迁移。私有状态仍沿用 A12 的路径协议 `runtime/airline-a12-*`；名称不是阶段能力标志。备份目录独立使用 `runtime/airline-a13-backup-*`。

备份目录包括：

```text
airline-a13-backup-NEW/           0700
  backup.json                   0600，完整文件清单、摘要和来源绑定
  pgdata/                       完整停止的 PGDATA，包括 WAL
  state/
    postgres-agent-state.json
    runtime-config.json
    credentials.json
    LICENSE.tau2-bench
```

API 的锁文件只在源实例中检查，不进入归档。归档中的应用文件严格为四份；没有 provision 配置。集群物理文件本身仍包含角色及口令校验值，runtime 配置和 token 也包含敏感信息，必须作为私有备份保存。本轮测试备份只放在自有 runtime 中，完成后删除；公开 evidence 只记录有限摘要和逐表指纹，不复制私有归档、配置或凭据。

目录要求本用户所有、0700，文件要求0600、单硬链接、普通文件。拒绝 symlink、FIFO、其他特殊文件、父路径 symlink、路径跳转和现有目标。上限为8192个文件／目录项、单文件128 MiB、PGDATA合计384 MiB；这是当前本地演练的输入限制，不是数据库容量设计。

## 3. 冷备步骤

先停止该新实例的 API 和所有 Worker，再用该实例的 `pg_ctl -m fast -w stop` 停止 PostgreSQL。工具不发现或停止旧服务，不接受一个“停写但仍运行”的数据库。

`backup` 持有本机 A13 操作锁及源 API 锁，确认：PG16、`pg_ctl status`明确未运行、无 `postmaster.pid`、控制状态为 `shut down`、runtime 配置 socket 与源 PGDATA 对应。然后对整个集群和四份私有文件建立清单，逐个复制并核对字节摘要，再次确认源目录未变化且依然干净停止。所有文件和目录同步后，最后写入 `backup.json` 并重新校验。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_postgres_backup.py backup \
  --pgdata runtime/airline-a12-db-NEW/data \
  --state runtime/airline-a12-app-NEW \
  --output runtime/airline-a13-backup-NEW

.venv-airline-agent/bin/python scripts/airline_postgres_backup.py verify \
  --backup runtime/airline-a13-backup-NEW
```

`verify` 只读归档，不连接数据库。它检查精确文件／目录集合、每份文件大小／SHA、应用身份和配置绑定、干净停机控制信息，以及本地运行源码、依赖锁和 PG 二进制摘要。备份后不能修改这些绑定源码再直接恢复；跨版本迁移需另行设计。

文件摘要用来发现损坏或混入，不是签名。拥有全部源目录及归档写权限的 OS 用户可以重写它们，因此不能称为防所有者篡改的审计系统。

## 4. 一次性恢复与源封存

恢复目标数据库根目录和应用目录必须是两个互不相同的新 A12 路径，并与源路径分离。工具只允许当前项目同机恢复；新数据库只使用独立私有 Unix socket，禁止 TCP。

```sh
.venv-airline-agent/bin/python scripts/airline_postgres_backup.py restore \
  --backup runtime/airline-a13-backup-NEW \
  --database-target runtime/airline-a12-restored-db-NEW \
  --state-target runtime/airline-a12-restored-app-NEW \
  --port 18214
```

恢复顺序：

1. 完整校验归档、兼容版本及原停机源目录；逐字节对比源和备份，任何源推进都拒绝。
2. 在 runtime 内持久创建 `.airline-a13-restore-<backup_id>.json`，独立于归档。重复使用同一个备份，包括复制到其他备份目录后再次恢复，均被正常入口拒绝。
3. 复制到目标 `data.pending`，暂不发布 PGDATA 或应用 ready marker。调整配置端点和 `config_sha256`；重写固定本地 PG 配置／HBA，移除旧自动配置覆盖，不改业务／账本行、不重算 catalog、不轮换身份或 token。
4. 再次确认源未推进，源 `data` 和应用目录分别改名为 `.retired-<backup_id>`，原路径只留下 `A13-RETIRED.json` 阻断标记。正常旧 PG 和 A12 应用入口无法再启动。
5. 发布目标 `data` 和应用 ready marker，返回 `restored_offline`。此时数据库和应用都未启动，`runtime_validation_pending=true`。

应保留恢复占用记录、封存目录和阻断标记，直到有独立的运维处置决定。失败后不自动删除占用记录、不自动退回源实例、不重试或重新 seed；部分目标留给检查。这样失败不会默默产生可运行的第二份队列。测试回放只在确认全部自有进程停止后清理它自己创建的测试资料。

源重新启用、删除占用记录、手动启动封存目录或将归档复制到另一台机器，均属于绕过本流程的 OS 所有者操作，不能声称被数据库权限沙箱阻止。本阶段没有跨机器预算权威或存储层 fencing。

## 5. 显式启动恢复实例

成功恢复后先显式启动新数据库，再启动原 A12 Worker／API；新进程只读恢复后的 runtime 配置。备份工具不需要 psycopg，但 A12 运行仍使用缓存驱动。

```sh
LD_LIBRARY_PATH=tools/airline-a11-postgres16/root/usr/lib/x86_64-linux-gnu \
  tools/airline-a11-postgres16/root/usr/lib/postgresql/16/bin/pg_ctl \
  -D runtime/airline-a12-restored-db-NEW/data \
  -l runtime/airline-a12-restored-db-NEW/postgres.log -w start

PYTHONPATH=src:tools/airline-a11-postgres16/python \
  .venv-airline-agent/bin/python scripts/airline_postgres_web.py worker \
  --state runtime/airline-a12-restored-app-NEW \
  --postgres --agent-fixture --policy-index --once

PYTHONPATH=src:tools/airline-a11-postgres16/python \
  .venv-airline-agent/bin/python scripts/airline_postgres_web.py api \
  --state runtime/airline-a12-restored-app-NEW --port 18215 \
  --postgres --agent-fixture --policy-index
```

上述 NEW 均为占位符；不能拿旧演示路径替换。不要传入任何 `PG*` 环境变量。新启动仍执行原 A12 的权限、固定来源、政策和 catalog 校验，未通过即拒绝，没有自动授予权限或修复 catalog 的入口。

## 6. 预算、停止与恢复含义

冷备不会暂停60秒 Agent 截止时间，停机耗时计入原 deadline。到期任务沿用原状态机终止，不获得新 run 预算；申请累计12次模型／18次工具及每run4／6上限保留。

| 恢复时账本事实 | 允许的行为 |
|---|---|
| 从未派发、原 lease 过期 | 可重新领取同一个 run；保留原 deadline／计数，generation 递增 |
| 模型或工具已有未完成预占 | 到期判为 unknown，保留占用次数，不重跑整图 |
| 未知工具派发，尝试同修订新 start key | 拒绝 `unresolved_tool_dispatch`；不能靠换幂等键绕过 |
| 已取消 | 保持取消，0派发记录不会自动执行 |
| 已交付方案 | 保留原方案和审计，不自动确认或办理 |

本轮模型／工具故障进程是在预占记录提交之后、实际调用之前硬退出，不能描述成“外部服务已执行后崩溃”；恢复策略仍按未知结果保守处理。零派发故障在本轮10秒真实DB租约到期后重新领取，原60秒deadline没有延长。

业务报价提交与队列反馈仍是两个事务；备份保存当时已提交的事实，不能消除“报价已存但反馈未知”的边界。A13也不提供图 checkpoint，不从某个节点恢复模型推理。多个 Worker 仍是队列消费者，不作为 Agent 决策质量或多 Agent 增强证据。

## 7. 回放、结果与工程覆盖

使用已缓存的 PG16.2、psycopg3.2.13 与固定框架环境执行：

```sh
.venv-airline-agent/bin/python scripts/airline_postgres_backup_replay.py \
  --output evidence/airline-a13-backup-NEW
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover \
  -s tests -p 'test_airline_*.py' -v
```

正式run3在新实例中全量导入500个profile、2000个reservation、9000个flight instance；移除外部初始化配置后使用原A12 API／Worker执行。先生成正常方案和补充修订的方案，验证申请累计预算，然后创建模型预占／工具预占／零派发三种真实硬退出、一个未领取任务及一个取消任务。

停库备份并在全新目录恢复后，首次claim前逐张比对**13张表、4个序列**的全部行／值指纹；业务、Agent及queue元数据全部相同。原运行权限重新校验通过，15条实际越权操作被拒绝；旧应用／旧PGDATA不能启动，重复恢复被拒绝。新Worker只恢复零派发任务，原run、原deadline保留，generation从1变2；从未领取的任务用generation1执行；模型和工具预占各保持一次未知占用，没有重放，同修订新start key仍被拒绝。全程新增4条经核对的未提交方案，没有确认或办理。

| 实际尝试 | 结果与处理 |
|---|---|
| [run1](../evidence/airline-a13-postgres-backup-20261117-run1/report.json) | 5项检查后测试脚本定位错误：PG多个目录含`PG_VERSION`，模糊查找产生歧义；改成归档内精确路径。尚未恢复，不能算成功。 |
| [run2](../evidence/airline-a13-postgres-backup-20261117-run2/report.json) | 7项检查后恢复被拒绝。代码检查发现共享runtime为0755、原私有写函数要求父目录0700的冲突；新增专用0600排他占用记录写入，不改变旧runtime权限，并补测试。此轮没有记录异常细码，保留其证据限制。 |
| [run3](../evidence/airline-a13-postgres-backup-20261117-run3/report.json) | 修复及独立审查后28项正式通过。执行源码[快照](../evidence/airline-a13-postgres-backup-20261117-run3/source-snapshot.json)与当前代码一致。 |

三轮源码、失败报告和清理结果分别保留，不合并成成功率。独立审查另收紧深层JSON的有限错误响应，以及归档状态严格四文件的规则；新增38项测试还覆盖symlink／hardlink／FIFO、错配／损坏／缺失、已有目标、API锁、源推进、恢复占用后的部分失败、重复副本、端点调整及CLI脱敏。

正式私有备份PGDATA为**75,137,511bytes（约71.66MiB），1342个文件**，另有四份应用文件和清单。从开始停止源应用到新runtime校验完成耗时**16.514秒**，包含本轮备份、负例检查和恢复准备，不是RTO保证或大数据量性能指标。源PG采样114次、目标50次，父进程和直接子进程RSS求和最大**104,914,944bytes（约100.05MiB）**，共享页可能重复计数；该值不含Python API／Worker及同时存在的全栈内存，也不代表磁盘峰值。

本轮没有下载或安装，继续使用缓存PG16.2／psycopg3.2.13。自有应用、两个先后运行的PG、私有备份、封存测试目录和本轮占用记录均已清理，18215端口已释放。共享runtime原权限及旧演示保留。源码保留核对、[独立复核](../evidence/airline-a13-backup-restore-20261117/independent-review.md)与回归记录在[阶段证据](../evidence/airline-a13-backup-restore-20261117/)中。fixture验收不产生模型质量分数，`human_pending`、`model_quality_score=null`继续保留。

| 六类工程要求 | A13新增及实际边界 |
|---|---|
| 并发 | 本机备份／恢复互斥、API锁、源封存；未实现所有者或跨机器 fencing |
| 存储 | 完整集群＋私有状态的精确冷备、逐表／序列恢复核对；没有源盘丢失恢复或PITR |
| 分布式 | API／Worker共享恢复后的PG；仍为单主机，没有多机故障切换 |
| 异常兜底 | 损坏、混入、源推进、重复恢复拒绝；中断留证，未知派发不重放 |
| 可观测性 | 安全CLI摘要、精确指纹、源码绑定、失败与成功尝试分别留证 |
| 权限沙箱 | 私有目录／文件、无外置链接、运行账号权限原样验证；归档未加密，没有OS出站沙箱 |

下一阶段应先明确图 checkpoint 的可恢复边界和交付价值，再决定是否推进；持久图状态不能覆盖未知外部派发的不重放规则。真实模型质量与人工标签核验仍需单独范围及新的调用预算。
