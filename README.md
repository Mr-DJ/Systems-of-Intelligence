# Systems of Intelligence — Space Race Ground Segment

Team-owned ground segment for the Space Race v18.4 sim (company `Kevin Swarm`, home pad Andoya 69.3°N).

```
server WSS /ws/company/stream ──► ground/ingestor.py ──► data/ground.db (SQLite, WAL)
                                                            │
ground/physics/twin.py (local RK4) ◄── validates ── ground/flight/*.py (onboard VM step())
                                                            │
ground/daemon.py (1 s control loop) ── reads DB ── POST /v1/company/actions (idempotency keys)
        └── logs/mission.log  (plain-English decisions, receipts, flights — for the judges)
```

| Module | Role |
|---|---|
| `ground/client.py` | REST client: bearer auth, gzip, retry/backoff on 429/5xx, never retries metered HITL |
| `ground/db.py` | SQLite schema: `packets` (PK epoch+seq), `cursor`, `stream_gaps`, `receipts`, `flights`, `pulses`, `hitl_runs`, `kv` |
| `ground/ingestor.py` | ws-ticket → WS replay from cursor, hello epoch reset / eviction gaps, `stream_lagged` HTTP backfill, reconnect backoff |
| `ground/physics/twin.py` | 0.5 s polar RK4 ascent twin from `/docs/physics`; runs the real VM `step()` source |
| `ground/flight/ascent_v1.py` | Starter Lifter ascent guidance (gravity turn + closed-loop S2 + explicit SECO) |
| `ground/hitl.py` | One-shot $2k HITL qualification run, logged to DB |
| `ground/daemon.py` | Mission state machine: software → buy prop → refuel → weather GO → launch → orbit |

## Run
```bash
python3 -m venv .venv && .venv/bin/pip install websockets requests
echo 'SPACERACE_API_TOKEN=sr-...' > .env      # gitignored
.venv/bin/python ground/daemon.py             # logs in logs/mission.log
```

## Validation
Local twin and the paid HITL stand agree: `ascent_v1` from Andoya at az −20° → 199×205 km orbit, T+538 s, max-Q 26.6 kPa, 5.2 g, 18.6 t S2 propellant left.

## Operating rules
- **Exactly one daemon per company token.** `ground/daemon.py` takes `data/daemon.lock` and refuses a second instance on the same machine. Teammates must NOT start another daemon (or any script that POSTs actions) with the same `sr-...` token from another machine: it would double-submit orders and steal action receipts. Contribute via proposals (`source = "agent:<role>"`) into the DB instead; the governor gates everything.
- Strategist agent: `ground/agents/strategist.py` (Claude via `anthropic.Anthropic()`, uses `ant auth login` profile or `ANTHROPIC_API_KEY`).
