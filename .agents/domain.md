# Domain docs

How the engineering skills should consume this repo's domain documentation when
exploring the codebase.

## Before exploring, read these

- **`GLOSSARY.md`** at the repo root, or
- **`GLOSSARY-MAP.md`** at the repo root if it exists: it points at one
  `GLOSSARY.md` per context. Read each one relevant to the topic.
- **`docs/adr/`**: read ADRs that touch the area you are about to work in.

If any of these files do not exist, **proceed silently**. Do not flag their
absence and do not suggest creating them upfront. The `domain-modeling` skill
(reached via `grill-with-docs` and `improve-codebase-architecture`) creates them
lazily when terms or decisions actually get resolved.

## File structure

Single-context repo (this repo):

```
/
├── GLOSSARY.md
├── docs/adr/
│   ├── 0001-example-decision.md
│   └── 0002-another-decision.md
└── ...
```

Multi-context repos use a root `GLOSSARY-MAP.md` pointing at per-context
`GLOSSARY.md` files. This repo has one bounded context (the ground segment), so
use the single-context layout.

## Use the glossary's vocabulary

When output names a domain concept (issue title, refactor proposal, hypothesis,
test name), use the term as defined in `GLOSSARY.md`. Do not drift to synonyms
the glossary explicitly avoids.

If the concept is not in the glossary yet, that is a signal: either you are
inventing language the project does not use (reconsider) or there is a real gap
(note it for `domain-modeling`).

## Flag ADR conflicts

If output contradicts an existing ADR, surface it explicitly rather than
silently overriding it:

> _Contradicts ADR-0007 (event-sourced orders), but worth reopening because…_
