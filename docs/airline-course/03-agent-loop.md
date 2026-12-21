# 第 3 课　预算和时间冲突时，谁决定下一步

[课程目录](README.md) · [上一课](02-booking-handoff.md) · [下一课](04-policy-rag.md)

在第 1 课中，旅客可以指定出发时刻和预算。这一课把条件收紧到**没有一班能同时满足**。你将分别沿模型和工具的调用路径走一遍，判断一次补问、一次数据库搜索、一份待确认报价究竟是谁做的。实验只需已准备好的项目工作区。先做离线实验，再读已经归档的真实模型轨迹，就能核对两种运行方式。

## 1. 先做一次选择题

两名旅客持有订单 `0BMOWC`，5 月 16 日要从迈阿密到洛杉矶。条件是上午走、整单最多补 30 模拟元。如果系统只显示“没有航班”，旅客不知道该调整多少。怎样回答下面的问题？

```text
我们两人想把5月16日迈阿密到洛杉矶的票改到上午，经济舱，整单最多补30元。如果不能同时满足，就分别查一下守住时间要多花多少、守住预算最早几点能走，先给我看，别动订单。
```

试着在纸上列三行。第一行带上全部条件，第二行只去掉补差上限，第三行只延后最晚起飞时刻。若每次搜索都同时放宽两项，出现一班更晚、更贵的机票，旅客就无法知道到底需要牺牲哪项要求。

本课金额取自初始订单 `0BMOWC`。若它还没改签，可以沿用当前离线实例。若已完成第 2 课，请正常停止该临时实例，在项目根目录用下方命令启动一个新的临时实例。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_postgres_interview_demo.py --offline
```

以「旅客」身份发送上面的问题。等回复自动显示，展开「查看退改分析依据」。初始快照中有以下结果。[完整操作用例](../AIRLINE_POSTGRES_USER_MANUAL.md#原条件无解时比较时间和预算)

| 查询 | 工具返回的业务事实 | 旅客看到的取舍 |
|---|---|---|
| 全部原条件 | `empty`，没有候选 | 当前没有可选航班 |
| 保留上午，仅看最便宜的可行方案 | HAT008，11:00，两人整单补 42 | 维持时间需要比预算多 12 |
| 保留补差上限，仅看较晚最早一班 | HAT232，13:00，整单补 28 | 比原起飞上限 11:59 晚 61 分钟 |

接着发 **“下午绝对不行，钱可以再商量。”** 第二轮只应显示保留上午的试算。即使发送付款方式，也要先明确采纳新上限并重新查价。打开依据，本次离线协商第一轮是 **0 次模型决策、3 次只读工具查询**，第二轮是 **0 次、2 次**。这里能演示条件核对、差额计算和授权范围。查看下一节的真实记录才能观察模型是否参与过决策。[固定规则的实际网页回放](../../evidence/airline-flight-negotiation-fixed-default-20261129/report.json)

## 2. 沿网页请求找到模型、工具和宿主

**第一站是确定查询对象。** 在浏览器开发者工具 Network 中看请求。页面可以先向 `POST /flight-search-orders` 查询哪笔本人订单与原话对应。有票选航进入 `POST /reservations/{reservation_id}/aftersales-runs`，带 `text`、`turn_key` 和 `search_flights: true`；普通班表查询走 `POST /flight-search-runs`。首次排队成功后，页面通过 `GET /aftersales-runs/{run_id}` 读取同一次运行。若在同一轮结果上改条件，下一条 POST 用新的 `turn_key` 并带 `previous_turn_key`，服务端重新验证其身份、范围和版本，沿用核对过的条件。[网页路由](../../scripts/airline_chinese_web.py) · [入队及跨轮关联 `PostgresAftersales.start_raw`](../../scripts/airline_postgres_aftersales.py)

**第二站是把旅客的意思变成可以核对的数据。** 选航请求由 Worker 交给 `run_discovery`，它先调用 `parse_preferences`。这一步将“上午”和“整单最多补30元”转为 `earliest_departure="06:00"`、`latest_departure="11:59"`、`max_extra_cents=3000`。金额字段单位是分。授权试算存放在 `criteria.negotiation` 下，与原条件分开；“别动订单”从未变成办理授权。举例说，“预算30元”没有说明新票总价还是补差，工作台应先补问。预算扩大 12 模拟元代表多付的额度，不代表原票售价改变了。[条件解析](../../scripts/airline_flight_preferences.py) · [授权、撤回和跨轮沿用](../../scripts/airline_flight_negotiation.py)

**第三站是读懂真正的循环。** `run_aftersales_graph` 利用 LangChain 的 `create_agent` 构图。模型输出一个动作；`_HostTools.wrap_tool_call` 把允许的工具及参数交给宿主执行，并把结果作为工具消息送回图。模型看到反馈后，才有条件在下一轮决定继续搜索还是结束。选航工具参数由宿主按受验条件填充，模型选工具名。评分时要同时看 `trace`、`counters`、结果和执行模式；一个 Worker 完成了任务，只能说明任务得到处理。[图入口](../../src/support_workbench/airline/aftersales_graph.py) · [模型与工具回调](../../src/support_workbench/airline/agent_graph.py)

**第四站是核实工具查了什么。** `run_discovery` 里的 `search` 和 `lookup` 校验权限、订单版本及工具是否允许调用。原查询 `search_flight_options` 返回空，且旅客明确允许放宽相应条件后，可用 `probe_flight_budget` 或 `probe_later_departure`。每次试算都复制原筛选条件，仅改变一项，并保存实际访问数据的版本。结果里的 `flight_options.items` 仍然为空，试算放在 `tradeoffs`。界面据此把“按新上限重查”和直接选班做成不同的操作。[决策与交付](../../scripts/airline_discovery_agent.py) · [票价与全员余座](../../src/support_workbench/airline/flight_options.py) · [结果卡与重查](../../web/airline-chinese/flight-offers.js)

## 3. 用真实记录验证一次“再决策”

默认启动器进入 `live_aftersales`，使用真实 DeepSeek。以下命令只读取一份已归档的真实网页报告，不产生新的模型请求。在项目根目录执行。[真实网页原始记录](../../evidence/airline-flight-discovery-live-20261129/report.json)

```sh
.venv-airline-agent/bin/python - <<'PY'
import json
from pathlib import Path

report = json.loads(Path("evidence/airline-flight-discovery-live-20261129/report.json").read_text())
for turn in report["turns"]:
    result = turn["result"]
    flights = [i["flight_number"] for i in result["flight_options"]["items"]]
    print(result["state"], result["counters"], flights)
PY
```

第一轮只有“预算300元”，输出 `needs_info`、1 次模型请求、0 次工具调用。第二轮澄清为整单新票总价，输出 `answer`、2 次模型请求、1 次工具调用，只列 HAT019。第三轮将整单上限调至 360 并要求最早起飞，仍是 2 次模型请求和 1 次工具调用，结果依次为 HAT008、HAT232、HAT019。两次请求分别用来选择搜索动作、读取工具反馈再交付。价格与排序由服务计算。三轮共 5 次已结算模型请求。

退改比较和选航要分开观察。当旅客同时比较改签和取消，真实模式先从原话识别退改意图和有依据的字段，再进入退改图。图中可选 `preview_change`、`check_cancellation`、`find_alternatives`、`read_cancellation_policy`。在 G03 的两个归档用例中，一次收到 `denied` 后结束，一次收到 `needs_review` 后又读了取消政策。后续动作有真实工具反馈，也有 V2 提示中写明的分支要求。单独办理改签报价使用本地替身，金额、确认和提交继续由业务宿主处理。[原话识别](../../scripts/airline_aftersales_raw_intent.py) · [V2 决策协议](../../src/support_workbench/airline/aftersales_protocol_v2.py) · [G03 实测说明](../AIRLINE_AFTERSALES_LIVE_REMAINING.md#v2-政策与多航段实跑)

## 4. 确定何时停，如何解释一次失败

| 观察到的情况 | 宿主怎样处理 |
|---|---|
| 普通选航缺目的地、人数或预算口径 | 先补问，保留属于这一轮的已验证条件。下一条消息按新运行处理。 |
| 选航准确命中 | 通常至多两次决策、一次只读搜索。候选可选，报价和确认另走业务接口。 |
| 原条件为空，旅客明确授权两项取舍 | 至多四次模型决策、三次只读查询。明确只需一个可行备选时，可在找到第一个后结束。 |
| 真实模型的下一动作已结算但格式无效 | 选航已查明原条件为空，且仍有明确授权时，固定规则可在本轮接手剩余的获准试算。页面标出接手，并分别记录来源。 |
| 派发后结果未知、订单已变化或预算已用完 | 查看该轮状态与派发记录，避免重复请求或在旧条件上交付。原运行的读回不续增模型预算。 |

退改比较每轮最多 5 次模型请求（含一次原话意图识别）和 4 次只读工具调用。一个真实实例累计最多预留 10 次模型请求、1 美元本地估算额度。时限、费用预留和 Worker 对运行的所有权都由宿主管理。换标签页、看轨迹或刷新，不会清零额度。可以在 `_LeasedLiveAgent._decision` 中找到“预占 → 发一次请求 → 记录结算或未知”的顺序；在 `fixed_plan` 里找到规则接手的范围。[预算配置](../../src/support_workbench/airline_postgres_state.py) · [真实派发与停止](../../scripts/airline_postgres_aftersales.py) · [已结算无效动作的故障注入报告](../../evidence/airline-negotiation-fallback-browser-20261129/report.json)

## 5. 实验结论与自查

如果要判断一次额外模型调用是否值得，比较条件应相同。曾固定同一订单、同一权限及工具，对 4 个开发会话的 5 轮输入分别执行三条路径：

| 路径 | 满足该轮业务预期 | 真实模型请求数 |
|---|---:|---:|
| 固定规则计算下一步 | 5/5 | 0 |
| 模型只规划一次，后续走固定流程 | 4/5 | 5 |
| 模型逐步读取反馈再选动作 | 3/5 | 7 |

多步路径在主案例原搜索为空后给了无效动作，没交付两个取舍，后续一轮随之阻断。这是增加最终规则接手机制之前的开发对照。规则接手另用 Chromium、PostgreSQL 和模拟 HTTP 故障验证过；单列这份报告才能看清哪些结果由模型独立完成。可用下面的问题检查自己是否读懂了实现。[三路对照及各轮失败](../../experiments/airline_business/negotiation_cases/README.md)

1. **如果取消预算放宽授权，应发生什么？** 在下一轮的 `criteria.negotiation` 确认获准方向不再包含预算，再看 `trace` 中是否还有预算试算。
2. **为什么看到两个试算仍不能“选第一班，用卡支付”？** 查看 `items` 与 `tradeoffs` 的区别。只有旅客明确修改条件、重新查到正常候选，再选班、给付款方式，才有生成方案的依据。
3. **刷新后只看到旧回复，怎样判定系统是否重跑？** 比较刷新前后的运行 ID 和账本次数。原 ID 和同一份结果能读回、无新增派发，是恢复成功；新条件的续问应有新的运行 ID。

继续读 [第 4 课　票规 RAG](04-policy-rag.md)，把“从工具得到一个金额”与“从资料给一句话找到可靠依据”放在同一笔旅客咨询里理解。
