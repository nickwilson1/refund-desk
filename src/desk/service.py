"""The desk as a service: many claims at once, each decided once.

What this adds around a single decision:
  - a fixed number of claims in flight, so a surge queues instead of fanning
    out into unbounded model calls
  - idempotency: the same claim id with the same content returns the stored
    decision, and two copies arriving together share one model call
  - a size cap, so an oversized message is escalated without paying for it
  - only finished decisions are stored. A decision that failed because the
    model was unavailable is returned as ESCALATE but not stored, so a retry
    gets a real attempt
  - the store keeps a hash of the claim text, never the text
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from concurrent.futures import Future, ThreadPoolExecutor

from . import agent, policy

MAX_CLAIM_CHARS = 6000


class Desk:
    def __init__(self, run=agent.run_desk_trip, store: str = ":memory:", workers: int = 16):
        self._run = run
        self._pool = ThreadPoolExecutor(workers)
        self._lock = threading.Lock()
        self._pending: dict[str, Future] = {}
        self._db = sqlite3.connect(store, check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS decisions "
                         "(key TEXT PRIMARY KEY, claim_id TEXT, text_sha TEXT, result TEXT)")
        self.model_runs = 0

    @staticmethod
    def key(claim_id: str, text: str, filed: str) -> str:
        return hashlib.sha256(f"{claim_id}\x00{filed}\x00{text}".encode()).hexdigest()

    def _decide(self, key: str, claim_id: str, text: str, filed: str) -> dict:
        if len(text) > MAX_CLAIM_CHARS:
            out = {"decision": policy.ESCALATE, "reason": "CLAIM_TOO_LONG",
                   "refund_cents": 0, "credit_cents": 0}
        else:
            with self._lock:
                self.model_runs += 1
            try:
                r = self._run(text, filed)
                out = {"decision": r.decision, "reason": r.reason,
                       "refund_cents": r.extra.get("refund_cents", 0),
                       "credit_cents": r.extra.get("credit_cents", 0),
                       "flight_id": r.flight_id}
            except Exception as err:  # a bug must cost a handoff, never a lost claim
                out = {"decision": policy.ESCALATE, "reason": "MODEL_UNAVAILABLE",
                       "refund_cents": 0, "credit_cents": 0,
                       "error": type(err).__name__}
        with self._lock:
            if out["reason"] != "MODEL_UNAVAILABLE":
                self._db.execute("INSERT OR IGNORE INTO decisions VALUES (?, ?, ?, ?)",
                                 (key, claim_id, hashlib.sha256(text.encode()).hexdigest(),
                                  json.dumps(out)))
                self._db.commit()
            self._pending.pop(key, None)
        return out

    def submit(self, claim_id: str, text: str, filed: str) -> Future:
        """Queue a claim. The future resolves to the decision dict."""
        key = self.key(claim_id, text, filed)
        with self._lock:
            stored = self._db.execute("SELECT result FROM decisions WHERE key = ?", (key,)).fetchone()
            if stored:
                done: Future = Future()
                done.set_result(json.loads(stored[0]))
                return done
            if key in self._pending:
                return self._pending[key]
            future = self._pool.submit(self._decide, key, claim_id, text, filed)
            self._pending[key] = future
            return future

    def stored(self) -> int:
        with self._lock:
            return self._db.execute("SELECT count(*) FROM decisions").fetchone()[0]

    def close(self) -> None:
        self._pool.shutdown(wait=True)
        self._db.close()
