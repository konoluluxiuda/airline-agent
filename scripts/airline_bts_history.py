"""Reproduce the small historical MIA–LAX exhibit from the pinned US BTS archive."""
import argparse
import csv
from datetime import datetime, timedelta
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

SOURCE = "https://transtats.bts.gov/PREZIP/On_Time_Reporting_Carrier_On_Time_Performance_1987_present_2024_5.zip"
ARCHIVE_SHA = "03e4ae26c2d1247de02d0b9a4d87160f8021718abf475a1421de9c45b7d68b04"
MEMBER = "On_Time_Reporting_Carrier_On_Time_Performance_(1987_present)_2024_5.csv"
OUTPUT = Path(__file__).resolve().parents[1] / "data/airline-reference/bts-mia-lax-2024-05-16.json"


def project(row):
    # The BTS day is the scheduled departure day. Airports use local clocks.
    dep = datetime.strptime(row["FlightDate"] + row["CRSDepTime"].zfill(4), "%Y-%m-%d%H%M").replace(
        tzinfo=ZoneInfo("America/New_York"))
    arr = (dep + timedelta(minutes=int(float(row["CRSElapsedTime"])))).astimezone(ZoneInfo("America/Los_Angeles"))
    if arr.strftime("%H%M") != row["CRSArrTime"].zfill(4):
        raise ValueError("scheduled local arrival mismatch")
    cancelled = int(float(row["Cancelled"])) == 1
    diverted = int(float(row["Diverted"])) == 1
    def observed(scheduled, clock, delay):
        if not row[clock] or not row[delay]:
            return None
        instant = scheduled + timedelta(minutes=int(float(row[delay])))
        if instant.strftime("%H%M") != row[clock].zfill(4).replace("2400", "0000"):
            raise ValueError("observed local clock mismatch")
        return instant.isoformat(timespec="minutes")
    return {
        "flight": row["IATA_CODE_Reporting_Airline"] + row["Flight_Number_Reporting_Airline"],
        "scheduled_departure": dep.isoformat(timespec="minutes"), "scheduled_arrival": arr.isoformat(timespec="minutes"),
        "actual_departure": observed(dep, "DepTime", "DepDelay"),
        "actual_arrival": observed(arr, "ArrTime", "ArrDelay"),
        "arrival_delay_minutes": int(float(row["ArrDelay"])) if row["ArrDelay"] else None,
        "status": "cancelled" if cancelled else "diverted" if diverted else "arrived",
    }


def extract(archive):
    with archive.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != ARCHIVE_SHA:
            raise ValueError("archive does not match the registered BTS snapshot")
    with ZipFile(archive) as z, z.open(MEMBER) as f:
        rows = [project(row) for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))
                if (row["FlightDate"], row["Origin"], row["Dest"]) == ("2024-05-16", "MIA", "LAX")]
    if not rows or len(rows) != len({r["flight"] for r in rows}):
        raise ValueError("invalid exhibit")
    return {"kind": "historical_operations", "dataset": "BTS Reporting Carrier On-Time Performance",
            "source": SOURCE, "archive_sha256": ARCHIVE_SHA, "archive_member": MEMBER,
            "date":"2024-05-16", "origin":"MIA", "destination":"LAX",
            "records": sorted(rows, key=lambda r: (r["scheduled_departure"],r["flight"]))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    value = json.dumps(extract(args.archive), ensure_ascii=False, indent=2) + "\n"
    if args.check:
        if OUTPUT.read_text() != value:
            raise SystemExit("history extract differs")
    else:
        # Preserve an existing reviewed snapshot.
        with OUTPUT.open("x", encoding="utf-8") as dest:
            dest.write(value)
    print("verified", len(json.loads(value)["records"]), OUTPUT.name)
