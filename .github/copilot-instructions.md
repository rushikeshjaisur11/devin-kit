Follow `AGENTS.md` at the repository root. It is the single source of rules for every AI agent in this repo.

Skills live in `.agents/skills/` (codebase-docs, lib-docs, minimal-change, verify, agents-md, karpathy-guidelines).
Load the one that matches the step you are on; run their scripts from the repo root, e.g.
`python .agents/skills/verify/scripts/review_diff.py`.

When reviewing a pull request: check the diff against AGENTS.md and against the probable-bug checklist in
`.agents/skills/verify/references/test-design.md` (section 5). Flag new code that duplicates an existing helper,
untested branches, and tests that were deleted, skipped or loosened.
