# AGENTS.md

Instructions for coding agents working in this repository.

## Start here

- `TEAM_PLAN.md` — roles, file ownership, hour-by-hour plan, evaluator checklist.
- `SPACE_RACE_NOTES.md` — condensed hackathon brief and server boundaries.
- `GROUND.md` — ground-segment layout and offline tooling.
- `spacerace-docs/` — ICDs/cookbooks downloaded by `scripts/connect_spacerace.sh`
  (local-only mirror; the live match server is authoritative).

## Agent skills

### Issue tracker

Local markdown under `.agents/issues/`. See `.agents/issue-tracker.md`.

### Triage labels

Default five canonical labels. See `.agents/triage-labels.md`.

### Domain docs

Single-context: root `GLOSSARY.md`, ADRs in `docs/adr/`. See `.agents/domain.md`.

Matt Pocock's skills are installed under `.agents/skills/` (see
`skills-lock.json`). They are documented but **not yet exercised**; do not
invoke them unless the team explicitly asks.

## Ground rules

- Never commit `.env`, tokens, credentials, or local `*.db` files.
- Paid actions (test stands, launches, `draw_credit`) need a second person to
  approve.
- Use deterministic idempotency keys. HTTP 200 on `/v1/company/actions` means
  queued, not executed; confirm via `action_receipt` packets.
- Respect file ownership in `TEAM_PLAN.md`; raise a PR comment instead of
  editing another dev's files.
