"""DeepSeek transport for an explicitly authorized aftersales batch."""

import re
import time

import httpx

from .aftersales_provider import AftersalesDeepSeekAdapter
from .deepseek_provider import ENDPOINT, ProviderError


_KEY = re.compile(r"sk-[A-Za-z0-9_-]{16,124}\Z")
_ENDPOINT = "https://api.deepseek.com/chat/completions"


class AftersalesLiveDeepSeekAdapter(AftersalesDeepSeekAdapter):
    """Reuse the read-only protocol and send one authenticated HTTP attempt per step."""

    def __init__(self, api_key):
        if type(api_key) is not str or not _KEY.fullmatch(api_key):
            raise ProviderError("provider_invalid_configuration")
        super().__init__(transport=httpx.MockTransport(self._send))
        self._api_key = api_key
        self.attempt_timings_ms = []
        self.transport_entries = 0

    def _request_action(self, body, definitions, timeout):
        entered = self.transport_entries
        start = time.monotonic()
        try:
            return super()._request_action(body, definitions, timeout)
        finally:
            if self.transport_entries != entered:
                self.attempt_timings_ms.append(round((time.monotonic() - start) * 1000, 3))

    def _send(self, request):
        if (request.method != "POST" or str(request.url) != _ENDPOINT or ENDPOINT != _ENDPOINT
                or "authorization" in request.headers):
            raise httpx.LocalProtocolError("provider_endpoint_rejected")
        request.headers["Authorization"] = "Bearer " + self._api_key
        self.transport_entries += 1
        return self._send_live(request)

    @staticmethod
    def _send_live(request):
        transport = httpx.HTTPTransport(verify=True, trust_env=False, proxy=None, retries=0)
        try:
            response = transport.handle_request(request)
        except BaseException:
            transport.close()
            raise
        if not isinstance(response.stream, httpx.SyncByteStream):
            transport.close()
            raise httpx.LocalProtocolError("provider_stream_rejected")
        response.stream = _TransportStream(response.stream, transport)
        return response


class _TransportStream(httpx.SyncByteStream):
    """Close the one-request transport once the shared parser finishes reading."""

    def __init__(self, stream, transport):
        self._stream = stream
        self._transport = transport

    def __iter__(self):
        yield from self._stream

    def close(self):
        try:
            self._stream.close()
        finally:
            self._transport.close()
