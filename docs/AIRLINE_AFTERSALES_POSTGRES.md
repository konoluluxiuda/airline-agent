# 中文退改分析接入 PostgreSQL

在独立 PostgreSQL 实例里，旅客从中文对话发起退改比较，API 将订单版本和结构化条件与本轮标识一并入队。独立 Worker 领取任务，通过 V2 协议运行 LangGraph 和四项只读工具。订单、工具派发和分析结果保存在 PostgreSQL，模拟供应商的尝试和费用预占记入该实例的私有 SQLite 账本。

排队、运行和最终结果在同一条助手消息中更新。同一标签页刷新后，恢复旅客身份即可继续最近一轮分析。连接中断可点「查询本轮退改分析」重查。展开已完成分析的依据可找到运行 ID，用于手动读回。重复提交同一编号和条件会返回原运行，同一编号带不同条件会被拒绝。读回会检查当前旅客权限、订单版本，以及完成分析时使用的库存和政策等数据版本。[中文入口](../web/airline-chinese/chat.js) · [售后队列与交付](../scripts/airline_postgres_aftersales.py)

## 启动与复现

使用 A12 的本地 PostgreSQL 缓存和私有配置准备方式。在新实例的 `init`、`api`、`worker` 命令上都加 `--aftersales-fixture`，其余参数按原 PG 启动说明。只在 `init` 使用 provision 配置，运行角色的表权限随新实例配置。旅客和操作员令牌从该实例的 `credentials.json` 读取。选中 `traveler-refund` 账户的订单后，可发送「行程有变，帮我比较改到2024年5月16日的HAT204商务舱和直接取消，各退多少？」。[PostgreSQL 配置与启动](AIRLINE_A12_POSTGRES_DEPLOYMENT.md#4-操作方式)

以下命令使用新的回放目录和新 PostgreSQL 私有集群。浏览器访问本机 `127.0.0.1:18238`，回放结束清理该批资源。

```sh
.venv-airline-agent/bin/python scripts/airline_postgres_aftersales_replay.py \
  --output evidence/airline-aftersales-postgres-local \
  --browser
```

## 验收结果

2026 年 11 月 26 日，真实 PostgreSQL、独立 Worker 和 Chromium 的联合回放通过 **21 项检查**，完整航空回归 **653 项通过**。前三个完成的分析各执行 3 次模拟模型请求和 2 次只读工具调用，与固定对照一致。真实模型请求为 0。[联合回放报告](../evidence/airline-aftersales-postgres-20261126-run3/report.json)

Chromium 发出比较请求后丢弃响应。API 重启后，原运行仍在队列中。Worker 完成分析并再次重启 API 后，旅客刷新、重新登录，用原运行 ID 读回 **643.00 模拟元改签退差**和 **900.00 模拟元原路退款试算**。跨账号读取被拒绝，重发同一编号也没有重复执行。回放确认订单、库存、付款和办理审计摘要一致。

最初两轮止于 API 启动，原因是运行态账本装配漏传模型名和输出上限。补齐后第三轮通过。三个回放均清理了自有进程和私有状态并释放端口。[首轮报告](../evidence/airline-aftersales-postgres-20261126-run1/report.json) · [第二轮报告](../evidence/airline-aftersales-postgres-20261126-run2/report.json)

## 工作进程停止与读回

售后任务复用 PostgreSQL 队列的租约、心跳与终态门禁。队列记录一次分析派发，实际模型与工具次数从售后运行和预算账本读取。Worker 在派发前丢失租约时，可由另一个 Worker 领取。派发记录存在且结果待定时，过期置为结果未知，迟到 Worker 的回写会被拒绝。API 只有在对应队列完成、订单及依赖版本有效时才交付保存的分析。[PostgreSQL 运行记录](../scripts/airline_postgres_aftersales.py) · [租约实现](../src/support_workbench/airline_queue.py)

## 真实模型运行入口

新建实例时可将 `--aftersales-fixture` 替换为 `--aftersales-live`。`init`、API 和 Worker 须选择同一模式。真实模式独立账本的上限为 **10 次尝试、本地峰值费率估算 1 美元**。只读分析的每次模型派发先写入数据库派发记录并预占额度，响应后由仍持有当前租约的 Worker 结算。使用量未知或响应到达时租约已失效，保留相应预占。派发状态和队列终态可读回。[运行入口](../scripts/airline_postgres_web.py) · [真实模型 Worker](../scripts/airline_postgres_aftersales.py)

仅真实模式 Worker 要求 `--provider-key-stdin`，从受控的非交互标准输入管道接收一行密钥。`init` 和 API 使用各自既有数据库和旅客授权路径，配置文件、命令行参数和日志均无模型密钥入口。旅客确认和办理人员权限沿用现有服务契约。

## 真实模型链路验收

2026 年 11 月 26 日，使用新 PostgreSQL 实例和真实模式 Worker 完成一条中文退改用例。旅客发出「行程有变，帮我比较改到HAT204商务舱和直接取消，各退多少？」后，Chromium 丢弃响应。API 在零模型派发时仅保存原任务。重启 API 后，独立 Worker 领取任务。模型先调用改签试算并收到缺日期反馈，再调用取消资格工具，最后结束本轮。宿主显示目标日期补问和 **900.00 模拟元原路退款试算**，与同工具固定对照一致。[真实回放报告](../evidence/airline-aftersales-postgres-live-20261126-final/report.json)

第二次重启 API 后，旅客刷新并重新登录，用原运行 ID 读回同一结果。全程只提交一次对话任务。跨账号读取被拒绝，订单、库存、付款及办理审计摘要一致。真实回放 **9 项检查通过**。三笔 PostgreSQL 派发和账本按标识逐一对应并复算，**3 次真实请求全部结算，本地估算 286 microUSD（0.000286 美元）**，未结算预占为 0。授权内使用航空项目已有的私有凭据，由回放调用方经管道交给 Worker，账本和报告只保存派发与用量摘要。所有本轮自有进程、私有状态和端口均已清理。[真实计划](../evidence/airline-aftersales-postgres-live-20261126-final/plan.json) · [离线同链路报告](../evidence/airline-aftersales-postgres-live-offline-20261126-final/report.json)

真实模式的离线同链路回放通过 9 项检查，原模拟入口的浏览器回归通过 21 项，完整航空回归 **657 项通过**。其中模拟超时验证了上一笔已结算后，下一笔用量未知时保留预占并封住任务。该批覆盖同一台机器的一个模拟订单与一轮对话，队列和业务结果分属独立事务。后续单机模拟验收覆盖 [PDF 会话](AIRLINE_POSTGRES_PDF.md)、[解析队列](AIRLINE_POSTGRES_PDF_JOBS.md) 和 [混合流量与完整办理](AIRLINE_POSTGRES_MIXED_ACCEPTANCE.md)。[原入口回归](../evidence/airline-aftersales-postgres-20261126-live-entry-fixture-regression/report.json) · [真实模式离线边界测试](../tests/test_airline_postgres_aftersales_live.py)
