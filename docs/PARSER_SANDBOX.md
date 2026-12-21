# 资料解析隔离切片

后续更新：[持久导入、原件存储与版本生命周期](DURABLE_IMPORTS.md) 已完成后端切片及最终 23 项专项检查。新增的是独立可选 API/Worker 与本地对象适配，尚未接现有组合页面；以下“未实现导入队列/原件存储”描述保留为本解析切片交付时的历史状态。

2026-11-07。已实现 UTF-8 TXT/Markdown 的独立容器解析及宿主安全入库适配；专项 18/18、PostgreSQL 38/38、共享检索 21/21 通过。当前没有上传 HTTP 路由、资料管理页面或持久导入任务，不影响正在运行的 18182 服务。

## 输入、输出和存储边界

`parsing.parse_document(bytes, filename=...)` 接受 1–256,000 字节、最多 200 字符的 `.txt`/`.md` 显示名。拒绝路径分隔符、NUL/控制字符、空输入、未知格式。显示名从不成为宿主挂载路径；宿主仅把字节写入独立、随机、私有暂存目录中的固定文件名。目录权限 0700，挂载输入文件 0444。

`parser_payload.py` 只按 UTF-8（允许 BOM）解码为原样文本，不渲染 Markdown/HTML，不执行代码块，不展开 include，也不获取链接和图片。拒绝非法 UTF-8、空白正文及除 TAB/CR/LF 外的 ASCII 控制字符；PDF、压缩包、OCR 暂不支持。返回正文、原始字节摘要、解析版本 `utf8-literal-v1`、解析程序摘要及固定镜像摘要。资料仍标为 `untrusted_source_data`，不因此获得模型指令或工具权限。

`parse_and_ingest` 在启动解析前验证 editor 身份，记录工作区，结束该短事务后执行解析。入库通过新增的 `KnowledgeStore.ingest(expected_workspace=...)` 再次检查当前角色和原工作区；解析期间的撤权、降级、跨工作区调动均不能提交。此参数同时适用于 SQLite 和 PostgreSQL。原正文、全文索引、可见指针仍在同一事务提交，解析失败不替换旧版本；更换仅显示文件名不会新增同一资料版本。身份由可信宿主传入，该适配函数不自行接受客户端身份声明。

当前去重沿用 evidence 身份：工作区、source_key、软件版本、标题、正文摘要、来源元数据和切片版本。来源元数据含原件摘要、解析配置版本、程序及镜像摘要。不同 source_key/标题仍可产生独立记录，并未实现跨资料的原件物理去重。

本轮原件仅暂存，正常结束即清理；没有持久原件存储、原件下载或导入状态表。因此不能把此函数描述为完整资料生命周期，也不能把原件清理说成已有业务原件删除功能。

## 实际隔离与成本

运行使用官方 Python 镜像固定引用：

```text
python@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72
```

本轮从 `python:3.13-slim-bookworm` 拉取并记录该摘要；运行强制 `--pull=never`，镜像缺失时失败，不退回宿主解析。镜像记录大小 180,822,810 字节，约 172.4 MiB；这是镜像 Size，不是独占增量磁盘或内存峰值。无新 Python 包、端口、常驻解析服务或外部模型调用。镜像来自 [Docker 官方 Python 镜像](https://hub.docker.com/_/python)，运行参数含义参考 [Docker 容器运行文档](https://docs.docker.com/engine/containers/run/)；下表的生效情况由本地探针验证。

| 边界 | 已实施值与验证 |
|---|---|
| 文件系统 | 只读根；仅单次输入、解析程序、监督程序三个只读绑定挂载；未挂载项目目录、HOME、数据库、凭据或 Docker socket。实际 mount flags 和宿主 canary 不可见已检查。 |
| 身份与权限 | UID/GID 65534，cap-drop ALL，no-new-privileges；实测 CapEff=0、NoNewPrivs=1、Seccomp=2（Docker 默认过滤）。 |
| 网络 | network=none，无端口；子进程连接外部地址返回 ENETUNREACH，不访问外部资源。 |
| CPU | 整个容器 0.5 CPU；解析子进程 RLIMIT_CPU 2 秒，忙循环被终止。 |
| 内存 | cgroup 128 MiB、额外 swap=0；解析子进程地址空间 96 MiB。另用三个子进程实际验证聚合超限产生 oom_kill=1。 |
| 进程/文件 | cgroup PIDs=16，子进程最多 32 FD、core=0；fork 探针达到限额后拒绝新进程。 |
| 临时盘 | `/tmp` 8 MiB、noexec/nosuid/nodev；单文件 1 MiB。实际验证短写/超限写入和聚合 ENOSPC。日志驱动 none，不把解析输出写进 Docker 日志。 |
| 时间 | 容器 PID 1 监督进程给解析 5 秒墙钟，另有 7 秒 alarm；宿主 attach 最多等 15 秒，Docker 管理命令各最多 10 秒。后两者包含管理开销，不能把 5 秒说成整个调用总时限。 |
| 输出 | 监督进程与宿主两层各限制 stdout 1 MiB；stderr 丢弃，输出 schema/正文再校验；失败只返回稳定错误码，无原始异常正文。 |
| 并发与回收 | 本项目单机 flock 只准一个解析槽；忙则 `parser_busy`，无隐式队列/重试。清理检查随机名称及项目标签。宿主进程被杀时，正常工作的容器监督进程继续限时；下一次调用先拒绝仍运行的遗留任务，再清理已退出容器和暂存文件。 |

新增解析容器限额 128 MiB / 0.5 CPU；原计划组件预算合计由 2,944 MiB / 4 CPU 增至 3,072 MiB / 4.5 CPU，仍在项目 4 GiB 内存预留内。API/Agent Worker 的 RSS/cgroup 强制限额尚未因此实现；这也不是整机实测占用。结束复核可用内存约 9,442 MiB，镜像缓存保留，临时解析容器、输入和回归数据库/卷均已清理。

## 复现与证据

操作员可先仅解析，不入库：

```sh
cd /home/zry/workspace/Support-Workbench
python3 scripts/parse_document.py --filename guide.md < your-local-guide.md
```

输出是包含正文的 JSON，应作为资料数据处理。该 CLI 无任意代码参数、HTTP 监听或身份配置，不应直接放进查询 API 的同步请求处理线程。

使用全新证据目录运行测试：

```sh
python3 scripts/run_parser_probe.py evidence/parser-probe-NEW
.venv-onyx/bin/python scripts/run_postgres_probe.py evidence/postgres-parser-NEW --suite storage
sh scripts/run_knowledge_probe.sh evidence/knowledge-parser-NEW
```

| 执行 | 结果 | 证据 |
|---|---|---|
| 首轮解析 | 15/16，31.178 秒；限额测试错误地认为首次越界 write 必须抛错。Linux 实际允许短写到 1 MiB，未发生越界写入。 | [首轮日志](../evidence/parser-probe-first/tests.log)；失败记录保留。 |
| 修正并补测 | 18/18，37.979 秒；修正为检查实际字节数和第二次写入被拒，增加实际 cgroup OOM 与 tmpfs 总容量探针。 | [专项日志](../evidence/parser-probe-second/tests.log)、[结果及清理](../evidence/parser-probe-second/result.json)、[资源生效](../evidence/parser-probe-second/isolation.json)。 |
| PostgreSQL | 38/38，18.330 秒；原 36 项加解析期间权限变更/正常提交两项。解析函数在这两项中用替身，真实容器由专项独立验证；数据库重启及清理通过。 | [PG 日志](../evidence/postgres-parser-regression/tests.log)、[重启/清理](../evidence/postgres-parser-regression/result.json)。 |
| 共享检索 | 21/21，11.961 秒；实际检索权限和固定 RAG/原循环共享基础检索回归。 | [检索日志](../evidence/knowledge-parser-regression/tests.log)。 |

专项还包括非法路径/格式/编码、Markdown 外部资源与代码原样处理、内存/CPU/墙钟/输出洪泛、宿主 SIGKILL 后停止和回收、跨进程忙拒绝、最大输入、畸形解析结果拒绝、实际解析→原子索引→替换/撤回、跨域访问拒绝、解析期间权限撤销和不持有数据库锁。墙钟超时探针含容器管理共 5.834 秒；CPU 忙循环约 4.650 秒。它们是故障验证，不是负载性能或导入吞吐成绩。

## 仍需完成

- 解析器仅处理被动文本。Docker daemon、宿主操作员、固定解析/监督程序及内核均在信任边界内；容器加固不是任意不可信代码执行的安全证明。同 UID 的恶意代码能够干扰监督进程，当前没有开放执行此类代码的入口。内核/daemon 故障、SIGKILL 中断清理会留下待回收事实，不能宣称任何情况下都能立即清理。
- 槽位与回收是单机机制，没有持久导入任务、跨机器调度/租约、导入取消/进度 API 或失败对账。若 daemon 不可用则失败关闭，后续恢复后按标签回收，不自动重新解析或提交。
- 原件对象存储、不可变资料版本、内容寻址/去重、原件授权下载、撤回后的物理清理、PDF 提取仍待接入。下一切片先做持久导入任务和原件存储，再接资料管理入口并验证导入期间查询响应。
- 本轮不改变原 Agent 循环、模型/工具预算、固定 RAG 对照及真实模型授权边界。第一项目保持冻结，原 18182 PID 51795 未重启，无远程推送或发布。
