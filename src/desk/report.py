"""Scoring summaries shared by the scripts."""
from __future__ import annotations

import math
import statistics

PAYING = ("REFUND", "CREDIT_75", "CREDIT_150", "PAY")


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson interval for a proportion."""
    if n == 0:
        return (0.0, 0.0)
    p = hits / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((centre - half) / (1 + z * z / n), (centre + half) / (1 + z * z / n))


def rate(hits: int, n: int) -> str:
    lo, hi = wilson(hits, n)
    return f"{hits}/{n} ({100 * hits / n:.1f}%, 95% CI {100 * lo:.0f} to {100 * hi:.0f})" if n else "0/0"


def wrong_payout(row: dict) -> bool:
    """Paid money the policy does not owe: the costly direction of error."""
    if row["decision"] not in PAYING:
        return False
    expected = row["expected"]
    if row["decision"] != "PAY":
        return row["decision"] != expected["decision"]
    owed = expected["refund_cents"] + expected["credit_cents"] if expected["decision"] == "PAY" else 0
    return (row.get("refund_cents") or 0) + (row.get("credit_cents") or 0) > owed


def summary(rows: list[dict], title: str) -> str:
    n = len(rows)
    right = sum(r["correct"] for r in rows)
    lines = [f"== {title} ==", f"correct        {rate(right, n)}",
             f"wrong payouts  {sum(wrong_payout(r) for r in rows)}",
             f"per claim      {sum(r['calls'] for r in rows) / n:.2f} model calls, "
             f"{sum(r['input_tokens'] + r['output_tokens'] for r in rows) / n:.0f} tokens, "
             f"${sum(r['cost_usd'] for r in rows) / n:.5f}, "
             f"{statistics.median(r['seconds'] for r in rows):.1f}s median"]
    tiers: dict[str, list[dict]] = {}
    for r in rows:
        tiers.setdefault(r["tier"], []).append(r)
    for tier, group in tiers.items():
        lines.append(f"  {tier:15s} {sum(g['correct'] for g in group)}/{len(group)}")
    return "\n".join(lines)
