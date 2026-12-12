"""Live cash watcher (free): reads cash from telemetry_pulse on the free stream and flags any drain.

Run: .venv/bin/python -m evals.cash_watch            # check every 20 s
     .venv/bin/python -m evals.cash_watch --once     # one reading, for scripts

Uses only GET /v1/company/stream ($0). Never calls /v1/company/state or telemetry.
Unexplained per-tick charges are almost always extra state/telemetry snapshots
(console tabs, scripts or a Claude session polling them); find and stop the poller.
"""
import argparse
import os
import time

import httpx

from ground_segment.ingestor import load_env

ALERT_PER_TICK = 50.0  # $/tick of unexplained loss worth shouting about


def read_cash(client: httpx.Client, api: str) -> dict[int, float]:
    r = client.get(f"{api}/v1/company/stream", params={"after_seq": 0, "limit": 1000})
    r.raise_for_status()
    return {p["tick"]: p["data"]["cash"] for p in r.json()["packets"] if p["kind"] == "telemetry_pulse"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--every", type=float, default=20.0, help="seconds between checks")
    args = ap.parse_args()
    load_env()
    api = os.environ["SPACERACE_API_URL"].rstrip("/")
    headers = {"Authorization": f"Bearer {os.environ['SPACERACE_API_TOKEN']}"}
    seen: dict[int, float] = {}
    with httpx.Client(headers=headers, timeout=15.0) as client:
        while True:
            seen.update(read_cash(client, api))
            ticks = sorted(seen)[-200:]
            seen = {t: seen[t] for t in ticks}
            if len(ticks) >= 2:
                span = ticks[-1] - ticks[0]
                rate = (seen[ticks[-1]] - seen[ticks[0]]) / span
                charged = sum(1 for a, b in zip(ticks, ticks[1:]) if seen[b] < seen[a])
                flag = "  <-- DRAIN: look for something polling state/telemetry" if rate < -ALERT_PER_TICK else ""
                print(f"tick {ticks[-1]}  cash ${seen[ticks[-1]]:,.0f}  {rate:+,.1f} $/tick over {span} ticks "
                      f"({charged} charges){flag}", flush=True)
            if args.once:
                return
            time.sleep(args.every)


if __name__ == "__main__":
    main()
