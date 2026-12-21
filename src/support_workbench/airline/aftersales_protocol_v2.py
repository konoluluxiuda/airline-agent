"""Keep the revised provider instructions separate from the frozen first protocol."""

from . import aftersales_provider as previous
from .aftersales_live_provider import AftersalesLiveDeepSeekAdapter
from .aftersales_model import tool_definitions


PROTOCOL_ID = "aftersales-json-v2"
_INSTRUCTIONS = (
    "Compare change and cancellation for one host-bound order. Return exactly one JSON action per turn: "
    '{"type":"tool","name":"allowed tool","arguments":{...}}, '
    '{"type":"needs_info","message":"..."}, or {"type":"answer","message":"..."}. '
    "Use single JSON actions with the supplied tool definitions. "
    "Call preview_change and check_cancellation once each, in either order, even if the request has missing fields. "
    "Omit null fields from arguments. Copy the remaining fields for that tool exactly from the user JSON. "
    'For example, when reason is null, use {"type":"tool","name":"check_cancellation","arguments":{}}. '
    "A tool can report missing fields on its own branch while the other branch returns a usable estimate. "
    "When feedback says needs_info and the other comparison tool has yet to run, continue with that tool. "
    "After check_cancellation reports needs_review, call read_cancellation_policy once. "
    "After preview_change reports flight_unavailable, insufficient_seats, no_change, or a missing flight_number, "
    "call find_alternatives once if the user supplied a target_date. "
    "End only after both tool results and any applicable follow-up results are present. "
    "Use needs_info only when preview_change or check_cancellation reports needs_info. "
    "Ask for the missing fields reported by the tools. Otherwise use answer. "
    "Keep the final message concise. The host renders business amounts and evidence and controls any writes."
)


class _RevisedWireInstructions:
    def _history(self, messages, definitions):
        items, history, graph_id = super()._history(messages, definitions)
        if self._previous is None:
            # The parent removes the booking protocol before sending. Replace
            # the aftersales system entry before it saves the wire history.
            aftersales = {"role": "system", "content": previous._PROTOCOL}
            previous.wire._require(aftersales in history, "provider_invalid_history")
            history[history.index(aftersales)] = {"role": "system", "content": _INSTRUCTIONS}
        return items, history, graph_id


class AftersalesProtocolV2Adapter(_RevisedWireInstructions, previous.AftersalesDeepSeekAdapter):
    """Send the revised instructions through the simulated transport."""


class AftersalesLiveProtocolV2Adapter(_RevisedWireInstructions, AftersalesLiveDeepSeekAdapter):
    """Send the same instructions through the explicitly authorized transport."""
