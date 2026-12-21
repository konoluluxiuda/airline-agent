"""Local aftersales decision fixture. Business facts come from host tool feedback."""

from copy import deepcopy
import json


_DATE = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
_FLIGHT = {"type": "string", "pattern": r"^HAT[0-9]{3}$"}
_CABIN = {"type": "string", "enum": ["basic_economy", "economy", "business"]}
_REASON = {"type": "string", "enum": ["change_of_plan", "airline_cancelled", "other"]}
_MISSING_LABELS = {"reason": "取消原因", "target_date": "目标出发日期", "flight_number": "目标航班号",
                   "cabin": "目标舱位"}
_ALTERNATIVE_CODES = {"flight_unavailable", "insufficient_seats", "no_change"}


def _definition(name, description, properties, *, required=()):
    return {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": list(required), "additionalProperties": False,
    }}


_TOOL_DEFINITIONS = [
    _definition("check_cancellation", "Check cancellation eligibility and original refund for the host-bound order.",
                {"reason": _REASON}),
    _definition("preview_change", "Read the host-bound order's change estimate at the requested target.",
                {"target_date": _DATE, "flight_number": _FLIGHT, "cabin": _CABIN}),
    _definition("find_alternatives", "Find bounded alternatives for the host-bound order on the same target date.",
                {"target_date": _DATE, "cabin": _CABIN}, required=("target_date",)),
    _definition("read_cancellation_policy", "Read fixed cancellation policy evidence after a needs_review result.", {}),
]


def tool_definitions():
    return deepcopy(_TOOL_DEFINITIONS)


def _tool(name, arguments):
    return {"type": "tool", "name": name, "arguments": arguments}


def _final(kind, message):
    return {"type": kind, "message": message}


def _tool_feedback(messages):
    return {message["name"]: message["content"] for message in messages if message["role"] == "tool"}


class AftersalesFixture:
    """Choose a single action based on structured input and actual feedback.

    Inputs are the JSON body of the last user message. Tools return a business
    status dictionary. The host renders the actual amounts, evidence and seats.
    """

    def __call__(self, messages, definitions):
        user_message = next(message["content"] for message in reversed(messages) if message["role"] == "user")
        fields = json.loads(user_message)
        feedback = _tool_feedback(messages)

        cancellation = feedback.get("check_cancellation")
        if cancellation is None:
            reason = fields.get("reason")
            return _tool("check_cancellation", {"reason": reason} if reason is not None else {})
        if cancellation["status"] == "needs_review" and "read_cancellation_policy" not in feedback:
            return _tool("read_cancellation_policy", {})

        change_fields = {key: fields[key] for key in ("target_date", "flight_number", "cabin") if fields.get(key)}
        change = feedback.get("preview_change")
        if change is None:
            return _tool("preview_change", change_fields)

        alternatives = feedback.get("find_alternatives")
        target_missing = "flight_number" in change.get("missing", ())
        target_unavailable = change.get("code") in _ALTERNATIVE_CODES
        alternative_fields = {key: change_fields[key] for key in ("target_date", "cabin") if key in change_fields}
        if ("target_date" in alternative_fields and "find_alternatives" not in feedback
                and (target_unavailable or target_missing)):
            return _tool("find_alternatives", alternative_fields)

        missing = [field for item in (change, cancellation) if item["status"] == "needs_info"
                   for field in item.get("missing", ()) if field in _MISSING_LABELS]
        if missing:
            message = "请补充" + "、".join(_MISSING_LABELS[field] for field in missing) + "，我可以继续比较。"
            if alternatives and alternatives.get("items"):
                message += "也可以从查询到的备选航班中提供一个航班号。"
            if cancellation["status"] == "needs_review":
                message += "取消资格需要人工核实。"
            return _final("needs_info", message)
        if cancellation["status"] == "needs_review":
            return _final("answer", "已核对当前改签结果。取消资格需要人工核实，可提交人工核验。")

        if alternatives is not None:
            if alternatives.get("items"):
                return _final("answer", "指定改签目标当前不可用，可查看本次查询找到的备选航班。")
            return _final("answer", "指定改签目标当前不可用，可提供其他目标日期或舱位继续查找。")
        return _final("answer", "已根据当前订单的改签与取消资格工具反馈整理结果。")
