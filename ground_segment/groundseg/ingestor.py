"""Persistent WebSocket stream ingestor (ICD section 4 state machine).

  mint ticket -> connect(after_seq=last_seq) -> hello
     |- epoch changed / latest_seq < stored seq  -> epoch reset: record, last_seq=0, cold snapshot, replay from 0
     |- buffer_evicted_before_seq > stored seq    -> gap: log + one cold snapshot
  data frames -> store atomically keyed by (stream_epoch, seq)
  stream_lagged -> REST backfill GET /v1/company/stream?after_seq=last_seq&limit=1000 while has_more
  disconnect -> backoff 0.5,1,2,5s, fresh ticket, after_seq=last_seq
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import websockets

from . import db
from .api import ApiError, SpaceRaceClient
from .config import Config

log = logging.getLogger("groundseg.ingestor")

RECONNECT_BACKOFF = (0.5, 1.0, 2.0, 5.0)


class Ingestor:
    def __init__(self, cfg: Config, conn=None):
        cfg.require_token()
        self.cfg = cfg
        self.conn = conn or db.connect(cfg.db_path)
        self.api = SpaceRaceClient(cfg)
        epoch, seq, _ = db.get_cursor(self.conn)
        self.epoch: int | None = epoch
        self.last_seq: int = seq
        self.stats = {"stored": 0, "dupes": 0, "backfilled": 0, "reconnects": 0}
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------- recovery
    async def cold_snapshot(self, reason: str) -> None:
        """One cold-recovery state pull (compact telemetry; free 2x per 16 ticks). Stored as a snapshot,
        never relied upon for ongoing state."""
        try:
            snap = await self.api.telemetry(compact=True)
        except ApiError as e:
            log.warning("cold snapshot failed (%s): %s", reason, e)
            return
        tick = int(snap.get("tick") or snap.get("current_tick") or 0)
        with db.Tx(self.conn):
            db.save_snapshot(self.conn, "telemetry", tick, snap)
            db.log_stream(self.conn, "cold_snapshot", self.epoch, {"reason": reason, "tick": tick})
        log.info("cold snapshot stored at tick %s (%s)", tick, reason)

    async def backfill(self) -> int:
        """Drain GET /v1/company/stream from last_seq until has_more is false."""
        n = 0
        while True:
            page = await self.api.stream_page(self.last_seq, 1000)
            epoch = int(page.get("stream_epoch", self.epoch or 0))
            if self.epoch is not None and epoch != self.epoch:
                log.warning("epoch changed during backfill (%s -> %s); reconnect will reset", self.epoch, epoch)
                return n
            for pkt in page.get("packets") or []:
                if self._store(pkt, "rest"):
                    n += 1
            if not page.get("has_more"):
                break
        if n:
            self.stats["backfilled"] += n
            with db.Tx(self.conn):
                db.log_stream(self.conn, "backfill", self.epoch, {"packets": n, "last_seq": self.last_seq})
        return n

    def _store(self, pkt: dict, source: str) -> bool:
        if "seq" not in pkt:
            return False
        ok = db.store_packet(self.conn, int(self.epoch or 0), pkt, source)
        if ok:
            self.stats["stored"] += 1
            self.last_seq = max(self.last_seq, int(pkt["seq"]))
        else:
            self.stats["dupes"] += 1
        return ok

    async def _handle_hello(self, hello: dict) -> None:
        h_epoch = int(hello.get("stream_epoch", 0))
        h_latest = int(hello.get("latest_seq", 0))
        evicted = hello.get("buffer_evicted_before_seq")
        with db.Tx(self.conn):
            db.log_stream(self.conn, "hello", h_epoch, hello)
        if self.epoch is None:
            self.epoch = h_epoch
            with db.Tx(self.conn):
                db.set_cursor(self.conn, h_epoch, self.last_seq, hello.get("current_tick"), hello.get("company_id"))
                db.kv_set(self.conn, "company_id", hello.get("company_id"))
                db.kv_set(self.conn, "home_spaceport_id", hello.get("home_spaceport_id"))
            return
        if h_epoch != self.epoch or h_latest < self.last_seq:
            log.warning("EPOCH RESET: stored (%s,%s) hello (%s,%s)", self.epoch, self.last_seq, h_epoch, h_latest)
            with db.Tx(self.conn):
                db.log_stream(self.conn, "epoch_reset", h_epoch,
                              {"old_epoch": self.epoch, "old_seq": self.last_seq, "hello": hello})
                db.set_cursor(self.conn, h_epoch, 0, hello.get("current_tick"), hello.get("company_id"))
            self.epoch, self.last_seq = h_epoch, 0
            await self.cold_snapshot("epoch_reset")
            raise _Reconnect(after_seq=0)
        if evicted is not None and int(evicted) > self.last_seq + 1:
            with db.Tx(self.conn):
                db.log_stream(self.conn, "gap", self.epoch,
                              {"from_seq": self.last_seq + 1, "to_seq": int(evicted) - 1,
                               "evicted_before_tick": hello.get("buffer_evicted_before_tick")})
            log.warning("gap: packets %s..%s evicted before we saw them", self.last_seq + 1, int(evicted) - 1)
            await self.cold_snapshot("gap")

    # ----------------------------------------------------------------- loop
    async def run(self) -> None:
        attempt = 0
        after_seq: int | None = self.last_seq
        while not self._stop.is_set():
            try:
                ticket = (await self.api.ws_ticket())["ticket"]
                url = f"{self.cfg.ws_base}/ws/company/stream?ticket={ticket}"
                if after_seq is not None:
                    url += f"&after_seq={after_seq}"
                async with websockets.connect(url, max_size=None, ping_interval=20, ping_timeout=30,
                                              open_timeout=15) as ws:
                    log.info("stream connected (after_seq=%s)", after_seq)
                    attempt = 0
                    first = json.loads(await ws.recv())
                    if first.get("kind") == "hello":
                        await self._handle_hello(first)
                    elif "seq" in first:
                        self._store(first, "ws")
                    async for raw in ws:
                        if self._stop.is_set():
                            break
                        msg = json.loads(raw)
                        kind = msg.get("kind")
                        if "seq" in msg:
                            self._store(msg, "ws")
                        elif kind == "stream_lagged":
                            with db.Tx(self.conn):
                                db.log_stream(self.conn, "lagged", self.epoch, msg)
                            log.warning("stream lagged by %s; backfilling", msg.get("skipped"))
                            await self.backfill()
                        elif kind == "hello":
                            await self._handle_hello(msg)
                        else:
                            log.debug("control frame %s", kind)
                after_seq = self.last_seq
            except _Reconnect as r:
                after_seq = r.after_seq
                continue
            except asyncio.CancelledError:
                raise
            except Exception as e:  # network, auth, server restart
                delay = RECONNECT_BACKOFF[min(attempt, len(RECONNECT_BACKOFF) - 1)]
                attempt += 1
                self.stats["reconnects"] += 1
                log.warning("stream error: %r; reconnecting in %.1fs", e, delay)
                with db.Tx(self.conn):
                    db.log_stream(self.conn, "disconnect", self.epoch, {"error": repr(e)[:500]})
                if isinstance(e, ApiError) and e.status == 401:
                    delay = 5.0
                await asyncio.sleep(delay)
                after_seq = self.last_seq
                # Catch up over REST before re-subscribing so a long outage cannot exceed the 16-tick window.
                try:
                    if self.epoch is not None:
                        await self.backfill()
                except Exception as be:
                    log.warning("backfill during reconnect failed: %r", be)

    async def aclose(self) -> None:
        await self.api.aclose()


class _Reconnect(Exception):
    def __init__(self, after_seq: int | None):
        self.after_seq = after_seq


async def run_forever(cfg: Config) -> None:
    ing = Ingestor(cfg)
    t0 = time.time()

    async def report():
        while True:
            await asyncio.sleep(30)
            log.info("ingestor: epoch=%s last_seq=%s stats=%s uptime=%.0fs",
                     ing.epoch, ing.last_seq, ing.stats, time.time() - t0)

    rep = asyncio.create_task(report())
    try:
        await ing.run()
    finally:
        rep.cancel()
        await ing.aclose()
