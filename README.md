# devin-kit

Skills and rules that make AI coding agents write minimal, tested, efficient code on a restricted network.
Works with **Devin** and **GitHub Copilot** (both read `.agents/skills/` and `AGENTS.md`; Copilot surfaces that
read only `.github/copilot-instructions.md` get the core rules from a kit-managed block in that file).
Scripts are Python 3.13+ standard library only, need git, and never touch the network.

How the skills, rules, scripts and plugin fit together: [docs/how-it-works.md](docs/how-it-works.md).

## Install

**A. Per repo (recommended; required for repos where vendors use Copilot)**
Keep this kit in one repo of yours. For each project repo:
```bash
python sync_to_repo.py /path/to/project --dry-run   # see what changes
python sync_to_repo.py /path/to/project             # copy skills, add AGENTS.md + .github/copilot-instructions.md
```
Commit on a branch and open a PR. Re-run after you update the kit (bump `VERSION`): it replaces the kit's own
skill folders, the `## Workflow` section of AGENTS.md and the `devin-kit` block of copilot-instructions.md, and
never touches the repo-specific sections. Then, once per repo, ask the agent:
`Use skill agents-md section A to set up AGENTS.md for this repo and open a PR.`

**B. Devin-only teams: one plugin for every repo (no copying)**
Push this kit to a repo, then in Devin: Customize -> Plugins -> Add plugin -> From repository, subdirectory
`devin-plugin` (build it with `python build_plugin.py`, which copies `.agents/skills` into `devin-plugin/skills`).
The plugin's AGENTS.md is always on; each repo's own AGENTS.md then holds only repo-specific lines.
Use A or B for a repo, not both, or each skill appears twice.

## Shared knowledge base (one repo for all projects)
A separate git repo (e.g. `knowledge-base`) collects what every project learns, in the AgentMemoryRepo
format (`MEMORY.md` index + `projects/`, `topics/`, `solutions/`, `docs/`; one fact per line with source and date).
```bash
K=.agents/skills/knowledge-hub/scripts/kb.py
python $K init ../knowledge-base           # once: skeleton + tools/kb.py + CI check; then git init/push
python sync_to_repo.py <project> --kb ../knowledge-base   # per project, each time you sync
python $K --kb ../knowledge-base publish   # send the KB changes sync made (branch + PR)
```
`--kb` moves the project's inbox entries into the KB, refreshes `projects/<repo>.md` from its AGENTS.md,
copies an offline snapshot into `.agents/kb/`, and writes `.agents/kb.json` so agents find the live clone.
- **Devin:** connect the KB repo too; it sits next to the project under `~/repos/`. Agents run `kb.py pull`
  and `search` at the start, `add` and `publish` at the end. `publish` opens a PR; `publish --direct` pushes
  to the default branch and, if someone edited the same lines, stops with both versions marked to merge.
- **Copilot vendors with access:** clone the KB next to the project (`../knowledge-base`); same commands.
- **Without access:** agents read the snapshot; `add` goes to `.agents/kb-inbox.md` in the project PR, and
  the next `sync_to_repo.py --kb` harvests it into the KB.

## Check the install (mixed Devin + Copilot teams)
```bash
python .agents/kit_check.py        # in any synced repo; exit 1 if something is broken
```
It confirms each skill exists in `.agents/skills/` (the folder Devin and Copilot both read), has valid
frontmatter, its scripts compile and run, its links resolve; that every skill AGENTS.md mentions exists;
that `.github/copilot-instructions.md` points to AGENTS.md; that no skill is duplicated in `.github/skills`,
`.claude/skills` and similar folders (agents would load it twice); and that files match the manifest
`.agents/kit.json` written by sync (missing = error, edited = warning). `--kit <path>` also reports if the
repo is behind the shared kit's `VERSION`. Add `--with-ci` to `sync_to_repo.py` to run it on every PR
(`.github/workflows/agent-kit-check.yml`). Agents are told in AGENTS.md to run it when a skill is missing.

## Skills
| Skill | What it does |
|---|---|
| `minimal-change` | Smallest-diff workflow. `diff_budget.py`: change size vs budget, out-of-scope files, whitespace-only churn, secrets, `.env` and files over 1 MB, debug prints, removed assertions, new skip/xfail/`.only`, new lint/type suppressions, edited test/lint config, new dependencies |
| `verify` | Testing and correctness in one folder. `test_matrix.py`: edge cases, boundaries, enum values, error paths and data risks per changed function. `affected_tests.py`: runs only tests reached from your diff. `mutate.py`: breaks each changed line on purpose and reports bugs the tests would miss. `review_diff.py`: security risks, imports that don't exist in the installed versions, probable bugs, duplicates of existing functions, unused new code, complexity growth, slow Spark/pandas/SQL/loop patterns. References: test design and edge-case catalog, TDD, debugging, verification, security bug checklist, property-based testing |
| `codebase-docs` | `repo_map.py`: fresh API map of the current branch (signatures + docstrings) instead of stale docs |
| `lib-docs` | `lib_doc.py`: signatures, docstrings and source from the installed library version, offline |
| `agents-md` | `agents_md.py`: `scan --write` puts repo facts in `.agents/repo-facts.md` (read on demand); `learn` adds one-line lessons (deduped, max 25, refuses secrets); `check` enforces size (80/100 lines) and flags stale facts, dead paths and rules to merge |
| `knowledge-hub` | `kb.py`: search, show, add, update, pull, publish (PR or direct, conflict-safe), project-sync, import-doc, harvest, snapshot, init, check for the shared knowledge-base repo |
| `karpathy-guidelines` | Simplicity first, surgical changes (forrestchang/andrej-karpathy-skills, MIT) |

Vendored third-party content and licenses: `.agents/skills/verify/SOURCES.md`, `.agents/skills/verify/LICENSES/`,
`.agents/skills/karpathy-guidelines/SOURCE.md`.

## Tune
- `diff_budget.py --max-files 3 --max-lines 80`, `review_diff.py --max-complexity 12`
- `--base develop` on any script if the default branch is not main/master.

## Develop the kit
`python -m unittest discover -s tests -v` installs the kit into a scratch repo and runs every script;
it also fails if `devin-plugin/` is stale (run `python build_plugin.py`). Bump `VERSION` and `plugin.json` together.
