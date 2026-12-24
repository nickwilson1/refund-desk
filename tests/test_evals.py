"""The committed eval files must agree with the policy code and the generators."""
import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from desk import policy  # noqa: E402
from desk.policy import Facts, Trip  # noqa: E402


def load(name):
    return [json.loads(line) for line in (ROOT / name).read_text().splitlines()]


class Labels(unittest.TestCase):
    def test_single_flight_labels_are_what_the_policy_returns(self):
        claims = load("evals/claims.jsonl")
        self.assertEqual(len(claims), 150)
        for c in claims:
            got = policy.decide(Facts(**c["stated"]), c["filed"])
            self.assertEqual([got.decision, got.flight_id, got.reason],
                             [c["expected"][k] for k in ("decision", "flight_id", "reason")], c["id"])

    def test_trip_labels_are_what_the_policy_returns(self):
        trips = load("evals/trips.jsonl")
        self.assertEqual(len(trips), 100)
        for c in trips:
            s = c["stated"]
            got = policy.decide_trip(Trip(tuple(Facts(**f) for f in s["flights"]),
                                          tuple(s["fares_cents"]), s["travelers"]), c["filed"])
            self.assertEqual([got.decision, got.refund_cents, got.credit_cents],
                             [c["expected"][k] for k in ("decision", "refund_cents", "credit_cents")], c["id"])

    def test_no_decision_dominates_either_set(self):
        for name in ("evals/claims.jsonl", "evals/trips.jsonl"):
            rows = load(name)
            top = max(sum(r["expected"]["decision"] == d for r in rows)
                      for d in {r["expected"]["decision"] for r in rows})
            self.assertLessEqual(top / len(rows), 0.45, name)

    def test_review_cases_are_balanced_and_seeded_defects_are_wrong(self):
        cases = load("experiments/review_cases.jsonl")
        bad = [c for c in cases if c["is_defect"]]
        self.assertTrue(0.4 <= len(bad) / len(cases) <= 0.6)
        truth = {f"{n}:{c['id']}": c["expected"] for n in ("claims", "trips") for c in load(f"evals/{n}.jsonl")}
        for c in cases:
            exp, ans = truth[c["id"]], c["answer"]
            same = ans["decision"] == exp["decision"] and (
                (ans.get("refund_cents"), ans.get("credit_cents")) == (exp["refund_cents"], exp["credit_cents"])
                if "refund_cents" in ans else
                ans["decision"] == "ESCALATE" or ans.get("flight_id") == exp["flight_id"])
            self.assertEqual(same, not c["is_defect"], c["id"])


class Reproducible(unittest.TestCase):
    def test_generators_rebuild_the_committed_files(self):
        for script, out in (("evals/generate.py", "evals/claims.jsonl"),
                            ("evals/generate_trips.py", "evals/trips.jsonl"),
                            ("experiments/seed_defects.py", "experiments/review_cases.jsonl")):
            before = hashlib.sha256((ROOT / out).read_bytes()).hexdigest()
            subprocess.run([sys.executable, str(ROOT / script)], check=True, capture_output=True)
            self.assertEqual(before, hashlib.sha256((ROOT / out).read_bytes()).hexdigest(), out)


if __name__ == "__main__":
    unittest.main()
