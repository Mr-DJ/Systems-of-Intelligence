"""Durable workflow layer: explicit mission state machines + traces.

Every mission (deterministic or agent-run) is a workflow with named states that
advance ONLY on verified stream evidence (action_receipt / flight_playback /
telemetry_pulse). State and every transition are persisted, so a restart resumes
exactly where it left off and never re-issues an order.

Backends:
  * LocalBackend (default): SQLite tables `workflows` + `workflow_events`.
  * DurableIntelBackend: mirrors the same start/transition/trace calls to the
    Durable Intelligence Swarm API when DURABLE_API_URL + DURABLE_API_KEY are set.
    The event's API contract ships in the starter repo handed out at check-in;
    the HTTP calls below are isolated in `_post` so they can be matched to it.
"""
from __future__ import annotations

import json
import logging
import os
import time

import requests

log = logging.getLogger("durable")

SCHEMA = """
CREATE TABLE IF NOT EXISTS workflows (id TEXT PRIMARY KEY, kind TEXT, state TEXT, data TEXT,
  created_at REAL, updated_at REAL, remote_id TEXT);
CREATE TABLE IF NOT EXISTS workflow_events (id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT, at REAL,
  from_state TEXT, to_state TEXT, evidence TEXT);
"""


class Durable:
    def __init__(self, db):
        self.db = db
        db.conn.executescript(SCHEMA)
        self.url = os.environ.get("DURABLE_API_URL")
        self.key = os.environ.get("DURABLE_API_KEY")
        self.remote = bool(self.url and self.key)
        log.info("durable backend: %s", "Durable Intelligence API + local mirror" if self.remote else "local SQLite only")

    def _post(self, path, body):
        if not self.remote:
            return None
        try:
            r = requests.post(self.url.rstrip("/") + path, json=body, timeout=10,
                              headers={"Authorization": f"Bearer {self.key}"})
            return r.json() if r.ok else None
        except Exception as e:  # never let tracing break operations
            log.warning("durable remote call failed: %s", e)
            return None

    def get(self, wf_id):
        row = self.db.conn.execute("SELECT state, data FROM workflows WHERE id=?", (wf_id,)).fetchone()
        return (row[0], json.loads(row[1])) if row else (None, None)

    def start(self, wf_id, kind, initial_state, data=None):
        st, d = self.get(wf_id)
        if st is not None:
            return st, d  # resume
        now = time.time()
        with self.db.lock:
            self.db.conn.execute("INSERT INTO workflows VALUES (?,?,?,?,?,?,NULL)",
                                 (wf_id, kind, initial_state, json.dumps(data or {}), now, now))
            self.db.conn.execute("INSERT INTO workflow_events(workflow_id, at, from_state, to_state, evidence) "
                                 "VALUES (?,?,?,?,?)", (wf_id, now, None, initial_state, "workflow started"))
        res = self._post("/workflows", {"id": wf_id, "kind": kind, "state": initial_state, "data": data or {}})
        if res and res.get("id"):
            with self.db.lock:
                self.db.conn.execute("UPDATE workflows SET remote_id=? WHERE id=?", (res["id"], wf_id))
        return initial_state, data or {}

    def transition(self, wf_id, to_state, evidence: str, data=None):
        st, d = self.get(wf_id)
        d = dict(data) if data is not None else (d or {})
        now = time.time()
        with self.db.lock:
            self.db.conn.execute("UPDATE workflows SET state=?, data=?, updated_at=? WHERE id=?",
                                 (to_state, json.dumps(d), now, wf_id))
            self.db.conn.execute("INSERT INTO workflow_events(workflow_id, at, from_state, to_state, evidence) "
                                 "VALUES (?,?,?,?,?)", (wf_id, now, st, to_state, evidence))
        self._post(f"/workflows/{wf_id}/transitions", {"from": st, "to": to_state, "evidence": evidence, "data": d})
        return d

    def trace(self, wf_id, event: str, payload: dict | None = None):
        """Free-form trace span (agent tool calls, reasoning summaries, verdicts)."""
        now = time.time()
        with self.db.lock:
            self.db.conn.execute("INSERT INTO workflow_events(workflow_id, at, from_state, to_state, evidence) "
                                 "VALUES (?,?,?,?,?)", (wf_id, now, None, None,
                                                        event + (" " + json.dumps(payload)[:4000] if payload else "")))
        self._post(f"/workflows/{wf_id}/events", {"event": event, "payload": payload or {}})
