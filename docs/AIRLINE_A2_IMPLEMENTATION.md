# 航空 A2：实际工具循环与持久执行边界

更新：2026-11-14（Asia/Shanghai）。在[A1 业务闭环](AIRLINE_A1_IMPLEMENTATION.md)上接入实际 LangChain 1.3.14 / LangGraph 1.2.10，参考保险顾问项目的 `create_agent` 和工具分层。模型响应来自明确标注的本地 fixture；本阶段证明工程机制，未验证真实模型自主决策或任务准确率。

当前演示：`http://127.0.0.1:18198`，新状态 `runtime/airline-a2-demo-20261114`，新凭据在该目录 `credentials.json`。A1 的 18195 和原支持宿主保留，状态、身份和预算均不共用。[完整操作手册](AIRLINE_A2_RUNBOOK.md)。

## 1. 这次实际增加了什么

| 文件 | 新增实现 |
|---|---|
| `src/support_workbench/airline/agent_graph.py` | 实际 `create_agent`、自定义 `BaseChatModel` 与原生 `ToolMessage`；模型/工具只走宿主回调。 |
| `src/support_workbench/airline/agent_store.py` | 独立私有 SQLite 派发账本：run、申请累计预算、幂等键、状态、反馈和脱敏事件。 |
| `src/support_workbench/airline/agent_runtime.py` | 可信身份/修订绑定，最多两个本地执行任务，派发前预占、返回后门禁、终态方案检查与持久交付。 |
| `src/support_workbench/airline/api.py` | 可选 A2 路由：能力、显式启动、按 ID/当前申请查询、取消。A1 默认不注册启动入口。 |
| `web/airline/` | 显式替身验证面板、预算/事件/调用记录、GET 轮询和断线恢复；复用 A1 确认/办理。 |
| `scripts/airline_agent_web.py` | 新 `airline-a2-*` 初始化、固定框架环境检查、私有账本、实例互斥和 loopback 启动。 |
| `scripts/airline_a2_replay.py` | 新临时实例上的浏览器补问、未知启动找回、方案、重启和授权办理回放。 |
| `requirements/airline-agent.lock` | 47 个包的固定版本与 wheel SHA256。只用于本次独立环境，不安装课程整套应用。 |

没有复制课程 `.env`、会话、端口、模型密钥、身份头或数据库。航空模型不具有确认、提交、SQL、文件系统、shell 或任意网络工具。

## 2. 怎样确认走的是上游循环

已定位并验证固定上游实现，详情和源码摘要见[扩展点验收](../evidence/airline-agent-graph-20261114/adapter-validation.json)：

| 上游事实 | 航空适配 |
|---|---|
| `create_agent` 默认递归上限是 9999。 | 显式设为 16 步，同时宿主在每次真实回调前执行 4/6 预算门禁；图步数不是调用账本。 |
| 模型输出无 `tool_calls` 时结束。 | `needs_info`、`proposal`、`answer` 转为不含工具调用的终态消息，不再额外总结。 |
| 工具执行通常回到模型。 | 宿主反馈由 middleware 构造原生 `ToolMessage`，下一模型回调拿到含结构化反馈的完整有界历史。 |
| 多个工具调用可以产生多个 `Send`。 | 进入图边之前拒绝多工具，以及工具与正文同时输出；始终串行。 |
| ToolNode 可能将部分异常转成错误反馈。 | 可信回调异常包装为停止信号，退出图后恢复原异常类型；未知派发不被吞掉后再请求模型。 |

适配器没有 provider SDK、路由模型、结构化输出纠错、节点重试策略、checkpointer 或图恢复入口。局部关闭 LangSmith tracing、显式关闭模型缓存，退出恢复原 tracing context，不改旧应用全局环境。测试覆盖伪装为框架特殊异常的宿主停止，不让它们变成意外恢复或额外调用。

## 3. 一条实际反馈轨迹

本地 fixture 只解析用户已保存文本中的显式日期、航班、舱位和付款方式，读取真实工具结果后决定下一步。它不读 `review-only`、隐藏目标或测试拟答案，也不自动选取付款方式和目标航班。

```text
运行 1：用户保存“请更换一天，目标日期待补充”
  fixture 1 → read_reservation → 本人原订单/登记方式
  fixture 2 → search_flights(target_date=null) → needs_info
  fixture 3 → needs_info（结束本 run）

旅客保存补充，业务 revision 1→2；显式启动新 run
  fixture 1 → read_reservation → 当前本人订单
  fixture 2 → search_flights(2024-05-16, economy) → 可用候选
  fixture 3 → quote_change(HAT008, gift_card_1617909) → 宿主方案与证据
  fixture 4 → proposal(工具返回的 quote_id) → 宿主核对后持久交付
```

两个运行合计 **7 次替身模型回调、5 次工具派发**，第二个 run 自身为 4/3，申请累计为 7/5。真实模型供应商调用是 **0**。实际原生工具消息、行动和计数见[回放轨迹](../evidence/airline-a2-20261114-final/runs.json)。这组固定替身行动是工程用例，不能称作真实模型根据反馈完成业务的质量证据。

`proposal` 只能引用本次成功工具输出已观察到的 quote ID，且要匹配当前申请、revision、活动方案和有效期。凭模型编造 quote ID 或从其他运行拿一个 ID 不能通过宿主交付。确认和办理始终使用 A1 的本人确认、operator 提交及原子事务；Agent 结束不产生订单/库存/资金效果。

## 4. 预算、停止和恢复保存在哪里

`airline-agent.sqlite3` 与业务数据库分开。短事务使用 `BEGIN IMMEDIATE`，模型或工具计算不在事务内执行。派发前原子增加 run 和 request 两级计数，再插入 `reserved_unknown`；收到仍有效的反馈才完成记录。

| 门禁 | 当前行为 |
|---|---|
| run 预算 | 最多 4 次模型、6 次工具；失败及未知派发仍计数。 |
| request 总预算 | 12/18；新 run、补充形成新 revision、重建工具门面和进程重启均不清零。 |
| 60 秒截止 | 到边界即停止新派发；已有未确认派发记 unknown，无未决派发记 limit；迟到反馈不交付。 |
| 启动幂等 | 同 actor/key/request/revision 只创建一次运行；同键换内容冲突。旧键在本地并发名额检查前找回，不再调度。 |
| 单活跃 | 每申请只有一个 running；新 revision 使旧运行取消，跨 Store 实例的竞争也受数据库约束。 |
| 用户取消 | 持久取消，保留已用预算和未决派发，迟到回应仅记丢弃元数据。 |
| 启动恢复 | 遗留 running：有未决派发为 unknown，无未决派发为 failed；只读取结果，不重新 invoke 图。 |
| 旧修订/撤权 | 所有 get/current/start 幂等返回/cancel 统一在账本操作后再次核业务身份和当前 revision；旧 action/transcript 不返回。 |

补问保存 `needs_info` 并结束运行，等待用户时释放本地执行任务。保存补充后重新开始一个有新 revision 的 run；这不是 LangGraph 的 `Command(resume)`，也没有启用 PG checkpoint。图的可恢复状态与订单事务事实没有混为一张表。

当前执行器最多同时两个本地线程任务，没有持久 Worker 队列。实例文件锁防止另一个 HTTP 进程错误执行 startup recovery；文件锁不是分布式租约。取消/deadline 会阻止后续派发和交付，不能强行终止任意正在计算的 Python 回调；真实 provider 的超时/取消仍须在后续接入时实现和实测。

现有损坏/空白或丢表/索引的账本会拒绝打开，不自动重建预算。运行期连接采用 `mode=rw`，数据库被删不会悄悄生成零预算空库。

## 5. 页面与未知结果

页面加载、查询和刷新都不会启动 Agent。用户显式 POST 后只做 GET 轮询；启动响应未知时保留原 `start_key`，按当前申请或已知 run ID 找回。取消响应未知也先查询，不自动重复写入。

切换身份、申请或 revision 会清运行显示并停止轮询，以 epoch 丢弃迟到结果。方案还会重新读宿主 quote 和当前申请，确认匹配才交回 A1 卡片；不能依赖前端自己声称“已授权”。后端独立做同样门禁。

## 6. 六类工程要求的新增证据

| 要求 | A2 新增验证 | 继续限制 |
|---|---|---|
| 并发 | 跨 Store 实例同键只一次创建、每申请单活跃、最后预算竞争；本地任务上限 2。 | 未做航空吞吐/多机负载测试。 |
| 存储 | 派发、回执、计数、终态、转录与事件持久；进程重启保留。损坏账本拒绝修复/清预算。 | AgentStore 仅 SQLite；PG 适配尚待实现与测试。 |
| 分布式机制 | 跨连接唯一约束/事务竞争；本机实例互斥；结果查询与执行解耦。 | 没有持久任务队列、租约接管、自动重启或多机容错。 |
| 异常兜底 | 模型/工具异常停止，未知不重派，取消/超时/新修订阻断交付，未知启动响应找回。 | 真实 provider 重试/网络故障与进程硬崩溃场景待专门接入。 |
| 可观测性 | 申请/revision/run/dispatch、两级预算、事件、内部完整反馈与终态转录；页面显示安全调用元数据。 | 没有生产 SLO、集中监控或跨服务追踪部署。 |
| 权限沙箱 | 可信 traveler 与 owner_actor 绑定；调用前后和所有投影返回后重验；五工具白名单，不含确认/提交。 | 本轮未增加 A2 独立容器资源沙箱；真实模型仍未配置。 |

## 7. 验证结果与复现

统一命令：

```sh
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover -s tests -p 'test_airline_*.py' -v
.venv-airline-agent/bin/python scripts/airline_a2_replay.py --out evidence/airline-a2-NEW --port 18200
```

| 范围 | 结果 |
|---|---|
| 统一 unittest | **141 项通过、0 skip**，22.538 秒。其中 A1 原有 79 项、实际图 17、派发存储 28、宿主/HTTP 集成 17；不是独立业务任务数量。 |
| A2 Chromium 回放 | **20 项通过**：丢失启动响应后查询同一 run、补问/补充、实际反馈链、两级预算、旧修订/跨身份拒绝、刷新/进程重启、不代确认/提交、最终人工办理。 |
| A1 旧环境页面回归 | **25 项通过**，保留人工补差/退差、拒绝与重启流程；不安装框架到旧环境。 |
| 框架独立环境 | 固定版本与哈希、`pip check`、已安装环境无索引 lock dry-run 通过。尚未做空白离线机器完整重装。 |
| 隔离 | 两种回放均清理自己的临时状态/进程；原支持宿主 115 个冻结文件摘要一致。两个正式演示未用于测试。 |

证据：[统一测试及快照](../evidence/airline-a2-20261114-final/validation.json)、[A2 回放](../evidence/airline-a2-20261114-final/report.json)、[A1 页面回归](../evidence/airline-a1-a2-regression-20261114/report.json)、[上游/环境](../evidence/airline-agent-graph-20261114/environment.json)。

首次宿主独立测试中，一个超时用例的临时目录清理与迟到线程写入发生竞争；改为测试清理前等待已释放的本地回调结束，后续回归通过。独立审查还实际复现了旧修订 cancel 返回和 current/幂等返回的后验鉴权缺口、满载旧 key 无法找回、干净副本初始化入口过早检查父目录；均在最终验证前修复。没有修改数据期望来掩盖业务失败。

## 8. 继续实施的边界

下一阶段将同版本父子块/BM25 真正接入工具，保留全文、固定 RAG 和固定业务流程对照，继续处理中英检索和跨章必要条件。当前 `search_policy` 仍是规则片段字面定位，不能称作在线 BM25 或语义 RAG 已完成。

真实模型质量需另行明确调用授权；新增企业业务样本与相关性标签仍待独立审核。PG、持久队列和后续 checkpoint 各自实现/验收，不借用第一项目状态、密钥或端口。本轮没有真实/付费模型、embedding、重排调用，未推送或发布远程内容。
