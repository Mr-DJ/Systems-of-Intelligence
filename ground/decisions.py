"""Plain-English decision log for the judges: logs/decisions.log + `decisions` table.

One line per decision:
  <utc time> tick=<n> [<actor>] <KIND> #<proposal> <message>
KINDs: PROPOSE (who + why), VERDICT (governor approve/reject + reason),
EXECUTE (actions sent + idempotency key), RECEIPT (server outcome), PHASE, NOTE.
"""
from __future__ import annotations

import time
from pathlib import Path

LOG = Path(__file__).resolve().parent.parent / "logs" / "decisions.log"
LOG.parent.mkdir(exist_ok=True)


class DecisionLog:
    def __init__(self, db, tick_fn=lambda: None):
        self.db, self.tick_fn = db, tick_fn

    def __call__(self, actor: str, kind: str, message: str, proposal_id: int | None = None):
        tick = self.tick_fn()
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ref = f" #{proposal_id}" if proposal_id else ""
        line = f"{ts} tick={tick if tick is not None else '-'} [{actor}] {kind}{ref} {message}"
        with LOG.open("a") as f:
            f.write(line + "\n")
        self.db.decision(actor, kind, message, proposal_id, tick)
        print(line, flush=True)
