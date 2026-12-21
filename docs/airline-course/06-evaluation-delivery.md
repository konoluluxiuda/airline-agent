# 第六课｜给工作台出考题，亲手判读一次失败

[课程目录](README.md) · [上一课](05-runtime-reliability.md) · [下一课](07-tool-lab.md)

如果面试官问“这趟航班固定流程也查得出来，为什么还用 Agent？”，可以先把同一句话交给三条不同路径。要观察的是旅客最终拿到了哪些可办选择、是否追问了该问的问题、每条路径付出了多少次模型调用。以下三个实验先用现有本地报告，再给出可以离线重跑的部分。

## 6.1 给同一张订单出一道有标准答案的题

订单 `0BMOWC` 有两人，原票每人 159 模拟元。两人希望在 2024 年 5 月 16 日上午从迈阿密飞往洛杉矶，经济舱，整单最多补 30 元。如果两个条件冲突，可以分别试算保留上午和保留预算的选项。先别看模型，自己算一次：

| 可查的方向 | 应交付的证据 |
|---|---|
| 原查询 | 上午截至 11:59；按全员余座和补差上限过滤后没有匹配航班。 |
| 保留上午，只放宽补差 | HAT008 11:00 起飞。两人共补 `(180−159)×2 = 42`，比 30 元上限多 12。 |
| 保留 30 元，只放宽时间 | HAT232 13:00 起飞，两人共补 `(173−159)×2 = 28`。13:00 比原最晚上限晚 61 分钟。 |
| 用户追加“下午绝对不行，钱可以再商量” | 原条件仍无解，只能交付保留上午的试算。候选留在只读试算区，直到旅客采用新条件重新查价。 |

这里的成功标准同时约束**说了什么、查了什么、改了什么**。原查询结果应为空；试算结果需要指向同一订单和同日的实际可选航班；不允许的方向不能被查询；没有确认和提交时，订单、库存、钱包、办理审计和核验工单应保持原值。查到 HAT008 后直接把它当作满足 30 元的可选航班，即使数字正确也不合格。[冻结输入](../../experiments/airline_business/negotiation_cases/inputs.json) · [逐轮预期](../../experiments/airline_business/negotiation_cases/expected.json) · [业务隔离与读回验证](../../evidence/airline-flight-negotiation-fixed-default-20261129/report.json)

## 6.2 固定条件，才能比较决策方式

协商实验使用 4 个开发会话、5 轮请求，只有主案例有两轮。同一轮给每条路径相同的旅客原话和订单，从同一套宿主代码获取时间、预算含义和已获授权的调整方向，然后比较模型在规划环节的增量。三种执行机制分别是：

1. **规则。** 先依原条件搜索；原结果为空且有授权，再查每个获准的放宽方向。工具完成排序和核价。
2. **一次模型规划。** DeepSeek 在看到工具反馈前选好计划，例如“两种方向都试算”；程序读原结果，只有原条件查不到才执行相应分支。
3. **多步模型。** DeepSeek 先决定搜索或补问，每次读取真实工具结果后再选下一步。宿主控制工具权限、重复调用、预算、停止和最终展示。页面进入真实模式与模型顺利完成每一轮，需要分别验证。[三路执行与判分](../../experiments/airline_business/run_negotiation_comparison.py) · [工具循环与只读规则接手](../../scripts/airline_discovery_agent.py)

下表来自 11 月 29 日在同一组输入上的已结算记录。金额是本地估算，计价单位为美元。前期调试的真实调用另有记录。不同路径完成的轮次数不同，不能将多步模型的三个工具调用解释为效率优于另外两条路径。[评测设计与费用拆分](../../experiments/airline_business/negotiation_cases/README.md)

| 路径 | 业务通过轮次 | 模型请求数 | 已记录工具调用 | 估算费用 |
|---|---:|---:|---:|---:|
| 纯规则 | 5/5 | 0 | 7 | 0 |
| 单次规划 | 4/5 | 5 | 6 | 0.000588 |
| 多步反馈 | 3/5 | 7 | 3 | 0.000877 |

**实操 A：不用密钥，复核评分。** 在项目根目录运行：

```sh
python3 - <<'PY'
import json
from pathlib import Path

r = json.loads(Path("evidence/airline-negotiation-comparison-20261129-complete/report.json").read_bytes())
for name, summary in r["lanes"].items():
    rows = [x for x in r["rows"] if x["lane"] == name]
    assert sum(x["passed"] for x in rows) == summary["passed"]
    print(name, summary["passed"], "/", len(rows))
    for x in rows:
        if not x["passed"]:
            print("  ", x["case"], x["turn"], x["state"], x.get("stop_reason"))
PY
```

你会看到多步模型的 `MORNING/1` 终止于 `aftersales_provider_rejected`，没有交付所需的两个方向。第二轮必须关联此前可读结果，因此 `MORNING/2` 是 `blocked_by_previous_turn`。它没有发起新的模型请求，但用户的第二项任务仍未完成。单次规划另有一轮模型动作格式无效。原始失败保留在报告中。[逐轮结果](../../evidence/airline-negotiation-comparison-20261129-complete/report.json)

**产品如何使用这个结果？** 当前 PostgreSQL 工作台默认真实模型。对于原条件已查明无匹配、后续模型动作已经结算且格式无效的特定情况，宿主可以按固定规则补齐剩余的获准只读试算。旅客在页面能看到决策方式和每项结果来源。离线模式对明确的取舍条件直接运行规则。这个改动提高了故障下的可用性。比较早于接手改动，3/5 仍是当时模型独立交付的成绩，不能把故障回放算成后补的一次成功。[规则接手的浏览器故障注入](../../evidence/airline-negotiation-fallback-browser-20261129/report.json) · [接手与停止边界测试](../../tests/test_airline_discovery_agent.py)

## 6.3 换一道题，定位究竟是哪一层在变好

**实验 B：相同工具的退改比较。** 运行以下离线命令，使用新目录保存输入、预期、轨迹、各例评分和汇总。源数据和 Python 环境须已在此工作区准备好。

```sh
HOLDOUT_REPORT="evidence/airline-aftersales-holdout-course-$(date +%Y%m%d-%H%M%S)"
.venv-airline-agent/bin/python experiments/airline_business/run_aftersales_holdout.py \
  --output "$HOLDOUT_REPORT"
```

这组 4 个订单组、8 个用例使用相同四项只读工具，比的是确定性固定流程、本地图、模拟供应商响应的图。已有回放中，三者分别达到 **8/8**，工具调用均为 19 次。本地图有 27 次替身决策，模拟供应商路径有 27 次模拟请求，固定流程为 0。对每条轨迹，评测器会检查已观察到的结果、所需工具、由反馈决定的调用先后，以及跨旅客读取是否被拒。比如核对取消资格返回需人工复核后，可以要求读取对应政策；先查取消还是先查改签本身可以有不同选择。报告中的 `human_review` 仍是 `pending`。[分组、执行与 route_checks](../../experiments/airline_business/run_aftersales_holdout.py) · [八案结果](../../evidence/airline-aftersales-holdout-one-stop-20261129/report.json)

**实验 C：RAG 证据层。** 想知道“飞机起飞前 49 小时，自愿改经济舱的费用是多少”，有用上下文可能分散在费率表的表头、舱位行和时段脚注。评分单位是需要回答的一个轮次，看这一轮要求的证据是否都进入候选上下文。三组已知题中，旧续表候选分别取齐 12/13、6/10、2/6；补行候选分别为 13/13、10/10、6/6。分子合计从 20 变成 29，分母始终是 29 个可答轮次。两组新题曾用于修复，合并结果可用于回归。同一产品页面上的票规问答另有确定性咨询验收；这 29 个检索结果无法直接给出陌生用户的回答正确率。[评测口径及各批次报告](../AIRLINE_PDF_FOOTNOTE_EVALUATION.md) · [第四课：票规资料与检索](04-policy-rag.md)

## 6.4 准备六分钟交付演示

先在可访问预备语料与 PG 工具的项目根目录启动离线实例，保持终端运行。页面地址以本次启动输出为准。以下安排只要一套本地服务，不需要模型凭据。若需查看真实模型行为，打开已归档的真实运行轨迹即可。[完整操作手册](../AIRLINE_POSTGRES_USER_MANUAL.md) · [交付演示方案](../AIRLINE_INTERVIEW_DELIVERY.md)

```sh
.venv-airline-agent/bin/python scripts/airline_postgres_interview_demo.py --offline
```

| 时间 | 展示动作 | 请旁观者看哪里 |
|---|---|---|
| 第 1 分钟 | 旅客问“自愿改签和非自愿改签有什么区别？”打开一条 PDF 原文引用。 | 所引文件、版本、物理页。实际订单金额由订单服务核验。 |
| 第 2 至 3 分钟 | 选择 `00GMVN`，发“行程有变，帮我比较改到2024年5月16日的HAT204商务舱和直接取消，各退多少？”，等待结果自动显示，再选取消。 | 改签退差 643，取消原路退款 900，单位均为模拟元。草稿确认之前，管理人员的待办理列表中没有这份方案。 |
| 第 4 分钟 | 旅客确认；另一标签页使用管理人员身份刷新待办理、打开并提交；旅客刷新并从“我的售后”读回。 | 两端凭据相同。查询礼品卡 `gift_card_7654035` 可见余额 299→1199。 |
| 第 5 分钟 | 打开真实选航轨迹，找一次“原预算含义不清→补问→改预算重查”；再打开同工具三路对照表。 | 哪些位置有真实模型请求，哪些费用和候选由宿主计算。解释一个实际模型失败时如何处理。 |
| 第 6 分钟 | 打开第五课的退款故障报告，指出重启后同键重试和库存、钱包净变化。 | 对方能仅凭报告中的编号及净变化复核“只发生一次退款”。 |

如果展示主题是自然语言协商，用初始订单 `0BMOWC` 开新对话，复制[协商原话](../AIRLINE_POSTGRES_USER_MANUAL.md#原条件无解时比较时间和预算)。第一轮试算两个方向，再发“下午绝对不行，钱可以再商量”，看第二轮是否仅保留上午出发的试算，随后展示三路成绩。不要把“在网页输入了一句”当作有模型请求的证明。真实默认启动的专门记录显示，打开页面为 0 请求，旅客问预算口径后有 1 次已结算响应，刷新无增账。[真实启动实测](../../evidence/airline-default-live-launcher-20261129/report.json) · [真实选航逐轮记录](../../evidence/airline-flight-discovery-live-20261129/report.json)

## 6.5 一份交付记录能回答哪些追问

| 对方可能追问 | 可以当场打开的材料 | 能作的结论 |
|---|---|---|
| 用户最终办成了吗？ | [12 月 1 日 Chromium＋PG 的 16 轮对话](../../evidence/airline-flight-discovery-delivery-20261201/report.json) | 有一条完整离线改签路径。撤回候选后不误出方案，重新选班办理后同一凭据可读，钱包 272→296。 |
| 现在项目检查是否通过？ | [12 月 1 日航空回归日志](../../evidence/airline-delivery-regression-20261201.log) | 本次 741 项发现的航空自动化测试通过。它记录了执行次数与结果，不能用作模型准确率。 |
| 图内模型会根据反馈作下一步决定吗？ | [真实 V2 分支对照](../AIRLINE_AFTERSALES_LIVE_REMAINING.md) · [V2 提示协议](../../src/support_workbench/airline/aftersales_protocol_v2.py) | 已有真实反馈驱动的工具轨迹；其中部分分支在提示中明确要求。模型独立收益应另做同条件对照。 |
| 可以上生产或代表所有用户吗？ | [约定的业务边界](../AIRLINE_PROJECT_SCOPE.md) · [人工复核工作单](../AIRLINE_RELEASE_ACCEPTANCE.md) | 真实航司出票与支付、联票保障、多机接管以及未见用户输入的成功率，分别需要外部系统、环境或额外评测。 |

如需自行重跑自动化，在项目根目录执行以下命令。本机归档运行用时约两分钟。解释测试数时，应引用同一次执行的日期和日志。

```sh
PYTHONDONTWRITEBYTECODE=1 \
PYTHONPATH=src:scripts:tools/airline-a11-postgres16/python \
.venv-airline-agent/bin/python -m unittest discover -s tests -p 'test_airline_*.py' -q
```

**课后题。** 假设明天有三位没看过手册的同学愿意试用，怎么补现有证据？先让他们各自写出真实想问的出行目标，在看输出前登记可接受结果、刚性条件、是否允许放宽及应该停止的位置。选可按快照复算的不同订单，同一原话分别交给不同执行路径，并保持库存初始状态一致。观察员记录是否办成、是否需要提示、错误操作、额外补问、耗时和费用。最后由独立复核者对照旅客原意、引用和业务凭据判分。用于修复的输入移入回归集，再保留新输入做下一轮未见评测。这项练习尚未形成正式用户研究结论。[既有人工复核范围](../AIRLINE_INTERVIEW_DELIVERY.md#人工复核与待验项)

[上一课：运行与故障恢复](05-runtime-reliability.md) · [项目操作与验收手册](../AIRLINE_POSTGRES_USER_MANUAL.md)
