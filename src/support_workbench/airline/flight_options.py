"""Read-only schedule shopping and order-bound rebooking against the same inventory."""

import re

from .contracts import AirlineError
from .repository import _record
from .service import CABINS, cents, flight_key, guarded, require


TIME_PATTERN = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
MAX_BUDGET_CENTS = 2_147_483_647
# A corrupt or unexpectedly large schedule should not produce a misleading top three.
MAX_ROUTE_FLIGHTS = 256


def party_fare(flight, cabin, party_size):
    seats = flight["available_seats"].get(cabin)
    require(type(seats) is int and seats >= 0, "invalid_inventory")
    require(seats >= party_size, "insufficient_seats")
    unit_price = cents(flight["prices"].get(cabin))
    require(unit_price >= 0, "invalid_money")
    return {"available_seats": seats, "party_size": party_size, "total_fare_cents": unit_price * party_size}


def original_total(order):
    old_price = cents(order["flights"][0]["price"])
    require(old_price >= 0, "invalid_money")
    return old_price * len(order["passengers"])


def target_fare(order, flight, cabin):
    """Same party, historical fare and seat checks for preview and ranked search."""
    require((flight["origin"], flight["destination"]) == (order["origin"], order["destination"]),
            "policy_denied")
    fare = party_fare(flight, cabin, len(order["passengers"]))
    return {**fare, "delta_cents": fare["total_fare_cents"] - original_total(order)}


def route_flights(tx, day, origin, destination):
    """Filter in the workspace-bound database before decoding itinerary records."""
    tx._check()
    document = "CAST(data_json AS jsonb)" if tx._postgres else "data_json"
    require(origin is not None or destination is not None, "invalid_flight_route", 422)
    filters, params = [], [tx.workspace, "%@" + day]
    for field, airport in (("origin", origin), ("destination", destination)):
        if airport is not None:
            filters.append(f"{document} ->> '{field}'=?")
            params.append(airport)
    rows = tx._execute(
        f"""SELECT entity_id, kind, owner_id, version, data_json FROM airline_entities
              WHERE workspace=? AND kind='flight' AND entity_id LIKE ?
                AND {' AND '.join(filters)}
              ORDER BY entity_id LIMIT ?""",
        (*params, MAX_ROUTE_FLIGHTS + 1),
    ).fetchall()
    require(len(rows) <= MAX_ROUTE_FLIGHTS, "search_capacity_exceeded", 503)
    return [_record(row) for row in rows]


def validate_preferences(earliest, latest, max_extra, max_total, sort_by):
    for value in (earliest, latest):
        require(value is None or isinstance(value, str) and re.fullmatch(TIME_PATTERN, value),
                "invalid_departure_time", 422)
    require(not earliest or not latest or earliest <= latest, "invalid_departure_window", 422)
    for value in (max_extra, max_total):
        require(value is None or type(value) is int and 0 <= value <= MAX_BUDGET_CENTS,
                "invalid_flight_budget", 422)
    require(sort_by in ("cheapest", "earliest"), "invalid_flight_sort", 422)


def display_time(value, *, arrival=False):
    # The benchmark stores next-day arrivals as e.g. 02:00:00+1. Preserve the day offset.
    pattern = rf"({TIME_PATTERN}):00" + (r"(\+1)?" if arrival else "")
    match = re.fullmatch(pattern, value) if isinstance(value, str) else None
    require(match is not None, "invalid_flight_schedule", 503)
    return match[1] + ("+1" if arrival and match[2] else "")


class FlightOptionsMixin:
    @guarded
    def search_flight_options(self, actor, reservation_id, **preferences):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler"})
            reservation = self._reservation(tx, member, reservation_id)
            result, _ = self._search_flight_options(tx, member, reservation, **preferences)
            return result

    def _search_flight_options(self, tx, member, reservation, *, target_date, cabin=None,
                               earliest_departure=None, latest_departure=None, max_extra_cents=None,
                               max_total_cents=None, sort_by="cheapest", origin=None, destination=None,
                               party_size=None):
        require(member["role"] == "traveler" and member["owner_id"] == reservation["owner_id"],
                "access_denied", 403)
        order = reservation["data"]
        self._shape(order)
        require((origin is None or origin == order["origin"])
                and (destination is None or destination == order["destination"]), "route_mismatch")
        count = len(order["passengers"])
        require(party_size is None or type(party_size) is int and party_size == count, "party_size_mismatch")
        require(order["cabin"] != "basic_economy", "policy_denied")
        cabin = order["cabin"] if cabin is None else cabin
        require(isinstance(cabin, str) and cabin in CABINS and order["cabin"] in CABINS, "unsupported_cabin")
        old = order["flights"][0]
        require((old["origin"], old["destination"]) == (order["origin"], order["destination"]),
                "invalid_source")
        original = tx.get("flight", flight_key(old["flight_number"], old["date"]))
        require(original is not None and self._future(original["data"]), "flight_unavailable")
        policy = self._policy(tx)
        versions = {(row["kind"], row["id"]): row["version"] for row in (reservation, original, policy)}
        result, dependencies = self._rank_options(
            tx, order["origin"], order["destination"], target_date, cabin, count, versions,
            earliest_departure, latest_departure, max_total_cents, sort_by, max_extra_cents=max_extra_cents,
            original_total_cents=original_total(order), exclude=original["id"] if cabin == order["cabin"] else None,
        )
        result.update(mode="rebooking", reservation_id=reservation["id"], reservation_version=reservation["version"])
        return result, dependencies

    @guarded
    def search_schedule_options(self, actor, **preferences):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler"})
            result, _ = self._search_schedule_options(tx, member, **preferences)
            return result

    def _search_schedule_options(self, tx, member, *, origin, destination, target_date, cabin, party_size,
                                 earliest_departure=None, latest_departure=None, max_extra_cents=None,
                                 max_total_cents=None, sort_by="cheapest", connection_mode="direct",
                                 via_airport=None, min_layover_minutes=None, max_layover_minutes=None, same_day_arrival=False):
        require(member["role"] == "traveler", "access_denied", 403)
        require(all(isinstance(code, str) and re.fullmatch(r"[A-Z]{3}", code) for code in (origin, destination))
                and origin != destination, "invalid_flight_route", 422)
        require(type(party_size) is int and 1 <= party_size <= 5, "invalid_party_size", 422)
        require(isinstance(cabin, str) and cabin in CABINS | {"basic_economy"}, "unsupported_cabin")
        require(max_extra_cents is None, "schedule_extra_budget_unsupported", 422)
        require(type(same_day_arrival) is bool and connection_mode in ("direct", "one_stop"), "invalid_connection_mode", 422)
        if connection_mode == "one_stop":
            from .connection_options import search_connections
            self._day(target_date)
            validate_preferences(earliest_departure, latest_departure, None, max_total_cents, sort_by)
            result, dependencies = search_connections(self, tx, origin, destination, target_date, cabin,
                party_size, earliest_departure, latest_departure, max_total_cents, sort_by,
                via_airport, min_layover_minutes, max_layover_minutes, same_day_arrival)
        else:
            require(not same_day_arrival and all(value is None for value in (via_airport, min_layover_minutes, max_layover_minutes)),
                    "invalid_connection_mode", 422)
            result, dependencies = self._rank_options(tx, origin, destination, target_date, cabin, party_size, {},
                                                     earliest_departure, latest_departure, max_total_cents, sort_by)
        result.update(mode="schedule", reservation_id=None, reservation_version=None)
        return result, dependencies

    def _rank_options(self, tx, origin, destination, target_date, cabin, party_size, versions,
                      earliest_departure, latest_departure, max_total_cents, sort_by, *,
                      max_extra_cents=None, original_total_cents=None, exclude=None):
        self._day(target_date)
        validate_preferences(earliest_departure, latest_departure, max_extra_cents, max_total_cents, sort_by)
        items = []
        for row in route_flights(tx, target_date, origin, destination):
            flight = row["data"]
            require(flight.get("date") == target_date
                    and row["id"] == flight_key(flight["flight_number"], target_date), "invalid_source")
            require(versions.setdefault(("flight", row["id"]), row["version"]) == row["version"], "stale_state")
            if not self._future(flight) or row["id"] == exclude:
                continue
            departure = display_time(flight["scheduled_departure_time_est"])
            if ((earliest_departure and departure < earliest_departure)
                    or (latest_departure and departure > latest_departure)):
                continue
            try:
                fare = party_fare(flight, cabin, party_size)
            except AirlineError as error:
                if error.code == "insufficient_seats":
                    continue
                raise
            delta = fare["total_fare_cents"] - original_total_cents if original_total_cents is not None else None
            if max_extra_cents is not None and max(delta, 0) > max_extra_cents:
                continue
            if max_total_cents is not None and fare["total_fare_cents"] > max_total_cents:
                continue
            items.append({"flight_number": flight["flight_number"], "date": target_date, "cabin": cabin,
                          "departure_time": departure, "arrival_time": display_time(flight["scheduled_arrival_time_est"], arrival=True),
                          "available_seats": fare["available_seats"], "delta_cents": delta,
                          "total_fare_cents": fare["total_fare_cents"]})
        rank = ("total_fare_cents", "departure_time") if sort_by == "cheapest" else ("departure_time", "total_fare_cents")
        items.sort(key=lambda item: (item[rank[0]], item[rank[1]], item["flight_number"]))
        result = {"status": "available" if items else "empty", "origin": origin, "destination": destination,
                  "target_date": target_date, "cabin": cabin, "party_size": party_size, "sort_by": sort_by,
                  "matched_count": len(items), "items": items[:3]}
        return result, [[kind, key, version] for (kind, key), version in sorted(versions.items())]
