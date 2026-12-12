# Dev 3: Control loop (1-second daemon)

**You own:** `ground_segment/client.py`, `ground_segment/dispatcher.py`, `ground_segment/daemon.py`, `ground_segment/missions.py`. All are new; nothing written yet.
**The supervisor already expects:** `ground_segment/daemon.py` exposing `run()` (blocking; the supervisor restarts it on crash).

## Checklist

- [ ] **10:30 `client.py`.** httpx client: base URL and Bearer token from `.env` (never logged), gzip, timeouts. Retries **only** for free reads (`whoami`, stream backfill) and for `POST /v1/company/actions` with the same idempotency key. No retries for anything else.
- [ ] **11:00 `dispatcher.py`.** Build action batches that match `spacerace-docs/schema.json` exactly; reject unknown fields locally before sending. Key = `mission:step:tick`, deterministic. At most 64 actions per batch. Write every sent batch to the DB (ask Dev 1 for an `actions_sent` table).
- [ ] **11:30 Receipts.** Match each sent action to its `action_receipt` packet in `stream_packets`. No receipt after N ticks → log an alert. HTTP 200 means queued, nothing more.
- [ ] **12:00 First-orbit mission**, in code, not by hand: buy fuel → refuel → upload and bind Dev 2's script → wait for weather `clear` → `launch` with Dev 4's azimuth. Each paid step needs the team's "go" the first time.
- [ ] **12:30 `missions.py` state machine.** `PLANNED → FUELED → AWAITING_WEATHER → LAUNCHED → IN_TRANSIT → ARRIVED → DEPLOYED`, advanced only by stream packets. State in the DB so a restart resumes without double-buying.
- [ ] **1:30 Directives.** Read Dev 4's `directives` table each tick and turn them into missions. Never call Claude from the daemon tick.
- [ ] **2:00 Autopilot guards.** Cash floor, no launch on `scrub`, never auto-retry test stands, reuse recovered boosters. Run unattended for 15 min.

## Hand-offs

- **From Dev 1:** DB tables (`actions_sent`, `missions`), the token.
- **From Dev 2:** the qualified flight script names and payload limits.
- **From Dev 4:** azimuth, target shell, `tof_hours`, and the `directives` table format.
- **To the Evaluator:** `evals/test_dispatcher.py` and `evals/test_missions.py` test your code; keep functions pure enough to test (build batch / next state without network).

## Kickoff prompt (paste into Claude Code)

```text
I am Dev 3 (control loop) on the Space Race team. Read CLAUDE.md, CLAUDE.local.md, tasks/dev3-control.md and SPACE_RACE_NOTES.md.
If spacerace-docs/ exists, read ACTIONS_REF.md, schema.json and the actions part of openapi.json first, and summarise the action types, required fields and receipt format before writing code.
Build client.py and dispatcher.py with /tdd: deterministic idempotency keys, schema validation, no retries on paid calls. Keep network and Claude calls out of the 1-second daemon tick.
Never call paid endpoints yourself; I run the first paid action by hand after the team agrees.
```
