# Space Race ground segment (Systems of Intelligence hackathon, 12 Dec 2026)

We run a space company inside a shared live simulation ("Space Race"). Our code records the game's stream, flies rockets with onboard Python, and issues actions. Score is **NEV** (net economic value) on the leaderboard. Build stops at 3:00 PM; the system must keep running unattended through the 4:30 PM finals.

## Who you are working for

Read `CLAUDE.local.md` (gitignored, one per person). It says which role this teammate has. **Only edit the files that role owns** (table below). If a change is needed in someone else's files, tell the user who to ask; don't edit them.

| Role | Task file | Owns |
|---|---|---|
| Dev 1: Infra & data | `tasks/dev1-infra.md` | `ground_segment/ingestor.py`, `schema.sql`, `supervisor.py`, `Dockerfile`, `docker-compose.yml`, `scripts/azure/*`, `scripts/*.sh` |
| Dev 2: Flight software | `tasks/dev2-flight.md` | `flight_sw/*`, `tools/sim_ascent.py`, `tools/lint_vm.py`, new `tools/sim_*.py` |
| Dev 3: Control loop | `tasks/dev3-control.md` | `ground_segment/client.py`, `dispatcher.py`, `daemon.py`, `missions.py` |
| Dev 4: Strategy & astro | `tasks/dev4-strategy.md` | `ground_segment/astro.py`, `lambert.py`, `strategist.py`, `market.py` |
| Evaluator | `tasks/evaluator.md` | `evals/*`; reviews every PR |

Shared, edit with care and say so in the PR: `TEAM_PLAN.md`, `CLAUDE.md`, `requirements.txt`, `.gitignore`.

## Where the truth is

1. `spacerace-docs/` — the official specs downloaded from the match server (`SKILL.md`, `PROTOCOL_ICD.md`, `ACTIONS_REF.md`, `PHYSICS_SPEC.md`, `FLIGHT_VM_SPEC.md`, `openapi.json`, `schema.json`, `catalog.json`). Created by `scripts/connect_spacerace.sh`. **These win over everything else.**
2. `SPACE_RACE_NOTES.md` — condensed notes of every page on the event site, including known doc inconsistencies (§12).
3. The `spacerace` MCP server (once connected): `read_docs`, `get_catalog`, `get_company_whoami`, `poll_company_stream`. Use it for lookups only, never to run the live game.

## Hard rules (money and safety)

- **Never call paid endpoints without the user's explicit OK in this session:** `POST /v1/company/test-stand/flight` ($2,000), `/test-stand/autonomy` ($750), `POST /v1/register`, any real `launch_transit`, `build_*`, `spot_trade` buys, `draw_credit`. Never retry them automatically.
- **Never poll `/v1/company/state` or `/v1/company/telemetry?compact=0`.** Extra full snapshots cost $2.5k–$25k each. Read `telemetry_pulse` from the stream (our DB) instead; `whoami` is free.
- Every `POST /v1/company/actions` carries a **deterministic** `idempotency_key` (`mission:step:tick`, no timestamps or random values). HTTP 200 only means queued; success comes from the `action_receipt` packet.
- Action payloads must match `spacerace-docs/schema.json` exactly; an unknown field rejects the whole batch.
- Secrets live only in `.env`. Never print tokens, never put them in code, commits, logs or command arguments.
- The live system reads and writes through SQLite (`DB_PATH`, tables in `ground_segment/schema.sql`). Keep slow work (network, Claude calls) out of the 1-second daemon loop.

## Onboard flight code (`flight_sw/`)

Python subset: `import math` only; no `is`/`is not` (use `== None`), no `try`, `lambda`, `class`, `with`, comprehensions, `//=` `%=` `**=`; ≤ 24,576 bytes; `clamp(x, lo, hi)` is a builtin. No auto engine cutoff: ascent must return `throttle: 0.0` inside a valid orbit (peri ≥ 145 km, e < 0.22). Landing phases must set `pitch_deg` explicitly (missing = +90°, straight up).

Before any flight code is proposed for the paid stand:
```bash
.venv/bin/python tools/lint_vm.py flight_sw/<file>.py step
.venv/bin/python tools/sim_ascent.py flight_sw/<file>.py --seeds 50
```

## Commands

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # setup
cp .env.example .env                                                   # then fill in
bash scripts/connect_spacerace.sh                                      # after 10:30: health, MCP, specs
.venv/bin/python -m ground_segment.supervisor                         # run everything locally, /status on :8080
.venv/bin/python -m pytest evals -q                                    # eval suite (must pass before merging)
bash scripts/azure/deploy.sh                                           # push current code to the Azure VM
```

## Agent model (Claude API calls from our code)

Default model for agents (strategist and any other Claude call): **`claude-fable-5-2`**. The organizer gives free credits for it. Override with `AGENT_MODEL` only if told to.

- Leave out the `thinking` parameter (or send `{"type": "adaptive"}`). `budget_tokens`, disabled thinking, `temperature`/`top_p`/`top_k` and forced `tool_choice` `any`/`tool` all return 400. Use `tool_choice` `auto`.
- Control depth with `output_config={"effort": "high"}`. Use `xhigh` only where it measurably helps.
- Always check `stop_reason` before reading `content`. Handle `"refusal"`, and turn on server-side fallbacks: `client.beta.messages...(betas=["server-side-fallback-2026-07-01"], fallbacks="default")`.
- Auth: `ant auth login` (zero-arg `anthropic.Anthropic()` picks it up) or `ANTHROPIC_API_KEY` in `.env`. Never commit keys.
- LLM calls never run inside the 1 s daemon tick. The strategist proposes; plain code approves and executes.

## Git workflow

- Branch per task: `dev2/booster-landing`, `eval/ingestor-replay`. Never commit to `main` directly.
- Small commits; open a PR; the Evaluator approves before merge. Use `/pr` to write the PR body and `/code-review` before asking for review.
- Pull often (`git pull --rebase origin main`); teammates are pushing all day.
- Code freeze at 2:45 PM: only fixes after that.

## Useful skills (mattpocock-skills plugin)

`/grill-with-docs` before non-trivial changes · `/tdd` for flight code, dispatcher, missions · `/diagnosing-bugs` for failures · `/code-review` before a PR · `/pr` for PR bodies.
