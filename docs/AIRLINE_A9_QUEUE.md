# A9：本机持久队列与租约 Worker

日期：2026-11-16。此页描述 A9 新入口、恢复边界与本轮离线验收范围。

A9 将航空替身 Agent 的启动请求持久入队，由独立本机 Worker 领取后运行原有 LangChain/LangGraph 图。HTTP 进程退出不会主动取消队列或其他 Worker。模型仍为明确的本地 fixture，没有配置或调用真实 provider。

这是 SQLite 参考模式下的本机多进程队列。多机容错、PostgreSQL 队列适配和图 checkpoint 恢复仍需另做设计与验收；A9 不使既有六类工程要求自动全部完成。

## 组件与职责

| 组件 | 职责 | 不承担的工作 |
| --- | --- | --- |
| `QueueStore` | 同事务创建 run 与队列项；领取、心跳、失租栅栏和超时回收 | 不调用模型、图或业务服务 |
| `QueuedAgentController` | 可信旅客范围检查、持久入队、复用交付与预算门禁 | API 不在本进程提交图任务 |
| `run_once` | 领取一项、绑定可信 actor 与租约、运行真实图、定时心跳 | 不自动重新执行失联图 |
| `LeaseGuardedService` | 报价业务事务期间持有同一队列 DB 的租约写栅栏 | 模型等待与整张图不持有此事务 |
| A1 业务服务 | 再核对身份、订单归属、修订、政策、库存与付款方式 | 不将租约当作旅客确认或办理授权 |

源码入口：

- [队列存储](../src/support_workbench/airline_queue.py)
- [队列运行层](../src/support_workbench/airline_queue_runtime.py)
- [独立启动脚本](../scripts/airline_queue_web.py)
- [既有图执行器](../src/support_workbench/airline/agent_graph.py)
- [既有航空宿主](../src/support_workbench/airline/agent_runtime.py)

## 生命周期

```mermaid
flowchart LR
    A[旅客显式启动] --> B[同事务持久入队]
    B --> C[Worker claim]
    C --> D[bound lease 运行原图]
    D --> E[模型选择受限工具]
    E --> F[实际工具反馈]
    F --> E
    E --> G[宿主校验最终行动]
    G --> H[finished]
    C --> I[失租或进程丢失]
    I --> J{尚无任何派发且可再次领取?}
    J -->|原 deadline 内且少于 3 次 claim| B
    J -->|已有派发或达到上限| K[安全终结 不整图重跑]
```

run 的业务状态仍使用 `running/proposal_ready/needs_info/completed/failed/limit/cancelled/unknown`。队列投影另提供 `queue.state`、`generation`、`attempts` 和 `lease_until`；领取 token 仅在 Worker 内部传递，不经公开投影交付。

原有单次预算 4 模型 / 6 工具、请求累计 12 / 18 与 60 秒 deadline 继续生效。排队时间是否达到 deadline 由存储门禁核验，领取不是重置预算或时钟。已预留且结果未知的派发继续计数。

同一 `start_key` 的恢复查询必须返回既有 run，不能重复入队或重新派发。`needs_info` 结束旧 run；旅客保存补充后生成新 revision，再显式启动新 run，请求累计预算继续沿用。

## 失租后具体能恢复什么

当前没有图 checkpoint。队列可以判断是否尚未派发，但不能从一条已完成的工具反馈重建完整安全执行位置。

| 回收时的事实 | 处理 | 保留的限制 |
| --- | --- | --- |
| 没有任何 dispatch，未到原 deadline，claim 次数少于 3 | 将同一任务重新排队，下一次领取使用新 generation/token | 原 run、原 deadline、请求累计预算均不重置 |
| 没有 dispatch，但已领取 3 次后再次失租 | 终结为 `failed`，原因 `queue_claim_limit` | 不允许无限领取 |
| 已派发，至少一条仍为 `reserved_unknown` | 终结为 `unknown` | 不知道实际调用是否完成，不能整图重跑 |
| 已派发，记录均已完成但图未终结 | 终结为 `failed` | 已完成反馈不等同 checkpoint，也不能整图重跑 |
| 已到原 run deadline | 按既有 deadline 门禁安全终结 | 排队或换 Worker 不延长 60 秒总窗口 |

pending tool 尤其需要谨慎：调用可能已生成报价，却尚未记入派发反馈。同一申请、同一 revision 再使用新的 `start_key` 会被 `unresolved_tool_dispatch` 拒绝；换 key 不能解决未知副作用。旅客应先核对独立业务状态，如需继续则保存补充生成新 revision，再明确启动；累计预算继续保留。

旧 epoch 的执行者持有旧 token/generation，只能得到租约拒绝，不能借失败回调终结新 owner 的执行。新 epoch 也不会获得旧执行者的模型/工具预留额度退款。

## 跨线程租约传递

真实 LangGraph 的工具节点可能在线程池运行。线程本地变量不会自动从 Worker 主线程传给工具线程。

运行层在图入口捕获 `store.current_claim()`，对模型与工具回调都显式使用 `with store.bound(claim)`。宿主准备和最终 `finish` 则位于 Worker 的外层绑定中。每次预留、完成、终结及报价栅栏均重新核验数据库中的 token、generation、worker 与有效期。

心跳使用独立短事务和 `Event.wait`，不在整张图期间持锁。心跳失败不授权写入，也不重试业务调用；后续租约校验负责阻断迟到结果。当前方案没有宣称能够强制中断任意阻塞模型函数。

报价栅栏锁住队列 DB 的写事务，在入口核验有效租约，再调用短业务报价事务。这防止回收/换租约与该报价同时通过。已经进入栅栏的授权短事务可能跨过 `lease_until` 后才提交；租约并不撤销已经写入的业务报价。

两个 SQLite 文件不构成分布式原子事务：报价可能提交，而派发反馈因进程丢失或下一次租约校验失败没有记为完成，必须保留未知状态，不能据此推断可安全重放。旅客可通过独立业务接口读取申请关联的 quote ID，再读取报价并核对有效期、内容及 digest；仍有效时继续原有明确确认及 operator 提交协议。报价过期或其他业务门禁不通过时，应按业务错误处理，不能绕过限制。

## 新实例初始化

下面命令是供后续操作的示例；本轮实现不自动启动服务。仅使用全新、直接位于本项目 `runtime` 下的 `airline-a9-*` 目录。

```bash
.venv-airline-agent/bin/python scripts/airline_queue_web.py init \
  --state runtime/airline-a9-NEW \
  --sqlite-reference --agent-fixture --policy-index
```

初始化复用已捕获且校验摘要的公开模拟数据与固定政策索引，创建本实例业务 DB、专用队列 DB、私有身份文件和最后写入的 A9 marker。该命令拒绝已有目录；部分失败的目录也不自动覆盖。

正常启动先验证同一新实例的 A1 元数据与业务 DB，再核对 A9 marker、队列 DB 是否存在及其格式，然后打开队列存储。缺失队列或 marker 会拒绝启动，不能通过重建账本清空预算。

## 独立 API 进程

```bash
.venv-airline-agent/bin/python scripts/airline_queue_web.py api \
  --state runtime/airline-a9-NEW \
  --sqlite-reference --agent-fixture --policy-index --port 18210
```

端口必须显式给出；已有航空演示与第一项目保留端口均拒绝使用。API 仅绑定回环地址。同实例的 API 使用独占本地锁；Worker 不持有此锁，可在独立进程运行。

认证沿用本实例部署生成的 Bearer 摘要映射。请求自报的 user/role 不能改变身份。仅在本地读取本实例私有身份文件使用；启动输出不打印令牌。

旧航空页面复用既有 API 路径，能力声明保留 `mode=fixture`，新增 `execution_mode=durable-queue`、`queue_backend=sqlite-local-multiprocess` 和明确的单机范围。页面轮询是读取，不触发 Worker 或重发模型。

## 独立 Worker

单次领取，队列空时输出 `idle`：

```bash
.venv-airline-agent/bin/python scripts/airline_queue_web.py worker \
  --state runtime/airline-a9-NEW \
  --sqlite-reference --agent-fixture --policy-index \
  --worker-id worker-1 --once
```

循环领取：

```bash
.venv-airline-agent/bin/python scripts/airline_queue_web.py worker \
  --state runtime/airline-a9-NEW \
  --sqlite-reference --agent-fixture --policy-index \
  --worker-id worker-2 --loop --lease-seconds 10 --poll-seconds 1
```

每轮通过 `claim` 在同一事务内处理当前 workspace 的过期任务，然后最多领取一项，不再额外重复调用回收。多个进程的排他领取由队列事务决定。同一控制器还用非阻塞信号量限制一个 `run_once`；每个 CLI Worker 进程只创建一个控制器。`SIGINT/SIGTERM` 请求 Worker 在当前调用结束后退出；不主动取消其他 Worker 或清空队列。

Worker 摘要只交付 run ID、run 状态及队列安全字段，不打印 actor、token、用户正文、参数或工具原回包。失联任务需要明确核对后续状态；启动不会调用旧的全局恢复逻辑把其他 Worker 终止。

## 本轮验收重点与剩余边界

- 同键启动只创建一个队列项；API 启动不执行模型或工具。
- 多 Worker 只能有一个有效租约；generation/token 栅栏拒绝旧执行者。
- 仅零派发失租任务可在原 deadline 和最多 3 次 claim 内重排；已经派发的图不会自动重跑。
- 在真实图工具线程内仍能核验租约，不能只验证同步假 runner。
- 心跳期间可继续执行；租约失效后不交付迟到行动，不重新执行未知调用。
- 报价前的租约栅栏与真实业务事务联合核验；旅客确认和 operator 提交仍独立。
- 栅栏内已授权的短报价事务可跨到期完成；未知反馈不意味着已写报价被撤销。
- API 关闭、其他 Worker 启动不会全局取消任务。
- 缺失 marker/DB、旧目录和保留端口均应拒绝；不得读取旧实例或真实 provider 密钥。

## 本轮离线验收

| 范围 | 实际结果 | 证据 |
| --- | --- | --- |
| 新增队列存储与真实图 Worker 验证 | 20 / 20 通过 | [队列测试日志](../evidence/airline-a9-queue-offline-20261116/tests.log) |
| 新增 CLI 隔离与恢复准备 | 13 / 13 通过 | [bootstrap 测试日志](../evidence/airline-a9-queue-offline-20261116/bootstrap-tests.log) |
| 航空统一回归 | 392 / 392 通过，0 skip，50.459 秒 | [完整测试日志](../evidence/airline-a9-queue-offline-20261116/full-airline-tests.log) |

队列验证包括两个真实 spawn 进程竞争同一任务，以及子进程通过 `os._exit(17)` 硬退出而不执行应用清理。硬退出分别发生在仅领取后、提交模型派发预留后、提交工具派发预留后；后两种尚未调用被预留的回调。租约过期的判定采用可控时钟推进 11 秒，并非真实等待 11 秒，也不是远程机器或真实网络分区实验。

图路径测试另行加载固定 `PolicyIndex`，实际运行既有 LangChain/LangGraph 图、本地 fixture、BM25 检索及受限工具，核对跨线程租约传递、报价与业务未办理。模型仍是确定性替身；这里没有新增真实 provider 调用。

bootstrap 测试多数使用 mock 替代全量源数据初始化、业务服务、控制器与服务器，只创建自建临时目录和轻量队列 DB。它验证缺失账本时拒绝重建、预算不重置、参数/路径隔离与启动分支，未实际启动 HTTP/API 服务、监听端口或全量 seed；不能将 mock server 调用当作已完成部署验收。

汇总与独立复核见 [report.json](../evidence/airline-a9-queue-offline-20261116/report.json) 和 [independent-review.md](../evidence/airline-a9-queue-offline-20261116/independent-review.md)。这些结果证明本轮检查覆盖的工程执行边界，不能证明真实模型决策质量、生产吞吐、多机容错或分布式高可用。
