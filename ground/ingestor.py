"""WebSocket stream ingestor: persists every CompanyStreamPacket into SQLite.

Implements the /docs/protocol reconnect state machine: single-use ws-ticket,
after_seq cursor replay, hello epoch-reset + eviction-gap detection,
stream_lagged HTTP backfill, capped exponential reconnect backoff.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ground.client import Client  # noqa: E402
from ground.db import DB  # noqa: E402

log = logging.getLogger("ingestor")
WS_BASE = "wss://space-race.durableintel.com"


class Ingestor:
    def __init__(self, client: Client, db: DB, on_packet=None):
        self.c, self.db, self.on_packet = client, db, on_packet
        self.epoch, self.last_seq = db.cursor()
        if self.epoch is None:
            self.epoch = 0

    def _store(self, p: dict):
        if "seq" not in p:
            return
        if self.db.store_packet(self.epoch, p):
            self.last_seq = max(self.last_seq, p["seq"])
            if self.on_packet:
                try:
                    self.on_packet(p)
                except Exception:  # never let a consumer kill ingestion
                    log.exception("on_packet handler failed")

    def backfill(self):
        while True:
            page = self.c.stream(self.last_seq, 1000)
            for p in page.get("packets", []):
                self._store(p)
            if not page.get("has_more"):
                return

    def _hello(self, h: dict):
        ep, latest = h.get("stream_epoch", 0), h.get("latest_seq", 0)
        if ep != self.epoch or latest < self.last_seq:
            log.warning("STREAM EPOCH RESET: stored epoch=%s seq=%s -> server epoch=%s latest=%s; replaying from 0",
                        self.epoch, self.last_seq, ep, latest)
            self.db.log_gap(self.epoch, self.last_seq, latest, f"epoch reset to {ep}")
            self.epoch, self.last_seq = ep, 0
            self.db.set_cursor(ep, 0)
            return True
        ev = h.get("buffer_evicted_before_seq")
        if ev is not None and ev > self.last_seq + 1:
            log.warning("STREAM GAP: packets %s..%s were evicted server-side before we saw them", self.last_seq, ev)
            self.db.log_gap(ep, self.last_seq, ev, "evicted before ingest")
        log.info("stream hello: tick=%s epoch=%s latest_seq=%s (we have %s)", h.get("current_tick"), ep, latest,
                 self.last_seq)
        return False

    async def run_forever(self):
        backoff = [0.5, 1, 2, 5]
        attempt = 0
        while True:
            try:
                ticket = await asyncio.to_thread(self.c.ws_ticket)
                url = f"{WS_BASE}/ws/company/stream?ticket={ticket}&after_seq={self.last_seq}"
                async with websockets.connect(url, max_size=64 * 1024 * 1024, ping_interval=20) as ws:
                    attempt = 0
                    async for raw in ws:
                        msg = json.loads(raw)
                        kind = msg.get("kind")
                        if kind == "hello":
                            if self._hello(msg):
                                await asyncio.to_thread(self.backfill)
                        elif kind == "stream_lagged":
                            log.warning("stream lagged (skipped %s); HTTP backfill", msg.get("skipped"))
                            await asyncio.to_thread(self.backfill)
                        else:
                            self._store(msg)
            except Exception as e:  # reconnect on anything
                d = backoff[min(attempt, len(backoff) - 1)]
                attempt += 1
                log.warning("stream disconnected (%s: %s); reconnecting in %ss", type(e).__name__, e, d)
                await asyncio.sleep(d)
