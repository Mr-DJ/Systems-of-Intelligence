"""Fast loop (1 s): executes governor-approved proposals and tracks receipts.

Plain code. One proposal in flight at a time so every action_receipt is
attributable to exactly one proposal. HTTP 200 only means *queued*; a proposal
is done only when its receipts arrive on the stream.
"""
from __future__ import annotations

import json
import time

from ground.client import ApiError

RECEIPT_TIMEOUT_S = 180  # ~70 ticks at 2.5 s/tick


class Executor:
    def __init__(self, client, db, dlog):
        self.c, self.db, self.dlog = client, db, dlog

    def last_receipt_seq(self):
        return self.db.conn.execute("SELECT coalesce(max(seq), 0) FROM receipts").fetchone()[0]

    def inflight(self):
        rows = self.db.proposals("executing", 1)
        return rows[0] if rows else None

    def tick(self):
        p = self.inflight()
        if p:
            self.track(p)
            return
        nxt = self.db.proposals("approved", 1)
        if nxt:
            self.execute(nxt[0])

    def execute(self, p):
        actions = json.loads(p["actions"])
        after = self.last_receipt_seq()
        try:
            r = self.c.actions(actions, p["idem_key"])
        except ApiError as e:
            self.db.update_proposal(p["id"], status="failed", result=json.dumps({"http_error": str(e)}),
                                    finished_at=time.time())
            self.dlog("executor", "RECEIPT", f"server rejected batch: {e}", p["id"])
            return
        self.db.update_proposal(p["id"], status="executing", after_seq=after, executed_at=time.time())
        self.dlog("executor", "EXECUTE", f"sent {[a['kind'] for a in actions]} key={p['idem_key']} "
                                         f"queued={r.get('queued')} dedup={r.get('deduplicated')}", p["id"])

    def track(self, p):
        n = len(json.loads(p["actions"]))
        rows = self.db.receipts_since(p["after_seq"] or 0)
        if len(rows) >= n:
            rows = rows[:n]
            ok = all(bool(r[2]) for r in rows)
            res = [{"seq": r[0], "tick": r[1], "ok": bool(r[2]), "summary": r[3], "created_id": r[4]} for r in rows]
            self.db.update_proposal(p["id"], status="done" if ok else "failed", result=json.dumps(res),
                                    finished_at=time.time())
            for x in res:
                self.dlog("executor", "RECEIPT", f"tick {x['tick']} ok={x['ok']}: {x['summary']}"
                          + (f" (id {x['created_id']})" if x["created_id"] else ""), p["id"])
        elif self.paused():
            self.db.update_proposal(p["id"], executed_at=time.time())  # clock doesn't run while paused
        elif time.time() - (p["executed_at"] or time.time()) > RECEIPT_TIMEOUT_S:
            self.db.update_proposal(p["id"], status="failed", result=json.dumps({"timeout": True}),
                                    finished_at=time.time())
            self.dlog("executor", "RECEIPT", f"no receipt after {RECEIPT_TIMEOUT_S}s; marking failed", p["id"])

    def paused(self):
        try:
            return bool(self.c.health().get("paused"))
        except Exception:
            return True
