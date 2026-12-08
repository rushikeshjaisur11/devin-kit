---
name: minimal-change
description: Use for every code change (bug fix, feature, refactor request). Enforces the smallest correct diff, reuse of existing code, and a diff-budget check before you finish or open a PR.
---

# Minimal change

Goal: solve the task with the fewest changed lines that are still correct and tested.
Every line in the diff must trace back to the task. Principles: see skill `karpathy-guidelines`.

`<skill>` = this skill's folder (repo install: `.agents/skills/minimal-change`). Other skills' folders are its siblings.

## 1. Locate before writing (cheap context)
```bash
python <skills>/codebase-docs/scripts/repo_map.py <dir> --query <keyword>   # <skills> = parent folder of <skill>
git grep -nw <symbol>            # callers + existing helpers
```
If a helper that does (almost) the same thing exists, reuse or extend it. Never write a parallel version.
Open only the files you will edit, plus direct callers and their tests.

## 2. Decide the diff (keep it to 3 lines in your notes)
- Files to touch (aim for 3 or fewer) and why each is needed.
- What you will NOT touch.

For a new feature or behavior change, first restate the ask in one sentence and list the edge cases
(empty, huge, malformed, unauthorized, concurrent). Mark anything the user did not say as `ASSUMPTION:`.
Ask before coding when the change is user-visible, changes a public API, schema or config, or needs a migration.

## 3. Write
Do:
- Change the narrowest function or branch that fixes the problem.
- Copy the surrounding style: naming, error handling, logging, typing.
- Use stdlib or dependencies that are already in the project.

Don't, unless the task asks for it:
- Rename, move, reformat, re-order imports, or fix unrelated lint.
- Add abstractions (base classes, factories, wrappers, config layers) for one use.
- Add new dependencies, new modules when an existing one fits, or speculative params/flags.
- Add try/except, validation or logging the surrounding code doesn't use.
- Write comments that restate the code. Add docstrings only for new public functions.
- Leave debug prints, commented-out code or TODOs.

## 4. Self-check before finishing
```bash
python <skill>/scripts/diff_budget.py            # size, scope, whitespace churn, debug prints, new deps
python <skill>/scripts/diff_budget.py --scope 'src/recon/*' --scope 'tests/*'
python <skills>/verify/scripts/review_diff.py     # security, made-up imports, bugs, duplicates, unused code, complexity, slow patterns
```
`diff_budget.py` also stops secrets, `.env` files, debug leftovers and `.only`, and asks you to justify
files over 1 MB, new lint/type suppressions, edited test/lint config and removed assertions.
- `FIX:` lines must be resolved (revert whitespace-only files, delete debug code, undo out-of-scope edits).
- `REVIEW:` lines and every `review_diff.py` finding: fix, or keep and justify in the PR.
- `DUPLICATE`: call the existing function instead of your copy. `UNUSED`: delete it.
- `OVER BUDGET`: re-read `git diff` and remove anything not required. If it is still over, keep it but
  add one line per extra file to the PR description explaining why.
