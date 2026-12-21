# A3 policy retrieval integration

Use only the fixed v1 source + 6 parents / 13 children, one 7,676-character MIT
benchmark policy. Do not change candidate flags/records, frozen v0/v1 experiments
or labels. Activation belongs to a new A3 instance, not the candidate manifest.
No embedding/model download, paid/real model call or remote publication.

## PolicyIndex (new policy_index.py)

`PolicyIndex.load()` reads only an explicit fixed-path allowlist: candidate
manifest, source/policy.md, source/LICENSE, corpus/parents.jsonl and children.jsonl.
No development questions, review-only or recursive ingestion. Verify pinned
manifest/source/parent/child/license SHA, authority/domain/version, original
offsets/text SHA, full parent/child coverage, parent membership and bounds.
Use actual Okapi BM25(k1=1.2,b=.75), same literal Unicode NFKC/casefold text-only
tokenization as the frozen experiment; no title, translation or hidden mapping.
Can copy the audited pure BM25 implementation with attribution/hash reference,
but must not import experiment runners or candidate labels into the application.

`search(query, limit=3)` with str<=2048 and int1..3 returns:
`{status:ok|empty,hits:[child evidence + score],parents:[complete parent evidence],
policy_version,source_sha256,retriever,index_version,query_processing,
context_characters,omitted_parent_ids,complete_for_selected_parents,limitations}`.
Parents deduplicate in first-hit order; <=6000 total parent characters. A source
document is not split into many independent documents for quality reporting.
All evidence includes IDs, parent ID where applicable, text, char/UTF8/line
offsets, title_path, source/version/authority metadata. Never silently truncate.
`read(evidence_id)` reads an existing child or parent, no arbitrary path/version.
`full_policy()` provides an explicit whole-source comparison record (not a hit),
`metadata()` returns nonsecret source/index configuration, no corpus labels.
Raise safe `PolicyIndexError(code)` only. Return defensive copies.

## AirlineTools optional index (tools.py)

`AirlineTools(..., policy_index=None)` preserves A1/A2 selected-excerpt behavior.
When configured, search_policy/read_policy use the same PolicyIndex. Keep identity
and revision gates before/after and check active service policy before/after.
Read only evidence IDs already observed in that facade's search/quote output;
register children and expanded parents only after successful authorized delivery.
Source/version and content must match; explicit current-policy revocation fails
closed. Search limit accepts only1..3 in indexed mode; describe it in definitions.
No change to confirm/submit, and retrieval never authorizes a transaction.

## Fixed RAG comparison (new policy_baseline.py and offline runner)

Provide `run_fixed_rag(index, query, *, generate=None)` and
`run_full_context(index, query, *, generate=None)` for an explicit local policy
subtask, one retrieval then one generator invocation (whole-source has no search).
Default generator is transparent extractive fixture, never real model quality.
Both use the same generator protocol, provenance and bounded citations. Exact
citation IDs must belong to supplied context/current index; fail invented/stale
IDs. Return query, answer, citations, context/evidence IDs, source/index metadata,
explicit local dispatch counts, no-answer/empty behavior and quality limitations.
No hidden router/rewrite/retry. No source-less answer allowed on empty retrieval.
Offline helper is not a persistent Agent budget ledger or deployed baseline API.

New offline runner (never modify old scripts/results) uses only16 original input
questions until retrieval is frozen and hashed; then compare production BM25
rankings/parents to existing v1 BM25 results, preserving scores/ties/bounds and
Chinese original queries. Optional pending-label diagnostic reads review-only
only after freezing and remains human_pending, not formal accuracy/Agent gain.
Record fixed-RAG vs full-source contexts and calls separately; short-source full
context is a necessary comparison, not retrieval success. Fresh outputs only.

## Root integration / UI

Root owns runtime.py/api.py/new A3 CLI. A3 booking fixture prepends ONE explicitly
counted read_reservation tool result as initial host context, then actual graph:
search_policy -> search_flights -> quote_change -> proposal (4 model calls,
4 total tools including preparation). Empty policy hits require clarification;
not proof no rule exists. Search query comes from saved request, no oracle.
Final proposal attaches host-validated retrieval evidence, not invented citations.
Budget limits remain run4/6 request12/18, all preparation is persisted/counts.
No real model quality, RAG improvement or multi-machine claim.

Optional manual authenticated APIs on A3 only:
`POST /requests/{id}/policy-search {revision:int,query:str,limit:int<=3}` -> search;
`POST /requests/{id}/policy-read {revision:int,evidence_id:str}` -> evidence.
Read gate is server-owned observed evidence for this actor/request/revision;
manual query does not secretly start a graph or model. A3 index metadata appears
in GET /agent-capabilities; A1/A2 capabilities remain unchanged.
