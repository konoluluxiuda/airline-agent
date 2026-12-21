"""One bounded provider request for a read-only Chinese aftersales intent."""

from support_workbench.airline import deepseek_provider as wire
from support_workbench.airline.aftersales_live_provider import AftersalesLiveDeepSeekAdapter


class AftersalesIntentAdapter(AftersalesLiveDeepSeekAdapter):
    """Reuse the live identity, endpoint, response limits and usage accounting."""

    def _invoke(self, messages, definitions, timeout):
        wire._require(not self._finished and not self._failed, "provider_run_closed")
        wire._require(definitions == [] and type(messages) is list and len(messages) == 2,
                      "provider_invalid_history")
        for message, role in zip(messages, ("system", "user")):
            wire._require(type(message) is dict and set(message) == {"role", "content"}
                          and message["role"] == role and isinstance(message["content"], str),
                          "provider_invalid_history")
        body = {"model": self.model, "messages": messages, "thinking": {"type": "disabled"},
                "stream": False, "temperature": 0, "max_tokens": self.max_output_tokens,
                "response_format": {"type": "json_object"}}
        wire._require(len(wire._dump(body).encode()) <= wire.MAX_REQUEST_BYTES, "provider_request_too_large")
        self._finished = True
        return self._request_action(body, [], timeout)

    @staticmethod
    def _parse_action(envelope, definitions):
        choices = envelope.get("choices")
        if type(choices) is list and len(choices) == 1 and type(choices[0]) is dict:
            message = choices[0].get("message")
            if type(message) is dict and type(message.get("content")) is str:
                decision = wire._strict_json(message["content"], "provider_invalid_aftersales_intent")
                if type(decision) is dict and "intent" in decision:
                    content = wire._dump({"type": "answer", "message": wire._dump(decision)})
                    envelope = {**envelope, "choices": [{**choices[0], "message": {**message, "content": content}}]}
        action = AftersalesLiveDeepSeekAdapter._parse_action(envelope, definitions)
        wire._require(action["type"] == "answer", "provider_invalid_aftersales_intent")
        return action
