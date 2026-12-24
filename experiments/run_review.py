"""The second reviewer experiment.

Part 1, seeded: each reviewer checks the 175 cases in review_cases.jsonl (86
with a seeded defect, 89 correct). Scored against the policy label:
  caught       share of defective decisions flagged
  false alarm  share of correct decisions flagged (flags that do not hold up)

Part 2, natural: the first pass desk's own wrong decisions, from a results
file, go to the same reviewers and to a self review by the model that made
them.

    python3 experiments/run_review.py seeded --reviewer haiku
    python3 experiments/run_review.py seeded --reviewer codex
    python3 experiments/run_review.py natural --reviewer sonnet \
        --results results/trips-loop-haiku-all.jsonl results/claims-loop-haiku-all.jsonl
    python3 experiments/run_review.py natural --mode self --all --reviewer haiku --results ...
    python3 experiments/run_review.py report
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from desk import report, review  # noqa: E402

OUT = ROOT / "results" / "review"


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open()]


def seeded(reviewer: str, workers: int, limit: int) -> None:
    cases = load(ROOT / "experiments" / "review_cases.jsonl")
    only = __import__("os").environ.get("REVIEW_ONLY_SET")
    if only:
        cases = [c for c in cases if c["set"] == only]
    if limit:
        cases = cases[:limit]
    ledger = str(OUT / f"seeded-{reviewer.replace(':', '_')}.calls.jsonl")
    Path(ledger).unlink(missing_ok=True)

    def one(case: dict) -> dict:
        got = review.blind(case["text"], case["filed"], case["answer"], reviewer, ledger=ledger)
        return {k: case[k] for k in ("id", "set", "tier", "seeded", "is_defect")} | got

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, cases))
    path = OUT / f"seeded-{reviewer.replace(':', '_')}{'-' + only if only else ''}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    print(score_line(reviewer, rows))


def natural(reviewer: str, results: list[str], workers: int, mode: str,
            everything: bool = False) -> None:
    claims = {}
    for name in ("claims", "trips"):
        for c in load(ROOT / "evals" / f"{name}.jsonl"):
            claims[f"{name}:{c['id']}"] = c
    wrong = []
    for path in results:
        name = "trips" if "trips" in Path(path).name else "claims"
        for row in load(Path(path)):
            if everything or not row["correct"]:
                wrong.append((f"{name}:{row['id']}", row))
    ledger = str(OUT / f"natural-{mode}-{reviewer.replace(':', '_')}.calls.jsonl")
    Path(ledger).unlink(missing_ok=True)

    def one(item: tuple[str, dict]) -> dict:
        key, row = item
        claim = claims[key]
        answer = ({"decision": row["decision"], "refund_cents": row["refund_cents"] or 0,
                   "credit_cents": row["credit_cents"] or 0} if key.startswith("trips") else
                  {"decision": row["decision"], "flight_id": row["flight_id"]})
        if mode == "self":
            got = review.self_review(claim["text"], claim["filed"], answer, row["transcript"],
                                     row["reason"], reviewer, ledger=ledger)
        elif mode == "informed":
            working = "\n".join(f"Sent: {json.dumps(a)}\nResult: {json.dumps(r)}"
                                for a, r in row["transcript"]) + f"\nStated reason: {row['reason']}"
            got = review.blind(claim["text"], claim["filed"], answer, reviewer, ledger=ledger,
                               working=working)
        else:
            got = review.blind(claim["text"], claim["filed"], answer, reviewer, ledger=ledger)
        return {"id": key, "tier": row["tier"], "is_defect": not row["correct"], "answer": answer,
                "expected": row["expected"]["decision"]} | got

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, wrong))
    scope = "-all" if everything else ""
    path = OUT / f"natural-{mode}-{reviewer.replace(':', '_')}{scope}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    bad = [r for r in rows if r["is_defect"]]
    good = [r for r in rows if not r["is_defect"]]
    print(f"natural / {mode} / {reviewer}: caught {sum(r['verdict'] == 'defect' for r in bad)} of "
          f"{len(bad)} first pass defects, flagged {sum(r['verdict'] == 'defect' for r in good)} of "
          f"{len(good)} correct decisions")


def score_line(name: str, rows: list[dict]) -> str:
    bad = [r for r in rows if r["is_defect"]]
    good = [r for r in rows if not r["is_defect"]]
    caught = sum(r["verdict"] == "defect" for r in bad)
    alarms = sum(r["verdict"] == "defect" for r in good)
    none = sum(r["verdict"] == "no_verdict" for r in rows)
    cost = sum(r["cost_usd"] for r in rows) / len(rows)
    return (f"{name:10s} caught {report.rate(caught, len(bad))} | false alarm "
            f"{report.rate(alarms, len(good))} | no verdict {none} | "
            f"{sum(r['calls'] for r in rows) / len(rows):.1f} calls, "
            f"{sum(r['tokens'] for r in rows) / len(rows):.0f} tokens, ${cost:.5f} a review")


def summarize() -> None:
    for path in sorted(OUT.glob("seeded-*.jsonl")):
        if ".calls" in path.name:
            continue
        rows = load(path)
        print(score_line(path.stem.removeprefix("seeded-"), rows))
        kinds: dict[str, list[int]] = {}
        for r in rows:
            if r["is_defect"]:
                k = kinds.setdefault(r["seeded"], [0, 0])
                k[0] += r["verdict"] == "defect"
                k[1] += 1
        print("           by defect: " + ", ".join(f"{k} {a}/{b}" for k, (a, b) in sorted(kinds.items())))
    for path in sorted(OUT.glob("natural-*.jsonl")):
        if ".calls" in path.name:
            continue
        rows = load(path)
        bad = [r for r in rows if r["is_defect"]]
        good = [r for r in rows if not r["is_defect"]]
        print(f"{path.stem}: caught {sum(r['verdict'] == 'defect' for r in bad)} of {len(bad)} first pass "
              f"defects" + (f", flagged {sum(r['verdict'] == 'defect' for r in good)} of {len(good)} "
                            f"correct decisions" if good else ""))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("part", choices=["seeded", "natural", "report"])
    ap.add_argument("--reviewer", default="haiku")
    ap.add_argument("--mode", choices=["blind", "self", "informed"], default="blind")
    ap.add_argument("--results", nargs="*", default=[])
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--all", action="store_true", help="natural: review every first pass decision")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.part == "seeded":
        seeded(args.reviewer, args.workers, args.limit)
    elif args.part == "natural":
        natural(args.reviewer, args.results, args.workers, args.mode, args.all)
    else:
        summarize()


if __name__ == "__main__":
    main()
