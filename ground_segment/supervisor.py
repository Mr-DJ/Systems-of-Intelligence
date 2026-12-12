"""Runs every ground-segment service in one process and serves GET /status for judges.

  .venv/bin/python -m ground_segment.supervisor

Services are started if their module exists and has an async `run()` / `run_ingestor()`:
  ingestor   (ground_segment/ingestor.py)    -- always
  daemon     (ground_segment/daemon.py)      -- 1 s control loop, when written
  strategist (ground_segment/strategist.py)  -- Claude strategy loop, when written
A crashed service is restarted after a short backoff; the others keep running.
"""
import asyncio
import importlib
import json
import os
import signal
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ground_segment.ingestor import load_env

ROOT = Path(__file__).resolve().parent.parent
STARTED = time.time()
SERVICES: dict[str, dict] = {}
SERVICE_ENTRYPOINTS = [("ingestor", "run_ingestor"), ("daemon", "run"), ("strategist", "run")]
TREND_PULSES = 200  # cash trend window, in telemetry pulses (one per tick)
STOP_GRACE_S = 8.0  # wait this long for services to finish after SIGTERM; Docker kills at 10 s
# Latest GET /v1/company/whoami ($0, checked live: cash did not move). The only place NEV is published;
# the free stream's telemetry_pulse has cash and revenue but no NEV.
WHOAMI: dict = {"fetched_at": None, "error": None, "data": {}}
WHOAMI_KEYS = ("tick", "net_economic_value", "physical_off_earth_assets_value", "cash_usd",
               "orbital_compute_revenue_usd", "beamed_power_revenue_usd")


def db_path() -> str:
    return os.environ.get("DB_PATH", str(ROOT / "ground_segment.db"))


def cash_trend(points: list[tuple[int, float]]) -> dict | None:
    """$/tick over the recorded pulses. `points` is (tick, cash), any order. Free-stream data only."""
    pts = sorted((t, c) for t, c in points if t is not None and c is not None)
    if len(pts) < 2 or pts[-1][0] == pts[0][0]:
        return None
    drops = [a[1] - b[1] for a, b in zip(pts, pts[1:]) if b[1] < a[1]]
    return {"from_tick": pts[0][0], "to_tick": pts[-1][0], "cash_from": pts[0][1], "cash_to": pts[-1][1],
            "usd_per_tick": round((pts[-1][1] - pts[0][1]) / (pts[-1][0] - pts[0][0]), 2),
            "ticks_with_charge": len(drops), "largest_charge": round(max(drops), 2) if drops else 0.0}


def status() -> dict:
    out = {"healthy": True, "uptime_s": round(time.time() - STARTED), "services": SERVICES}
    try:
        conn = sqlite3.connect(f"file:{db_path()}?mode=ro", uri=True, timeout=2)
        row = conn.execute("SELECT stream_epoch, last_seq, updated_at FROM stream_cursor WHERE id=1").fetchone()
        tick = conn.execute("SELECT MAX(tick) FROM stream_packets").fetchone()[0]
        kinds = dict(conn.execute("SELECT kind, COUNT(*) FROM stream_packets GROUP BY kind").fetchall())
        pulse = conn.execute("SELECT payload_json FROM stream_packets WHERE kind='telemetry_pulse' "
                             "ORDER BY stream_epoch DESC, seq DESC LIMIT 1").fetchone()
        gaps = conn.execute("SELECT COUNT(*) FROM stream_gaps").fetchone()[0]
        out["recent_decisions"] = [dict(zip(("tick", "actor", "kind", "message"), d)) for d in conn.execute(
            "SELECT tick, actor, kind, message FROM decisions ORDER BY id DESC LIMIT 10").fetchall()]
        out["directives_by_status"] = dict(conn.execute(
            "SELECT status, COUNT(*) FROM directives GROUP BY status").fetchall())
        out["receipts_failed"] = conn.execute("SELECT COUNT(*) FROM action_receipts WHERE ok = 0").fetchone()[0]
        out["receipts_total"] = conn.execute("SELECT COUNT(*) FROM action_receipts").fetchone()[0]
        out["recent_failed_receipts"] = [dict(zip(("tick", "summary"), r)) for r in conn.execute(
            "SELECT tick, summary FROM action_receipts WHERE ok = 0 ORDER BY stream_epoch DESC, seq DESC LIMIT 5")]
        if row:  # current epoch only: a new epoch is a new match, so its cash isn't comparable
            out["cash_trend"] = cash_trend(conn.execute(
                "SELECT tick, json_extract(payload_json, '$.cash') FROM stream_packets WHERE kind='telemetry_pulse' "
                "AND stream_epoch = ? ORDER BY seq DESC LIMIT ?", (row[0], TREND_PULSES)).fetchall())
        from ground_segment import observer
        out["observer"] = observer.summary(conn)
        out["recent_stand_runs"] = [dict(zip(("run_id", "tick", "program_id", "source_sha256", "payload_t", "outcome",
                                               "diagnostic"), r)) for r in conn.execute(
            "SELECT run_id, tick, program_id, substr(source_sha256, 1, 16), payload_t, outcome, "
            "substr(diagnostic, 1, 200) FROM stand_runs ORDER BY recorded_at DESC, rowid DESC LIMIT 3")]
        flights = conn.execute("SELECT flight_id, phase, outcome, diagnostic FROM flight_logs "
                               "ORDER BY tick DESC LIMIT 5").fetchall()
        conn.close()
        out.update(stream_epoch=row[0] if row else None, last_seq=row[1] if row else None,
                   cursor_updated_at=row[2] if row else None, last_tick=tick, packets_by_kind=kinds,
                   stream_gaps=gaps, recent_flights=[dict(zip(("id", "phase", "outcome", "diagnostic"), f)) for f in flights])
        if pulse:
            p = json.loads(pulse[0])
            out.update(cash=p.get("cash"), credit_debt=p.get("credit_debt"),
                       orbital_compute_revenue_usd=p.get("orbital_compute_revenue_usd"),
                       beamed_power_revenue_usd=p.get("beamed_power_revenue_usd"),
                       home_weather=(p.get("home_weather") or {}).get("clearance"),
                       assemblies=len(p.get("assemblies", [])))
    except Exception as exc:  # DB not created yet, or locked briefly
        out["db_error"] = repr(exc)
    who_age = round(time.time() - WHOAMI["fetched_at"], 1) if WHOAMI["fetched_at"] else None
    out["nev"] = WHOAMI["data"].get("net_economic_value")
    out["whoami"] = {**WHOAMI["data"], "age_s": who_age, "error": WHOAMI["error"]}
    from ground_segment.ingestor import STATE as ING
    last = ING.get("last_packet_at")
    age = round(time.time() - last, 1) if last else None
    out["stream"] = {"connected": ING["connected"], "seconds_since_packet": age,
                     "reconnects": ING["reconnects"], "last_error": ING["last_error"]}
    out["healthy"] = (all(s["state"] == "running" for s in SERVICES.values()) and "db_error" not in out
                      and ING["connected"] and age is not None and age < 30)
    return out


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.rstrip("/") in ("", "/status", "/health"):
            body = json.dumps(status(), indent=2, default=str).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):  # keep logs for the services
        pass


async def keep_running(name: str, fn) -> None:
    backoff = 1.0
    while True:
        SERVICES[name] = {"state": "running", "restarts": SERVICES.get(name, {}).get("restarts", 0)}
        try:
            await fn()
            SERVICES[name]["state"] = "exited"
            return
        except Exception as exc:
            SERVICES[name] = {"state": "restarting", "last_error": repr(exc)[:300],
                              "restarts": SERVICES[name]["restarts"] + 1}
            print(json.dumps({"service": name, "event": "crash", "error": repr(exc)[:300]}), flush=True)
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 2)


async def poll_whoami() -> None:
    """Keeps WHOAMI fresh for /status. Never raises: a failed poll only shows up as whoami.error."""
    every = float(os.environ.get("WHOAMI_POLL_S", "60"))
    api = os.environ.get("SPACERACE_API_URL", "").rstrip("/")
    token = os.environ.get("SPACERACE_API_TOKEN")
    if every <= 0 or not api or not token:
        WHOAMI["error"] = "polling off"
        return
    import httpx
    headers = {"Authorization": f"Bearer {token}", "X-Spacerace-Source": "daemon"}
    async with httpx.AsyncClient(headers=headers, timeout=10.0) as client:
        while True:
            try:
                r = await client.get(f"{api}/v1/company/whoami")
                r.raise_for_status()
                body = r.json()
                WHOAMI.update(fetched_at=time.time(), error=None, data={k: body.get(k) for k in WHOAMI_KEYS})
            except Exception as exc:
                WHOAMI["error"] = repr(exc)[:200]
            await asyncio.sleep(every)


def single_instance_lock():
    """Only one supervisor per machine/DB: two recorders on one token would double-send actions."""
    import fcntl
    path = Path(db_path()).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(f"another supervisor already holds {path}; refusing to start")
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


async def run_until_stopped(tasks: list, stop: asyncio.Event, grace_s: float = STOP_GRACE_S) -> None:
    """Runs the service tasks until `stop` is set, then cancels them and waits for them to finish, so each
    service's `finally` runs (SQLite handles and HTTP clients are closed). Without a stop it behaves like
    `asyncio.gather(*tasks)`: it returns when every task has ended and re-raises what a task raised."""
    waiter = asyncio.ensure_future(stop.wait())
    services = asyncio.gather(*tasks)
    try:
        await asyncio.wait({waiter, services}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()
    if services.done():
        services.result()
        return
    print(json.dumps({"event": "stopping", "reason": "stop signal"}), flush=True)
    services.cancel()  # cancels every service task
    _, late = await asyncio.wait(tasks, timeout=grace_s)
    print(json.dumps({"event": "stopped", "services_still_running": len(late)}), flush=True)


def stop_on_sigterm(stop: asyncio.Event) -> None:
    """`docker stop` and every redeploy send SIGTERM. Python running as PID 1 in a container ignores it unless
    a handler is installed, so the container used to be SIGKILLed after Docker's 10 s grace (exit 137)."""
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    except (NotImplementedError, RuntimeError, ValueError):  # no signal support here: keep the old behaviour
        pass


async def main() -> None:
    load_env()
    _lock = single_instance_lock()  # held for the life of the process
    stop = asyncio.Event()
    stop_on_sigterm(stop)
    from ground_segment.ingestor import open_db
    open_db(db_path()).close()  # create every table before /status or the services read them
    port = int(os.environ.get("STATUS_PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({"event": "status_server", "port": port}), flush=True)

    tasks = [asyncio.create_task(poll_whoami())]  # not a service: it must not affect "healthy"
    from ground_segment import observer
    tasks.append(asyncio.create_task(observer.run()))  # public market and leaderboard samples; not a service either
    for mod_name, entry in SERVICE_ENTRYPOINTS:
        try:
            mod = importlib.import_module(f"ground_segment.{mod_name}")
        except ModuleNotFoundError:
            continue
        fn = getattr(mod, entry, None)
        if fn is not None:
            tasks.append(asyncio.create_task(keep_running(mod_name, fn)))
            print(json.dumps({"event": "service_started", "service": mod_name}), flush=True)
    await run_until_stopped(tasks, stop)


if __name__ == "__main__":
    asyncio.run(main())
