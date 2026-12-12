# Agent configuration

Repo-local agent setup, kept under `.agents/` so it travels with the repo.

| Path | Purpose |
|---|---|
| `.agents/skills/` | 40 skills from `mattpocock/skills` (copied, editable). Lockfile: `skills-lock.json`. |
| `.agents/issue-tracker.md` | Where issues/specs live: local markdown under `.agents/issues/`. |
| `.agents/triage-labels.md` | Five canonical triage labels (defaults). |
| `.agents/domain.md` | Single-context domain docs: root `GLOSSARY.md` + `docs/adr/`. |
| `.agents/issues/` | Issue/spec files created by the skills. |

## Status

Installed and documented, but **not exercised**. Do not invoke the skills until
the team explicitly asks. `AGENTS.md` carries the pointer block so any agent can
find this configuration.

## Re-syncing

```bash
npx skills@latest update          # update installed skills
npx skills@latest list            # show what is installed
```

The setup skill (`setup-matt-pocock-skills`) is intentionally not run; these
files are its output, written by hand for this repo.
