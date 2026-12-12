"""The supervisor stops cleanly on SIGTERM (what `docker stop` and every redeploy send).
Run: .venv/bin/python -m pytest tests/dev1 -q"""
import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ground_segment import supervisor  # noqa: E402


def service(log: list, name: str):
    async def run():
        try:
            await asyncio.sleep(3600)
        finally:
            log.append(f"{name} cleaned up")
    return run


def test_stop_cancels_services_and_lets_their_cleanup_run():
    async def scenario():
        log, stop = [], asyncio.Event()
        tasks = [asyncio.create_task(supervisor.keep_running(n, service(log, n))) for n in ("a", "b")]
        asyncio.get_running_loop().call_later(0.05, stop.set)
        await supervisor.run_until_stopped(tasks, stop, grace_s=2.0)
        return log, tasks
    log, tasks = asyncio.run(scenario())
    assert sorted(log) == ["a cleaned up", "b cleaned up"]
    assert all(t.cancelled() for t in tasks)


def test_a_task_that_ends_early_does_not_stop_the_others():
    """poll_whoami returns at once when polling is off; that must not end the supervisor."""
    async def scenario():
        log, stop = [], asyncio.Event()

        async def ends_at_once():
            log.append("early task ended")
        tasks = [asyncio.create_task(ends_at_once()),
                 asyncio.create_task(supervisor.keep_running("a", service(log, "a")))]
        runner = asyncio.create_task(supervisor.run_until_stopped(tasks, stop, grace_s=2.0))
        await asyncio.sleep(0.1)
        still_running = not runner.done() and not tasks[1].done()
        stop.set()
        await runner
        return log, still_running
    log, still_running = asyncio.run(scenario())
    assert still_running
    assert log == ["early task ended", "a cleaned up"]


def test_without_a_stop_it_returns_when_every_task_has_ended():
    async def scenario():
        async def quick():
            await asyncio.sleep(0.01)
        await asyncio.wait_for(supervisor.run_until_stopped(
            [asyncio.create_task(quick()), asyncio.create_task(quick())], asyncio.Event()), timeout=2.0)
    asyncio.run(scenario())


def test_without_a_stop_a_task_error_is_raised_as_before():
    async def scenario():
        async def boom():
            raise RuntimeError("not caught by keep_running because it is not wrapped in it")

        async def forever():
            await asyncio.sleep(3600)
        other = asyncio.create_task(forever())
        try:
            await supervisor.run_until_stopped([asyncio.create_task(boom()), other], asyncio.Event())
        finally:
            other.cancel()
    with pytest.raises(RuntimeError):
        asyncio.run(scenario())


def test_a_service_that_will_not_stop_is_reported_after_the_grace_period(capsys):
    async def scenario():
        async def stubborn():
            while True:
                try:
                    await asyncio.sleep(3600)
                except asyncio.CancelledError:
                    await asyncio.sleep(0.5)  # ignores the first cancel for longer than the grace period
                    raise
        stop = asyncio.Event()
        task = asyncio.create_task(stubborn())
        await asyncio.sleep(0)
        stop.set()
        started = time.monotonic()
        await supervisor.run_until_stopped([task], stop, grace_s=0.1)
        elapsed = time.monotonic() - started
        await asyncio.gather(task, return_exceptions=True)
        return elapsed
    elapsed = asyncio.run(scenario())
    assert elapsed < 0.4
    assert '"services_still_running": 1' in capsys.readouterr().out


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(sys.platform == "win32", reason="the supervisor is POSIX-only (fcntl lock, signals)")
def test_real_process_exits_zero_soon_after_sigterm(tmp_path):
    """Starts the real supervisor against a closed local port (no game server, no Claude, nothing sent),
    sends SIGTERM and expects a clean exit well inside Docker's 10 s grace period."""
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "SPACERACE_", "STRATEGIST_"))}
    env.update(DB_PATH=str(tmp_path / "ground_segment.db"), STATUS_PORT=str(port), WHOAMI_POLL_S="0",
               SPACERACE_API_URL="http://127.0.0.1:9", SPACERACE_API_TOKEN="test-token-not-real",
               CONTROL_ARMED="0", XDG_CONFIG_HOME=str(tmp_path / "no-config"), PYTHONUNBUFFERED="1")
    proc = subprocess.Popen([sys.executable, "-m", "ground_segment.supervisor"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=1).read()
                break
            except OSError:
                assert proc.poll() is None, f"supervisor exited early:\n{proc.stdout.read()}"
                assert time.monotonic() < deadline, "status server never came up"
                time.sleep(0.2)
        time.sleep(1.0)  # let the services reach their loops
        sent = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=9)
        took = time.monotonic() - sent
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0, out
    assert took < 5.0, f"took {took:.1f}s\n{out}"
    assert '"event": "stopping"' in out and '"services_still_running": 0' in out, out
