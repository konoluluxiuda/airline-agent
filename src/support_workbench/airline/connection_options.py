"""Build read-only one-stop options from two dated flights in the benchmark schedule."""

from collections import defaultdict
from datetime import datetime, timedelta
import re

from .contracts import AirlineError
from .flight_options import display_time, party_fare, route_flights
from .service import flight_key, require


# Product search limits, not minimum connection times established by an airport or carrier.
DEFAULT_MIN = 60
DEFAULT_MAX = 240
MAX_WAIT = 12 * 60


def _dated_time(day, time):
    value = datetime.fromisoformat(day + "T" + time[:5])
    return value + timedelta(days=time.endswith("+1"))


def _leg(service, row, cabin, party, versions):
    flight = row["data"]
    require(row["id"] == flight_key(flight["flight_number"], flight["date"]), "invalid_source")
    require(versions.setdefault(("flight", row["id"]), row["version"]) == row["version"], "stale_state")
    if not service._future(flight):
        return None
    try:
        fare = party_fare(flight, cabin, party)
    except AirlineError as error:
        if error.code == "insufficient_seats":
            return None
        raise
    day = flight["date"]
    departure = display_time(flight["scheduled_departure_time_est"])
    arrival = display_time(flight["scheduled_arrival_time_est"], arrival=True)
    departs = _dated_time(day, departure)
    arrives = _dated_time(day, arrival)
    require(arrives > departs, "invalid_flight_schedule", 503)
    return departs, arrives, {k: flight[k] for k in ("origin", "destination", "flight_number", "date")} | {
        "departure_time": departure, "arrival_time": arrival[:5], "arrival_date": arrives.date().isoformat(),
        "cabin": cabin, **fare,
    }


def search_connections(service, tx, origin, destination, day, cabin, party, earliest, latest, budget,
                       sort_by, via, minimum, maximum, same_day_arrival):
    require(via is None or isinstance(via, str) and re.fullmatch(r"[A-Z]{3}", via)
            and via not in (origin, destination), "invalid_transfer_airport", 422)
    minimum = DEFAULT_MIN if minimum is None else minimum
    maximum = DEFAULT_MAX if maximum is None else maximum
    require(type(minimum) is int and type(maximum) is int and DEFAULT_MIN <= minimum <= maximum <= MAX_WAIT,
            "invalid_connection_window", 422)
    versions, first_legs, departure_days = {}, [], set()
    for row in route_flights(tx, day, origin, via):
        flight = row["data"]
        if flight["destination"] in (origin, destination):
            continue
        first = _leg(service, row, cabin, party, versions)
        if first is None:
            continue
        departure = first[2]["departure_time"]
        if (earliest and departure < earliest) or (latest and departure > latest):
            continue
        first_legs.append(first)
        # Both boundaries are inclusive, including a second flight after midnight.
        departure_days.update((first[1] + timedelta(minutes=n)).date().isoformat() for n in (minimum, maximum))

    second_legs = defaultdict(list)
    hubs = {first[2]["destination"] for first in first_legs}
    for departure_day in sorted(departure_days):
        if departure_day > service.date_window["max"]:
            continue
        for row in route_flights(tx, departure_day, via, destination):
            if row["data"]["origin"] not in hubs:
                continue
            second = _leg(service, row, cabin, party, versions)
            if second:
                second_legs[second[2]["origin"]].append(second)

    options = []
    for start, arrival, leg1 in first_legs:
        for transfer, finish, leg2 in second_legs[leg1["destination"]]:
            wait = int((transfer - arrival).total_seconds() // 60)
            total = leg1["total_fare_cents"] + leg2["total_fare_cents"]
            if same_day_arrival and leg2["arrival_date"] != day:
                continue
            if not minimum <= wait <= maximum or (budget is not None and total > budget):
                continue
            options.append({
                "flight_number": leg1["flight_number"] + " → " + leg2["flight_number"],
                "date": day, "cabin": cabin, "departure_time": leg1["departure_time"],
                "arrival_time": leg2["arrival_time"], "arrival_date": leg2["arrival_date"],
                "available_seats": min(leg1["available_seats"], leg2["available_seats"]),
                "transfer_airport": leg1["destination"], "segments": [leg1, leg2],
                "layover_minutes": wait, "elapsed_minutes": int((finish - start).total_seconds() // 60),
                "delta_cents": None, "total_fare_cents": total,
            })
    rank = ("total_fare_cents", "departure_time") if sort_by == "cheapest" else ("departure_time", "total_fare_cents")
    options.sort(key=lambda item: (item[rank[0]], item[rank[1]], item["elapsed_minutes"], item["flight_number"]))
    return {
        "connection_mode": "one_stop", "price_basis": "sum_of_two_simulated_legs",
        "min_layover_minutes": minimum, "max_layover_minutes": maximum, "via_airport": via, "same_day_arrival": same_day_arrival,
        "status": "available" if options else "empty", "origin": origin, "destination": destination,
        "target_date": day, "cabin": cabin, "party_size": party, "sort_by": sort_by,
        "matched_count": len(options), "items": options[:3],
    }, [[kind, key, version] for (kind, key), version in sorted(versions.items())]
