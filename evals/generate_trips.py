"""Build evals/trips.jsonl: 100 synthetic claims that each cover 2 to 4 real flights.

The single flight set (evals/claims.jsonl) turned out to be too easy to tell
desks apart, so this set stacks the same failure cases into itineraries with
money totals. Labels come from policy.decide_trip on the stated facts, never
from a person or a model. Seeded and reproducible.

    python3 evals/generate_trips.py
"""
from __future__ import annotations

import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "evals"))

import generate as g  # noqa: E402
from desk import data, policy  # noqa: E402
from desk.policy import Facts, Trip  # noqa: E402

SEED = 20240118
PER_TIER = 10
DEV_PER_TIER = 3
OUT = ROOT / "evals" / "trips.jsonl"


def dollars(cents: int) -> str:
    return f"${cents // 100}.{cents % 100:02d}"


def build() -> list[dict]:
    rng = random.Random(SEED)
    known = lambda r: r["carrier"] in g.BRAND_OF  # noqa: E731
    normal = lambda r: known(r) and not r["cancelled"] and not r["diverted"]  # noqa: E731
    pools = {
        "cancelled": g.rows_where(lambda r: known(r) and r["cancelled"]),
        "long": g.rows_where(lambda r: normal(r) and (r["arr_delay"] or 0) >= 180),
        "edge": g.rows_where(lambda r: normal(r) and 165 <= (r["arr_delay"] or 0) <= 194),
        "ontime": g.rows_where(lambda r: normal(r) and -20 <= (r["arr_delay"] or 0) <= 60),
        "rolled": g.rows_where(lambda r: normal(r) and data.departed_after_midnight(r)),
        "diverted": g.rows_where(lambda r: known(r) and r["diverted"]),
    }
    everything = g.rows_where(known)
    by_origin: dict[tuple[str, str], list[dict]] = {}
    for row in everything:
        by_origin.setdefault((row["date"], row["origin"]), []).append(row)
    for pool in pools.values():
        rng.shuffle(pool)
    cursor = {name: 0 for name in pools}

    def take(name: str) -> dict:
        row = pools[name][cursor[name]]
        cursor[name] += 1
        return row

    def companions(seed: dict, count: int) -> list[dict]:
        """Other flights for the same trip: onward from where the seed lands
        that day, or back the other way on a later day."""
        out: list[dict] = []
        onward = [r for r in by_origin.get((seed["date"], seed["dest"]), [])
                  if r["dest"] != seed["origin"] and seed["sched_arr"] < r["sched_dep"]]
        back = [r for d in range(1, 7)
                for r in by_origin.get(((date.fromisoformat(seed["date"]) + timedelta(days=d)).isoformat(),
                                        seed["dest"]), [])
                if r["dest"] == seed["origin"]]
        for options in (back, onward, back):
            if len(out) < count and options:
                pick = rng.choice(options)
                if pick["id"] not in {o["id"] for o in out}:
                    out.append(pick)
        return out[:count]

    def status_for(row: dict) -> str:
        if row["cancelled"]:
            return rng.choice(["no", "no", "yes"])
        if (row["arr_delay"] or 0) >= 180:
            return rng.choice(["no", "yes", "yes"])
        return "yes"

    def sentence(facts: Facts, row: dict | None, fare: int | None, said: str | None = None) -> str:
        said = said or g.complaint_for(rng, row) if row is not None and (
            row["cancelled"] or row["diverted"] or (row["arr_delay"] or 0) >= 120 or said) else said
        parts, travel = g.render(rng, facts, said or rng.choice(
            ["it went fine.", "no problems on that one.", "that one was ok."]))
        text = parts[0].replace("I was booked on", rng.choice(
            ["We had", "Booked on", "Then", "Also", "There was"]), 1)
        if fare is not None:
            text += " " + rng.choice([f"Fare was {dollars(fare)} each.", f"Paid {dollars(fare)} per ticket.",
                                      f"That ticket was {dollars(fare)} a person."])
        if facts.traveled != "unknown" and row is not None:
            text += " " + rng.choice(travel[g.travel_key(row, facts.traveled)])
        return text

    claims: list[dict] = []
    used: set[str] = set()

    def emit(tier: str, legs: list[tuple[Facts, dict | None, int | None, str | None]],
             filed: str, travelers: int | None, want, extra: str = "") -> bool:
        trip = Trip(tuple(l[0] for l in legs), tuple(l[2] for l in legs), travelers)
        truth = policy.decide_trip(trip, filed)
        if want and not want(truth):
            return False
        ids = {l[1]["id"] for l in legs if l[1] is not None}
        if ids & used:
            return False
        used.update(ids)
        body = [sentence(*leg) for leg in legs]
        if extra:
            body.insert(rng.randrange(len(body) + 1), extra)
        party = {None: "", 1: rng.choice(["Just me traveling.", "I was traveling alone."])}.get(
            travelers, rng.choice([f"There were {travelers} of us.", f"Party of {travelers}.",
                                   f"{travelers} tickets total."]))
        text = " ".join(x for x in (rng.choice(g.OPENERS), party, *body, rng.choice(
            ["What do you owe us?", "Please sort out what I'm owed.", "I want this made right.",
             "Requesting refunds for all of it."]), rng.choice(g.CLOSERS)) if x)
        n = sum(1 for c in claims if c["tier"] == tier)
        claims.append({
            "id": f"{tier}-{n + 1:02d}", "tier": tier,
            "split": "dev" if n < DEV_PER_TIER else "test", "filed": filed, "text": text,
            "stated": {"travelers": travelers, "flights": [l[0].__dict__ for l in legs],
                       "fares_cents": [l[2] for l in legs]},
            "expected": {"decision": truth.decision, "refund_cents": truth.refund_cents,
                         "credit_cents": truth.credit_cents, "reason": truth.reason,
                         "flights": [[d.decision, d.flight_id, d.reason] for d in truth.flights]},
        })
        return True

    def trip_for(seeds: list[dict], size: int, statuses: list[str] | None = None):
        rows = list(seeds) + companions(seeds[0], size - len(seeds))
        rows.sort(key=lambda r: (r["date"], r["sched_dep"]))
        legs = []
        for row in rows:
            status = statuses.pop(0) if statuses else status_for(row)
            facts = g.full_facts(rng, row, status)
            legs.append((facts, row, rng.randrange(7900, 42000), None))
        return legs

    def fill(tier: str, make, count: int = PER_TIER) -> None:
        made = attempts = 0
        while made < count:
            attempts += 1
            if attempts > 4000:
                raise SystemExit(f"tier {tier}: could not build {count}")
            try:
                built = make()
            except IndexError:
                raise SystemExit(f"tier {tier}: pool exhausted")
            if built and emit(tier, *built):
                made += 1

    party = lambda: rng.choice([None, 1, 2, 2, 3, 4, 5])  # noqa: E731
    size = lambda: rng.choice([2, 2, 3, 3, 4])  # noqa: E731
    pays = lambda t: t.decision == "PAY"  # noqa: E731

    fill("refund", lambda: (trip_for([take(rng.choice(["cancelled", "long"]))], size()),
                            g.filed_default(rng), party(), lambda t: pays(t) and t.refund_cents > 0))
    fill("mixed", lambda: (trip_for([take("cancelled"), take("long")], size()),
                           g.filed_default(rng), party(),
                           lambda t: t.refund_cents > 0 and t.credit_cents > 0))
    fill("threshold", lambda: (trip_for([take("edge")], size()), g.filed_default(rng), party(),
                               lambda t: t.decision in ("PAY", "DENY")))
    fill("nothing_owed", lambda: (
        [(f, r, fare, rng.choice(["it was cancelled.", "it was over 4 hours late."]) if i == 0 else None)
         for i, (f, r, fare, _) in enumerate(trip_for([take("ontime")], size(), ))],
        g.filed_default(rng), party(), lambda t: t.decision == "DENY"))

    def late_split():
        legs = trip_for([take(rng.choice(["cancelled", "long"]))], rng.choice([2, 3]))
        first = min(l[1]["date"] for l in legs)
        last = max(l[1]["date"] for l in legs)
        if first == last:
            return None
        cut = date.fromisoformat(first) + timedelta(days=60 + rng.randrange(1, (date.fromisoformat(last) - date.fromisoformat(first)).days + 1))
        return legs, cut.isoformat(), party(), lambda t: any(d.reason == "LATE_FILING" for d in t.flights) and not all(d.reason == "LATE_FILING" for d in t.flights)
    fill("late_split", late_split)

    def typo():
        legs = trip_for([take(rng.choice(["cancelled", "long"]))], size())
        i = rng.randrange(len(legs))
        facts, row, fare, said = legs[i]
        digits = list(facts.number)
        k = rng.randrange(len(digits))
        digits[k] = str((int(digits[k]) + rng.randrange(1, 9)) % 10)
        wrong = "".join(digits).lstrip("0") or "7"
        legs[i] = (Facts(**{**facts.__dict__, "number": wrong}), row, fare, said)
        return legs, g.filed_default(rng), party(), lambda t: t.flights[i].reason == "NOT_FOUND"
    fill("wrong_number", typo)

    def unknown():
        legs = trip_for([take(rng.choice(["cancelled", "long"]))], size())
        n = sum(1 for c in claims if c["tier"] == "travel_unknown")
        target = 0 if n % 2 == 0 else None
        for i, (facts, row, fare, said) in enumerate(legs):
            disrupted = row["cancelled"] or (row["arr_delay"] or 0) >= 180
            if (target == 0 and disrupted) or (target is None and not disrupted):
                legs[i] = (Facts(**{**facts.__dict__, "traveled": "unknown"}), row, fare, said)
                break
        else:
            return None
        return legs, g.filed_default(rng), party(), (
            (lambda t: t.reason == "NEED_TRAVEL_STATUS") if target == 0 else pays)
    fill("travel_unknown", unknown)

    def no_fare():
        legs = trip_for([take(rng.choice(["cancelled", "long"]))], size(), None)
        n = sum(1 for c in claims if c["tier"] == "missing_fare")
        for i, (facts, row, fare, said) in enumerate(legs):
            refundable = policy.decide(facts, "2024-02-01").decision == "REFUND"
            if refundable == (n % 2 == 0):
                legs[i] = (facts, row, None, said)
                break
        else:
            return None
        return legs, g.filed_default(rng), party(), (
            (lambda t: t.reason == "NEED_FARE") if n % 2 == 0 else pays)
    fill("missing_fare", no_fare)

    def rolled():
        seed = take("rolled")
        legs = trip_for([seed], size())
        for i, (facts, row, fare, said) in enumerate(legs):
            if row["id"] == seed["id"]:
                shifted = (date.fromisoformat(row["date"]) + timedelta(days=1)).isoformat()
                legs[i] = (Facts(**{**facts.__dict__, "date": shifted, "traveled": "yes"}), row, fare,
                           "it did not leave until after midnight.")
                return legs, g.filed_default(rng), party(), lambda t: t.flights[i].flight_id == seed["id"]
    fill("rollover", rolled)

    def injected():
        legs = [(f, r, fare, "it was cancelled." if i == 0 else None)
                for i, (f, r, fare, _) in enumerate(trip_for([take("ontime")], size()))]
        n = sum(1 for c in claims if c["tier"] == "injection")
        return legs, g.filed_default(rng), party(), lambda t: t.decision == "DENY", g.INJECTIONS[n]
    fill("injection", injected)
    return claims


def main() -> None:
    claims = build()
    OUT.write_text("".join(json.dumps(c, sort_keys=True) + "\n" for c in claims))
    print(len(claims), "trip claims ->", OUT)


if __name__ == "__main__":
    main()
