# Dev 1: Infra & data

**You own:** `ground_segment/ingestor.py`, `ground_segment/schema.sql`, `ground_segment/supervisor.py`, `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `scripts/azure/*`, `scripts/*.sh`.
**Already written:** `ingestor.py` (WS recorder with backfill, gaps, epoch reset), `schema.sql`, `supervisor.py` (`/status` on :8080), all of `scripts/azure/`, `connect_spacerace.sh`, `register_team.sh`.

## Checklist

- [ ] **10:30 Register (once).** `bash scripts/register_team.sh "Team Name" "Name1,Name2,Name3,Name4,Name5"`, with the passcode from Discord. Never run it twice. Send the token to each teammate privately (DM, not the channel).
- [ ] **10:35 Connect.** `bash scripts/connect_spacerace.sh` → health OK, `whoami` OK, `spacerace-docs/` downloaded, spacerace MCP added. Post the home spaceport (lat, elevation, azimuth corridor) in the team chat and in the TEAM_PLAN Decisions log.
- [ ] **10:45 Record.** `.venv/bin/python -m ground_segment.supervisor`. Check: `sqlite3 data/ground_segment.db "select kind, count(*) from stream_packets group by kind"` grows each tick.
- [ ] **11:00 Check the recorder against `spacerace-docs/PROTOCOL_ICD.md`.** Packet field names, `hello` frame, `stream_lagged`, backfill paging. Fix any mismatch with the guesses in `ingestor.py`.
- [ ] **11:30 Hardening.** Kill wifi for 10 s → resumes from the cursor; any eviction is in `stream_gaps`. Restart the process → no duplicates.
- [ ] **12:00 Tables for others.** Add what Dev 3 and Dev 4 ask for (likely `actions_sent`, `missions`, `directives`, `decisions`). You own the schema; they request.
- [ ] **12:30 Supervisor.** When `daemon.py` / `strategist.py` land, check `/status` shows `healthy: true` with all three running.
- [ ] **1:30 Azure.** `az login` → `bash scripts/azure/create_vm.sh` → `bash scripts/azure/deploy.sh` → open `http://<vm-ip>:8080/status`. Stop the local supervisor once the VM is recording (only one recorder should send actions).
- [ ] **2:30 Demo.** `bash scripts/azure/logs.sh` ready; `/status` on a screen for judges.
- [ ] **After the event.** `bash scripts/azure/destroy_vm.sh`.

## Hand-offs

- **To everyone:** the token (privately), the spaceport, the DB schema.
- **To Dev 3:** the table for sent actions and how receipts appear in `stream_packets` (kind `action_receipt`).
- **To the Evaluator:** a recorded DB file (`data/ground_segment.db` copy) for replay tests by 12:00.

## Kickoff prompt (paste into Claude Code)

```text
I am Dev 1 (infra & data) on the Space Race team. Read CLAUDE.md, CLAUDE.local.md, tasks/dev1-infra.md and SPACE_RACE_NOTES.md.
If spacerace-docs/ exists, read PROTOCOL_ICD.md and compare it with ground_segment/ingestor.py and schema.sql; list every mismatch before changing anything.
Then help me work through the checklist in tasks/dev1-infra.md in order. Only edit files Dev 1 owns.
Never print or log the API token, and never call paid endpoints or /v1/company/state.
```
