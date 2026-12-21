# PostgreSQL 事务存储切片

后续进展：已追加 [持久任务与两个 Worker](DURABLE_TASKS.md) 及 `002_tasks.sql`，原 001 迁移未改。本文保留存储阶段的实现与检查记录；其“下一步”中的队列后端已实现，持续组合入口和页面接入仍待完成。

2026-11-07。独立 PostgreSQL 业务适配已实现并完成替身验证，原 SQLite 演示保留。现有 API、原 Onyx 循环、草稿与审核流程可注入 `PostgresWorkflow`；本次没有切换正在运行的 18180 服务，没有搬移或读取其业务数据。

## 实现与一致性边界

`src/support_workbench/postgres.py` 提供数据库连接、资料库、预算账本和业务适配；业务规则继续使用原 `Workflow` / `Ledger`，没有再实现一套 Agent 循环。`migrations/001_postgres.sql` 显式建表，事务内保存迁移版本与 SHA256；重复迁移只核验，已有历史与文件不匹配则拒绝。上游参考源码未修改。

业务数据包括成员/角色、不可变证据与可见指针、支持请求/消息/修订、run、派发/回执、草稿、人工确认、内部工单、事件和私有原生运行快照。新增外键、预算范围约束、每请求单个 running run 的部分唯一索引、草稿编号与确认幂等键唯一约束。时间戳使用 double precision，避免 PostgreSQL 单精度 real 损失秒级精度。模型步骤仍由固定原 runtime 执行。

并发策略采用**工作区级短事务串行化**。普通事务先持有共享身份锁，再根据可信成员/宿主范围取得工作区事务锁；成员撤销/调换工作区取得独占身份锁。这样确认、预算预占、修订、资料切换/撤回不会在同一工作区交错越过检查。锁在事务结束时释放，模型和工具实际执行在事务外；不同工作区能独立推进。哈希锁键包含 schema 和工作区，不用用户输入 SQL。全局身份写入会等待其他工作区的短事务，这是保守迁移取舍，尚非高吞吐方案。[PostgreSQL 事务锁机制](https://www.postgresql.org/docs/17/explicit-locking.html#ADVISORY-LOCKS)用于实现该边界；正确性仍以本项目检查为准。

同库的交付检查复用账本事务和连接，同时核对运行、成员、版本与证据可见性；不能在已持工作区锁时另开连接再抢同一把锁。新建的适配对象只要配置指向同一数据库/schema，也按同库处理。旧的独立 SQLite 检索实验仍可使用两个文件，其结果不代表跨库原子交付；持久业务始终使用同库。

连接每次操作显式开启和结束事务，无自动事务/业务重试。连接超时 3 秒、锁超时 2 秒、单语句及空闲事务超时 5 秒。锁竞争/数据库不可用返回脱敏 503；提交结果可能不明时不重发，保留已有派发预算，后续只读查询事实。审计快照写入失败也会释放进程内运行句柄；可能缺少该次审计快照，但不能重新生成业务结果。事务生命周期参考 [Psycopg 文档](https://www.psycopg.org/psycopg3/docs/basic/transactions.html)，实际驱动固定为 3.2.13。

## 检索与固定对照

PostgreSQL 使用生成的 `tsvector`、GIN 索引和 `plainto_tsquery('simple', ...)`，保留工作区、精确版本、可见指针过滤及稳定 ID 排序。文档内容、来源摘要和证据 ID 算法沿用现有资料库。切换可见版本和新增文档/索引在同一事务完成；撤回后回读、交付和确认都再次检查可见性。

这与 SQLite FTS5 的分词并不完全等价，不宣称迁移后中文检索质量不变，也未做向量或混合检索。实现参考 [PostgreSQL 全文检索控制](https://www.postgresql.org/docs/17/textsearch-controls.html)；报告中使用独立的 `postgres-simple-fts-and-stable-id-v1` 标记。

同一 PostgreSQL 资料、版本、身份和替身策略下，固定 RAG 为模型/工具 1/1，Agent 为 3/2，引用一致，见 `evidence/postgres-contract-release/postgres-shared-comparison.json`。这是共享资料、工具反馈及预算接线验证，**不是模型质量或 Agent 收益成绩**。十条开发题的资料缺口和人工待审状态未改变。

## 实际验证

| 记录 | 范围与结果 |
|---|---|
| `postgres-contract-first/` | 原 22 项业务契约 + 9 项 PostgreSQL 检查，共 31/31；数据库重启检查通过。强制移除容器后残留 UID 999 的 sticky socket 文件，最终清理失败，进程退出 1。原 `passed` 字段当时未包含清理，不作为整体成功；补充说明见 `cleanup-followup.json`，残留已清理。 |
| `postgres-contract-final/` | 修复为优先正常停库、必要时仅对本次 socket 挂载恢复属主；补固定对照、数据库不可用和锁等待检查，34/34。重启及容器/卷/临时目录清理通过。 |
| `postgres-contract-release/` | 增加同库不同适配对象和审计写入失败两项，最终 36/36；重启与清理通过。包含先前 34 项，不累加为不同测试数量。 |
| `workflow-probe-postgres-release/` | 共享业务规则改动后，SQLite 22/22。前次同轮回归记录在 `workflow-probe-postgres-regression/`，保留。 |
| `knowledge-probe-postgres-regression/` | SQLite 检索与固定/Agent 对照回归 21/21。 |

覆盖真实 HTTP TestClient 与原循环替身流程、跨身份/版本拒绝、引用撤回、旧修订/旧尝试结果拒绝、累计预算、确认与编辑竞争、进程异常退出后未知回执保留。另有八个独立进程争抢预算（只允许四次）、八进程同键确认（一张工单）、工单/确认/事件事务回滚、其他工作区不被阻塞、成员撤销等待当前交付事务、约束兜底、迁移历史校验、锁等待有界、连接不可用不泄密/不触发模型、审计失败不重发。

独立数据库重启后验证工单、草稿摘要、检索调用计数和未知模型派发记录仍在，刷新没有自动续跑。测试客户端处于独立禁网 namespace，数据库也为 network=none，通过项目私有目录中的 Unix socket 通信；无主机端口映射。数据库使用已有固定 PostgreSQL 17.11 镜像，512 MiB / 1 CPU / 128 PID 限额；使用全新的专用卷、随机凭据和非 superuser/createdb/createrole 业务角色。凭据文件权限 600，父目录 700。测试结束删除容器、专用卷及临时凭据目录。未复用第一项目任何实例、卷、凭据或端口。

`sampled_stats` 是重启验证后一次采样，不能当作测试峰值或完整系统容量。没有浏览器改动，本轮没有重跑历史 9 项浏览器成绩。业务异常测试保留原 runtime stderr 中的合成错误文本；全链路日志脱敏仍是待办，不能据安全业务事件推断所有日志已脱敏。

## 复现与下一步

依赖记录为 `evidence/postgres-requirements.lock`；新增包只有 `psycopg` / `psycopg-binary` 3.2.13，独立环境约 473 MiB。复现命令：

```sh
cd /home/zry/workspace/Support-Workbench
.venv-onyx/bin/python scripts/run_postgres_probe.py evidence/postgres-contract-NEW
```

要求 Docker 可用、固定镜像已存在、可用内存至少 4 GiB，以及输出目录不存在。脚本不会拉镜像；失败也尝试清理，清理结果单独落盘。该命令是完整可重现的存储探针，结束后不留下常驻 PostgreSQL。

本轮交付的是新库适配和验证，不是旧 SQLite 数据搬迁工具或长期数据库运维方案。当前 CLI/UI 默认仍是 SQLite，持续 PostgreSQL 启动入口留待任务/Worker 组合完成后接入。专用业务角色拥有本项目库/schema；工作区隔离由宿主执行，未部署 RLS，不能把工作区锁称作权限边界。尚无连接池、细粒度同工作区锁、备份恢复演练、对象存储、持久任务队列或多机容错。

下一步在此事务边界加入持久任务创建/领取、attempt 与 lease/owner 版本，两个 Worker 独立进程接管可安全重试的任务。未知是否已发出的模型调用继续禁止自动重放。Worker 数量不作为 Agent 完成证据，真实模型调用仍需另行授权。
