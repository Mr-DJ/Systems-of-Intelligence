"""Typed-ish HTTP client for the Space Race company plane (retries per /docs/protocol)."""
from __future__ import annotations

import os
import time
from pathlib import Path

import requests

BASE = os.environ.get("SPACERACE_BASE", "https://space-race.durableintel.com")


def load_env(path: str | None = None) -> None:
    p = Path(path or Path(__file__).resolve().parent.parent / ".env")
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body


class Client:
    def __init__(self, token: str | None = None, base: str = BASE):
        load_env()
        self.token = token or os.environ["SPACERACE_API_TOKEN"]
        self.base = base.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({
            "Authorization": f"Bearer {self.token}",
            "Accept-Encoding": "gzip",
            "X-Spacerace-Source": "daemon",
        })

    def _req(self, method, path, *, retry=True, **kw):
        delays = [0.35, 0.8, 1.6, 3.0]
        for i in range(len(delays) + 1):
            try:
                r = self.s.request(method, self.base + path, timeout=30, **kw)
            except (requests.ConnectionError, requests.Timeout):
                if not retry or i == len(delays):
                    raise
                time.sleep(delays[i])
                continue
            if r.status_code in (429, 502, 503, 504) and retry and i < len(delays):
                time.sleep(max(delays[i], float(r.headers.get("Retry-After", 0) or 0)))
                continue
            try:
                body = r.json()
            except ValueError:
                body = r.text
            if r.status_code >= 400:
                raise ApiError(r.status_code, body)
            return body

    # ---- free endpoints ----
    def whoami(self):
        return self._req("GET", "/v1/company/whoami")

    def health(self):
        return self._req("GET", "/v1/health")

    def catalog(self):
        return self._req("GET", "/v1/catalog")

    def ws_ticket(self):
        return self._req("POST", "/v1/company/ws-ticket")["ticket"]

    def stream(self, after_seq: int, limit: int = 1000):
        return self._req("GET", f"/v1/company/stream?after_seq={after_seq}&limit={limit}")

    def leaderboard(self):
        return self._req("GET", "/v1/leaderboard")

    # ---- metered: cold recovery only (2 compact / 16 ticks free) ----
    def telemetry_compact(self):
        return self._req("GET", "/v1/company/telemetry")

    # ---- actions: always idempotent ----
    def actions(self, actions: list, idempotency_key: str):
        assert 1 <= len(actions) <= 64
        return self._req("POST", "/v1/company/actions",
                         json={"actions": actions, "idempotency_key": idempotency_key})

    # ---- metered HITL stand: NEVER auto-retry ----
    def test_flight(self, body: dict):
        return self._req("POST", "/v1/company/test-stand/flight", retry=False, json=body)
