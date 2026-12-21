# A2 integration contract (implementation boundary)

This adds an explicitly local fixture Agent runtime, not a real model provider.
Existing A1 state and web service remain untouched; A2 uses a new airline-* state,
new tokens and independent port. Only the fixed, reviewed framework wheels and
minimal dependencies may be installed in `.venv-airline-agent`, never in A1's
environment. No paid/real model, embedding, remote publication or provider retry.

## Graph adapter

`agent_graph.run_graph(initial_messages, definitions, model_call, tool_call)`
uses actual pinned LangChain/LangGraph code (prefer create_agent). All model and
tool calls go through these trusted callbacks, no hidden routers/retries.
Callbacks may raise to abort the graph. Graph invocation itself is not resumed
after a crash: persisted dispatch facts decide what can be queried/retried.

`model_call(messages, definitions) -> action` where messages are bounded JSON
dicts, roles user/assistant/tool/system, and tool results remain structured JSON.
Allowed action shapes, exactly one per model response:

* `{type:'tool', name:str, arguments:dict}` (one serial tool)
* `{type:'needs_info', message:str}`
* `{type:'proposal', message:str, quote_id:str}`
* `{type:'answer', message:str}`

No simultaneous tool + prose, tool fanout, model confirmation or submit action.
`tool_call(name, arguments, call_id) -> structured tool result` is the only tool
execution path. call_id binds framework feedback; the host separately allocates
its persisted dispatch ID. `run_graph` returns final action and transcript.
Final actions are host-validated; model quote IDs are never sufficient authority.

## Persistent store (SQLite reference)

`AgentStore(path, *, clock=time.time)` explicitly creates/initializes a private
new SQLite file, independent of business DB. Safe `AgentStoreError(code)` only.
Run limits 4 model / 6 tool; request totals 12/18; deadline 60s from start.
Stored result size <=100KB and transcript <=120KB; text <=24000 per request.

Methods (all IDs/trusted context come from the host):

* `start(workspace, actor_id, request_id, revision, start_key) -> run projection`.
  Bind request+actor once; monotonically sync to live business revision, cancel
  prior active runs when revision increases, never reset totals. Same actor/key
  and same request/revision return the same run. Different payload conflicts.
  Only one running run per request across store instances/connections. A prior
  unknown/expired run is finalized without automatic redispatch on start/get.
* `get(workspace, actor_id, run_id) -> projection` with dispatch metadata,
  events, counters, final action/transcript if terminal. Unknown scopes rejected.
* `reserve(workspace, actor_id, run_id, kind) -> dispatch_id`, kind=model|tool.
  Reserve and increment run/request counters atomically before calling provider
  or tool. Refuse if active dispatch already exists, stale, cancelled, expired,
  or limits hit. Reservation stays charged even if completion is unknown.
* `lookup_start(workspace, actor_id, request_id, revision, start_key) -> run|None`
  only finds the prior key before local slots are acquired; never creates work.
* `current(workspace, actor_id, request_id, revision) -> run|None` only finds
  the latest same-revision execution, including recovery after response loss.
* `complete(workspace, actor_id, run_id, dispatch_id, result)`: persist received
  feedback only for the still active run; never deliver after cancel/deadline.
* `finish(workspace, actor_id, run_id, state, action, transcript)` with state
  proposal_ready|needs_info|completed|failed|limit|cancelled|unknown; refuse
  success with reserved_unknown dispatch or expired/cancelled run.
* `cancel(workspace, actor_id, run_id)`: cancellation is terminal and fences
  pending responses. New runs never reset request totals.
* `recover(workspace)`: on startup, active runs become unknown (reserved call)
  or failed (no pending call). No dispatch is repeated. Prior terminal runs stay.

Projections expose safe event/dispatch metadata, counters and persisted final
action/transcript to the authenticated owner only; do not include model secrets,
exception strings, hidden answers or old project state. Late response may be
recorded as discarded metadata but cannot replace terminal/cancelled delivery.

## Host/controller and HTTP

Root owns AgentController/runtime integration and API changes. Business service
remains the authority on owner/member/revision before and after every call and
before reading any stored result. Tool allowlist excludes confirm/submit.

Implemented optional API (default A1 create_app has no Agent start route):
`POST /requests/{id}/agent-runs {revision:int,start_key:str}` starts bounded local
fixture work asynchronously; `GET /agent-runs/{id}`, `POST /agent-runs/{id}/cancel`.
Start/cancel use authenticated traveler; never accept role/workspace/provider or
arbitrary model script in HTTP. Supplement creates a new business revision; the
new run receives saved text and counts against the same request totals.
Every outward projection, including idempotent start/current/cancel, rechecks
live membership and business revision after the Agent store operation. Prior
revision action/transcript are withheld; metadata is historical only.

UI remains explicit that fixture actions test engineering, not model quality.
Quote preparation is a model tool; owner confirmation and operator transaction
remain A1 host endpoints. No automatic write retry or graph invoke on page load.
