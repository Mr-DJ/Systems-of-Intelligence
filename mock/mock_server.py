"""Offline mock of the Space Race company plane.

Lets you develop and test the ingestor, control loop and dashboards before the
match server URL exists. One port serves both HTTP and WebSocket, matching the
real deployment shape.

    python -m mock.mock_server          # serves on 127.0.0.1:8787

Handlers implemented: whoami, ws-ticket, stream (HTTP + WS), actions, catalog,
event, health. Everything else returns JSON 404 like the real server.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSMsgType, web

log = logging.getLogger(__name__)


class MockWorld:
    def __init__(
        self,
        *,
        epoch: int = 0,
        prefill: int = 4,
        ring_size: int = 16,
        company_id: str = "co-test",
        tick_ms: int = 20,
    ) -> None:
        self.epoch = epoch
        self.tick = 0
        self.seq = 0
        self.company_id = company_id
        self.tick_ms = tick_ms
        self.ring: deque[dict[str, Any]] = deque(maxlen=ring_size)
        self.actions: list[dict[str, Any]] = []
        self._cond: asyncio.Condition | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        for _ in range(prefill):
            self.step()

    # -- world model ------------------------------------------------------------

    def step(self) -> dict[str, Any]:
        self.tick += 1
        self.seq += 1
        pkt = {
            "seq": self.seq,
            "tick": self.tick,
            "kind": "telemetry_pulse",
            "data": {
                "tick": self.tick,
                "cash": 4_000_000.0 - 1234.0 * self.tick,
                "credit_debt": 0.0,
                "home_spaceport_id": "earth_cape_canaveral",
                "home_weather": {"clearance": "clear", "wind_shear_ms": 4.2},
                "in_transit_count": 0,
                "command_queue_len": 0,
                "assemblies": [],
            },
        }
        self.ring.append(pkt)
        return pkt

    def backlog(self, after_seq: int) -> list[dict[str, Any]]:
        return [p for p in self.ring if int(p["seq"]) > after_seq]

    def hello(self) -> dict[str, Any]:
        return {
            "kind": "hello",
            "company_id": self.company_id,
            "current_tick": self.tick,
            "home_spaceport_id": "earth_cape_canaveral",
            "stream_epoch": self.epoch,
            "latest_seq": self.seq,
            "min_available_seq": self.ring[0]["seq"] if self.ring else 0,
            "retention_window_ticks": 16,
            "buffer_evicted_before_seq": None,
            "buffer_evicted_before_tick": None,
        }

    def restart_epoch(self) -> None:
        """Simulate a server restart: new epoch, seq restarts at 0."""
        self.epoch += 1
        self.seq = 0
        self.ring.clear()
        self.step()

    def whoami(self) -> dict[str, Any]:
        return {
            "company_id": self.company_id,
            "name": "Mock Company",
            "tick": self.tick,
            "cash_usd": 4_000_000.0,
            "net_economic_value": 4_000_000.0,
            "retention_window_ticks": 16,
            "home_spaceport_id": "earth_cape_canaveral",
            "home_spaceport": {
                "id": "earth_cape_canaveral",
                "lat_deg": 28.57,
                "min_azimuth_deg": 35.0,
                "max_azimuth_deg": 120.0,
                "weather": "clear",
            },
            "stream_latest_seq": self.seq,
        }

    # -- live pump --------------------------------------------------------------

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._cond = asyncio.Condition()
        self._closed = False
        self._task = loop.create_task(self._pump())

    async def _pump(self) -> None:
        assert self._cond is not None
        while True:
            await asyncio.sleep(self.tick_ms / 1000.0)
            if self._closed:
                return
            self.step()
            async with self._cond:
                self._cond.notify_all()

    async def wait_after(self, seq: int) -> None:
        assert self._cond is not None
        async with self._cond:
            await self._cond.wait_for(lambda: self.seq > seq or self._closed)

    def close(self) -> None:
        """Called from inside the server loop; wakes any waiting handlers."""
        self._closed = True
        if self._task is not None:
            self._task.cancel()
        if self._cond is not None:
            asyncio.ensure_future(self._notify())

    async def _notify(self) -> None:
        assert self._cond is not None
        async with self._cond:
            self._cond.notify_all()


# -- HTTP / WS application -----------------------------------------------------


def build_app(world: MockWorld) -> web.Application:
    app = web.Application()

    async def whoami(_: web.Request) -> web.Response:
        return web.json_response(world.whoami())

    async def ws_ticket(_: web.Request) -> web.Response:
        return web.json_response(
            {"ok": True, "ticket": "wst-mock", "expires_in_seconds": 60,
             "scope": f"team:{world.company_id}"}
        )

    async def stream(request: web.Request) -> web.Response:
        after = int(request.query.get("after_seq", 0))
        limit = int(request.query.get("limit", 500))
        packets = world.backlog(after)[:limit]
        return web.json_response(
            {
                "company_id": world.company_id,
                "current_tick": world.tick,
                "stream_epoch": world.epoch,
                "retention_window_ticks": 16,
                "min_available_seq": world.ring[0]["seq"] if world.ring else 0,
                "latest_seq": world.seq,
                "has_more": False,
                "packets": packets,
            }
        )

    async def actions(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "bad_json"}, status=400)
        world.actions.append(payload)
        return web.json_response(
            {
                "ok": True,
                "company_id": world.company_id,
                "queued": len(payload.get("actions", [])),
                "deduplicated": False,
            }
        )

    async def catalog(_: web.Request) -> web.Response:
        return web.json_response(
            {
                "earth_spaceports": [
                    {
                        "id": "earth_cape_canaveral",
                        "lat_deg": 28.57,
                        "min_azimuth_deg": 35.0,
                        "max_azimuth_deg": 120.0,
                    }
                ],
                "nodes": [],
            }
        )

    async def event(_: web.Request) -> web.Response:
        return web.json_response(
            {
                "starting_cash": 4_000_000.0,
                "sim_hours_per_tick": 8.64,
                "retention_window_ticks": 16,
                "registration_mode": "passcode",
                "site_password_enabled": False,
            }
        )

    async def health(_: web.Request) -> web.Response:
        return web.json_response(
            {"status": "ok", "tick": world.tick, "tick_ms": world.tick_ms}
        )

    async def ws_stream(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        after = int(request.query.get("after_seq", 0))
        await ws.send_json(world.hello())
        for pkt in world.backlog(after):
            await ws.send_json(pkt)
        last = world.seq
        try:
            while not ws.closed and not world._closed:
                await world.wait_after(last)
                for pkt in world.backlog(last):
                    await ws.send_json(pkt)
                last = world.seq
        finally:
            await ws.close()
        return ws

    app.router.add_get("/v1/company/whoami", whoami)
    app.router.add_post("/v1/company/ws-ticket", ws_ticket)
    app.router.add_get("/v1/company/stream", stream)
    app.router.add_post("/v1/company/actions", actions)
    app.router.add_get("/v1/catalog", catalog)
    app.router.add_get("/v1/event", event)
    app.router.add_get("/v1/health", health)
    app.router.add_get("/ws/company/stream", ws_stream)
    return app


@dataclass
class RunningMock:
    url: str
    port: int
    world: MockWorld
    loop: asyncio.AbstractEventLoop
    _stop: Any = None
    _thread: threading.Thread | None = field(default=None, repr=False)

    def stop(self) -> None:
        if self._stop is not None:
            self.loop.call_soon_threadsafe(self._stop.set)


@contextlib.contextmanager
def running(world: MockWorld | None = None, *, tick_ms: int = 20):
    world = world or MockWorld(tick_ms=tick_ms)
    world.tick_ms = tick_ms
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    state: dict[str, Any] = {}

    async def main() -> None:
        runner = web.AppRunner(build_app(world))
        await runner.setup()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        port = sock.getsockname()[1]
        site = web.SockSite(runner, sock)
        await site.start()
        world.start(loop)
        stop = asyncio.Event()
        state["port"] = port
        state["stop"] = stop
        ready.set()
        try:
            await stop.wait()
        finally:
            world.close()
            await runner.cleanup()

    def runner() -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(main())
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # pragma: no cover - startup failures
            state["error"] = exc
            ready.set()

    thread = threading.Thread(target=runner, name="mock-server", daemon=True)
    thread.start()
    if not ready.wait(10):
        raise RuntimeError("mock server did not start within 10s")
    if "error" in state:
        raise state["error"]

    mock = RunningMock(
        url=f"http://127.0.0.1:{state['port']}",
        port=state["port"],
        world=world,
        loop=loop,
        _stop=state["stop"],
        _thread=thread,
    )
    try:
        yield mock
    finally:
        mock.stop()
        thread.join(timeout=5)
        if not loop.is_running():
            loop.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    with running(tick_ms=1000) as srv:
        log.info("mock Space Race server: %s (Ctrl+C to stop)", srv.url)
        try:
            while True:
                import time

                time.sleep(1)
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
