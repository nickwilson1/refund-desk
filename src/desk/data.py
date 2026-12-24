"""The flight records: one pinned week of public on-time data, read only.

Loaded once into an in-memory SQLite table. Every query is parameterised and
nothing in this module writes, so no model output can change a record.
"""
from __future__ import annotations

import csv
import gzip
import sqlite3
import threading
from pathlib import Path

DATA = Path(__file__).resolve().parents[2] / "data" / "flights.csv.gz"
TEXT = ("date", "carrier", "number", "origin", "origin_city", "dest", "dest_city",
        "sched_dep", "actual_dep", "sched_arr", "actual_arr")
INTS = ("dep_delay", "arr_delay", "cancelled", "diverted", "carrier_delay",
        "weather_delay", "nas_delay", "security_delay", "late_aircraft_delay")
FIELDS = TEXT + INTS

# Brand a passenger names -> carriers that report its flights in this data.
# Regional partners fly under the brand's flight numbers (9E for Delta, and so on).
BRANDS = {
    "american": ("AA", "MQ", "OH", "OO", "YX"),
    "delta": ("DL", "9E", "OO"),
    "united": ("UA", "OO", "YX"),
    "alaska": ("AS", "OO"),
    "southwest": ("WN",),
    "jetblue": ("B6",),
    "frontier": ("F9",),
    "spirit": ("NK",),
    "allegiant": ("G4",),
    "hawaiian": ("HA",),
}

_db: sqlite3.Connection | None = None
_lock = threading.Lock()
_query_lock = threading.Lock()


def flight_id(row: dict) -> str:
    return "|".join((row["date"], row["carrier"], row["number"], row["origin"], row["dest"]))


def db() -> sqlite3.Connection:
    global _db
    with _lock:
        if _db is None:
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.row_factory = sqlite3.Row
            cols = ", ".join(f"{c} TEXT" for c in TEXT) + ", " + ", ".join(f"{c} INTEGER" for c in INTS)
            conn.execute(f"CREATE TABLE flights ({cols})")
            with gzip.open(DATA, "rt", newline="") as handle:
                rows = ([r[c] if c in TEXT else (int(r[c]) if r[c] != "" else None)
                         for c in FIELDS] for r in csv.DictReader(handle))
                conn.executemany(
                    f"INSERT INTO flights VALUES ({','.join('?' * len(FIELDS))})", rows)
            conn.execute("CREATE INDEX by_day ON flights (date, origin, dest)")
            conn.execute("CREATE INDEX by_number ON flights (date, number)")
            conn.execute("PRAGMA query_only = ON")
            _db = conn
    return _db


def carriers_for(name: str | None) -> tuple[str, ...] | None:
    """Carrier codes for a stated airline.

    A brand name (Delta) or the brand's own code (DL) covers the brand and its
    regional partners. Any other code matches only itself.
    """
    if not name:
        return None
    key = name.strip().lower()
    for suffix in (" airlines", " air lines", " airways", " air"):
        key = key.removesuffix(suffix)
    if key in BRANDS:
        return BRANDS[key]
    code = name.strip().upper()
    for codes in BRANDS.values():
        if codes[0] == code:
            return codes
    return (code,)


def _place(column: str, value: str, where: list, args: list) -> None:
    value = value.strip()
    if len(value) == 3 and value.isalpha() and value.isupper():
        where.append(f"{column} = ?")
        args.append(value)
    else:
        where.append(f"lower({column}_city) LIKE ?")
        args.append(value.split(",")[0].strip().lower() + ",%")


def minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[2:])


def search(date: str, *, carrier: str | None = None, number: str | None = None,
           origin: str | None = None, dest: str | None = None,
           around: str | None = None, window: int = 60) -> list[dict]:
    """Flights on a date matching every given field.

    origin and dest take an airport code (ATL) or a city name (Chicago covers
    ORD and MDW). carrier takes a brand name or a code. around is a local
    scheduled departure time, HHMM, matched within `window` minutes.
    """
    where, args = ["date = ?"], [date]
    codes = carriers_for(carrier)
    if codes:
        where.append(f"carrier IN ({','.join('?' * len(codes))})")
        args.extend(codes)
    if number:
        where.append("number = ?")
        args.append(str(number).lstrip("0") or "0")
    if origin:
        _place("origin", origin, where, args)
    if dest:
        _place("dest", dest, where, args)
    sql = f"SELECT * FROM flights WHERE {' AND '.join(where)} ORDER BY sched_dep, carrier, number"
    conn = db()
    with _query_lock:   # one connection, many threads: found by scripts/load_test.py
        rows = [dict(r) for r in conn.execute(sql, args)]
    if around:
        target = minutes(around)
        rows = [r for r in rows if abs(minutes(r["sched_dep"]) - target) <= window]
    for row in rows:
        row["id"] = flight_id(row)
    return rows


def get(fid: str) -> dict | None:
    parts = fid.split("|")
    if len(parts) != 5:
        return None
    date, carrier, number, origin, dest = parts
    rows = search(date, carrier=carrier, number=number, origin=origin, dest=dest)
    return rows[0] if len(rows) == 1 else None


def departed_after_midnight(row: dict) -> bool:
    """True when a delayed flight left on the day after its scheduled date."""
    return bool(row["actual_dep"] and (row["dep_delay"] or 0) > 0
                and row["actual_dep"] < row["sched_dep"])
