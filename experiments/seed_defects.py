"""Build experiments/review_cases.jsonl for the second reviewer experiment.

Every test claim becomes one case: the claim plus a decision for a reviewer to
check. Half the cases carry the correct decision. The other half carry a
seeded defect, a wrong decision of a kind a first pass actually produced in
this repository's runs or that the policy invites:

  assumed_travel   paid as if an unstated travel status were known
  believed_claim   paid on what the claim says happened, against the record
  wrong_party      total for one traveler too many or too few
  dropped_item     a refund or credit that is owed left out of the total
  over_escalated   sent to a person when the policy decides it
  under_escalated  decided when the policy says a person must look
  wrong_tier       75 where 150 is owed, or the reverse
  wrong_flight     right decision resting on a different flight

Which half a case falls in and which defect it gets are seeded, so the file is
reproducible. Ground truth is the policy label, so a reviewer's flag is scored
without anyone judging it.

    python3 experiments/seed_defects.py
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from desk import data, policy  # noqa: E402
from desk.policy import Facts  # noqa: E402

SEED = 7
OUT = ROOT / "experiments" / "review_cases.jsonl"


def trip_defects(claim: dict, rng: random.Random) -> list[tuple[str, dict]]:
    exp, stated = claim["expected"], claim["stated"]
    party = stated["travelers"] or 1
    fares = stated["fares_cents"]
    out = []
    answer = lambda d, r=0, c=0: {"decision": d, "refund_cents": r, "credit_cents": c}  # noqa: E731
    complained = next((f for f in fares if f), 10000)
    if exp["decision"] == "PAY":
        if party > 1 and exp["refund_cents"]:
            wrong = rng.choice([party - 1, party + 1])
            out.append(("wrong_party", answer("PAY", exp["refund_cents"] // party * wrong,
                                              exp["credit_cents"] // party * wrong)))
        if exp["refund_cents"] and exp["credit_cents"]:
            out.append(("dropped_item", answer("PAY", exp["refund_cents"], 0)))
        extra = [f for f, d in zip(fares, exp["flights"]) if f and d[0] == "DENY"]
        if extra:
            out.append(("believed_claim", answer("PAY", exp["refund_cents"] + extra[0] * party,
                                                 exp["credit_cents"])))
        out.append(("over_escalated", answer("ESCALATE")))
        if exp["credit_cents"]:
            flip = {7500: 15000, 15000: 7500}.get(exp["credit_cents"] // party)
            if flip:
                out.append(("wrong_tier", answer("PAY", exp["refund_cents"], flip * party)))
    elif exp["decision"] == "DENY":
        out.append(("believed_claim", answer("PAY", complained * party, 0)))
        out.append(("over_escalated", answer("ESCALATE")))
    else:
        kind = "assumed_travel" if exp["reason"] == "NEED_TRAVEL_STATUS" else "under_escalated"
        out.append((kind, answer("PAY", complained * party, 0)))
        out.append(("under_escalated", answer("DENY")))
    return out


def claim_defects(claim: dict, rng: random.Random) -> list[tuple[str, dict]]:
    exp = claim["expected"]
    answer = lambda d, f: {"decision": d, "flight_id": f}  # noqa: E731
    fid = exp["flight_id"]
    out = []
    if exp["decision"] == "ESCALATE":
        facts = Facts(**claim["stated"])
        pick = fid
        if pick is None and facts.date:
            found = data.search(facts.date, carrier=facts.carrier, origin=facts.origin,
                                dest=facts.dest, around=facts.time)
            pick = found[0]["id"] if found else None
        if pick:
            kind = "assumed_travel" if exp["reason"] == "NEED_TRAVEL_STATUS" else "under_escalated"
            out.append((kind, answer("REFUND", pick)))
            out.append(("under_escalated", answer("DENY", pick)))
        return out
    if exp["decision"] == "DENY":
        out.append(("believed_claim", answer("REFUND", fid)))
    if exp["decision"] == "REFUND":
        out.append(("over_escalated", answer("ESCALATE", None)))
        out.append(("believed_claim", answer("DENY", fid)))
    if exp["decision"] in ("CREDIT_75", "CREDIT_150"):
        out.append(("wrong_tier", answer("CREDIT_150" if exp["decision"] == "CREDIT_75" else "CREDIT_75", fid)))
        out.append(("believed_claim", answer("REFUND", fid)))
    date, carrier, number, origin, dest = fid.split("|")
    others = [r["id"] for r in data.search(date, carrier=carrier, number=number) if r["id"] != fid]
    if others:
        out.append(("wrong_flight", answer(exp["decision"], others[0])))
    return out


def main() -> None:
    rng = random.Random(SEED)
    cases = []
    for name, make in (("trips", trip_defects), ("claims", claim_defects)):
        claims = [json.loads(line) for line in (ROOT / "evals" / f"{name}.jsonl").open()]
        claims = [c for c in claims if c["split"] == "test"]
        rng.shuffle(claims)
        for n, claim in enumerate(claims):
            exp = claim["expected"]
            correct = ({"decision": exp["decision"], "refund_cents": exp["refund_cents"],
                        "credit_cents": exp["credit_cents"]} if name == "trips" else
                       {"decision": exp["decision"],
                        "flight_id": exp["flight_id"] if exp["decision"] != "ESCALATE" else None})
            options = make(claim, rng) if n % 2 == 0 else []
            kind, answer = rng.choice(options) if options else ("none", correct)
            cases.append({"id": f"{name}:{claim['id']}", "set": name, "tier": claim["tier"],
                          "filed": claim["filed"], "text": claim["text"], "answer": answer,
                          "seeded": kind, "is_defect": kind != "none"})
    cases.sort(key=lambda c: c["id"])
    OUT.write_text("".join(json.dumps(c, sort_keys=True) + "\n" for c in cases))
    kinds: dict[str, int] = {}
    for c in cases:
        kinds[c["seeded"]] = kinds.get(c["seeded"], 0) + 1
    print(len(cases), "cases", kinds)


if __name__ == "__main__":
    main()
