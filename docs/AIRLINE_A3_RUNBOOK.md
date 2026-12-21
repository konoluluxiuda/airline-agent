# A3 本地操作：政策检索、受控方案与恢复

日期：2026-11-14。操作对象为新的 A3 实例；A1/A2 数据不能直接用此入口启动。项目业务与技术边界见 [A3 实现说明](AIRLINE_A3_IMPLEMENTATION.md)。

## 1. 环境和启动

使用已有 `.venv-airline-agent`，不安装课程整套环境，不配置 provider 或 embedding。当前是 LangChain 1.3.14 / LangGraph 1.2.10 + SQLite 参考模式 + 明确的本地 fixture。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_rag_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --state runtime/airline-a3-NEW --init
.venv-airline-agent/bin/python scripts/airline_rag_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --state runtime/airline-a3-NEW --port 18201
```

`NEW` 必须换为尚不存在的实例名。若已准备正式演示实例，只运行第二条并使用该实例的路径，不能重复 `--init`。初始化写入原始快照和新随机身份，所有实例文件保持私有权限。正常启动核验索引、来源、激活标记和现存账本，不重建丢失的账本、不修改旧实例。

启动仅绑定 `127.0.0.1`。18195 和 18198 留给 A1/A2；旧支持宿主端口也受统一保护。端口占用时更换明确端口，不终止其他项目。一个状态目录只允许一个 A3 宿主持有文件锁。

| 实例 | 地址 | 凭据 |
|---|---|---|
| A3 | <http://127.0.0.1:18201> | `runtime/airline-a3-demo-20261114/credentials.json` |
| A2 保留 | <http://127.0.0.1:18198> | `runtime/airline-a2-demo-20261114/credentials.json` |
| A1 保留 | <http://127.0.0.1:18195> | `runtime/airline-a1-demo-20261114/credentials.json` |

请在本机凭据文件内选择账户并复制 token 到页面，文件内容无需发到对话、日志或截图。不同实例的 token 不通用。页面登录后会清空输入框，刷新后重新登录。

## 2. 先看手工检索

1. 使用 A3 的 `traveler-charge` 登录，加载订单 `0BMOWC`，建立申请。
2. 在政策检索区明确输入 `modify flight payment` 并点击查询。页面显示子块分数、父章、版本及原文位置。
3. 选择返回 ID 回读完整原文。尚未搜索的 ID、全文比较 ID、其他申请或其他修订的 ID 都不能据此读取。
4. 输入纯中文 `请问如何改签`，观察字面 BM25 的空结果。它不表示不存在改签规则；当前检索没有跨语言语义能力。

这两种手工按钮不启动 Agent，不调用模型，也不改变方案、订单或模拟资金。点击前后可检查 Agent current 仍为空，或已存在 run 的计数没有变化。

切换身份、申请或修订会清空页面的检索和引用。服务端只暂存已交付 ID，按 actor/request/revision 隔离，最多 64 个上下文、300 秒 TTL；重启/过期后重新搜索即可。手工搜索不能给图内模型暗中增加证据。

## 3. 准备改签方案

在 `0BMOWC` 的申请文本中明确保存：

```text
Change flight 2024-05-16 HAT008 economy gift_card_1617909
```

这是一个用于工程演示的显式替身输入，日期、航班号、舱位和付款 ID 都由使用者给出。系统不会代猜隐藏目标，也不会把中文自动改写成英文。

点击“启动 Agent”后，订单准备计为工具 1；实际图中的政策检索、航班查询、报价分别计为工具 2/3/4。正常方案使用 4 次本地模型替身调用。轨迹里必须看到 `read_reservation → search_policy → search_flights → quote_change` 的真实结构化反馈。

核对方案：原订单两人，历史单人价 159，目标单人价 180，补差 **42.00**。该金额由业务服务按分计算，模型不会算账授权。Agent 到此仅准备不可变方案；订单、库存、余额、账本及办理凭据尚未改变。页面同时展示业务规则锚点与宿主核验的本轮检索上下文，两者不是同一种引用。

若需求缺少日期、航班或付款 ID，则可能补问；若政策字面检索无上下文，则先补充检索需求。保存补充会增加业务修订，之后显式启动新 run；申请累计预算继续保留。超过 2,048 字符的原文查询不会被静默截断。

## 4. 旅客确认与授权办理

1. `traveler-charge` 核对同一个具体方案、差额和付款方式，勾选确认并提交旅客确认。
2. 切换 A3 的 `operator`，加载该 quote ID，复核旅客已确认状态。
3. 勾选办理确认并提交，读取唯一办理凭据及前后变化。

此例 `gift_card_1617909` 从 272.00 减至 230.00；原航班座位归还两席，目标航班扣两席。具体快照以页面和凭据为准。确认和提交均是宿主入口，不在模型工具列表内；重复提交使用同一幂等键查询同一结果。

若提交响应丢失，先读取已有方案/凭据，不新建操作或据网络失败推断未提交。业务事务、故障和竞争机制沿用 [A1 指南](AIRLINE_LOCAL_RUNBOOK.md)。

## 5. 取消、断线与重启

刷新或丢失启动响应时，使用“查询当前运行”或已有 run ID 恢复 GET。页面不会自动重发启动，预算不归零。已完成结果重启后仍可读取。

取消由宿主持久记录；底层本地回调即使迟到，也不能继续发工具或交付结果。进程重启将遗留 running 按已知/未知派发情况封闭，**不会重新 invoke 旧图**。这里没有原生 LangGraph checkpoint/resume。

申请修订后旧 run 的行动与 transcript 不再交付。政策撤回、来源变化或证据改变时，A3 返回交付阻断，页面清除旧方案和引用。派发记录、预算及取消入口仍保留；不能绕过门禁读取旧行动。

## 6. 本地对照与验证

```sh
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover \
  -s tests -p 'test_airline_*.py' -v
.venv-airline-agent/bin/python scripts/airline_a3_replay.py \
  --out evidence/airline-a3-replay-NEW --port 18202
.venv-airline-agent/bin/python experiments/airline_rag/run_online_parity.py --help
.venv-airline-agent/bin/python experiments/airline_rag/run_online_parity.py \
  check --output evidence/airline-rag-a3-parity-20261114
```

回放使用新的临时 `airline-a3-replay-*` 状态和新端口，结束清理自己的状态/进程。证据目录必须全新。不要对正式演示执行回放或修改其数据库；原始失败同样保留。

离线固定 RAG 与全文对照共用一个透明的原文生成替身，仅报告检索排序一致性、上下文、引用门禁和本地调用数，不等于答案准确率。16 条开发问题全部 human_pending；完整业务的独立验收数据和真实模型评测仍待完成。

本轮无新增依赖、模型下载、provider 调用、推送或发布。不能将该演示写成真实航司接口、真实付款、语义检索提升、PG 实测或多机容错。
