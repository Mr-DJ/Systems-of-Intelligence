"""Runs every ground-segment service in one process and serves the status page for judges.

  .venv/bin/python -m ground_segment.supervisor

  GET /  (or /dashboard)   the page for people: NEV, cash, health and the decision log, refreshed every 5 s
  GET /status (or /health) the same facts as JSON, for scripts and the container healthcheck

Services are started if their module exists and has an async `run()` / `run_ingestor()`:
  ingestor   (ground_segment/ingestor.py)    -- always
  daemon     (ground_segment/daemon.py)      -- 1 s control loop, when written
  strategist (ground_segment/strategist.py)  -- Claude strategy loop, when written
  geo_campaign (ground_segment/geo_campaign.py) -- GEO missions; does nothing unless GEO_CAMPAIGN_ARMED=1
A crashed service is restarted after a short backoff; the others keep running.
"""
import asyncio
import html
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
SERVICE_ENTRYPOINTS = [("ingestor", "run_ingestor"), ("daemon", "run"), ("strategist", "run"),
                       ("geo_campaign", "run")]  # idles unless GEO_CAMPAIGN_ARMED=1
TREND_PULSES = 200  # cash trend window, in telemetry pulses (one per tick)
STOP_GRACE_S = 8.0  # wait this long for services to finish after SIGTERM; Docker kills at 10 s
# Latest GET /v1/company/whoami ($0, checked live: cash did not move). The only place NEV is published;
# the free stream's telemetry_pulse has cash and revenue but no NEV.
WHOAMI: dict = {"fetched_at": None, "error": None, "data": {}}
WHOAMI_KEYS = ("name", "tick", "net_economic_value", "physical_off_earth_assets_value", "cash_usd",
               "orbital_compute_revenue_usd", "beamed_power_revenue_usd")
# What a reader looks for first comes first in the /status JSON.
STATUS_FRONT = ("healthy", "last_tick", "cash", "nev", "cash_trend", "credit_debt",
                "orbital_compute_revenue_usd", "beamed_power_revenue_usd")
DECISION_ROWS = 40   # decision-log rows on the page
SNAPSHOT_TTL_S = 1.0  # the page is public: however many browsers poll, the DB is read at most once a second
STALE_STREAM_S = 30   # no packet for this long (a tick is 2.5 s) means the recorder is not healthy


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
        out["recent_decisions"] = [dict(zip(("tick", "actor", "kind", "message", "created_at"), d))
                                   for d in conn.execute("SELECT tick, actor, kind, message, created_at "
                                                         "FROM decisions ORDER BY id DESC LIMIT 10").fetchall()]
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
    try:
        from ground_segment import geo_campaign
        out["geo_campaign"] = geo_campaign.status_summary()
    except Exception as exc:  # the campaign view must never break /status
        out["geo_campaign"] = {"error": repr(exc)[:200]}
    who_age = round(time.time() - WHOAMI["fetched_at"], 1) if WHOAMI["fetched_at"] else None
    out["nev"] = WHOAMI["data"].get("net_economic_value")
    out["whoami"] = {**WHOAMI["data"], "age_s": who_age, "error": WHOAMI["error"]}
    from ground_segment.ingestor import STATE as ING
    last = ING.get("last_packet_at")
    age = round(time.time() - last, 1) if last else None
    out["stream"] = {"connected": ING["connected"], "seconds_since_packet": age,
                     "reconnects": ING["reconnects"], "last_error": ING["last_error"]}
    out["healthy"] = (all(s["state"] == "running" for s in SERVICES.values()) and "db_error" not in out
                      and ING["connected"] and age is not None and age < STALE_STREAM_S)
    return {**{k: out[k] for k in STATUS_FRONT if k in out}, **out}


def decision_log(limit: int = DECISION_ROWS) -> list[dict]:
    """Newest decisions first, for the page. Raises sqlite3.Error when the DB is missing or locked: an
    unreadable log must not look like an empty one."""
    conn = sqlite3.connect(f"file:{db_path()}?mode=ro", uri=True, timeout=2)
    try:
        rows = conn.execute("SELECT tick, created_at, actor, kind, message FROM decisions "
                            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    finally:
        conn.close()
    return [dict(zip(("tick", "created_at", "actor", "kind", "message"), r)) for r in rows]


_SNAPSHOT_LOCK = threading.Lock()
_SNAPSHOT: dict = {"at": 0.0, "status": None, "decisions": [], "decisions_error": None}


def snapshot() -> tuple[dict, list[dict], str | None]:
    """(status, decision log, decision-log error), read from the DB at most once per SNAPSHOT_TTL_S.
    When the log cannot be read, the last good copy is kept and the error is returned with it."""
    with _SNAPSHOT_LOCK:
        if _SNAPSHOT["status"] is None or time.time() - _SNAPSHOT["at"] >= SNAPSHOT_TTL_S:
            _SNAPSHOT.update(status=status(), at=time.time())
            try:
                _SNAPSHOT.update(decisions=decision_log(), decisions_error=None)
            except Exception as exc:
                _SNAPSHOT["decisions_error"] = repr(exc)[:200]
        return _SNAPSHOT["status"], _SNAPSHOT["decisions"], _SNAPSHOT["decisions_error"]


def health_problems(st: dict) -> list[str]:
    """Why `healthy` is false, in words. The same conditions as status()."""
    out = [f"{name} is {s.get('state')}" for name, s in (st.get("services") or {}).items()
           if s.get("state") != "running"]
    if "db_error" in st:
        out.append(f"database: {st['db_error']}")
    stream = st.get("stream") or {}
    age = stream.get("seconds_since_packet")
    if not stream.get("connected"):
        out.append("stream not connected")
    if age is None:
        out.append("no stream packet received yet")
    elif age >= STALE_STREAM_S:
        out.append(f"no stream packet for {age:.0f} s")
    return out


def _usd(v, cents: bool = False) -> str:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "not known"
    v = round(v, 2 if cents else 0)  # round first: -0.004 is $0.00, not a negative zero
    return ("−" if v < 0 else "") + (f"${abs(v):,.2f}" if cents else f"${abs(v):,.0f}")


def _count(n, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _duration(seconds) -> str:
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return "not known"
    return f"{s} s" if s < 120 else f"{s // 60} min" if s < 7200 else f"{s // 3600} h {s % 3600 // 60} min"


PAGE_CSS = """
.viz-root{--page:#f9f9f9;--surface:#ffffff;--ink:#191919;--ink2:#666666;--hair:rgba(11,11,11,.10);--grid:#e7e7e7;
 --good:#0aac23;--warning:#fbb315;--critical:#dc3c3d;color-scheme:light}
@media (prefers-color-scheme:dark){.viz-root{--page:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
 --hair:rgba(255,255,255,.10);--grid:#303030;color-scheme:dark}}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1180px;margin:0 auto;padding:20px 20px 40px}
header{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap}
h1{font-size:22px;margin:0}h2{font-size:16px;margin:28px 0 4px}
.sub,.note,th,dt,footer{color:var(--ink2)}.sub{margin:2px 0 0;font-size:13px}
.st{display:inline-flex;align-items:center;gap:7px;white-space:nowrap}
.st i{width:17px;height:17px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;
 font-style:normal;font-size:11px;font-weight:700;color:#fff;flex:none}
.st.good i{background:var(--good)}.st.critical i{background:var(--critical)}
.st.warning i{background:var(--warning);color:#0b0b0b}
.badge{font-size:17px;font-weight:600;padding:6px 14px;border:1px solid var(--hair);border-radius:999px;
 background:var(--surface)}
.problems{margin:12px 0 0;padding:10px 14px 10px 32px;border:1px solid var(--critical);border-radius:10px;
 background:var(--surface)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin-top:18px}
.tile,.card{background:var(--surface);border:1px solid var(--hair);border-radius:10px}
.tile{padding:14px 18px}.tile.hero{grid-column:span 2}
.label{color:var(--ink2);font-size:13px}.value{font-size:28px;font-weight:600;line-height:1.2;margin-top:4px}
.hero .value{font-size:54px}.note{font-size:12.5px;margin-top:6px}
.card{padding:2px 10px;overflow-x:auto}
table{width:100%;border-collapse:collapse}
th{font-weight:600;font-size:12.5px;text-align:left;padding:8px 10px;border-bottom:1px solid var(--grid);
 white-space:nowrap}
td{padding:8px 10px;border-bottom:1px solid var(--grid);vertical-align:top}
tr:last-child td{border-bottom:0}
td.n{font-variant-numeric:tabular-nums;white-space:nowrap}td.k{white-space:nowrap}
td.msg{white-space:pre-wrap;overflow-wrap:anywhere}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px 20px}
dl{display:grid;grid-template-columns:auto 1fr;gap:6px 16px;margin:8px 0}dd{margin:0;overflow-wrap:anywhere}
footer{margin-top:28px;font-size:13px}a{color:inherit}
.lost{position:sticky;top:0;z-index:2;padding:10px 20px;background:var(--critical);color:#fff;font-weight:600}
@media (max-width:520px){.tile.hero{grid-column:span 1}.hero .value{font-size:40px}}
"""

# Replaces the page body in place every 5 s (the scroll position is kept), and says so when the server stops
# answering: a page that silently stops updating would look live.
PAGE_JS = """
(function(){var lost=document.getElementById('lost'),last=new Date();
function refresh(){fetch(location.pathname,{cache:'no-store'}).then(function(r){
  if(!r.ok)throw new Error(r.status);return r.text();}).then(function(t){
  var next=new DOMParser().parseFromString(t,'text/html').getElementById('app');
  if(!next)throw new Error('no page');
  document.getElementById('app').innerHTML=next.innerHTML;last=new Date();lost.hidden=true;
 }).catch(function(){lost.textContent='Connection to the ground segment lost. Showing data from '
  +last.toISOString().slice(11,19)+' UTC. Retrying every 5 s.';lost.hidden=false;});}
setInterval(refresh,5000);})();
"""

_STATE_MARK = {"running": ("good", "✓", "Running"), "restarting": ("warning", "!", "Restarting"),
               "exited": ("critical", "✕", "Exited")}


def render_dashboard(st: dict, decisions: list[dict], decisions_error: str | None = None,
                     now: float | None = None) -> str:
    """The status page as HTML. Every value from the DB or the network is escaped: decision text comes from
    Claude and can quote other teams, and the page is public."""
    def e(v) -> str:
        return html.escape("" if v is None else str(v), quote=True)

    def mark(level: str, glyph: str, label: str) -> str:  # status is never colour alone: glyph and label too
        return f'<span class="st {level}"><i aria-hidden="true">{glyph}</i>{e(label)}</span>'

    def tile(label: str, value: str, note: str = "", hero: bool = False) -> str:
        return (f'<div class="tile{" hero" if hero else ""}"><div class="label">{e(label)}</div>'
                f'<div class="value">{e(value)}</div><div class="note">{e(note)}</div></div>')

    who = st.get("whoami") or {}
    stream = st.get("stream") or {}
    trend = st.get("cash_trend") or {}
    problems = health_problems(st)
    healthy = bool(st.get("healthy"))
    clock = time.strftime("%H:%M:%S", time.gmtime(now if now is not None else time.time()))

    who_age = who.get("age_s")
    nev_note = (f"from whoami at tick {who.get('tick')}, {who_age:.0f} s ago" if who_age is not None
                else f"whoami not fetched yet ({who.get('error') or 'starting'})")
    trend_note = (f"ticks {trend.get('from_tick')} to {trend.get('to_tick')}; "
                  f"{_count(trend.get('ticks_with_charge'), 'tick')} with a charge, "
                  f"largest {_usd(trend.get('largest_charge'), True)}"
                  if trend else "needs two recorded pulses")
    tiles = "".join([
        tile("Net economic value (the score)", _usd(st.get("nev")), nev_note, hero=True),
        tile("Cash", _usd(st.get("cash")), f"live from the stream, tick {st.get('last_tick')}"),
        tile("Cash change per tick", _usd(trend.get("usd_per_tick"), True) if trend else "not known", trend_note),
        tile("Debt", _usd(st.get("credit_debt")), "venture credit drawn"),
        tile("Compute revenue to date", _usd(st.get("orbital_compute_revenue_usd")), "orbital compute sector"),
        tile("Beamed power revenue to date", _usd(st.get("beamed_power_revenue_usd")), "beamed energy sector"),
        tile("Off-Earth assets", _usd(who.get("physical_off_earth_assets_value")),
             ("1 assembly" if st.get("assemblies") == 1 else f"{st.get('assemblies', 0)} assemblies")
             + " in the last pulse"),
    ])

    rows = "".join(
        f'<tr><td class="n">{e(d.get("tick") if d.get("tick") is not None else "")}</td>'
        f'<td class="n">{e(str(d.get("created_at") or "")[11:19])}</td><td class="k">{e(d.get("actor"))}</td>'
        f'<td class="k">{e(d.get("kind"))}</td><td class="msg">{e(d.get("message"))}</td></tr>' for d in decisions)
    decisions_html = (f'<div class="card"><table><thead><tr><th>Tick</th><th>Time (UTC)</th><th>Who</th>'
                      f'<th>Kind</th><th>Decision and reasoning</th></tr></thead><tbody>{rows}</tbody></table></div>'
                      if decisions else "" if decisions_error else '<p class="sub">No decisions recorded yet.</p>')
    if decisions_error:  # never show an unreadable log as an empty or a current one
        decisions_html = (f'<p>{mark("warning", "!", "Decision log could not be read just now")}'
                          f' <span class="note">({e(decisions_error)}). '
                          f'{"Showing the last copy." if decisions else "Nothing to show yet."}</span></p>'
                          + decisions_html)

    services = "".join(
        f'<tr><td>{e(name)}</td><td>{mark(*_STATE_MARK.get(s.get("state"), ("warning", "!", str(s.get("state")))))}'
        f'</td><td class="n">{e(s.get("restarts", 0))}</td></tr>'
        + (f'<tr><td colspan="3" class="msg note">Last error: {e(s["last_error"])}</td></tr>'
           if s.get("last_error") else "")
        for name, s in (st.get("services") or {}).items())
    age = stream.get("seconds_since_packet")
    stream_mark = (mark("good", "✓", "Connected") if stream.get("connected")
                   else mark("critical", "✕", "Not connected"))
    packets = ", ".join(f"{k} {v:,}" for k, v in sorted((st.get("packets_by_kind") or {}).items())) or "none yet"
    recorder = (f'<dl><dt>Stream</dt><dd>{stream_mark}</dd>'
                f'<dt>Last packet</dt><dd>{e(f"{age:.1f} s ago" if age is not None else "none yet")}</dd>'
                f'<dt>Position</dt><dd>tick {e(st.get("last_tick"))}, seq {e(st.get("last_seq"))}, '
                f'epoch {e(st.get("stream_epoch"))}</dd>'
                f'<dt>Gaps</dt><dd>{e(st.get("stream_gaps", "not known"))} lost ranges, '
                f'{e(stream.get("reconnects", 0))} reconnects</dd>'
                f'<dt>Recorded</dt><dd>{e(packets)}</dd>'
                f'<dt>Last error</dt><dd>{e(stream.get("last_error") or "none")}</dd></dl>')
    failed = "".join(f'<tr><td class="n">{e(r.get("tick"))}</td><td class="msg">{e(r.get("summary"))}</td></tr>'
                     for r in st.get("recent_failed_receipts") or [])
    directives = ", ".join(f"{k} {v}" for k, v in sorted((st.get("directives_by_status") or {}).items())) or "none"
    flights = "".join(f'<tr><td>{e(f.get("id"))}</td><td>{e(f.get("phase"))}</td><td>{e(f.get("outcome"))}</td>'
                      f'<td class="msg">{e(f.get("diagnostic"))}</td></tr>' for f in st.get("recent_flights") or [])
    actions = (f'<dl><dt>Receipts</dt><dd>{e(st.get("receipts_total", 0))} recorded, '
               f'{e(st.get("receipts_failed", 0))} failed</dd><dt>Directives</dt><dd>{e(directives)}</dd>'
               f'<dt>Launch weather</dt><dd>{e(st.get("home_weather") or "not known")}</dd></dl>'
               + (f'<table><thead><tr><th>Tick</th><th>Failed receipt</th></tr></thead><tbody>{failed}</tbody>'
                  f'</table>' if failed else ""))
    flights_html = (f'<h2>Recent flights</h2><div class="card"><table><thead><tr><th>Flight</th><th>Phase</th>'
                    f'<th>Outcome</th><th>Diagnostic</th></tr></thead><tbody>{flights}</tbody></table></div>'
                    if flights else "")
    problems_html = ('<ul class="problems">' + "".join(f"<li>{e(p)}</li>" for p in problems) + "</ul>"
                     if problems else "")
    badge = mark("good", "✓", "Healthy") if healthy else mark("critical", "✕", "Not healthy")
    title = f"{who.get('name')} ground segment" if who.get("name") else "Ground segment"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title><noscript><meta http-equiv="refresh" content="10"></noscript>
<style>{PAGE_CSS}</style></head>
<body class="viz-root"><div id="lost" class="lost" role="alert" hidden></div>
<main id="app">
<header><div><h1>{e(title)}</h1>
<p class="sub">Space Race, tick {e(st.get("last_tick"))}. Updated {clock} UTC, refreshes every 5 s.
Up {e(_duration(st.get("uptime_s")))}.</p></div><div class="badge">{badge}</div></header>
{problems_html}
<section class="tiles">{tiles}</section>
<h2>Decision log</h2><p class="sub">Newest first: who decided what, and why. Showing {len(decisions)}.</p>
{decisions_html}
<section class="cols"><div><h2>Services</h2><div class="card"><table><thead><tr><th>Service</th><th>State</th>
<th>Restarts</th></tr></thead><tbody>{services}</tbody></table></div></div>
<div><h2>Recorder</h2>{recorder}</div><div><h2>Actions</h2>{actions}</div></section>
{flights_html}
<footer>The same facts as JSON: <a href="/status">/status</a></footer>
</main><script>{PAGE_JS}</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path in ("/status", "/health"):
            self._send(200, "application/json", json.dumps(snapshot()[0], indent=2, default=str).encode())
        elif path in ("", "/dashboard"):
            try:
                body = render_dashboard(*snapshot()).encode()
            except Exception as exc:  # a rendering bug must not take the JSON endpoint or the services down
                self._send(500, "text/plain; charset=utf-8", f"status page error: {exc!r}; see /status".encode())
                return
            self._send(200, "text/html; charset=utf-8", body)
        else:
            self.send_response(404)
            self.end_headers()

    def _send(self, code: int, content_type: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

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
