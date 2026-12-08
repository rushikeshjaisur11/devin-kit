---
name: agents-md
description: Use (1) once per repo, or when asked, to set up or refresh AGENTS.md with verified commands, architecture and conventions; and (2) at the end of every session, or whenever the user corrects you, a command fails, or you spend several steps discovering something non-obvious, to record a one-line learned rule so the next session starts smarter.
---

# Keep AGENTS.md accurate and learning

AGENTS.md is loaded at the start of every session, so every line costs tokens every time.
Keep only lines that save more than they cost. Devin auto-loads the first 16 KiB only. Target under 80 lines, never over 100; the script enforces this.

Script (offline, stdlib): `python <skill>/scripts/agents_md.py {scan,learn,check}`, where `<skill>` is this
skill's folder (repo install: `.agents/skills/agents-md`).

## A. Set up or refresh (first session in a repo, or when `check` says facts are stale)
1. `python <skill>/scripts/agents_md.py scan --write`
   Writes auto-detected facts (languages, deps, layout, test runner, markers, shared fixtures, lint tools,
   Make targets, CI commands, env var names, generated and large files, other agent rule files) to
   `.agents/repo-facts.md`, which is read only when needed. AGENTS.md gets one pointer line to it.
2. Verify the candidate commands cheaply, then write the working ones into `## Commands (verified)`:
   - Tests: collect only first (`python -m pytest -q --co`), then run one small test file.
   - Lint: run it on one file.
   - Install: only if dependencies are missing.
   - CI commands in the facts block are the source of truth. If a command fails, find the working
     variant (CI file, Makefile, README) and note required env vars or flags.
3. `## Architecture`: 5-10 bullets, each verified in code. What each top-level package or dir does,
   the main data flow, where config, DB and external clients live. Use
   `the `codebase-docs` skill (`repo_map.py <dir>`)` and the README. Don't speculate.
4. `## Conventions`: only patterns you saw 3+ times in the code and that no linter enforces
   (logging, config access, error handling, test style, naming). One line each.
5. If other rule files exist (`.cursorrules`, `CLAUDE.md`, `.github/copilot-instructions.md`), copy
   their still-valid rules into the right section. Don't delete those files.
6. Run `python <skill>/scripts/agents_md.py check` until it prints `check: OK`.
   Commit AGENTS.md on its own: `docs: set up AGENTS.md`.

## B. Learn (end of every session; under a minute)
Ask: "What did I learn this session that would have saved steps if I had known it at the start?"

Record a rule when:
- The user corrected you (style, approach, scope, naming).
- A command failed and you found the one that works (flags, env vars, order).
- You spent several steps finding something non-obvious (where X is configured, which fixture to use,
  files you must not edit, a slow test to avoid).
- A test, lint or CI gotcha specific to this repo.

Write one imperative line with the concrete detail, plus the reason if it isn't obvious:
```bash
python <skill>/scripts/agents_md.py learn "Use the session fixture spark from tests/conftest.py; never create a SparkSession in tests"
python <skill>/scripts/agents_md.py learn "Never edit src/gen/*_pb2.py; regenerate with make proto"
python <skill>/scripts/agents_md.py learn "Integration tests need GCP_PROJECT set; run them only with -m integration"
```
Don't record: details of this one task, things obvious from the code, things a skill already covers,
opinions, or secrets, hosts and credentials (record the env var name instead; the script refuses
anything that looks like a secret).

Read the existing `## Learned rules` first. If a rule says nearly the same thing, either skip yours
or pass `--replace` when yours is more correct. The script also blocks near-duplicates.
Include the AGENTS.md change in the same PR as the task.

## C. Prune (when `check` warns: over 80 lines, 25 rules (new ones are refused), stale paths, MERGE pairs)
- Merge each `MERGE:` pair into one line. Delete rules whose paths no longer exist or that the code or linters now enforce.
- Move long procedures out of AGENTS.md into a new skill at `.agents/skills/<name>/SKILL.md` and leave
  a one-line pointer to it.
- Re-run `scan --write` if the facts are stale, then `check`.
