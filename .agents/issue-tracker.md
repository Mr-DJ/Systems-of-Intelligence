# Issue tracker: local markdown under `.agents/issues/`

Issues and specs for this repo live as markdown files in `.agents/issues/`.
No `gh`/`glab` CLI or external account is required.

## Conventions

- One feature per directory: `.agents/issues/<feature-slug>/`
- Spec: `.agents/issues/<feature-slug>/spec.md`
- Implementation issues: one file per ticket at
  `.agents/issues/<feature-slug>/NN-<slug>.md`, numbered from `01`.
  Never a single combined tickets file.
- Triage state: a `Status:` line near the top of each issue file
  (role strings in `.agents/triage-labels.md`).
- Comments and conversation history append to the bottom under `## Comments`.

## When a skill says "publish to the issue tracker"

Create a new file under `.agents/issues/<feature-slug>/` (creating the
directory if needed).

## When a skill says "fetch the relevant ticket"

Read the file at the referenced path. The user normally passes the path or the
issue number directly.

## Wayfinding operations

Used by `wayfinder`. The **map** is a file with one **child** file per ticket.

- **Map**: `.agents/issues/<effort>/map.md` (Notes / Decisions-so-far / Fog).
- **Child ticket**: `.agents/issues/<effort>/issues/NN-<slug>.md`, numbered from
  `01`, with the question in the body. A `Type:` line records the ticket type
  (`research`/`prototype`/`grilling`/`task`); a `Status:` line records
  `claimed`/`resolved`.
- **Blocking**: a `Blocked by: NN, NN` line near the top. A ticket is unblocked
  when every file it lists is `resolved`.
- **Frontier**: scan `.agents/issues/<effort>/issues/` for files that are open,
  unblocked, and unclaimed; first by number wins.
- **Claim**: set `Status: claimed` and save before any work.
- **Resolve**: append the answer under an `## Answer` heading, set
  `Status: resolved`, then add a context pointer under `## Decisions so far` in
  `map.md`.
