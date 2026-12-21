# 第 7 课 · 动手把查航班接成一个只读工具

[课程目录](README.md) · [上节：评测与交付](06-evaluation-delivery.md)

第 3 课读过模型和宿主之间的协议。这次从一个空的 Python 进程开始，把已有的航空查询接入一个最小的 LangGraph 工具循环。你会跑两遍同一句业务请求，只改补差上限，观察工具反馈怎样改变下一步。再换一个测试旅客，检查知道订单号能否查到别人的机票。

本实验在工作区已有的 Python 环境中运行。快照取自项目本地数据；为方便反复实验，使用项目现成的测试辅助函数把这笔订单、同航线班次和两个模拟身份装入**临时 SQLite**。图使用本地决策回调，模型费用为零。网页默认入口用的是 PostgreSQL、队列和独立 Worker，它们的交接和故障处理分别在第 2、5 课验收。

## 7.1 写代码前，先画出工具的边界

需求是“帮我看这笔订单两位旅客在 5 月 16 日上午可改哪些班次”。调用方已经知道用户是谁、查哪张票、允许的时间和金额。工具名使用项目已有的 `search_flight_options`，模型提出的参数为 `{}`，宿主从本轮已经核对的上下文取值。工具返回足以决策的字段：查询状态、匹配数量和候选航班号。把乘机人姓名、礼品卡号和付款凭据送给模型，对这个问题没有帮助。[正式工具定义](../../scripts/airline_discovery_agent.py#L16) · [服务端筛选和计价](../../src/support_workbench/airline/flight_options.py)

这条工具链只有三次交接：

1. 决策回调第一次执行，返回一个 tool 动作。LangChain 为这次调用生成标识。
2. 工具回调读取绑定旅客的订单和当天可用航班，将结构化反馈送回图。观察返回的匹配数量。
3. 决策回调第二次执行。上一条消息已经是 tool，它能读取实际结果，选择结束或补问。终端中的角色顺序可以验证反馈确实回到了决策处。[图装配](../../src/support_workbench/airline/aftersales_graph.py) · [消息与动作协议](../../src/support_workbench/airline/agent_graph.py)

## 7.2 可直接运行的实验

从项目根目录执行整段命令。实验里只有一个工具，负责决定的十来行代码故意写成容易检查的本地回调。留意 `result["action"]` 是谁决定的，`feedback["items"]` 又是谁算出来的。

```sh
cd /home/zry/workspace/Support-Workbench
PYTHONPATH=src:scripts:experiments/airline_business .venv-airline-agent/bin/python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory

from airline_discovery_agent import DEFINITIONS, SEARCH
from run_aftersales_pair import ACTOR, OTHER_ACTOR, business_digest, seed
from support_workbench.airline.aftersales_graph import run_aftersales_graph
from support_workbench.airline.bootstrap import validate_sources
from support_workbench.airline.contracts import AirlineError

order_id = "0BMOWC"
db, policy, _, _ = validate_sources()
case = {"order_id": order_id, "mutations": []}
base = {
    "target_date": "2024-05-16",
    "cabin": "economy",
    "earliest_departure": "06:00",
    "latest_departure": "11:59",
}

def ask(service, cap):
    filters = {**base, "max_extra_cents": cap}
    decisions = []

    def decide(messages, definitions):
        decisions.append(messages[-1]["role"])
        if messages[-1]["role"] != "tool":
            return {"type": "tool", "name": SEARCH, "arguments": {}}
        observed = messages[-1]["content"]
        if observed["matched_count"] == 0:
            return {"type": "needs_info", "message": "原条件下没有候选，请选择是否调整上限。"}
        return {"type": "answer", "message": "可以展示已核实的候选。"}

    def search(name, arguments, call_id):
        assert call_id and name == SEARCH and arguments == {}
        result = service.search_flight_options(ACTOR, order_id, **filters)
        return {"status": result["status"], "matched_count": result["matched_count"],
                "items": [[item["flight_number"], item["delta_cents"]] for item in result["items"]]}

    result = run_aftersales_graph(
        [{"role": "user", "content": "请按本轮已确认的条件查找上午的航班。"}],
        decide, search, definitions=DEFINITIONS,
    )
    # 工具反馈遵守 JSON 类型约束。这里每行是 [航班号, 整单差额（分）]。
    tool_message, = [message for message in result["transcript"] if message["role"] == "tool"]
    print("补差上限(分)", cap, "决策依次读到", decisions, "候选", tool_message["content"]["items"],
          "最终动作", result["action"]["type"])
    return tool_message["content"]["items"], result["action"]["type"]

with TemporaryDirectory() as tmp:
    service = seed(Path(tmp), case, db, policy, "2024-05-30")
    before = business_digest(service)
    assert ask(service, 3000) == ([], "needs_info")
    assert ask(service, 4200) == ([["HAT008", 4200]], "answer")

    try:
        service.search_flight_options(OTHER_ACTOR, order_id, **base)
    except AirlineError as error:
        assert error.status_code == 403
        print("另一位旅客查询原订单", error.status_code)
    else:
        raise AssertionError("其他旅客不应读到此订单")
    assert before == business_digest(service)
    print("两次试算后受保护的业务记录保持原值")
PY
```

**预期观察。** 第一轮输出 `['user', 'tool']`、空候选和 `needs_info`；第二轮仍然经过 user 和 tool，却得到 `[['HAT008', 4200]]` 和 `answer`。下一行显示 `403`。最后一个断言对比了业务表、办理审计和人工待办的摘要。查询过程中创建临时数据库和图内消息，因此应检查具体的受保护记录，不能将“只读”误解为整个实验没有创建任何文件。[测试种子与摘要](../../experiments/airline_business/run_aftersales_pair.py#L78)

## 7.3 回到产品代码，检查还差哪几件事

实验用两组预设上限来观察反馈。真实页面里，“如果多花一点会怎么样”只允许一次假设性试算；先得到旅客授权，才允许围绕预算或最晚起飞时间分别查。选中试算卡后系统还要按新条件重新查询。把 4200 直接写入原申请，会改变旅客尚未同意的预算。这是把上面的小实验接回产品时最容易犯的业务错误。[授权和撤回](../../scripts/airline_flight_negotiation.py) · [协商页面逻辑](../../web/airline-chinese/flight-offers.js)

实验中的 `ACTOR` 来自测试种子。网页中的身份由服务器根据本实例凭证解析；订单版本、队列租约、调用预算、剩余时间也在执行期间重新检查。若工具返回后尚未交付，原订单已经由另一笔办理修改，页面应读取当前订单，历史结果不能作为新的可确认报价。可以对照第 5 课的故障回放，观察单个纯函数示例覆盖不到的情况。[工作台的 PostgreSQL 队列适配](../../scripts/airline_postgres_aftersales.py) · [运行与恢复](05-runtime-reliability.md)

## 练习与核对

- **把第二次的 4200 分换成 4199 分，会发生什么？** 算式 `(180 − 159) × 2 = 42` 表示 4200 是可行边界。改成 4199 后应与第一轮一样得到空列表。同步改掉第二条断言再验证。
- **若任务是说明 Agent 比固定流程更好，这段代码够吗？** 这段代码能证明实际查询进了图，以及收到不同反馈后能走不同终态；决策函数是你刚写的固定规则。判断模型收益需要相同输入、权限和工具下的真实模型对照，以及明确的评分依据。[第 6 课的判分练习](06-evaluation-delivery.md)
- **如果把“上午”改为“最晚 15:00”，能提前告诉旅客有哪几班吗？** 保留整单补差 30 模拟元，预期有 HAT019 和 HAT232。先算出它们的差额，再修改 `latest_departure` 和断言。若计划用于正式办理，还要回到网页生成具体方案，由旅客确认。

[回到课程目录](README.md)
