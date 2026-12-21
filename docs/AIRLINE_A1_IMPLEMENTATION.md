# 航空 A1：确定性业务闭环与受限工具

更新：2026-11-14（Asia/Shanghai）。本阶段开始实际实现已固定的航空方向，参考保险顾问源码的工具、Service、Repository 分层。不是新的选题方案。

已能在独立页面完成：读取本人订单、建立申请、查询航班、核算补退差、查看政策原文锚点、旅客确认、办理人员提交，以及重启后查询同一凭据。当前没有接入航空 Agent 循环；页面选择和工具门面不作为自主决策证据。

## 1. 代码与技术边界

| 文件 | 已实现职责 |
|---|---|
| `src/support_workbench/airline/service.py` | 可信成员/订单归属、申请修订、资格与报价、确认、锁后重验和原子提交。 |
| `src/support_workbench/airline/repository.py` | SQLite 与 PostgreSQL 共用存储合同，workspace 隔离、CAS、操作唯一约束和审计。 |
| `migrations/airline_001.sql` | 独立航空实体、成员、幂等操作、审计表与迁移校验。 |
| `src/support_workbench/airline/api.py` | 本实例令牌映射、严格请求体、受控错误、业务 API 与静态页面。 |
| `src/support_workbench/airline/tools.py` | 五个运行时无关工具，逐次校验身份、申请和修订；确认和提交不作为工具。 |
| `web/airline/` | 独立原生 HTML/CSS/JS：旅客办理准备、方案与引用、身份切换和办理结果。 |
| `src/support_workbench/airline/bootstrap.py` | 固定公开数据核验、新状态和身份生成、只读检查、独立监听。 |
| `scripts/airline_web.py` | 显式初始化、检查或启动，不读取旧宿主配置。 |
| `scripts/airline_a1_replay.py` | 新临时实例上的真实 Chromium 页面操作、服务重启、持久事实与旧源码摘要检查。 |

业务接口合同见 [CONTRACT.md](../src/support_workbench/airline/CONTRACT.md)，完整操作见[运行指南](AIRLINE_LOCAL_RUNBOOK.md)。代码在第二项目的独立航空命名空间内；第一医疗项目未修改，原支持宿主源码和既有状态保留。

PostgreSQL 是已编写的适配器，不是本阶段验收后端。当前 WSL 会话没有可用 Docker/PostgreSQL，未启动或连接其他数据库。实际启动必须明确 `--sqlite-reference`；SQLite 文件级串行写入不能转述为 PostgreSQL 吞吐、多机容错或生产可靠性。

## 2. 数据从哪里来

只导入已固定的 MIT `tau2-bench` 航空模拟快照，不执行其工具源码，不加载课程 `.env`、账户或端口。

| 项目 | 固定事实 |
|---|---|
| commit | `c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4` |
| 原库 | 500 用户、2,000 订单、300 航班号，展开为 9,000 个按日航班实例。 |
| DB SHA256 | `1af9fea6e03ca7ca15a22bb3fcaf3e351393e3fc9070b6777947da8996f7531b` |
| policy SHA256 | `10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4` |
| 政策版本 | `tau-airline-c06b07dd7c4d-10dc05254215` |
| 场景时钟 | 2024-05-15 15:00 EST；用于可办理行程判断，独立于当前机器时间和方案过期计时。 |

初始化检查 capture manifest、commit、文件摘要/大小及 MIT 原件，将许可证保留在新实例内。运行时不加载 `review-only` 预期、隐藏目标或拟答案。浏览器和单元测试使用开发事实，不能声称是独立未见测试集；五条自然语言候选及 RAG 问题仍为 `human_pending`。

## 3. 报价与办理如何保证一致

首版只接受本人已有单程、单航段订单，保持起终点、乘客不变，正向办理原舱限定 economy/business。basic 改航班日期明确拒绝；联程、新订、取消、真实支付不在首版范围。

差额使用订单的历史票价与目标当前价格，按人数计算整数 cents。保险、行李不重复收费，信用卡不虚构余额或授信。

| 已验证开发例 | 依据 | 单次办理效果 |
|---|---|---|
| `0BMOWC`，2 人，economy | 历史 159 → 目标 180，差额 `(180−159)×2=42`。旧航班挂牌 140 不参与核价。 | 礼品卡 272→230；旧余座 3→5，新余座 19→17。 |
| `00GMVN`，1 人，business | 历史 900 → 目标 257，退差 643。旧航班挂牌 500 不参与核价。 | 信用卡资料不改写；旧余座 7→8，新余座 18→17；新增模拟退款账本。 |

这里沿用 benchmark 的模拟 dollars，不涉及换汇或真实付款。页面显示的模拟金额只是该本地业务单位。

```mermaid
stateDiagram-v2
    [*] --> 申请已保存
    申请已保存 --> 不可变方案: 查询与确定性核价
    不可变方案 --> 旅客已确认: 本人确认同一摘要
    旅客已确认 --> 已办理: 授权人员提交且锁后重验通过
    不可变方案 --> 需重新核价: 过期或事实/修订变化
    旅客已确认 --> 需重新核价: 过期或事实/修订变化
    需重新核价 --> 不可变方案: 新方案与新确认
    已办理 --> 已办理: 查询凭据或同键同内容重放
```

方案摘要绑定申请修订、原订单、乘客数、目标行程、每人价格、总差额、付款方式、政策摘要/版本、相关数据版本及有效期。旅客确认不会修改库存、订单或资金；operator 可以提交，但不能代旅客确认。

提交在同一短事务内重新验证权限、归属、确认摘要、修订、有效期、价格、余座和礼品卡余额，再更新订单、库存、模拟付款/账本、凭据、申请和审计。同航班换舱按库存净变化处理。相同授权 actor、幂等键和内容返回原凭据；相同键换内容冲突，换键也不能再次办理已提交方案。

提交响应丢失不等于回滚。页面在结果未知时停止自动写重试，先读取持久凭据；测试覆盖提交后丢失响应和重新打开数据库的恢复。

## 4. 工具为下一阶段准备什么

五个工具：`read_reservation`、`search_flights`、`quote_change`、`search_policy`、`read_policy`。宿主绑定 Actor、订单、申请与 revision，模型参数不能包含身份、角色、workspace 或替换申请的字段。调用前后均复核权限和修订；新修订、撤权后不交付旧结果。

`quote_change` 只能准备不可变方案。工具列表没有确认、提交、任意 SQL、文件读写、联网抓取或命令执行入口。`read_policy` 只能回读本门面已观察、仍在同一政策版本且内容一致的证据。

当前工具门面只有实例内最多 6 次计数、call ID 去重及结构化反馈，失败也保留已接纳的次数。**重建实例会重置这份局部计数**，因此不能用它替代计划中的持久预算、请求累计 12/18、deadline、取消或未知派发账本；这些是下一阶段接模型循环之前的门槛。

当前政策搜索只对宿主规则所选的少量片段做字面 AND 定位，并明确返回覆盖限制。它没有接入离线父子块 BM25，也没有翻译、向量、语义重排或模型生成；零命中不能解释为政策不存在。[既有固定检索对照](AIRLINE_RAG_ITERATION_V1.md)保留，不把静态引用称作完整 RAG，更不把工具数量称作 Agent 完成。

## 5. 六类工程要求的本阶段证据

| 要求 | 航空 A1 已实现/验证 | 尚待验证 |
|---|---|---|
| 并发 | 相同幂等键竞争只有一次效果；两订单争抢最后座位不超卖；版本 CAS。 | PostgreSQL 实际竞争、负载、航空任务并发与性能。 |
| 存储 | 独立持久 SQLite；方案/确认/账本/凭据同事务；进程重启后可查。PG 显式 schema 与迁移已写入。 | PG 后端验收，航空备份恢复与任务存储。 |
| 分布式 | PG 适配器写入 workspace 事务锁与 CAS；业务不依赖进程内订单状态。 | 尚无航空多 Worker 队列、租约/接管或多机演练，不能记作完成。 |
| 异常兜底 | 五个提交前故障点回滚，提交后响应丢失查询、过期/陈旧方案拒绝、安全错误与无自动写重试。 | 模型/工具未知派发、Worker 崩溃、租约和请求取消。 |
| 可观测性 | 事务内持久审计、HTTP 请求标识、工具局部元数据、可查询凭据；回放留截图和机器报告。 | Agent 的 request/revision/run/dispatch 全链路、延迟/预算监控与告警。 |
| 权限沙箱 | 新随机令牌、服务端角色映射、owner/workspace 门禁、严格工具参数、无交易模型工具；仅 loopback。 | Agent 持久调用网关；航空应用没有单独容器资源限制验证。 |

旧支持宿主的 115 项冻结文件摘要在浏览器回放中核对。旧宿主已有的队列、容器、压测和备份成绩不能直接移作航空成绩。

## 6. 复现与失败记录

```sh
cd /home/zry/workspace/Support-Workbench
PYTHONPATH=src .venv-onyx/bin/python -m unittest discover -s tests -p 'test_airline_*.py' -v
.venv-onyx/bin/python scripts/airline_a1_replay.py --out evidence/airline-a1-NEW --port 18197
```

回放使用现有 Playwright、浏览器和中文字体缓存，不下载安装内容。输出必须全新，初始化本次临时状态、启动自己的子进程，结束停止该进程并删除该临时状态；保留截图和 `report.json`。实际演示实例与测试实例分离，凭据不写日志/报告/截图。

保留首次失败，不覆盖：

| 记录 | 结果与修正 |
|---|---|
| [第一次回放](../evidence/airline-a1-20261114/report.json) | 已完成页面提交，在查询后文本比较断言处失败。改为等待查询完成再比较实际文本；另从截图发现切身份后付款提示残留，已修复清空。 |
| [第二次回放](../evidence/airline-a1-20261114-replay2/report.json) | 端口残留 TIME_WAIT 导致启动失败；监听增加 `SO_REUSEADDR`，未启用端口共享。 |
| [第三次回放](../evidence/airline-a1-20261114-replay3/report.json) | 页面和进程恢复通过，随后回放脚本漏调用 Repository 显式 initialize；修正测试入口。补上中文字体配置。 |
| [第四次回放](../evidence/airline-a1-20261114-replay4/report.json) | 18 项检查通过，含补差闭环、basic 拒绝、进程重启与 115 文件摘要。 |

扩展回放保留了 [final](../evidence/airline-a1-20261114-final/report.json)、[final2](../evidence/airline-a1-20261114-final2/report.json) 和 [final3](../evidence/airline-a1-20261114-final3/report.json) 的失败：先是 Playwright 对 disabled fieldset 本身的断言不适用，改为验证内部订单按钮确实不可用；随后发现测试将最小化存储的 profile 与整个上游 user 对象比较，改为只比较源 user_id/payment_methods。两者是回放断言问题，未修改业务结果来迁就预期。

**最终 [final4 回放](../evidence/airline-a1-20261114-final4/report.json) 25 项通过**，包含补差、退差、basic 拒绝、viewer 控件、身份切换付款提示清理、实际进程重启、持久金额/库存/唯一账本及 115 项旧源码摘要。无未捕获浏览器错误；临时实例已清理，演示初始订单没有用于回放。

**统一 unittest 79 项全部通过**：45 业务、6 HTTP/页面资源、14 受限工具、14 初始化/健康检查，耗时 11.266 秒，模型调用为 0。[测试汇总与环境](../evidence/airline-a1-20261114-final4/validation.json)、[实现文件摘要](../evidence/airline-a1-20261114-final4/source-manifest.json)保留本阶段快照。测试分支数量不代表独立业务样本数量或 Agent 分数。

独立代码审查还发现异常 traveler 缺 owner 时列表可能退化为全 workspace、以及启动检查未验证数据库事实，两处均在交付前修复并保留回归；只读健康检查拒绝未合并 WAL，避免把它忽略为健康快照。

## 7. 下一阶段的固定任务

围绕本业务继续做 LangChain/LangGraph 单 Agent 适配，先用显式 fixture 验证真实工具反馈→再次决策、补问结束/新修订恢复、预算/取消/未知派发；业务工具和交易服务共用，不再另写模型交易路径。持久预算与状态隔离验证通过后再接页面。

随后接入固定版本政策父子检索与 BM25，保留全文、固定 RAG 和固定业务流程对照；中文和跨章缺口继续单列。真实模型质量需要另行明确调用授权，当前实际模型调用为 0，不能报告 Agent 准确率或收益。PostgreSQL/队列验收在可用的独立运行环境中继续，不借用第一项目数据库或端口。
