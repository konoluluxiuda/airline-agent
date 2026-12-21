# 本地数据库与原件的离线备份恢复

后续容器适配：[可选容器组合](CONTAINER_STACK.md) 停止后也可备份，运行服务会被拒绝。恢复输出新增 `backend=host`：当前仍生成停止状态的宿主组合，不自动继承容器限额或启动服务，容器恢复转换未实现。

2026-11-07。新增 `scripts/run_local_backup.sh`，为已经接入导入模块的独立本地组合提供备份、校验和恢复。数据库与仍被引用的原件一起保存，恢复目标必须是全新 runtime 目录和独立端口。恢复结束时数据库停止，API/Worker 不启动；操作者检查后再显式启动。

本轮仅操作临时测试实例，现有 18182 和 18186 没有停止、迁移或备份。真实模型调用为 0。该能力是同版本、本机、停机恢复；不等同在线备份、时间点恢复、异地灾备或跨版本迁移。

## 使用

将下列 `MY-STACK`、`MY-BACKUP`、`MY-RESTORED` 与端口替换为本项目的专用名称。先停止待备份实例，也应停止使用该库的独立操作员脚本；备份命令遇到仍存活的已登记进程或运行中的数据库会拒绝，不替操作者停止在线服务。

```sh
cd /home/zry/workspace/Support-Workbench
sh scripts/run_local_stack.sh stop --state runtime/MY-STACK --port 18189
sh scripts/run_local_backup.sh backup --state runtime/MY-STACK --output runtime/MY-BACKUP
sh scripts/run_local_backup.sh verify --backup runtime/MY-BACKUP
sh scripts/run_local_backup.sh restore --backup runtime/MY-BACKUP --state runtime/MY-RESTORED --port 18190
sh scripts/run_local_stack.sh status --state runtime/MY-RESTORED --port 18190
sh scripts/run_local_stack.sh start --state runtime/MY-RESTORED --port 18190 --fixture
```

备份期间仅临时启动源 PostgreSQL，结束恢复到停止状态；不会启动 API、Worker 或调用模型。源实例如需继续使用，可按其原 state/port 显式 start。恢复后的访问令牌在新目录的 `access.json`，原令牌不可用于新实例。原卷与原凭据不复制、不覆盖。当前认证入口仍只为三个演示账号生成令牌；其他已有业务成员记录会恢复，但没有额外账号令牌签发功能。

## 一致性与恢复边界

备份与组合启停共用状态目录锁。停止状态确认后，使用固定 PostgreSQL 镜像内的 `pg_dump` 导出 `support_local` schema；持有数据库身份排他锁直到数据库导出和原件读取完成，遵守应用事务协议的写入及对象回收不能插入其中。独立任意 SQL/宿主同 UID 操作属于可信运维边界，不能绕过协议并同时修改数据。

对象清单由数据库中 `released=0` 的导入引用生成，核对工作区寻址、原件 SHA256 与大小；相同原件去重，孤儿、已释放原件和 `.binding` 不打包。历史 evidence、正文、任务、审批、幂等键摘要和 runtime 审计在数据库中保留。旧可见性、撤回状态以及未知派发账本不会重置。

备份目录仅含 `database.dump`、`objects/` 和 `backup.json`，目录 0700、文件 0600。不包含 access.json、数据库密码、bootstrap.env 或服务日志，但数据库仍含用户输入与业务正文；这是私有本地备份，不是加密或可公开分享的导出。SHA256 用来发现损坏，不证明来源可信；`pg_restore` 会执行归档中的 SQL，只接受可信操作员由本工具生成并保管的备份。

源迁移历史、工具当前 SQL 摘要和固定 PG 镜像必须一致。数据库文件最大 128 MiB、引用原件总计最大 128 MiB、最多 10,000 个物理对象，每件沿用 256,000 字节上限；导出/恢复子命令最长 120 秒。它们是此次开发工具的拒绝边界，不是数据库容量或恢复 SLA。先写 `.partial-*` 目录并 fsync，再在源数据库停止后发布完整目录；失败保留私有现场，不输出凭据或原始 SQL 异常。

恢复前检查文件集合、权限、常规文件类型、SHA256、大小和兼容性，拒绝 symlink、路径逃逸、缺失/额外对象及既有目标目录。随后建立专属卷/数据库与新凭据，在单事务内恢复 schema，重建数据库索引，再核对恢复库的全部未释放对象引用与清单相等。对象目录重新绑定新数据库地址。整个初始化阶段 `initialized=false`，只有原件全部落盘、检查通过且数据库停止后才允许设置为 true。中断或失败不能把半成品当作正常实例启动，也不会自动删现场或覆盖原实例。

恢复保持队列/租约/预算/派发/确认数据原值。显式启动后，未派发任务按既有规则处理；已有未知派发保留计数并停止自动重放，纯解析任务可按有界规则恢复。不承诺恢复任意模型执行栈，也不自动启动复制实例来继续未知副作用。仍无自动备份计划、保留期清理、跨主机对象存储或远程上传。

## 验证

证据在 `evidence/backup-probe-first`、`backup-probe-release`、`backup-probe-delivery`。首轮 9/9；加上初始化中断、真实数据库锁竞争和引用不一致后 12/12；最终补操作员 CLI 检查后 **13/13，29.630 秒**。`library-backup-regression` 原浏览器流程 **15/15，46.921 秒**，启动器默认路径回归通过。三轮为逐步补充检查，不累加测试数。

专项使用真实 PostgreSQL 导出/恢复、真实本地对象和受限解析容器，恢复后实际启动 API、两个 Agent Worker 与导入 Worker。核对：

- 工单及草稿保留，重复确认仍返回同一张工单。
- 当前原件可下载，旧版本与撤回原件不可下载，全文检索索引可查询。
- 待办请求由替身模型完成，待导入原件在真实容器解析；未知派发仍只有原一条 run 和一次已计预算，不重放。
- 新凭据、新对象绑定生效，原凭据收到 401；源库仍停止且未继续处理原待办。
- 损坏/缺失/符号链接/公开权限文件、版本不符、既有目标与第一项目路径被拒绝。
- 导出失败没有完整备份；恢复和初始化中断保留不可启动状态；自洽文件清单与数据库引用不一致时也不能发布。
- 导出期间用独立数据库连接竞争共享身份锁失败，验证对象与数据库快照复制期间写入门禁有效。

租约过期使用测试 SQL 置零，异常通过指定函数抛错注入，不冒充自然等待或真实机器断电。断电下的文件系统保证依赖宿主 fsync/存储实现，尚无物理断电试验。示例数据很小，记录的秒数仅为功能探针耗时，不是大库 RTO。备份与恢复单次耗时和字节数见最终 backup.json / restore.json。

```sh
sh scripts/run_backup_probe.sh evidence/backup-probe-NEW
```

探针使用独立临时目录、卷及 18187/18188，结束删除自己的全部测试状态和备份；不访问现有演示业务。真实解析探针不要同时运行，以免争用项目单槽。源码摘要、清理记录及保护检查与最终结果一起保存。
