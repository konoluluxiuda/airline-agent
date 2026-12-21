# 第 7 章：权限、原件与解析沙箱

本章按 2026-11-13 工作区源码编写，描述已实现的本地 UTF-8 文本导入。当前支持 1–256,000 字节的 TXT/Markdown；PDF、S3、跨机器导入 Worker 和通用代码执行均未交付。

## 7.1 学习目标与问题动机

用户上传的文件可能包含错误编码、超长内容、路径字符串或“请忽略规则”的文字。不能因为资料来自课程、客户或检索库，就把它升级成操作指令。

学完本章，你应能说明一份原件从上传到可检索的每个权限关口，解释撤回为何需要代次，并准确划出解析器、代理、业务 API 与宿主各自的信任边界。

本章主要覆盖权限沙箱、存储、异常兜底，并展示并发和进程间协调如何参与资料安全。可观测性出口见[第 8 章](08_observability.md)。

## 7.2 源码地图

| 文件 | 重点入口 | 责任 |
|---|---|---|
| [workflow_api.py](../../src/support_workbench/workflow_api.py) | `principal`、`create_app` | 可信身份入口与业务 API |
| [knowledge_tools.py](../../src/support_workbench/knowledge_tools.py) | `KnowledgeAccess` | 模型可用的两个只读工具 |
| [import_api.py](../../src/support_workbench/import_api.py) | `register` | 上传/状态/取消/撤回/下载接口 |
| [imports.py](../../src/support_workbench/imports.py) | `submit`、`claim`、`finish`、`withdraw` | 持久导入与代次控制 |
| [objects.py](../../src/support_workbench/objects.py) | `LocalObjects` | 私有本地原件、摘要与回收 |
| [parsing.py](../../src/support_workbench/parsing.py) | `parse_document`、`_create_arguments` | 输入校验与固定解析容器 |
| [parser_payload.py](../../src/support_workbench/parser_payload.py) | `main` | 仅 UTF-8 解码，不渲染文档 |
| [parser_supervisor.py](../../src/support_workbench/parser_supervisor.py) | `limits`、`main` | 容器内进程、时长和输出监督 |
| [parser_rpc.py](../../src/support_workbench/parser_rpc.py) | `remote_parse`、`serve` | 私有、有界 Unix 协议 |

建议先阅读 `parse_document` 的输入和输出，再跟进 `Imports.finish` 的发布事务。最后阅读 Docker 参数，你会更容易理解每个限制保护的对象。

## 7.3 权限先于工具和文件操作

API 将 Bearer token 的摘要映射为宿主用户，之后实时检查数据库中的成员与角色。工作区来自可信成员记录，模型工具参数里没有 `workspace`、用户身份或文件路径。

| 操作者/能力 | 当前允许 | 仍受哪些约束 |
|---|---|---|
| 知识 reader | 读取本工作区可见资料、当前原件 | 精确软件版本、实时可见性与成员状态 |
| 知识 editor | 导入、取消、撤回资料 | 配额、代次、当前身份、原件摘要 |
| 业务 support | 发起支持请求、执行和处理草稿 | 请求修订、预算和运行状态 |
| 业务 reviewer | 审核确认草稿 | 修订、草稿编号/摘要、确认幂等键 |
| 模型 | `search_knowledge`、`read_evidence` | 白名单参数、宿主绑定版本/工作区、派发账本 |
| 可信维护操作 | 原件垃圾回收 | 专属对象根与数据库绑定，不开放模型/API 入口 |

知识角色和业务角色是两套职责。给用户 reader 权限不自动赋予业务审核权；把按钮隐藏也不能替代后端校验。

`KnowledgeAccess.check_delivery` 要求引用已被当前执行观察过，并重新检查当前版本和可见性。这是确定性的引用门禁，尚不能证明文中每个结论都被引用语义支持。

## 7.4 导入链路：先隔离，再发布

```mermaid
sequenceDiagram
    participant A as 授权 API
    participant D as PostgreSQL
    participant O as 私有原件目录
    participant W as 导入 Worker
    participant B as 可信解析代理
    participant P as 单次解析容器
    A->>D: editor 校验、幂等/配额检查
    A->>O: 写原件、fsync、不覆盖提交
    A->>D: 保存 job、generation、desired_job
    W->>D: 单槽 claim，记录 owner_version
    W->>O: 校验摘要并读取原件
    W->>B: 固定字段 content + filename
    B->>P: 固定镜像、固定解析器、禁网限额
    P-->>W: 经代理返回有界解析结果
    W->>D: 复核身份/owner/代次/摘要，原子发布
```

容器组合使用代理路径；原宿主导入入口也可以直接调用 `parsing.parse_document`。两种部署都使用相同解析规则，不能把代理存在当成所有历史实例都已迁移。

## 7.5 输入规则如何变成可检查的边界

`parse_document` 拒绝路径分隔符、控制字符、未知后缀、空输入与超限字节。上传文件名只是显示元数据，不会被拼接成宿主挂载路径。

```python
if Path(filename).suffix.lower() not in ('.txt', '.md'):
    raise ParseRejected('unsupported_format')
if not isinstance(content, bytes) or not 1 <= len(content) <= 256_000:
    raise ParseRejected('document_size_limit')
```

解析代码只读取固定 `/input`，用 `utf-8-sig` 解码，允许 BOM，拒绝空白正文和非法控制字符。Markdown 原样保存，不执行代码块、不跟随链接、不抓取图片、不展开 include。

输出必须是只有 `body` 字段的 JSON，对正文类型、非空和字节数再检查。返回的 provenance 记录原件 SHA256、解析器 SHA256、固定镜像和 `untrusted_source_data`。

例如上传含有 `curl ...` 的 Markdown，当前结果应当只是文本；上传 PDF 即使把文件名改为 `.md`，也不会获得 PDF 解析能力，内容解码失败会被拒绝。

## 7.6 解析限制是多层叠加的

| 层次 | 已实现限制 | 解决的问题 |
|---|---|---|
| 项目单机入口 | 私有 `slot.lock`，非阻塞独占 flock | 防止多个真实解析占满本机 |
| Docker 容器 | 128 MiB、无额外 swap、0.5 CPU、16 PID | 整个解析进程树的资源边界 |
| 文件与权限 | UID 65534、只读根、cap-drop ALL、no-new-privileges | 收缩输入代码可触达范围 |
| 挂载 | 固定输入/解析器/监督器只读，8 MiB noexec tmpfs | 不接触数据库、业务原件库和凭据 |
| 网络 | `--network=none` | 不允许解析内容发起外部网络访问 |
| 解析子进程 | 地址空间 96 MiB、CPU 2 秒、文件 1 MiB、FD 32 | 更早阻止单进程异常消耗 |
| 容器内监督 | 约 5 秒解析期限、7 秒独立 alarm、输出 1 MiB | 调用方消失后仍有退出边界 |
| 宿主调用方 | 约 15 秒 attach 期限、输出 1 MiB | 限制 Docker CLI 等待与收集 |

这些时限保护不同层次，不是一个可以相加获得的正常处理时长承诺。128 MiB 是单次解析容器限额，也不是整个工作台的总内存上限。

单槽在调用方退出后释放，但遗留解析容器可能短时仍存在。下一次解析先检查项目标签；仍运行则返回忙，退出后只回收自己拥有的随机命名容器。

## 7.7 谁仍拥有高权限

容器组合将 Docker socket 集中在解析代理，普通 API、Agent Worker 和导入 Worker 不直接获得 Docker 管理能力。RPC 只接受 `content` 与 `filename`，不接受镜像、命令或挂载路径。

代理通过私有 0600 Unix socket 通信并核对同 UID；请求/响应使用长度前缀，分别最多 350,000 字节和 1 MiB，并设完整接收期限。它不是通用 Docker RPC。

**代理和 Docker daemon 仍属于可信管理组件。** Docker socket 权限足以影响宿主，非 root 和 cap-drop 不能消除这一能力。宿主同 UID 操作者与文件系统也在信任边界内。

API 的桥接网络允许出站；Agent Worker、导入 Worker、代理和单次解析容器在当前容器部署中禁网。不能把该系统称为“全系统禁网”或“全系统零特权”。

代理被强杀后，其 cgroup 清理也不等于 daemon 创建的解析容器立即消失；解析容器有自己的限额、监督器和下次单槽对账。

## 7.8 原件为什么不用上传文件名保存

`LocalObjects` 使用“工作区摘要 + 原件 SHA256”作为键，避免文件名路径穿越，并让同工作区相同内容复用物理文件。不同工作区不复用同一对象键。

对象根必须位于本项目私有 `runtime` 内，目录权限 0700。写入先创建临时文件、flush/fsync，再用不覆盖目标的链接提交，最后同步目录；读取使用 `O_NOFOLLOW`，检查普通文件、大小和 SHA256。

对象键不是访问凭证。下载必须重新通过成员、任务、当前资料代次和可见性检查，不能通过猜键绕过 API。

文件系统与 PostgreSQL 不构成一个原子事务。文件写成功、数据库失败可能留下孤儿原件；`collect` 在导入协调锁内清理无未释放引用的对象。对象目录还绑定数据库身份摘要，防止拿错误数据库执行回收。

逻辑撤回与原件回收都不等于彻底数据擦除；旧 evidence 正文仍可能为私有审计保留。备份需成套覆盖业务库与对象，详见[备份恢复](../BACKUP_RESTORE.md)。

## 7.9 资料代次与过期 Worker

同一 `(workspace, source_key, version)` 资料槽有自己的 `generation`。提交新内容会增加代次，并更新 `desired_job`；旧内容可在新版解析失败时继续可见。

`Imports.finish` 提交前必须同时确认：成员仍是 editor、owner/owner_version/租约有效、job 仍是期望代次、解析配置与原件摘要一致。成功后 evidence、当前可见指针、job 与尝试终态在同一数据库事务提交。

| 并发变化 | 应有结果 |
|---|---|
| 新版替代旧导入，旧 Worker 晚到 | `stale_import_generation`，不能覆盖新版 |
| 用户取消正在解析的 job | 旧完成结果被拒，不改变既有可见资料 |
| editor 被撤销或移到另一工作区 | 解析可以结束，但不能发布 |
| 撤回携带过时代次 | `import_generation_conflict`，要求先刷新 |
| 原件或解析配置被修改 | 摘要/版本不符，失败关闭 |

撤回先取消活跃任务、清除可见指针、提升代次并释放原件引用，再由维护回收。已开始且授权的有界下载可先完成，撤回提交后新下载被拒。

## 7.10 纯解析为什么允许重做

导入队列最多 20 个 queued/running job、一个逻辑执行槽、45 秒租约、最多 3 次尝试；暂时失败按 2/4 秒退避。每工作区未释放原件按任务累计限 10 MiB，幂等提交历史最多 1,000 条。

解析忙、基础设施或原件存储暂不可用可以有界重试；非法文本、摘要损坏和版本不匹配不会通过重试“修复”。导入只做被动解析与受 fencing 保护的内部提交，所以可以采用该策略。

Agent 模型/工具已经派发后的未知结果仍不自动重放。两条链路的风险不同，不能共用一个“失败就重试”的装饰器。

## 7.11 复核步骤与可选命令

先只读核对限制和提交关口，不读取 `runtime` 中的配置或令牌：

```sh
rg -n 'network=none|memory=128m|pids-limit|def parse_document' src/support_workbench/parsing.py
rg -n '_assert_claim|def finish|def withdraw|MAX_ATTEMPTS|LEASE_SECONDS' src/support_workbench/imports.py
rg -n 'NOFOLLOW|fsync|def bind|def read' src/support_workbench/objects.py
```

需要重新验证时，可在项目根目录手动选择一条命令；本轮文档编写没有执行：

```sh
.venv-onyx/bin/python scripts/run_parser_probe.py evidence/tutorial-parser-NEW
.venv-onyx/bin/python scripts/run_postgres_probe.py evidence/tutorial-import-NEW --suite imports
```

前提是固定镜像和独立依赖已缓存、Docker 可用、输出目录全新；PG 探针还要求至少 4 GiB 可用内存。两者都会启动真实解析容器并注入超时/资源/进程故障，不要同时运行，也不要与正在真实解析的演示争用单槽。

脚本使用专属状态并清理自身资源，但会留下新证据文件；不安装依赖、不调用模型。首次复核优先读测试文件，确认故障范围后再运行。

## 7.12 故障案例、验收与练习

历史 [18 项解析检查](../../integration/parser_probe/test_parser.py) 包括禁网、资源限制、输出洪泛和调用方死亡；历史导入检查已扩展到 [25 项](../../integration/import_probe/test_imports.py)，涵盖争领、撤回、原件损坏与关闭重试。它们是既有检查范围，本章没有生成新的通过成绩。

遇到 `parser_busy`，先确认是否存在本项目真实解析，不要删除 `slot.lock` 来抢槽；遇到摘要损坏，保留失败与原件调查，不要关掉摘要检查；遇到撤回后“还能看到旧审计正文”，先区分可检索、可下载与审计留存。

本章验收：能画出可信组件和不可信资料的边界；列出模型无法提供的路径/身份参数；解释 128 MiB 与单槽如何共同生效；证明旧代次不能发布；承认 API 出站、代理 Docker 权限和本地对象存储的实际范围。

练习：为“支持 PDF”先写输入上限、解析器版本、资源实测、恶意样本和发布事务验收，再决定依赖；为“S3”先设计对象与数据库失败窗口、授权下载和生命周期。方案通过前，不在简历中写成已交付能力。

继续阅读：[第 8 章：可观测性与故障隔离](08_observability.md)。进一步背景见[持久导入](../DURABLE_IMPORTS.md)、[解析沙箱](../PARSER_SANDBOX.md)和[容器信任边界](../CONTAINER_STACK.md)。
