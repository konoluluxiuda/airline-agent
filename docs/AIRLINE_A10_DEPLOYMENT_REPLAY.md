# A10：真实 CLI、API 与两个独立 Worker 的本机联调

日期：2026-11-16。最终第二轮实际部署回放通过 34 项检查，耗时 25.646 秒；结果与操作边界见文末。检查数不是独立业务样本数或模型成功率。

A10 在一个全新 A9 实例中，实际执行初始化 CLI、回环 HTTP API 和两个独立 Worker CLI 进程。它补充 A9 的 mock bootstrap 测试，验证这些组件实际连接后能否入队、跨 API 重启保留任务、运行图并隔离取消/修订/越权结果。

模型仍为明确的本地 fixture；政策检索使用真实固定 BM25 索引；业务库来自校验过的公开模拟数据。此轮没有真实 provider、航司接口或真实付款。

## 与前一阶段的区别

| 范围 | A9 已有证据 | A10 本轮实际核验 |
| --- | --- | --- |
| CLI 初始化与 API 启动边界 | bootstrap 多数使用 mock，无端口监听与全量 seed | 新目录实际全量 seed、正常 CLI 启动 API |
| 独立 Worker | 存储 spawn 竞争与单独真实图测试 | 两个正常 Worker CLI 进程与 API 联调 |
| API 重启 | 入队与存储重开测试 | 无 Worker 时入队，API 退出后重新启动并查询同一 run |
| 硬退出后租约回收 | 真 `os._exit(17)`，超时用虚拟时钟推进 11 秒 | 独立故障进程真硬退出，真实短租约与真实等待 |
| 模型迟到结果 | 离线图边界测试 | 测试专用阻塞 fixture 配合真实 HTTP 取消与结果查询 |

表中的 A10 项已在本轮实际回放报告中核对。A9 的 [20 项队列测试与 13 项 bootstrap 测试](AIRLINE_A9_QUEUE.md) 继续保留，A10 不改写旧证据。

## 运行结构与文件职责

```mermaid
flowchart LR
    U[旅客 Bearer 身份] --> API[正常 API CLI 进程]
    API --> Q[(本实例队列与 Agent DB)]
    W1[正常 Worker CLI 进程 1] --> Q
    W2[正常 Worker CLI 进程 2] --> Q
    W1 --> G[既有 LangChain / LangGraph 图]
    W2 --> G
    G --> R[固定 BM25 政策索引]
    G --> S[受限工具与租约报价栅栏]
    S --> B[(本实例业务 SQLite DB)]
```

主要入口：

- [正常 A9 CLI](../scripts/airline_queue_web.py)：`init`、`api`、`worker` 三个子命令。
- [队列存储](../src/support_workbench/airline_queue.py)：持久入队、排他领取、心跳、回收和 epoch 栅栏。
- [Worker 运行层](../src/support_workbench/airline_queue_runtime.py)：跨图线程传递租约，复用原有预算与交付门禁。
- [航空 HTTP API](../src/support_workbench/airline/api.py)：部署映射的 Bearer 身份、业务及 Agent 路由。
- [本轮回放脚本](../scripts/airline_queue_replay.py)：准备本轮新实例、管理自有子进程并收集联调证据。
- [故障专用 Worker](../scripts/airline_queue_fault_worker.py)：仅用于显式故障注入的领取后硬退出或阻塞 fixture，不是生产启动入口。

正常 CLI 不提供故障注入开关。回放调用的硬退出/阻塞模型包装器只用于本轮可控故障验收，不能将它们写成正常部署组件或真实模型行为。

## 自动回放的复现入口

如需重跑完整部署验收，应选择新输出目录；回放器会自行生成 `runtime/airline-a9-a10-UUID`，无需向它传入旧状态路径：

```bash
.venv-airline-agent/bin/python scripts/airline_queue_replay.py \
  --output evidence/airline-a10-deployment-NEW-UNIQUE --port 18210 \
  --agent-fixture --fault-injection
```

两个显式开关分别确认使用本地替身和测试故障进程。回放使用正常 CLI 负责初始化、API 和正常 Worker；只在故障场景调用专用 helper。它为子进程构造受限环境，不继承 provider key 或其他项目配置。

该命令会真实启动自己的本机 API/Worker 并写入新模拟状态，和 A8 的纯离线静态记录查看命令不同。下文分步命令用于解释正常部署路径，不需要与自动回放同时执行，否则会争用端口或制造不同实例。

## 运行前先确定隔离范围

以下命令是人工复现说明，本文本身不执行它们。每次复现都必须使用未存在的新状态名和新输出名，不能重用本轮已归档的报告目录。

| 对象 | 新实例示例 | 要求 |
| --- | --- | --- |
| 状态目录 | `runtime/airline-a9-a10-NEW-UNIQUE` | 本项目 runtime 的直接子目录；必须不存在 |
| 新回放输出 | `evidence/airline-a10-deployment-NEW-UNIQUE` | 必须不存在；不覆盖归档报告 |
| 回环 API | `127.0.0.1:18210` | 显式端口；端口空闲才能启动 |
| 两个 Worker | `a10-worker-1`、`a10-worker-2` | 同一新实例，不同进程标签 |

`NEW-UNIQUE` 需要换成此次复现的独立名称。正常 CLI 拒绝旧 A3/A5 等实例前缀、路径穿越及保留的第一项目/旧航空端口。若指定端口已被占用，应停止本次准备并明确核对占用者，不能终止未知进程。

上述人工实例名适用于正常 CLI。故障 helper 另外要求 `airline-a9-a10-` 后为合法 UUID；自动回放器会生成符合要求的名字。人工操作应先准备好终端再启动申请：原 60 秒 deadline 包含排队与 API 重启，超时不能通过换 Worker 延长。

本轮阶段汇总位置为 [evidence/airline-a10-deployment-20261116/report.json](../evidence/airline-a10-deployment-20261116/report.json)，其目录同时保留 readiness 测试日志。正式部署结果为 [run2/report.json](../evidence/airline-a10-deployment-20261116-run2/report.json)，[run1/report.json](../evidence/airline-a10-deployment-20261116-run1/report.json) 保留首轮成功记录及其旧版本脚本摘要。两轮使用各自全新状态和输出目录；下一次复现也不能复用这些目录。

## 第一步：实际初始化新实例

```bash
.venv-airline-agent/bin/python scripts/airline_queue_web.py init \
  --state runtime/airline-a9-a10-NEW-UNIQUE \
  --sqlite-reference --agent-fixture --policy-index
```

初始化读取固定公开模拟源及 capture 摘要，创建本实例业务 DB、专用队列 DB、私有身份文件、许可证和最后写入的 A9 marker。只有该步骤创建新的队列账本。

已存在或部分初始化的状态目录不会被覆盖。正常启动如果发现 marker 或队列 DB 丢失，必须拒绝；不能为解决启动错误而新建空账本清除原调用预算。

本轮实际全量 seed 与正常加载已核对：500 个 profile、2000 个 reservation、9000 个 flight instance、5 个 member 和 1 个 policy。这与 A9 bootstrap 测试中的轻量合成目录不同。

## 第二步：只启动 API，先不启动 Worker

```bash
.venv-airline-agent/bin/python scripts/airline_queue_web.py api \
  --state runtime/airline-a9-a10-NEW-UNIQUE \
  --sqlite-reference --agent-fixture --policy-index --port 18210
```

正常 API 只接受回环访问，同实例 API 有独占本地锁。能力接口应声明 `mode=fixture`、`execution_mode=durable-queue`、`api_dispatches_graph=false`；公开能力信息不提供旅客身份或业务正文。

业务请求需使用本次新实例部署生成的 Bearer 身份。请求体不接受自报 role/user 来提升权限。文档和公开报告不写入实际令牌；回放只能读取它自己刚创建的新实例身份文件，不能读取旧演示或真实模型实例的凭据。

使用本人订单创建申请后，显式启动一个 run：

```text
POST /requests
{"reservation_id":"本人订单ID","text":"本次明确的改签需求"}

POST /requests/申请ID/agent-runs
{"revision":1,"start_key":"a10-new-start-key"}
```

这些 JSON 是请求形状示例，`本人订单ID` 等需替换为新实例受权数据。目标日期、航班、舱位和本人已登记的模拟付款方式必须来自明确需求及受权订单反馈，不能从隐藏测试答案填入运行输入。

无 Worker 时，目标事实是 run 已持久保存、`queue.state=queued`，模型和工具尚未派发。`running` 是原 run 生命周期状态，不表示 API 已经执行图。

## 第三步：重启 API 并确认同一任务仍在

仅停止自己启动的 API 进程，然后用相同命令、相同新实例重新启动。此时仍不启动 Worker。

通过以下只读接口核对原 run ID、申请 revision、原 deadline、队列状态及零派发；不要以新 `start_key` 代替查询：

```text
GET /agent-runs/原runID
GET /requests/申请ID/agent-runs/current
```

如启动响应未确认，`current` 用于找回当前 revision 最新 run。同 key 的启动恢复必须返回原任务，不能产生第二个队列项。API 重启不调用会全局终止其他 Worker 的旧 `recover` 方法。

## 第四步：启动两个正常 Worker CLI

为对齐实际回放，先用一个正常单次 Worker 消化第三步留下的排队任务：

```bash
.venv-airline-agent/bin/python scripts/airline_queue_web.py worker \
  --state runtime/airline-a9-a10-NEW-UNIQUE \
  --sqlite-reference --agent-fixture --policy-index \
  --worker-id a10-restart-worker --once
```

确认该任务已结束、队列为空后，再启动两个循环 Worker，等双方就绪后创建新的并发任务。启动校验要求业务数据库处于稳定快照；不能让第一个 Worker 已开始写报价时，再把第二个的启动校验失败当作租约竞争结果。

在两个独立终端运行，状态路径与 API 相同：

```bash
.venv-airline-agent/bin/python scripts/airline_queue_web.py worker \
  --state runtime/airline-a9-a10-NEW-UNIQUE \
  --sqlite-reference --agent-fixture --policy-index \
  --worker-id a10-worker-1 --loop --lease-seconds 10 --poll-seconds 1
```

```bash
.venv-airline-agent/bin/python scripts/airline_queue_web.py worker \
  --state runtime/airline-a9-a10-NEW-UNIQUE \
  --sqlite-reference --agent-fixture --policy-index \
  --worker-id a10-worker-2 --loop --lease-seconds 10 --poll-seconds 1
```

两个进程竞争队列领取，只有当前 token/generation 对应的 owner 能派发、完成及终结该 run。每个 CLI Worker 顺序处理一个任务；心跳用独立短事务维持租约，模型等待期间不持有队列写事务。

### 等待明确就绪信号

循环 Worker 在完成 bootstrap 与信号处理注册之后、第一次领取任务之前，刷新输出一次：

```json
{"status":"worker-ready","provider_calls":0,"execution_mode":"langchain-langgraph-rag-fixture-durable-queue"}
```

回放应分别等两个进程的此信号，不能仅通过固定 sleep 猜测 bootstrap 已完成。就绪只证明该进程已到领取边界，不代表已经领取任务、生成报价或通过业务验收。

该记录固定只有三项，不含 actor、token、需求正文或租约。仅 `--loop` 输出一次；`--once` 保持原有单条任务/idle JSON，不增加 ready 行。bootstrap 失败不能输出 ready。

这项 A10 CLI 可观测性变更已有 [4 项 readiness 离线测试](../evidence/airline-a10-deployment-20261116/readiness-tests.log) 通过。测试组合复用轻量 bootstrap 装配 helper，没有重复执行其原 13 项；服务与 Worker 回调仍为 mock，不代替下面的实际部署回放。

正常方案场景已实际运行：真实图收到受权订单准备反馈，fixture 选择政策检索、航班查询和报价工具，实际工具反馈再次进入决策，最后交付待审核方案。回放核对整单差额为 `4200` 分，即 `42.00` 模拟美元；该固定订单对应 2 人，每人 `159.00 → 180.00`、整单 `318.00 → 360.00`，票价单位以宿主报价为准。

此过程只准备报价。本轮不据此调用旅客确认或 operator 提交；需要独立核对订单、库存、付款账本及 receipt 没有发生办理变化。政策引文既不是确认 token，也不是付款/办理授权。

报价仍是业务写入：它会创建 quote、更新所属申请并新增 `proposal_created` 审计，不能将“未办理”写成“业务数据库完全无变化”。本轮应分别核对：

- `reservation/profile/flight/confirmation/receipt/ledger/policy` 七类受保护实体，以及 members、operations 保持不变。
- request 与 quote 的变化与本轮明确创建、补充和成功报价对应。
- 旧 audit 记录完整保留；新增 audit 只允许与已核 quote/request/revision 一一对应的唯一 `proposal_created`，不能出现确认或办理审计。

## 第五步：核对取消、修订与越权

| 场景 | 操作边界 | 需保存的事实 |
| --- | --- | --- |
| 排队取消 | 本人 `POST /agent-runs/{id}/cancel`，请求体 `{}` | 取消后 Worker 不得开始该任务的模型派发 |
| 修改申请 | 本人 `POST /requests/{id}/supplements`，提供当前 `revision` 与 `text` | 旧 revision 的行动/轨迹不再交付；新 revision 需显式新启动 |
| 其他旅客查询 | 使用另一可信旅客身份查询该 run/申请 | 拒绝访问，不泄露原正文、引用或 token |
| 未认证、无效身份及 viewer 写入 | 缺少/错误 Bearer 调用 session；viewer 创建申请 | 401/403 拒绝，不能自报身份提升权限 |
| 模型在等待时取消 | 使用测试专用阻塞 fixture 后由真实 API 取消，再释放结果 | 已预留调用仍计数，迟到行动不得交付，不能继续下一工具 |

补充接口的真实请求字段为 `{"revision":1,"text":"补充后的完整需求"}`。补充不是旧图 checkpoint 的继续执行；它更新业务 revision，旧 run 结束或失去交付资格后，需要创建新 run，请求累计预算不重置。

operator 启动 Agent 的 traveler/owner 限制属于现有接口门禁；本次正式 run2 没有另列 operator 启动的 HTTP 场景，不能将它冒充为新增实际部署覆盖。

## 第六步：专用故障包装器与真实租约等待

回放脚本将创建自己的短生命周期故障进程：连接本轮新队列库、领取任务，在指定边界通过 `os._exit(17)` 真硬退出，不执行 Python finally 清理。正常部署 CLI 不包含这些故障开关。

应逐项区分故障发生前是否已经提交 dispatch 预留：

| 硬退出边界 | 租约失效后的正确方向 | 不能得出的结论 |
| --- | --- | --- |
| 仅领取，零 dispatch | 原 deadline 内、claim 小于 3 时可重新排队 | 不是恢复一个执行到一半的图 |
| 模型 dispatch 已预留 | pending 结果按未知保留，不能整图重跑 | 预留不证明实际模型回调已调用 |
| 工具 dispatch 已预留 | pending tool 按未知保留；同 revision 新启动受阻 | 不能假设工具一定未产生副作用 |

A10 实际使用 2 秒短租约和真实等待观察上述回收，没有用 A9 的虚拟时间推进代替。各次实测等待与状态见文末。

此外，阻塞 fixture 包装器用于覆盖真正已经进入回调的三种情况：

| 故障/控制 | 实际注入方式 | 目标核验 |
| --- | --- | --- |
| 用户取消 | fixture 回调进入等待后，通过真实 HTTP 取消，再释放回调 | 原预留继续计数，迟到结果丢弃，行动不交付 |
| Worker 暂停再恢复 | 对自有故障进程发 `SIGSTOP`，跨真实 2 秒租约等待回收，再 `SIGCONT` 并释放回调 | 暂停心跳后的失租成为未知；恢复后迟到结果仍被丢弃 |
| 回调中进程被杀 | 先观察真实心跳延长租约，API 重启时 Worker 保持存活，再对该自有进程发 `SIGKILL` | API 重启不终止活跃租约；真正进入 fixture 回调后宕机也不能重跑未知派发 |

这些回调都是确定性的本地测试 fixture，不是挂起或杀死真实模型请求。表中的三种控制均已执行，状态以本轮运行报告为证。

旧 epoch 的迟到执行不能改写新 owner。另一方面，已通过 `effect_guard` 入口校验的短报价事务可能跨过租约到期才提交；失租不撤销已经写入的报价。两个 SQLite DB 不构成跨库原子事务，未知工具反馈必须与独立业务状态一并核对。

## 结束与清理

回放只负责自己的 API、两个正常 Worker 及故障子进程。结束后应停止并 wait 这些自有进程，核对本轮回环端口释放。成功时删除本轮 UUID 新状态及其中的私有身份文件；失败时保留该私有新状态用于人工排查，不对外复制凭据。进程状态、清理范围与结果应进入本轮证据。

不能使用按端口强杀未知进程、批量删除 runtime、扫描旧凭据等方式清理。A1/A2/A3 演示、真实模型历史实例、A8 静态交付包和第一项目均不在本轮影响范围。

## 最终结果与证据范围

[run2/report.json](../evidence/airline-a10-deployment-20261116-run2/report.json) 是正式结果：`passed`、34 项检查、25.646 秒总耗时、0 provider 调用和 0 真实航司交易。该耗时包含初始化、子进程启动及故障等待，不能用于声称吞吐或 P95。

| 验证层 | 本轮结果 | 范围 |
| --- | --- | --- |
| 最终实际 CLI/API/双 Worker 回放 | 34 / 34，25.646 秒 | 真全量 seed、真本机 HTTP/进程/租约等待，模型为 fixture |
| readiness 测试 | 4 / 4 | mock 装配验证 ready 输出顺序与安全字段 |
| 故障 helper 边界测试 | 14 / 14 | 测试工具自身的参数、路径、信号文件边界 |
| 回放器边界测试 | 11 / 11 | mock Popen/children/HTTP，不启动业务实例或端口 |
| 完整航空回归 | 421 / 421，0 skip，53.368 秒 | 392 项既有回归加新增 4 + 14 + 11 项；与实际回放分层计数 |

| 实际场景 | 已观测结果 |
| --- | --- |
| 无 Worker 入队与 API 重启 | 同一 run、原 deadline、零模型/工具派发保留；同 key 没有另建任务 |
| 两个正常循环 Worker 处理 4 个任务 | 两进程各处理 2 项；每项 1 次 claim、generation 1；均得到实际图/BM25/报价反馈链 |
| 正常报价 | 每次核对 4 模型 / 4 工具（含宿主准备）、`proposal_ready`、差额 4200 分、未提交 |
| 排队取消与旧 revision | 取消任务和旧 revision 都没有派发；新 revision 另行运行 |
| 缺日期后补充 | 实际 fixture 图结束为 `needs_info`；显式保存日期后新 revision/new run 生成报价，累计预算保留 |
| 未知 tool 后改 key/补充 | 同 revision 新 key 被 `unresolved_tool_dispatch` 拒绝；显式新 revision 可继续，旧工具预留仍计数 |
| 取消、暂停、杀死阻塞 fixture | 迟到行动不交付；暂停恢复后的结果记录丢弃；进入回调后被杀仍为未知，不重新执行 |
| 活 Worker 期间重启 API | Worker 仍存活，租约心跳仍有效，API 没有全局取消或恢复它 |

硬退出后的实际等待以 `time.monotonic()` 测量，过期判断使用未覆写的 `time.time()`：

| 故障 | 实际等待秒数 | 回收/交付结果 |
| --- | --- | --- |
| 仅 claim 后 `os._exit(17)` | 2.004 | 零 dispatch 可再次领取；原 run/deadline 保留，generation/attempts 变为 2，随后得到未提交方案 |
| 模型预留后 `os._exit(17)` | 2.005 | `unknown`，1 模型预留；回调尚未调用，没有自动重跑 |
| 工具预留后 `os._exit(17)` | 2.004 | `unknown`，1 工具预留；回调尚未调用，没有自动重跑 |
| 阻塞回调 `SIGSTOP/SIGCONT` | 1.503 | `unknown`，迟到结果丢弃 |
| 已进入阻塞回调后 `SIGKILL` | 1.604 | `unknown`，没有行动或报价，没有自动重跑 |

后两次测量的是开始等待时剩余租约，故小于配置的 2 秒；不能将其误读为另一个 lease 配置或虚拟时间。

业务摘要显示七类受保护实体及 members、operations 前后相同。初始 audit 为 0 行；新增 9 条 `proposal_created`，全部绑定已核对的 quote/request/revision，没有确认或办理审计。request、quote 的变化是本轮明确允许的业务准备，不能宣称整个 DB 没有变化。

清理结果为：累计 25 个自有子进程全部停止，18210 端口释放，UUID 新私有状态目录已删除，`cleanup_failed_roles` 为空。这 25 个包括初始化、API 重启、正常单次/循环 Worker 和测试故障进程，不是 25 个并发 Worker。两个正常循环 Worker 各有 1 次 ready、各处理 2 项、退出码均为 0；报告不将预期的 `os._exit(17)`、`SIGTERM` 或 `SIGKILL` 退出码伪装成全部正常退出 0。

执行源码的六项摘要及前后不变检查保存在 run2 报告，对应源码副本在 [run2/executed-source](../evidence/airline-a10-deployment-20261116-run2/executed-source/)。本次执行期间源码未变化，六项副本与记录一致。这支持本地执行版本核对，不构成外部真实性签名。

## 首轮记录与回放器版本差异

[run1](../evidence/airline-a10-deployment-20261116-run1/report.json) 同样为成功首轮，34 项、26.752 秒，其 [源码副本](../evidence/airline-a10-deployment-20261116-run1/executed-source/) 原样保留。最终 run2 在重新执行前冻结了三处回放器增强：

1. 故障进程 ready 文件必须能够解析为预期 JSON，再判定就绪；不能仅凭文件存在推断写入已完成。
2. 允许两个 Worker 自然调度时分配不均；若某进程未覆盖，明确停止已覆盖的 peer，再给未覆盖者安排任务并记录该额外步骤。本次 run2 两进程自然各处理 2 项，不据此宣称队列调度公平性或生产负载均衡。
3. 子进程错误仅导出编译时固定白名单安全码，不复制未知错误正文。

第二轮使用新 UUID 状态重新进行完整部署，作为最终源码对应的证据。两轮的 34 项不能相加成“68 分”、68 个独立业务样本或业务成功率。

其他证据：

- [阶段汇总 report.json](../evidence/airline-a10-deployment-20261116/report.json)。
- [执行前 acceptance-contract.json](../evidence/airline-a10-deployment-20261116/acceptance-contract.json)。
- [最终第二轮源码绑定 final-acceptance-contract.json](../evidence/airline-a10-deployment-20261116/final-acceptance-contract.json)。
- [4 项 readiness 测试](../evidence/airline-a10-deployment-20261116/readiness-tests.log)：mock 装配，未启动服务。
- [14 项故障 helper 边界测试](../evidence/airline-a10-deployment-20261116/fault-worker-tests.log)：独立于真实部署回放计数。
- [11 项回放器边界测试](../evidence/airline-a10-deployment-20261116/replay-boundary-tests.log)：临时信号/失败目录，mock 子进程和 HTTP。
- [421 项完整航空测试](../evidence/airline-a10-deployment-20261116/full-airline-tests.log)：0 skip，独立于 34 项实际回放计数。

本轮结论限于单机 SQLite、多进程、固定公开模拟源和本地 fixture。它验证实际 CLI/API/Worker 组装及租约安全边界，不能替代多机容错、PostgreSQL 队列、图 checkpoint 恢复、真实模型质量或真实航司业务验收。
