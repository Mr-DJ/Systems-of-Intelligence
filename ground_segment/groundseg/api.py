"""HTTP client for the Space Race company plane, implementing the ICD retry rules:

* GETs and POST /v1/company/ws-ticket are retried on 429/502/503/504/reset with 0.35/0.8/1.6 s backoff.
* POST /v1/company/actions is retried ONLY when a deterministic idempotency_key is supplied.
* /v1/register and metered test-stand POSTs are never retried automatically.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .config import Config

log = logging.getLogger("groundseg.api")

RETRY_STATUSES = {429, 502, 503, 504}
BACKOFF = (0.35, 0.8, 1.6)


class ApiError(RuntimeError):
    def __init__(self, status: int, body: Any, path: str):
        super().__init__(f"{path} -> HTTP {status}: {body}")
        self.status = status
        self.body = body
        self.path = path


class SpaceRaceClient:
    def __init__(self, cfg: Config, timeout: float = 20.0):
        self.cfg = cfg
        headers = {"Accept-Encoding": "gzip", "X-Spacerace-Source": cfg.source_tag}
        if cfg.token:
            headers["Authorization"] = f"Bearer {cfg.token}"
        self._http = httpx.AsyncClient(base_url=cfg.base_url, headers=headers, timeout=timeout)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "SpaceRaceClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ core
    async def _request(self, method: str, path: str, *, retry: bool, **kw) -> Any:
        attempts = len(BACKOFF) + 1 if retry else 1
        last_exc: Exception | None = None
        for i in range(attempts):
            try:
                r = await self._http.request(method, path, **kw)
            except (httpx.TransportError,) as e:  # connection reset, timeouts
                last_exc = e
                if i + 1 < attempts:
                    await asyncio.sleep(BACKOFF[i])
                    continue
                raise
            if r.status_code in RETRY_STATUSES and i + 1 < attempts:
                delay = BACKOFF[i]
                if r.status_code == 429:
                    try:
                        delay = max(delay, float(r.json().get("retry_after_seconds", delay)))
                    except Exception:
                        pass
                log.warning("%s %s -> %s, retrying in %.2fs", method, path, r.status_code, delay)
                await asyncio.sleep(delay)
                continue
            try:
                body = r.json()
            except ValueError:
                body = r.text
            if r.status_code >= 400:
                raise ApiError(r.status_code, body, path)
            return body
        raise last_exc or RuntimeError("unreachable")

    async def get(self, path: str, **params) -> Any:
        return await self._request("GET", path, retry=True, params={k: v for k, v in params.items() if v is not None})

    # ---------------------------------------------------------------- public
    async def health(self) -> dict:
        return await self.get("/v1/health")

    async def event(self) -> dict:
        return await self.get("/v1/event")

    async def catalog(self) -> dict:
        return await self.get("/v1/catalog")

    async def macro(self) -> dict:
        return await self.get("/v1/market/macro")

    async def orderbook(self, node_id: str | None = None, commodity: str | None = None) -> dict:
        return await self.get("/v1/market/orderbook", node_id=node_id, commodity=commodity)

    async def rfps(self) -> dict:
        return await self.get("/v1/rfps")

    async def leaderboard(self) -> dict:
        return await self.get("/v1/leaderboard")

    # --------------------------------------------------------------- company
    async def whoami(self) -> dict:
        return await self.get("/v1/company/whoami")

    async def ws_ticket(self) -> dict:
        return await self._request("POST", "/v1/company/ws-ticket", retry=True)

    async def stream_page(self, after_seq: int, limit: int = 1000) -> dict:
        return await self.get("/v1/company/stream", after_seq=after_seq, limit=limit)

    async def events(self, since_tick: int) -> dict:
        return await self.get("/v1/company/events", since_tick=since_tick)

    async def telemetry(self, compact: bool = True) -> dict:
        """METERED beyond the free quota (compact: 2 free / 16 ticks; full: 1 free / 32 ticks).
        Callers must budget this; the daemon only uses it for cold recovery."""
        return await self.get("/v1/company/telemetry", compact=None if compact else 0)

    async def p2p_contracts(self) -> dict:
        return await self.get("/v1/p2p/contracts")

    async def actions(self, actions: list[dict], idempotency_key: str | None) -> dict:
        if not 1 <= len(actions) <= 64:
            raise ValueError("1..64 actions per batch")
        body: dict[str, Any] = {"actions": actions}
        if idempotency_key:
            body["idempotency_key"] = idempotency_key
        # Retry is only safe with a deterministic idempotency key.
        return await self._request("POST", "/v1/company/actions", retry=bool(idempotency_key), json=body)

    async def test_stand_flight(self, body: dict) -> dict:
        """$2,000 per completed run. Never retried automatically."""
        return await self._request("POST", "/v1/company/test-stand/flight", retry=False, json=body, timeout=120)

    async def test_stand_autonomy(self, body: dict) -> dict:
        """$750 per completed run. Never retried automatically."""
        return await self._request("POST", "/v1/company/test-stand/autonomy", retry=False, json=body, timeout=120)
