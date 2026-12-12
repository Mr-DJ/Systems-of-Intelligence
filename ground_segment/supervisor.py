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


def db_path() -> str:
    return os.environ.get("DB_PATH", str(ROOT / "ground_segment.db"))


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
        flights = conn.execute("SELECT flight_id, phase, outcome, diagnostic FROM flight_logs "
                               "ORDER BY tick DESC LIMIT 5").fetchall()
        conn.close()
        out.update(stream_epoch=row[0] if row else None, last_seq=row[1] if row else None,
                   cursor_updated_at=row[2] if row else None, last_tick=tick, packets_by_kind=kinds,
                   stream_gaps=gaps, recent_flights=[dict(zip(("id", "phase", "outcome", "diagnostic"), f)) for f in flights])
        if pulse:
            p = json.loads(pulse[0])
            out.update(cash=p.get("cash"), credit_debt=p.get("credit_debt"),
                       home_weather=(p.get("home_weather") or {}).get("clearance"),
                       assemblies=len(p.get("assemblies", [])))
    except Exception as exc:  # DB not created yet, or locked briefly
        out["db_error"] = repr(exc)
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


async def main() -> None:
    load_env()
    _lock = single_instance_lock()  # held for the life of the process
    from ground_segment.ingestor import open_db
    open_db(db_path()).close()  # create every table before /status or the services read them
    port = int(os.environ.get("STATUS_PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({"event": "status_server", "port": port}), flush=True)

    tasks = []
    for mod_name, entry in SERVICE_ENTRYPOINTS:
        try:
            mod = importlib.import_module(f"ground_segment.{mod_name}")
        except ModuleNotFoundError:
            continue
        fn = getattr(mod, entry, None)
        if fn is not None:
            tasks.append(asyncio.create_task(keep_running(mod_name, fn)))
            print(json.dumps({"event": "service_started", "service": mod_name}), flush=True)
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
