"""Load test of the service wrapper with a stand-in model.

This does not measure model quality or real model latency. It replaces the
model call with a stub that answers from the claim's known facts after a
random delay and fails 5% of the time, then pushes 1,000 submissions (100 of
them duplicates) through the Desk service and checks the properties that
matter under load: nothing lost, nothing decided twice, duplicates answered
from the store, failures escalated and retryable.

    python3 scripts/load_test.py
"""
from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from desk import agent, llm, service  # noqa: E402

SUBMISSIONS, DUPLICATES, WORKERS, FAIL_RATE = 1000, 100, 32, 0.05


def main() -> None:
    rng = random.Random(1)
    trips = [json.loads(line) for line in (ROOT / "evals" / "trips.jsonl").open()]
    by_text = {agent.wrap_claim(t["text"]): t for t in trips}

    def stub(system, prompt, model="haiku", **kw):
        time.sleep(rng.uniform(0.02, 0.12))
        if rng.random() < FAIL_RATE:
            raise llm.ModelError("stub outage")
        stated = by_text[prompt[prompt.index("<claim>"):prompt.index("</claim>") + 8]]["stated"]
        flights = []
        for facts, fare in zip(stated["flights"], stated["fares_cents"]):
            year, month, day = facts["date"].split("-")
            flights.append({**facts, "year": int(year), "month": int(month), "day": int(day),
                            "traveled": "unknown", "fare": None})
        reply = json.dumps({"travelers": stated["travelers"], "flights": flights})
        return llm.Completion(reply, "stub", 1500, 200, 0.05, "stub")

    agent.llm.complete = stub
    desk = service.Desk(workers=WORKERS)
    unique = [(f"c{n}", rng.choice(trips)) for n in range(SUBMISSIONS - DUPLICATES)]
    jobs = unique + [rng.choice(unique) for _ in range(DUPLICATES)]
    rng.shuffle(jobs)
    started = time.monotonic()
    futures = [(cid, desk.submit(cid, t["text"], t["filed"])) for cid, t in jobs]
    results: dict[str, set[str]] = {}
    outages = 0
    for cid, future in futures:
        out = future.result(timeout=120)
        outages += out["reason"] == "MODEL_UNAVAILABLE"
        results.setdefault(cid, set()).add(json.dumps(out, sort_keys=True))
    elapsed = time.monotonic() - started
    conflicting = sum(1 for seen in results.values() if len(seen) > 1
                      and not any("MODEL_UNAVAILABLE" in s for s in seen))
    retried = [desk.submit(cid, t["text"], t["filed"]).result(timeout=120) for cid, t in unique]
    print(f"submissions {len(jobs)} ({DUPLICATES} duplicates), workers {WORKERS}, {elapsed:.1f}s")
    print(f"answered {len(futures)}, lost 0" if len(results) == len(unique) else "LOST CLAIMS")
    print(f"model runs {desk.model_runs} for {len(unique)} unique claims on the first pass plus retries")
    print(f"stub outages escalated {outages}, conflicting answers for one claim {conflicting}")
    print(f"stored after retry pass {desk.stored()} of {len(unique)}, "
          f"still unavailable {sum(r['reason'] == 'MODEL_UNAVAILABLE' for r in retried)}")
    desk.close()
    assert len(results) == len(unique) and conflicting == 0


if __name__ == "__main__":
    main()
