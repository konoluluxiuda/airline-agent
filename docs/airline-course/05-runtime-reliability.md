# 第五课｜点击办理后断线，900 元到底退了几次

[课程目录](README.md) · [上一课](04-policy-rag.md) · [下一课](06-evaluation-delivery.md)

管理人员刚提交订单 `00GMVN` 的取消退款，页面就失去了响应。旅客重新打开工作台时，礼品卡还是原来的 299 模拟元。此刻应该再点一次提交、查一下办理凭据，还是让模型重新分析？本课要用两个可以单独运行的故障回放回答这个问题。

学完后，你应该能找出一次查询的队列记录、模型调用的费用记录和一次退款的业务凭据，判断哪种故障可以重试，并用库存、余额及账本检验实际效果。本课所有练习从项目根目录运行，使用独立临时实例和本地模型替身，不需要密钥。

## 5.1 先认清一次售后里的四个编号

| 编号 | 谁创建、用来问什么 | 在哪里观察 |
|---|---|---|
| 分析运行 ID | 浏览器发起选航或退改分析时携带本轮 `turn_key`。问的是“上次查询算出了什么”。API 对外可按此键读回原运行。 | 结果卡的“查看退改分析依据”，或 `GET /aftersales-runs/{run_id}` |
| 方案 ID | 旅客选择具体处理方式后，宿主生成绑定内容和版本的报价。问的是“旅客核对并确认了哪份方案”。 | 方案卡和管理人员的待办理列表 |
| 提交幂等键 | 管理端提交时给这次请求生成键。同一次提交的重试使用原键。 | 浏览器向 `/quotes/{quote_id}/submit` 发送的请求，由回放自动检查 |
| 凭据 ID | 业务事务真正落账时产生。问的是“哪次办理产生了订单和资金变动”。 | 办理结果、原方案的凭据接口、退款流水 |

另有一个 `attempt_id` 只用来对账模型调用。例如助手问用户“预算是总票价还是最多补差”，就可能产生一次模型费用记录，完全没有退款凭据。以下是退改比较后选择退款时实际相连的路径。[分析 API](../../scripts/airline_chinese_web.py) · [办理 API](../../src/support_workbench/airline/api.py)

```mermaid
sequenceDiagram
    actor T as 旅客
    participant A as API
    participant Q as PostgreSQL 队列
    participant W as 售后 Worker
    participant B as 业务库
    actor O as 管理人员
    T->>A: 对比改签和取消，携带本轮键
    A->>Q: 保存条件和任务
    A-->>T: 已排队
    W->>Q: 领取租约
    W->>B: 按当前旅客权限查询、保存分析
    W->>Q: 记录完成
    T->>A: 读取原轮次、选择退款并确认具体方案
    A->>B: 保存方案和旅客确认
    O->>A: 提交同一方案及幂等键
    A->>B: 事务内更新订单、库存、钱包、流水和凭据
    T->>A: 从我的售后读回原凭据
```

从源码追这张图时，在 `airline_postgres_aftersales.py` 找到 `PostgresAftersales.start_raw`、`_enqueue` 和 `_project`。先看进入队列的订单版本，再看读回时的当前身份与数据版本检查。换一笔订单、换一位旅客或库存已有变化时，宿主需要重新判断旧结果能否交付。浏览器刷新通过读取保存的运行继续显示，新建一个运行会产生不同的调用语义。[售后入队与交付](../../scripts/airline_postgres_aftersales.py) · [页面自动恢复专项](../../evidence/airline-postgres-raw-input-20261129-offers/report.json)

## 5.2 钱包、数据库和模型预算各由谁管

PostgreSQL 的业务 schema 保存订单、库存、旅客钱包、确认、业务流水、凭据和售后运行。队列 schema 保存谁领取了任务、租约何时到期、执行派发和完成状态。供应商尝试及费用由实例自己的 SQLite 预算文件保存。在后两处，PG 的模型步骤 `dispatch_id` 会关联到预算账本的 `attempt_id`。数据库并没有横跨这两种存储和远程模型服务的单个原子事务。因此代码把“已预占、尚未能证实结果”的情况作为可见状态保留下来。[派发状态迁移](../../src/support_workbench/airline/aftersales_provider_dispatch.py) · [费用预占与结算](../../src/support_workbench/airline/provider_store.py)

打开 `_LeasedLiveAgent._decision`，按以下四步读一遍。先建立本步派发并预占费用，再检查当前租约与剩余时限，之后才调用模型。最后用返回的用量结算，更新 PG 中对应派发的状态。若调用结果未知，保留相应预占。申请人不能靠刷新对话恢复预算。当前真实模式的实例上限是 10 次尝试和 1 美元本地估算额度，账本金额以 microUSD 为单位。1,000,000 microUSD 对应 1 美元；它与模拟礼品卡上的 900 模拟元属于不同账本。[真实 Worker](../../scripts/airline_postgres_aftersales.py) · [实例配置](../../src/support_workbench/airline_postgres_state.py)

还要区分两套身份。**旅客和管理人员**是应用角色，前者确认归属于自己的具体方案，后者提交已确认方案。**Provision 和 Runtime** 是数据库角色，前者供初始化建表授权，后者给 API 和 Worker 运行时访问。运行角色不能任意建表或修改成员权限。成员撤权与办理写入发生竞争时，PG 可以用受限函数对成员行加锁。由此，模型拿到的权限取决于宿主绑定的身份、版本和工具白名单。[初始化时的权限划分](../AIRLINE_A12_POSTGRES_DEPLOYMENT.md) · [权限回放](../../evidence/airline-a12-postgres-deployment-20261117-run3/report.json)

## 5.3 实验一：同一个 Worker 崩溃，为什么有两种结局

以下命令使用本机端口 18238，生成一个新的证据目录。执行前可先用 `ss -ltn` 检查端口是否空闲。已经存在的输出目录会被拒绝，以保留原报告。

```sh
QUEUE_REPORT="evidence/airline-aftersales-postgres-course-$(date +%Y%m%d-%H%M%S)"
.venv-airline-agent/bin/python scripts/airline_postgres_aftersales_replay.py \
  --browser --output "$QUEUE_REPORT"
```

`run_once` 领取任务后得到 `token`、`generation` 和租约截止时间，随后独立心跳线程续租。每次续租不能超过原运行的总截止时间。即使心跳线程停了，执行线程也要在派发和回写时重新检查数据库中的租约。演练里的 `check_lease_expiry` 专门把失联点放在两种不同的位置。[Worker 循环](../../src/support_workbench/airline_queue_runtime.py) · [队列的 claim、heartbeat 和 reap](../../src/support_workbench/airline_queue.py) · [故障注入点](../../scripts/airline_postgres_aftersales_replay.py)

| 失联发生的位置 | 接管者能知道什么 | 过期后的处理 |
|---|---|---|
| 刚领取，尚无派发记录 | 这次执行还没有越过派发门槛 | 在总时限和领取次数允许时重新排队；下一次领取的代次增加 |
| 已预占派发，当前仍有未决派发 | 原任务可能已对外发送，单凭 Worker 失联无法证明结果 | 记录 `unknown`，停止自动重放；过期 Worker 不能回写迟到反馈 |

读报告时，除了 `status: passed`，再检查下面三个名字。第一个证明确实有过接管；第二个证明未决派发没有被重发；第三个证明旧 Worker 恢复也不能交付结果。三者一起才能说明恢复边界。[已归档的 21 项队列与浏览器检查](../../evidence/airline-aftersales-postgres-20261129-autorecover-web/report.json)

```sh
python3 - "$QUEUE_REPORT/report.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
for key in ("lease_can_be_reclaimed_before_dispatch",
            "lost_reserved_dispatch_stays_unknown_and_is_not_replayed",
            "expired_worker_cannot_publish_late_feedback"):
    print(key, key in r["checks"])
print("退出后的清理", r["cleanup"])
PY
```

## 5.4 实验二：退款提交暂缓，再从数据库读回结果

使用本机端口 18243。脚本从干净的临时 PostgreSQL 和 Chromium 开始。它在浏览器侧拦住原始提交，先让用户看到响应无法确认，然后才投递原始提交内容，以便稳定重现先查不到凭据、稍后又有凭据的顺序。

```sh
REFUND_REPORT="evidence/airline-postgres-full-journey-course-$(date +%Y%m%d-%H%M%S)"
.venv-airline-agent/bin/python scripts/airline_postgres_full_journey_replay.py \
  --output "$REFUND_REPORT"
python3 - "$REFUND_REPORT/report.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
for section in ("status", "booking", "receipt_review", "pg_counts", "cleanup"):
    print(section, r[section])
PY
```

在纸上画出三个时刻，再对照报告：

1. **确认已保存，原提交尚未到达。** 这时退款仍是 0。单纯“核对办理结果”只查现有凭据；旅客和办理人各自显式申请结果核验时，宿主为同一方案复用一条待办。
2. **原提交到达。** `CancellationMixin._submit_cancellation` 在业务事务内校验身份、方案摘要、原确认和当前资格。订单置为已取消、原航班商务舱回补一席、礼品卡退回 900，流水和凭据在同一事务产生。结果核验若与提交并发，会再次查询权威凭据。
3. **API 和 PG 重启后再查和重试。** 读回的凭据 ID 与原提交一致；同一办理人对同一方案、摘要使用原幂等键重试，系统返回已存在的凭据。另一份此前确认的旧方案还必须通过当前版本校验。

归档中的 `booking` 可用六个值复核：卡余额 299→1199，原商务舱余座 7→8，目标商务舱余座仍是 18，`receipts=1`，`ledger_entries=1`，`browser_submissions_delivered=1`。`refund_cents=90000` 的单位是分。凭据 ID 每个临时实例都不同，只比较同一实例的提交和读回。这里退款是业务资金效果；核验单状态只记录核对进度。[提交事务](../../src/support_workbench/airline/cancellation.py) · [原凭据与待办核对](../../src/support_workbench/airline/manual_review.py) · [故障与重启回放数据](../../evidence/airline-postgres-full-journey-20261129-offers/report.json)

## 5.5 六项工程要求如何落到可观察的行为

| 工程要求 | 可以实际检查的问题 | 已有观察 |
|---|---|---|
| 并发 | 两份已确认方案竞争同一订单，哪个能生效？ | 6 次竞争或重复提交中，1 次新办理、2 次读回同一凭据、3 次旧方案被拒。[并发实测](../../evidence/airline-postgres-mixed-20261126-final3/report.json) |
| 存储 | 重开后如何知道退过款？ | 同一账本、方案与凭据继续对应；同机冷备与有前提的恢复另有专项。[退款恢复](../../evidence/airline-postgres-full-journey-20261129-offers/report.json) · [冷备恢复边界](../AIRLINE_A13_BACKUP_RESTORE.md) |
| 分布式机制 | 一个进程失联，另一个进程凭什么接管？ | 单机独立 API 与两个售后 Worker，按租约代次和派发状态决定接管或停止；跨主机接管仍待验证。[部署验收](../AIRLINE_A12_POSTGRES_DEPLOYMENT.md) |
| 异常兜底 | 模型动作无效和模型请求是否已发送不明，能否同样处理？ | 前者仅在已结算特定格式错误、原查询已证实为空且有授权时可由规则接续；后者保留未知状态。[规则接续回放](../../evidence/airline-negotiation-fallback-browser-20261129/report.json) |
| 可观测性 | 变慢发生在入队前、队列里还是工具执行中？ | `mixed` 区分 HTTP 时长、队列等待、端到端时长与锁等待。该单机混合负载的队列等待 P95 是 2.92 秒，端到端 P95 是 4.07 秒，属于同一历史样本的不同观测段。[混合负载口径](../AIRLINE_POSTGRES_MIXED_ACCEPTANCE.md) |
| 权限沙箱 | 解析外部 PDF 的进程能动哪些文件？ | 独立解析 Worker 持解析槽，Linux 挂载、网络、PID 命名空间和资源限制约束子进程；核对超时清理、原件只读与宿主凭证隔离。[解析沙箱与测试环境](../AIRLINE_POSTGRES_PDF_JOBS.md) |

**课后练习。** 在混合负载报告中，`booking.replayed_submissions` 是 2。如果监控将三次成功返回都统计为三笔退款，应改哪个指标？答案是按新产生的凭据与资金流水计办理量，同一凭据的重试成功另外计数。进一步检查原库存和钱包的净变化。若申请只是等待模型结果，优先查运行 ID、队列状态和派发账本；若已经提交退款，优先查方案和凭据。[混合负载原始报告](../../evidence/airline-postgres-mixed-20261126-final3/report.json)

[上一课：票规资料与检索](04-policy-rag.md) · [下一课：设计评测与演示交付](06-evaluation-delivery.md)
