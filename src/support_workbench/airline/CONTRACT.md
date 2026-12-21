# A1 integration contract

This module is an independent local airline slice. Existing Onyx, support APIs,
state, secrets and ports are not changed. All callable identity comes from a
server-issued Actor, whose membership/role is checked in the repository.

Imports: `airline.contracts.Actor`, `AirlineError(code, status_code=409)`.
Service re-exports both types for convenience.

`AirlineService(repository, workspace='airline-local', *, clock=time.time,
quote_ttl_seconds=300, fault_hook=None)` uses integer cents. `clock` returns Unix
seconds for quote expiry, independent of the fixed 2024 scenario clock.

Trusted initialization: `seed_snapshot(db, policy_text, actors)` where db is the
raw public airline DB (or a source-shaped subset), and actors maps local actor IDs
to dictionaries `{role: 'traveler'|'operator'|'viewer', owner_id: source_id|None}`.
It calls repository.initialize() and refuses to overwrite an existing workspace.
It never reads development answers or review-only material.

Public methods, each first argument is Actor:

```python
session(actor) -> {user_id, role, workspace, owner_id, runtime_mode}
list_reservations(actor) -> {items: [reservation projections]}
get_reservation(actor, reservation_id) -> reservation projection
create_request(actor, reservation_id, text='') -> request
get_request(actor, request_id) -> request
supplement(actor, request_id, revision, text) -> request
search_flights(actor, request_id, target_date=None, cabin=None, limit=10)
quote_change(actor, request_id, revision, target_flight_number, target_date, cabin, payment_id)
get_quote(actor, quote_id) -> quote
confirm(actor, quote_id, digest) -> {quote_id, digest, status, confirmed_at}
submit(actor, quote_id, digest, idempotency_key) -> receipt
receipt_for_quote(actor, quote_id) -> {status: pending|committed, receipt: dict|None}
get_receipt(actor, receipt_id) -> receipt
policy_evidence(actor) -> {policy_version, source_sha256, items: [evidence]}
```

Request fields: request_id, reservation_id, revision (business revision), state,
text, quote_id (nullable), owner_id. Only traveler owners create/supplement/quote.
Operators may inspect the request/quote and submit; operators cannot confirm for
travelers. Viewers have no booking access. All members are workspace-scoped.

Flight search returns `{status: ok|empty|needs_info, missing: [...], items: [...]}`.
Each item has flight_number, date, cabin, price_cents, available_seats, version,
origin, destination. It is constrained to the owned reservation's endpoints.

Quote fields: quote_id, request_id, status, digest, expires_at, proposal.
`proposal` is the immutable canonical payload bound by digest and includes:
reservation_id, owner_id, request_revision, old_flight, new_flight, party_size,
old_fare_cents, new_fare_cents, delta_cents, payment_id, payment_kind, currency,
policy_version, policy_sha256, host_rule_version, read_versions, evidence.
new_flight/old_flight carry flight_number/date/cabin/origin/destination.
Evidence fields: evidence_id, source_sha256, policy_version, char_start/char_end,
text. Amounts are simulated benchmark dollars, never real payment authorization.

Receipt fields: receipt_id, quote_id, request_id, reservation_id, owner_id,
signed_delta_cents, payment_id, status='committed', committed_at, replayed.
Same authorized actor/key and identical quote/digest return the original receipt
even after expiry; different content on that key conflicts. A different key for
an already committed quote is rejected, without a second effect.

All mutation uses repository.transaction(workspace, write=True). SQLite uses
BEGIN IMMEDIATE; PG uses a conservative workspace write lock plus CAS. This is
not a claim of row-granular throughput or multi-machine failover. Source has no
total capacity or credit-card credit-limit field; neither is invented.

`fault_hook(stage)` is trusted constructor injection for tests only. Stages:
after_reservation, after_inventory, after_payment, after_ledger, before_commit,
after_commit. The first five must rollback. after_commit represents loss of the
response after a successful commit; query receipt instead of blindly rewriting.

Suggested error codes: access_denied(403), invalid_argument(422), needs_info(409),
policy_denied, unsupported_itinerary, unsupported_cabin, no_change,
stale_revision, stale_quote, quote_expired, digest_mismatch, confirmation_required,
insufficient_seats, insufficient_funds, invalid_payment, already_committed,
idempotency_conflict (409), storage_unavailable(503). Safe codes only, never SQL,
raw exception, credentials or other users' data in HTTP errors.

Seed and repository administration are trusted setup methods, not model tools or
HTTP routes. Final submission is an authenticated host route, not an Agent tool.
