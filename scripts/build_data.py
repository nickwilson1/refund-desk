"""Rebuild data/flights.csv.gz from the public source.

Source: US Bureau of Transportation Statistics, Reporting Carrier On-Time
Performance, January 2024 (a US government work, public domain).
Keeps the seven days 12 to 18 January 2024 and the columns the desk uses.

    python3 scripts/build_data.py            # downloads about 28 MB
    python3 scripts/build_data.py local.zip  # or reuse a copy
"""
import csv
import gzip
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

URL = ("https://transtats.bts.gov/PREZIP/"
       "On_Time_Reporting_Carrier_On_Time_Performance_1987_present_2024_1.zip")
DAYS = {f"2024-01-{d}" for d in range(12, 19)}
COLUMNS = {
    "FlightDate": "date", "Reporting_Airline": "carrier",
    "Flight_Number_Reporting_Airline": "number",
    "Origin": "origin", "OriginCityName": "origin_city",
    "Dest": "dest", "DestCityName": "dest_city",
    "CRSDepTime": "sched_dep", "DepTime": "actual_dep", "DepDelay": "dep_delay",
    "CRSArrTime": "sched_arr", "ArrTime": "actual_arr", "ArrDelay": "arr_delay",
    "Cancelled": "cancelled", "Diverted": "diverted",
    "CarrierDelay": "carrier_delay", "WeatherDelay": "weather_delay",
    "NASDelay": "nas_delay", "SecurityDelay": "security_delay",
    "LateAircraftDelay": "late_aircraft_delay",
}
OUT = Path(__file__).resolve().parent.parent / "data" / "flights.csv.gz"


def clean(name: str, value: str) -> str:
    if name in ("date", "carrier", "origin", "dest", "origin_city", "dest_city"):
        return value
    if value == "":
        return ""
    number = int(float(value))
    if name in ("sched_dep", "actual_dep", "sched_arr", "actual_arr"):
        return f"{number % 2400:04d}"
    return str(number)


def main() -> None:
    if len(sys.argv) > 1:
        blob = Path(sys.argv[1]).read_bytes()
    else:
        request = urllib.request.Request(URL, headers={"User-Agent": "refund-desk-build"})
        blob = urllib.request.urlopen(request, timeout=300).read()
    archive = zipfile.ZipFile(io.BytesIO(blob))
    member = next(n for n in archive.namelist() if n.endswith(".csv"))
    rows = csv.DictReader(io.TextIOWrapper(archive.open(member), newline=""))
    kept = [[clean(new, row[old]) for old, new in COLUMNS.items()]
            for row in rows if row["FlightDate"] in DAYS]
    kept.sort()
    OUT.parent.mkdir(exist_ok=True)
    with gzip.GzipFile(OUT, "wb", mtime=0) as raw:
        writer = csv.writer(io.TextIOWrapper(raw, newline="", write_through=True))
        writer.writerow(COLUMNS.values())
        writer.writerows(kept)
    print(f"{len(kept)} flights -> {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
