---
name: codebase-docs
description: Use when you need to understand repo structure, find where something lives, or learn an internal API. Builds an up-to-date map from the current branch instead of trusting READMEs, wikis or memory. Also use when you change a public function, to keep its docs in sync.
---

# Codebase docs, always from the current branch

The code on the current branch is the source of truth. READMEs, wiki pages, DeepWiki, Knowledge and your
own memory can be stale. When they disagree with the code, the code wins.

`<skill>` = this skill's folder (repo install: `.agents/skills/codebase-docs`).

## Get a map (instead of opening many files)
```bash
python <skill>/scripts/repo_map.py .                    # public API of whole repo
python <skill>/scripts/repo_map.py src/recon            # one area
python <skill>/scripts/repo_map.py . --query reconcile  # match name or docstring
python <skill>/scripts/repo_map.py src/recon --private  # include _helpers
```
Output per file: classes, methods and functions with signatures, decorators, first docstring line,
UPPER_CASE constants and `[entrypoint]` marks. The header shows the commit it was generated from.

## Then drill down only where needed
- Usages: `git grep -nw <name>`
- Why code looks the way it does: `git log -n 5 --oneline -- <file>`
- Non-Python assets: `git ls-files '*.sql' '*.yaml' | head -50`
- Open a file only when you need the body.

## Keep docs current when you change things
If you change a public function or class signature or behavior:
- Update its docstring in the same diff.
- Find mentions in docs: `git grep -n <name> -- '*.md'`. Update only those lines.
- Do not create new doc files unless the task asks.
