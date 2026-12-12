# Individual tasks: how each person starts

1. Pull `main`, then set up once:
   ```bash
   python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
   cp .env.example .env          # Dev 1 sends the token privately; paste it in
   cp CLAUDE.local.md.example CLAUDE.local.md   # then put your role in it
   ```
2. Open the repo in Claude Code. Accept the project MCP servers (microsoft-learn, azure-mcp) and the `mattpocock-skills` plugin when asked.
3. Once Dev 1 has run `scripts/connect_spacerace.sh` on their machine, run it on yours too. It downloads `spacerace-docs/` and adds the `spacerace` MCP server for you.
4. Open your task file and paste its **Kickoff prompt** into Claude Code.

| Role | Task file | Name |
|---|---|---|
| Dev 1: Infra & data | [dev1-infra.md](dev1-infra.md) | |
| Dev 2: Flight software | [dev2-flight.md](dev2-flight.md) | |
| Dev 3: Control loop | [dev3-control.md](dev3-control.md) | |
| Dev 4: Strategy & astro | [dev4-strategy.md](dev4-strategy.md) | |
| Evaluator | [evaluator.md](evaluator.md) | |

## How the five Claudes stay in sync

- **Same rules:** every Claude session loads `CLAUDE.md` (shared rules, file ownership, money limits).
- **Your role:** `CLAUDE.local.md` (gitignored) tells your Claude who you are, so it only edits your files.
- **Shared contracts:** the SQLite tables in `ground_segment/schema.sql` and the interfaces listed under "Hand-offs" in each task file. Change a contract only after telling the people listed.
- **Shared state:** git. Pull often; each person works on their own branch and opens PRs. The Evaluator reviews them.
- **Decisions:** written in the "Decisions log" at the bottom of `TEAM_PLAN.md`, so every Claude can read them.
