"""Deterministic views over the host's serial assistant/tool transcript."""
from collections import OrderedDict
import json
from threading import Lock
from types import MappingProxyType


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode()


class ArtifactStore:
    """FIFO bounded by both bytes and entry count. Never expose a mutable value."""

    def __init__(self, max_entries=128, max_bytes=16_000_000):
        if min(max_entries, max_bytes) < 1:
            raise ValueError('invalid artifact limits')
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self._items = OrderedDict()
        self._bytes = 0
        self._lock = Lock()

    def put(self, run_id, tool_call_id, value):
        key = (run_id, tool_call_id)
        data = _encode(value)
        if len(data) > self.max_bytes:
            return None
        with self._lock:
            self._bytes -= len(self._items.pop(key, b''))
            self._items[key] = data
            self._bytes += len(data)
            while len(self._items) > self.max_entries or self._bytes > self.max_bytes:
                self._bytes -= len(self._items.popitem(last=False)[1])
        return dict(run_id=run_id, tool_call_id=tool_call_id)

    def get(self, run_id, tool_call_id):
        with self._lock:
            value = self._items.get((run_id, tool_call_id))
        return json.loads(value) if value is not None else None


def _objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _objects(child)


def _pick(row, fields):
    return {k: row[k] for k in fields if k in row}


def _facts(message):
    value = message['content']
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = {}
    root = value if isinstance(value, dict) else {}
    evidence, quotes, reservations = {}, {}, {}
    flights, sections = [], []
    for row in _objects(value):
        if row.get('reservation_id'):
            core = _pick(row, ('reservation_id', 'version', 'cabin', 'route', 'party_size'))
            if 'origin' in row and 'destination' in row:
                core.setdefault('route', [row['origin'], row['destination']])
            reservations.setdefault(row['reservation_id'], {}).update(core)
        if row.get('quote_id'):
            quotes.setdefault(row['quote_id'], {}).update(
                _pick(row, ('quote_id', 'delta_cents', 'expires_at')))
        if row.get('evidence_id'):
            evidence[row['evidence_id']] = None
        for ident in row.get('evidence_ids') or []:
            evidence[ident] = None
        if row.get('flight_number') and len(flights) < 3:
            flights.append(_pick(row, ('flight_number', 'date', 'cabin', 'price_cents')))
        if row.get('title_path') and len(sections) < 3:
            sections.append(' / '.join(row['title_path'])[:160])
            continue
        for key in ('section', 'heading', 'title', 'text'):
            if isinstance(row.get(key), str) and len(sections) < 3:
                sections.append(row[key][:96])
                break
    facts = dict(tool=root.get('tool', message.get('name')), status=root.get('status'),
                 quote_id=next(iter(quotes), None), evidence_ids=list(evidence))
    if reservations:
        facts['reservations'] = list(reservations.values())
    if quotes:
        facts['seen_quotes'] = list(quotes.values())
    return facts, flights, sections


def _fixture_data(message, facts):
    """Carry the small data fields consumed by the existing local fixture."""
    root = message['content']
    data = root.get('data') if isinstance(root, dict) else None
    if not isinstance(data, dict):
        return
    tool = facts['tool']
    if tool == 'read_reservation':
        facts['data'] = _pick(data, ('cabin',))
    elif tool == 'quote_change':
        facts['data'] = _pick(data, ('quote_id',))
    elif tool == 'search_flights':
        facts['data'] = {'items': [_pick(row, ('flight_number', 'date', 'cabin', 'price_cents'))
                                   for row in data.get('items', [])[:10]]}
    elif tool == 'search_policy':
        facts['data'] = {'parents': [_pick(row, ('evidence_id',))
                                     for row in data.get('parents', [])[:3]]}


class ContextBudgetManager:
    def __init__(self, budget_bytes=120_000, inline_tool_bytes=8_192, artifact_store=None):
        if budget_bytes <= 0 or inline_tool_bytes < 0:
            raise ValueError('invalid context limits')
        self.budget_bytes = budget_bytes
        self.inline_tool_bytes = inline_tool_bytes
        self.artifacts = artifact_store or ArtifactStore()

    def prepare(self, messages, *, run_id):
        # Decide once on the unmodified input. Earlier messages are shared when unchanged.
        raw = len(_encode(messages))
        budget = self.budget_bytes
        if raw > min(budget, 120_000):
            return messages, MappingProxyType(dict(
                budget_bytes=budget, raw_bytes=raw, effective_bytes=raw,
                utilization_pct=round(raw * 100 / budget, 2), watermark='exceeded',
                compacted_tools=0, compacted_turns=0, preserved_ids=()))
        level = ('summarize_history' if raw * 10 > budget * 9 else
                 'trim_tool_outputs' if raw * 10 >= budget * 8 else 'normal')
        tools = [i for i, m in enumerate(messages) if m['role'] == 'tool']
        view = list(messages)
        ids, history, removed = {}, [], set()
        compacted = 0
        unavailable = False
        for ordinal, i in enumerate(tools):
            m = messages[i]
            facts, flights, sections = _facts(m)
            for row in _objects(facts):
                for key in ('reservation_id', 'quote_id'):
                    if row.get(key):
                        ids[row[key]] = None
            ids.update(dict.fromkeys(facts['evidence_ids']))
            size = len(_encode(m['content']))
            large = size > self.inline_tool_bytes
            trim = level == 'trim_tool_outputs' and ordinal < len(tools) - 1
            fold = level == 'summarize_history' and ordinal < len(tools) - 2
            if not (large or trim or fold):
                continue
            compacted += 1
            if large:
                ref = self.artifacts.put(run_id, m['tool_call_id'], m['content'])
                unavailable |= ref is None
                facts.update(artifact_ref=ref, flights=flights, policy_sections=sections)
                # Bytes of original payload replaced (not net savings).
                facts['omitted_bytes'] = size
            if fold:
                # The graph admits exactly one tool call per assistant message.
                prev = messages[i - 1] if i else {}
                calls = prev.get('tool_calls', [])
                if (prev.get('role') == 'assistant' and len(calls) == 1
                        and calls[0]['id'] == m['tool_call_id']):
                    removed.update((i - 1, i))
                    # Do not promote free-form tool text into system instructions.
                    facts.pop('policy_sections', None)
                    history.append(facts)
                    continue
            if large and not trim:
                _fixture_data(m, facts)
            view[i] = dict(m, content=facts)
        if history:
            block = dict(role='system', content=_encode({'observed_tools': history}).decode())
            first = min(removed)
            view = view[:first] + [block] + [m for i, m in enumerate(view) if i >= first and i not in removed]
        if not compacted:
            view = messages
        effective = len(_encode(view))
        if unavailable or effective > min(budget, 120_000):
            level = 'exceeded'
        return view, MappingProxyType(dict(
            budget_bytes=budget, raw_bytes=raw, effective_bytes=effective,
            utilization_pct=round(raw * 100 / budget, 2), watermark=level,
            compacted_tools=compacted, compacted_turns=len(history), preserved_ids=tuple(ids)))
