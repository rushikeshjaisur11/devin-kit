---
name: verify
description: Use for anything about testing and correctness - designing test cases and edge cases for changed code, writing tests (TDD), running only affected tests, checking that tests catch bugs (mutation check), hunting probable bugs and slow patterns in the diff, debugging a failure to its root cause, and verifying before saying done or opening a PR. Works offline.
---

# Verify: tests, edge cases, bugs, proof

`<skill>` below means this skill's folder. In a repo install it is `.agents/skills/verify`.
Scripts are Python 3.13+ stdlib only and need git. On Windows use `py` if `python` is not found.

## Workflow for any code change
1. **Plan cases** before or right after writing code:
   `python <skill>/scripts/test_matrix.py` lists, per changed function: existing tests, branches,
   input edge cases, boundaries, enum values, error paths, external calls, data risks, non-determinism.
   Choose the minimal set with [references/test-design.md](references/test-design.md).
2. **Write tests** test-first for bug fixes and new logic: [references/tdd/tdd.md](references/tdd/tdd.md).
3. **Run only affected tests** while iterating:
   `python <skill>/scripts/affected_tests.py` (add `--run` to execute; `--base <branch>` if not main/master).
   On a failure, re-run just that test: `python -m pytest -q path::test_name`.
4. **Hunt bugs in your diff:**
   `python <skill>/scripts/review_diff.py` (run it with the project's venv python) flags security risks
   (shell=True, eval, pickle/yaml.load, verify=False, hard-coded secret fallbacks), imports of modules or
   names that don't exist in the repo or the installed versions (made-up APIs, typos), probable bugs (silent excepts, mutable defaults, `is`
   with literals, NOT IN with NULLs, f-string SQL, blocking calls in async), duplicates of existing
   functions, new code nothing calls, complexity growth, and slow patterns (Spark collect/toPandas/UDF/
   actions in loops, pandas row loops, I/O per loop iteration, SELECT *). Fix each finding or justify it in the PR.
   Then read your diff once against the checklist in [references/test-design.md](references/test-design.md#5-probable-bug-checklist-read-your-diff-once-against-this).
   For security-sensitive changes (inputs, auth, SQL, secrets) also run the checklist in
   [references/find-bugs.md](references/find-bugs.md) on your own diff. Its "report only, don't change"
   rule is for reviewing other people's code; on your own diff, fix what you find.
5. **Prove the tests catch bugs** (new logic or a bug fix; skip for docs and pure refactors):
   `python <skill>/scripts/mutate.py` puts one small bug at a time on your changed lines (`<` to `<=`,
   `and` to `or`, `return x` to `return None`, n to n + 1, ...) and runs the affected tests. For each
   SURVIVED, add a test that fails for it, or say in the PR why that mutant behaves the same (equivalent).
   Files are always restored. Slow suite: `--cmd "python -m pytest -q <focused tests>"`, `--max 15`.
6. **Full suite once** at the end (`python -m pytest -q`) unless AGENTS.md says it is too slow; then run
   the affected tests plus the test folder of the package you touched.
7. **Prove it:** no "done", "fixed" or "passing" without the command output in this session:
   [references/verification.md](references/verification.md). Put the commands and pass/fail counts in the PR.

## When something fails or behaves oddly
Root cause first, fix second: [references/debugging/debugging.md](references/debugging/debugging.md).
If it worked at an earlier commit, `git bisect` finds the commit that broke it.
After 3 failed fixes, stop and question the approach instead of trying a 4th.
After the fix, `git grep` for the same pattern elsewhere and list other instances in the PR.

## Rules
- Unit tests never touch network, cloud, DB or cluster: mock at the boundary, reuse existing fixtures.
- Never delete, skip, xfail or loosen an existing assertion to get green. If a test is wrong, say why in the PR.
- Install nothing new for tests. Property-based tests only if the repo already uses Hypothesis, or the user agrees.
- Each new test must name the bug it would catch; no tests that restate the implementation.
  A surviving mutant on a line you changed is that missing test.

## Sources
Vendored with their licenses in `LICENSES/`, see `SOURCES.md`: TDD, debugging and verification from
obra/superpowers (MIT); find-bugs from getsentry/skills (Apache-2.0); property-based testing from
trailofbits/skills (CC BY-SA 4.0). Scripts and test-design.md are part of this kit.
