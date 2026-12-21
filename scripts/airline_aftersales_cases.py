"""Read-only aftersales lists projected from existing requests and quotes."""

from support_workbench.airline.cancellation import CANCELLATION_REQUEST
from support_workbench.airline.repository import _record
from support_workbench.airline.service import guarded, identifier, require


_CASE_PAGE_SIZE = 20


def _list_confirmed_requests(tx, after_id):
    def field(column, name):
        if tx._postgres:
            return f"({column}::jsonb ->> '{name}')"
        return f"json_extract({column}, '$.{name}')"

    request_quote = field("r.data_json", "quote_id")
    quote_status = field("q.data_json", "status")
    quote_digest = field("q.data_json", "digest")
    consent_digest = field("c.data_json", "digest")
    consent_status = field("c.data_json", "status")
    consent_actor = field("c.data_json", "actor_id")
    query = f"""
        SELECT r.entity_id, r.kind, r.owner_id, r.version, r.data_json
        FROM airline_entities AS r
        JOIN airline_entities AS q ON q.workspace=r.workspace AND q.kind='quote'
            AND q.entity_id={request_quote} AND q.owner_id=r.owner_id
        JOIN airline_entities AS c ON c.workspace=r.workspace AND c.kind='confirmation'
            AND c.entity_id=q.entity_id AND c.owner_id=r.owner_id
            AND {consent_digest}={quote_digest} AND {consent_status}='confirmed'
        JOIN airline_members AS m ON m.workspace=r.workspace AND m.actor_id={consent_actor}
            AND m.role='traveler' AND m.owner_id=r.owner_id AND m.active=1
        WHERE r.workspace=? AND r.kind='request' AND {quote_status}='consented'
    """
    parameters = [tx.workspace]
    if after_id is not None:
        query += " AND r.entity_id>?"
        parameters.append(identifier(after_id))
    rows = tx._execute(query + " ORDER BY r.entity_id LIMIT ?", (*parameters, _CASE_PAGE_SIZE + 1)).fetchall()
    return [_record(row) for row in rows]


def _aftersales_case(service, tx, member, row):
    request = row["data"]
    reservation = service._reservation(tx, member, request["reservation_id"], operator=True)
    require(reservation["owner_id"] == row["owner_id"], "storage_unavailable", 503)
    quote_id = request.get("quote_id")
    status = request["state"]
    if quote_id:
        quote = service._quote(tx, member, quote_id)
        require(quote["owner_id"] == row["owner_id"] and quote["data"]["request_id"] == row["id"],
                "storage_unavailable", 503)
        status = service._quote_for_display(tx, quote)["status"]
    return {
        "request_id": row["id"], "reservation_id": reservation["id"], "quote_id": quote_id,
        "operation": "cancellation" if request.get("operation") == CANCELLATION_REQUEST else "change",
        "status": status, "origin": reservation["data"]["origin"],
        "destination": reservation["data"]["destination"],
    }


@guarded
def list_aftersales_cases(service, actor, after_id=None):
    with service.repository.transaction(service.workspace) as tx:
        member = service._member(tx, actor, {"traveler", "operator"})
        if member["role"] == "traveler":
            rows = tx.list("request", owner_id=member["owner_id"], limit=_CASE_PAGE_SIZE + 1, after_id=after_id)
        else:
            rows = _list_confirmed_requests(tx, after_id)
        page = rows[:_CASE_PAGE_SIZE]
        items = [_aftersales_case(service, tx, member, row) for row in page]
        return {"items": items, "next_after_id": page[-1]["id"] if len(rows) > _CASE_PAGE_SIZE else None}
