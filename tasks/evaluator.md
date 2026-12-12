# Evaluator: code quality, safety, "is there a better way?"

**You own:** `evals/*` (new). You review every PR; you don't write features.
**Full PR checklist:** `TEAM_PLAN.md` → "Evaluator" section. Run `/code-review` first, then the checklist by hand.

## Checklist

- [ ] **10:30 Set up `evals/`.** `evals/__init__.py`, a `conftest.py` with an in-memory SQLite fixture built from `ground_segment/schema.sql`. Add `pytest` to `requirements.txt` (shared file: mention it in the PR).
- [ ] **10:45 `evals/test_lint.py`.** Every `flight_sw/*.py` passes `tools/lint_vm.py`; plus negative cases (a file with `try`, `lambda`, `import os` must fail).
- [ ] **11:00 `evals/test_flight_sweeps.py`.** Each flight script, 50 seeds at our spaceport and azimuth (from the Decisions log) → ≥ 98% orbit. Mark it slow if it takes long.
- [ ] **11:30 `evals/test_ingestor_replay.py`.** Feed fake packets into `persist_packet`: duplicates, out-of-order, `stream_lagged`, an epoch reset → no duplicates, cursor correct, gaps logged.
- [ ] **12:00 `evals/test_dispatcher.py`.** Same mission step twice → same key; every action type built by Dev 3 validates against `spacerace-docs/schema.json`; unknown field → rejected locally.
- [ ] **12:30 `evals/test_missions.py`.** Replay a stream with a crash, a weather scrub and a restart → missions end in the right state with no double purchase.
- [ ] **1:30 `evals/cost_audit.py`.** Reads the DB, totals spend by category (fuel, stands, snapshot fees, builds), flags anything unexpected (any snapshot fee is a bug).
- [ ] **2:00 → 4:30 Live watch.** Every 15 min: stream gaps, unmatched receipts, cash trend, leaderboard. Post a one-line report in the team chat.
- [ ] **2:45 Code freeze.** Run `.venv/bin/python -m pytest evals -q`; only fixes merge after this.

## Hand-offs

- **From Dev 1:** a copy of a recorded DB by 12:00 for replay tests.
- **From Dev 3:** pure functions to test (batch building, next mission state).
- **To everyone:** PR reviews within 10 minutes; a "go" or "no" on every paid action.

## Kickoff prompt (paste into Claude Code)

```text
I am the Evaluator on the Space Race team. Read CLAUDE.md, CLAUDE.local.md, tasks/evaluator.md, the Evaluator section of TEAM_PLAN.md and SPACE_RACE_NOTES.md.
Set up evals/ with pytest and an in-memory SQLite fixture from ground_segment/schema.sql, then write evals/test_lint.py and evals/test_ingestor_replay.py against the code already in the repo. Only edit files under evals/ (and requirements.txt to add pytest).
When I give you a PR number, run /code-review on it, then check it against the TEAM_PLAN checklist and suggest a cheaper or simpler approach where there is one, with evidence.
```
