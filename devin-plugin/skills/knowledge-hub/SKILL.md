---
name: knowledge-hub
description: Use at the start of a task to search the shared knowledge base (lessons, reusable solutions, project overviews and docs from all our projects), and at the end to add what other projects should know and publish it to the shared knowledge repo. Works offline from a local clone or a read-only snapshot.
---

# Shared knowledge base

One git repo (e.g. `knowledge-base`) holds what we learn across projects, in the AgentMemoryRepo format:
`MEMORY.md` (short index), `projects/<name>.md`, `topics/<topic>.md`, `solutions/<name>.md`, `docs/<name>.md`.
Entries are one line each, ending with `[source: repo@sha; added: date]`; links are `[[path]]`.

`<skill>` = this skill's folder (repo install: `.agents/skills/knowledge-hub`). Script: `python <skill>/scripts/kb.py`.
It finds the KB via `--kb`, env `AGENT_KB`, `.agents/kb.json` (e.g. `~/repos/knowledge-base` for Devin,
`../knowledge-base` for a local clone), else the read-only snapshot `.agents/kb/` synced into this repo.
`kb.py where` shows which one is used.

## Start of a task (before reading code)
1. `kb.py pull` (live clone only; skip if it fails, the local copy still works).
2. `kb.py search "<3-5 words from the task>"`, then `kb.py show <path>` for the files that matter and follow
   their `[[links]]`. Prefer a listed solution over writing new code (it names `repo:path#symbol`).
3. If knowledge and code disagree, the code wins; fix the entry at the end (`kb.py update`).

## End of a task: share what other projects should know
Add an entry when you found something that would save another project time: a reusable function,
a library/platform gotcha, a working config, a decision and its reason. Repo-only rules go to
skill `agents-md` instead.
```bash
kb.py search "<words>"                       # first: maybe it is already there
kb.py add topics/spark "Cache the small dimension table before joining it inside a loop"
kb.py add solutions/bq-retry "recon:src/recon/bq.py#run_query retries 503/429 with backoff; reuse it"
kb.py update topics/spark --match "Cache the small" "corrected text"     # or --remove
kb.py project-sync                           # refresh projects/<this repo> from AGENTS.md (no AI)
kb.py publish                                # commit on a branch, push, open a PR (gh if present)
```
- One fact per line, max 300 chars, concrete (names, numbers, paths). Long content: `kb.py import-doc` into
  `docs/` and add a one-line pointer with a `[[link]]`.
- Never secrets, hosts or credentials (refused); record env var names.
- No live KB here (snapshot, or no push access)? `add` writes to `.agents/kb-inbox.md`; commit it with your
  project PR. A maintainer runs `kb.py harvest <project>` (or `sync_to_repo.py --kb`) to move it into the KB.
- `publish --direct` pushes straight to the default branch. If someone changed the same lines, it stops and
  leaves both versions between conflict markers: keep the correct facts, delete the markers, publish again.

## Maintainers
`kb.py init <path>` creates a new KB repo (with `tools/kb.py` and a CI check), `kb.py check` finds broken
links, duplicates and entries without metadata, `kb.py snapshot <project>` refreshes a project's offline copy.
Format spec: https://github.com/AgentMemoryRepo/agentmemoryrepo
