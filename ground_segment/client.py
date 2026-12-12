"""HTTP client for the control loop. Retry rules from PROTOCOL_ICD §2:

* free GETs (`whoami`, `listings`) and `POST /v1/company/actions` WITH an idempotency key are retried on
  429/502/503/504 and connection errors, backing off 0.35 s, 0.8 s, 1.6 s;
* nothing else is retried, and this client has no method for test stands, register or state snapshots.

The token comes from the environment (.env) and is never logged or returned.
"""
from __future__ import annotations

import asyncio
import os

import httpx

RETRY_STATUSES = frozenset({429, 502, 503, 504})
BACKOFF_S = (0.35, 0.8, 1.6)


class Client:
    def __init__(self, base_url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout_s: float = 10.0, backoff_s: tuple[float, ...] = BACKOFF_S):
        if not base_url or not token:
            raise ValueError("SPACERACE_API_URL and SPACERACE_API_TOKEN must be set (see .env.example)")
        self._backoff = backoff_s
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout_s, transport=transport,
            headers={"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip", "X-Spacerace-Source": "daemon"},
        )

    @classmethod
    def from_env(cls, **kw) -> "Client":
        return cls(os.environ.get("SPACERACE_API_URL", ""), os.environ.get("SPACERACE_API_TOKEN", ""), **kw)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send(self, method: str, path: str, **kw) -> tuple[int, object]:
        """Returns (status, body). Raises httpx.TransportError once the retries are used up."""
        for attempt in range(len(self._backoff) + 1):
            last = attempt == len(self._backoff)
            try:
                resp = await self._http.request(method, path, **kw)
            except httpx.TransportError:
                if last:
                    raise
                await asyncio.sleep(self._backoff[attempt])
                continue
            if resp.status_code in RETRY_STATUSES and not last:
                await asyncio.sleep(self._backoff[attempt])
                continue
            try:
                return resp.status_code, resp.json()
            except ValueError:
                return resp.status_code, resp.text[:500]
        raise AssertionError("unreachable")

    async def whoami(self) -> tuple[int, object]:
        return await self._send("GET", "/v1/company/whoami")

    async def listings(self) -> tuple[int, object]:
        """The public P2P service board (free GET, PROTOCOL_ICD §3)."""
        return await self._send("GET", "/v1/p2p/listings")

    async def post_actions(self, key: str, actions: list[dict]) -> tuple[int, object]:
        """Queue a batch. 200 means queued, not executed: the result is the `action_receipt` packet."""
        if not key:
            raise ValueError("refusing to post actions without an idempotency key")
        return await self._send("POST", "/v1/company/actions", json={"actions": actions, "idempotency_key": key})
