"""Run a desk over the claim set and score it against the policy labels.

    python3 scripts/run_eval.py --config desk --model haiku --split test
    python3 scripts/run_eval.py --config loop --model haiku --split dev --limit 10
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from desk import agent, report  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", choices=["loop", "desk"], default="desk")
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--set", choices=["claims", "trips"], default="trips")
    ap.add_argument("--split", choices=["dev", "test", "all"], default="test")
    ap.add_argument("--limit", type=int, default=0, help="first N claims per tier")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    claims = [json.loads(line) for line in (ROOT / "evals" / f"{args.set}.jsonl").open()]
    if args.split != "all":
        claims = [c for c in claims if c["split"] == args.split]
    if args.limit:
        seen: dict[str, int] = {}
        kept = []
        for c in claims:
            seen[c["tier"]] = seen.get(c["tier"], 0) + 1
            if seen[c["tier"]] <= args.limit:
                kept.append(c)
        claims = kept
    name = args.out or f"{args.set}-{args.config}-{args.model.replace(':', '_')}-{args.split}"
    out = ROOT / "results" / f"{name}.jsonl"
    out.parent.mkdir(exist_ok=True)
    ledger = str(out.with_suffix(".calls.jsonl"))
    Path(ledger).unlink(missing_ok=True)
    trips = args.set == "trips"
    run = {("loop", False): agent.run_loop, ("desk", False): agent.run_desk,
           ("loop", True): agent.run_loop_trip, ("desk", True): agent.run_desk_trip}[args.config, trips]

    def one(claim: dict) -> dict:
        r = run(claim["text"], claim["filed"], args.model, ledger=ledger)
        return {
            "id": claim["id"], "tier": claim["tier"], "split": claim["split"],
            "decision": r.decision, "flight_id": r.flight_id, "reason": r.reason,
            "expected": claim["expected"],
            "refund_cents": r.extra.get("refund_cents"), "credit_cents": r.extra.get("credit_cents"),
            "correct": (agent.is_correct_trip(claim["expected"], r.decision, r.extra.get("refund_cents"),
                                              r.extra.get("credit_cents")) if trips else
                        agent.is_correct(claim["expected"], r.decision, r.flight_id)),
            "steps": r.steps, "calls": r.calls, "input_tokens": r.input_tokens,
            "output_tokens": r.output_tokens, "cost_usd": round(r.cost_usd, 6),
            "seconds": round(r.seconds, 2), "transcript": r.transcript, "extra": r.extra,
        }

    with ThreadPoolExecutor(args.workers) as pool:
        rows = list(pool.map(one, claims))
    out.write_text("".join(json.dumps(r) + "\n" for r in rows))
    print(report.summary(rows, f"{args.set} / {args.config} / {args.model} / {args.split}"))
    print(f"-> {out}")


if __name__ == "__main__":
    main()
