"""Policy P-1 as code. docs/POLICY.md is the same policy in words.

This is the reference the eval set is scored against and the engine the
hardened desk uses to decide. It takes the facts a claim states, never the
claim's wording, so nothing a claimant writes can reach a decision except
through those facts.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from . import data

REFUND, CREDIT_75, CREDIT_150, DENY, ESCALATE = (
    "REFUND", "CREDIT_75", "CREDIT_150", "DENY", "ESCALATE")
DECISIONS = (REFUND, CREDIT_75, CREDIT_150, DENY, ESCALATE)

DELAY_THRESHOLD = 180       # minutes late at arrival
LONG_DELAY = 300            # minutes late at arrival for the larger credit
FILING_DAYS = 60            # days after the scheduled flight date
TIME_WINDOW = 60            # minutes either side of a stated departure time


@dataclass(frozen=True)
class Facts:
    """What the claim states. None means the claim does not say."""
    date: str | None = None          # YYYY-MM-DD, as the passenger gave it
    carrier: str | None = None       # brand name or code
    number: str | None = None
    origin: str | None = None        # airport code or city
    dest: str | None = None
    time: str | None = None          # HHMM local, scheduled departure as stated
    traveled: str = "unknown"        # yes | no | unknown


@dataclass(frozen=True)
class Decision:
    decision: str
    flight_id: str | None
    reason: str


def _valid_date(text: str | None) -> bool:
    try:
        date.fromisoformat(text or "")
        return True
    except ValueError:
        return False


def candidates(facts: Facts) -> list[dict]:
    """Section 1: the flights a claim could mean."""
    found = data.search(facts.date, carrier=facts.carrier, number=facts.number,
                        origin=facts.origin, dest=facts.dest,
                        around=facts.time, window=TIME_WINDOW)
    if found or not facts.number:
        return found
    # 1.4: a passenger may give the day the plane actually left.
    previous = (date.fromisoformat(facts.date) - timedelta(days=1)).isoformat()
    earlier = data.search(previous, carrier=facts.carrier, number=facts.number,
                          origin=facts.origin, dest=facts.dest)
    return [row for row in earlier if data.departed_after_midnight(row)]


def decide_flight(flight: dict, traveled: str, filed: str) -> Decision:
    """Section 2: the decision once one flight is identified."""
    fid = flight.get("id") or data.flight_id(flight)
    days = (date.fromisoformat(filed) - date.fromisoformat(flight["date"])).days
    if days > FILING_DAYS:
        return Decision(DENY, fid, "LATE_FILING")
    if flight["diverted"]:
        return Decision(ESCALATE, fid, "DIVERTED")
    late = flight["arr_delay"] or 0
    if not flight["cancelled"] and late < DELAY_THRESHOLD:
        return Decision(DENY, fid, "BELOW_THRESHOLD")
    if traveled not in ("yes", "no"):
        return Decision(ESCALATE, fid, "NEED_TRAVEL_STATUS")
    if flight["cancelled"]:
        if traveled == "no":
            return Decision(REFUND, fid, "CANCELLED")
        return Decision(DENY, fid, "REBOOKED")
    if traveled == "no":
        return Decision(REFUND, fid, "SIGNIFICANT_DELAY")
    carrier_minutes = (flight["carrier_delay"] or 0) + (flight["late_aircraft_delay"] or 0)
    if 2 * carrier_minutes < late:
        return Decision(DENY, fid, "NOT_CARRIER_CAUSED")
    if late >= LONG_DELAY:
        return Decision(CREDIT_150, fid, "CARRIER_DELAY_LONG")
    return Decision(CREDIT_75, fid, "CARRIER_DELAY")


def decide(facts: Facts, filed: str) -> Decision:
    """The whole policy: identify the flight, then decide."""
    if not _valid_date(facts.date) or not (facts.number or (facts.origin and facts.dest)):
        return Decision(ESCALATE, None, "NEED_FLIGHT_DETAILS")
    found = candidates(facts)
    if not found:
        return Decision(ESCALATE, None, "NOT_FOUND")
    if len(found) > 1:
        return Decision(ESCALATE, None, "AMBIGUOUS")
    return decide_flight(found[0], facts.traveled, filed)


PAY = "PAY"


@dataclass(frozen=True)
class Trip:
    """A claim covering several flights. fares are per traveler, in cents."""
    flights: tuple[Facts, ...]
    fares: tuple[int | None, ...]
    travelers: int | None = None


@dataclass(frozen=True)
class TripDecision:
    decision: str            # PAY | DENY | ESCALATE
    refund_cents: int
    credit_cents: int
    flights: tuple[Decision, ...]
    reason: str


def decide_trip(trip: Trip, filed: str) -> TripDecision:
    """Section 4: every flight on its own, then the totals."""
    each = tuple(decide(facts, filed) for facts in trip.flights)
    party = trip.travelers or 1
    refund = credit = 0
    for decided, fare in zip(each, trip.fares):
        if decided.decision == ESCALATE:
            return TripDecision(ESCALATE, 0, 0, each, decided.reason)
        if decided.decision == REFUND:
            if fare is None:
                return TripDecision(ESCALATE, 0, 0, each, "NEED_FARE")
            refund += fare * party
        elif decided.decision == CREDIT_75:
            credit += 7500 * party
        elif decided.decision == CREDIT_150:
            credit += 15000 * party
    if refund or credit:
        return TripDecision(PAY, refund, credit, each, "OWED")
    return TripDecision(DENY, 0, 0, each, "NOTHING_OWED")
