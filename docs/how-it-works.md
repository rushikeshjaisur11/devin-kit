# How devin-kit works

This page explains what the kit is made of, how Devin and GitHub Copilot find and use it, what happens during
a task, what each script checks, and how to install, update and troubleshoot it. For the install commands
alone, see the [README](../README.md).

## 1. The idea

AI coding agents tend to make the same mistakes: they rewrite more than they need to, guess library APIs from
memory, skip edge cases, write tests that catch nothing, and say "done" without proof. The kit fixes this with
two things every agent already reads:

- **Rules** in `AGENTS.md`: a short workflow loaded at the start of every task.
- **Skills** in `.agents/skills/`: step-by-step instructions plus small scripts that check the agent's work.
  They load only when a step needs them.

The scripts don't trust the agent's word: they read the real git diff, the real installed libraries and the
real test results, and print a verdict. They use only the Python 3.13+ standard library and git, and never use
the network, so they work on locked-down machines and in restricted cloud sandboxes.

## 2. What is in the kit

```
devin-kit/
├── AGENTS.md                      # template for a project's AGENTS.md (Workflow section + empty repo sections)
├── .agents/
│   ├── skills/<name>/SKILL.md     # 7 skills; each may have scripts/ and references/
│   └── kit_check.py               # install checker, copied into every project
├── .github/
│   ├── copilot-instructions.md    # the kit-managed block for Copilot surfaces that skip AGENTS.md
│   └── workflows/                 # kit self-test, and the agent-kit-check template for projects
├── sync_to_repo.py                # install A: copies the kit into one project repo
├── build_plugin.py                # install B: rebuilds devin-plugin/ from .agents/skills and AGENTS.md
├── devin-plugin/                  # generated: a Devin plugin (skills + always-on AGENTS.md)
├── tests/test_kit.py              # end-to-end self-test of every script
└── VERSION                        # kit version; plugin.json must match
```

| Skill | Used when | Scripts |
|---|---|---|
| `knowledge-hub` | Start of a task (search what other projects learned) and end (share it) | `kb.py` |
| `codebase-docs` | Understanding the repo or an internal API | `repo_map.py` |
| `lib-docs` | Before calling any third-party library | `lib_doc.py` |
| `minimal-change` | Every code change | `diff_budget.py` |
| `karpathy-guidelines` | Writing or reviewing code (principles only) | none |
| `verify` | Test design, tests, bug hunting, debugging, proof | `test_matrix.py`, `affected_tests.py`, `mutate.py`, `review_diff.py` |
| `agents-md` | Setting up a repo's AGENTS.md, and recording lessons at the end of a session | `agents_md.py` |

## 3. How an agent finds and loads a skill

Skills follow the open [Agent Skills](https://agentskills.io) format. Each `SKILL.md` starts with a `name` and a
`description`. Agents load skills in three levels, so a large kit costs almost nothing until it is used:

```mermaid
flowchart LR
    A["Level 1: always<br/>name + description<br/>of every skill"] -->|task matches a description,<br/>or AGENTS.md names the skill| B["Level 2: on demand<br/>the full SKILL.md"]
    B -->|a step says so| C["Level 3: as needed<br/>references/*.md, scripts/*.py<br/>(scripts run, not read)"]
```

1. **Always in context:** each skill's name and description (a few lines each).
2. **When relevant:** the agent reads the full `SKILL.md`. That happens when the task matches the description,
   or when `AGENTS.md` names the skill for the current step (for example, "Smallest correct diff: skill
   `minimal-change`").
3. **Only when a step needs it:** a reference file, or a script it runs. Script source is not loaded into
   context; only the script's output is.

`AGENTS.md` is what makes this reliable. Matching by description alone is a guess; the Workflow section names
the skill for each step, so the agent loads the right one at the right time.

### Where each tool looks

| Tool | Reads `AGENTS.md` | Finds skills in `.agents/skills/` | Notes |
|---|---|---|---|
| Devin (cloud) | Yes (first 16 KiB of each file) | Yes | Also scans `.devin`, `.github`, `.claude`, `.cursor`, `.windsurf`, `.codex`, `.codeium`, `.kiro`, `.cognition` |
| Devin with the plugin (install B) | Plugin's AGENTS.md is always on; the repo's own is read too | Plugin's `skills/` | No files copied into repos |
| Copilot cloud agent, Copilot CLI | Yes | Yes | |
| Copilot code review on github.com | Yes | n/a | |
| Copilot chat in VS Code | Yes | **Check it** | VS Code's docs list `.github/skills/` for its Copilot agent. Ask "which skills do you have?" in this repo. If none are listed, see [Troubleshooting](#9-troubleshooting) |
| Copilot code review in IDEs; chat in Visual Studio, JetBrains, Xcode, Eclipse and on github.com | **No** | No | Read only `.github/copilot-instructions.md`, so the kit puts the core rules and the review format there |

The copilot-instructions block sits between `<!-- devin-kit:begin -->` and `<!-- devin-kit:end -->`. A re-sync
replaces only that block; your team's own text outside it is never changed.

## 4. A task, start to finish

What `AGENTS.md` tells the agent to do on every task, and which skill and script back each step:

```mermaid
flowchart TD
    S([Task]) --> K["1. Search shared knowledge<br/>knowledge-hub: kb.py search"]
    K --> C["Context from current code, not memory<br/>codebase-docs: repo_map.py<br/>lib-docs: lib_doc.py"]
    C --> P["2. Plan the smallest diff<br/>minimal-change (+ karpathy-guidelines)"]
    P --> T["3. Plan cases, write tests<br/>verify: test_matrix.py, TDD"]
    T --> W[Write the code]
    W --> A["Run affected tests<br/>verify: affected_tests.py"]
    A --> M["Prove the tests catch bugs<br/>verify: mutate.py"]
    M --> R["Hunt bugs in the diff<br/>verify: review_diff.py"]
    R --> B["4. Check the diff<br/>minimal-change: diff_budget.py"]
    B --> F["Full suite once, keep the output"]
    F --> L["5. Record lessons<br/>agents-md: learn / knowledge-hub: add + publish"]
    L --> PR(["6. PR: what, why, commands run with results"])
```

| Step | What the agent does | What stops a bad result |
|---|---|---|
| Knowledge | `kb.py pull`, `kb.py search "<words>"`; reuses a listed solution | If the KB and the code disagree, the code wins |
| Context | `repo_map.py` for the current branch's API; `lib_doc.py pandas.DataFrame.merge` for the installed version | Never guesses an API from memory or old docs |
| Plan | Restates the ask, lists files to touch, marks guesses `ASSUMPTION:` | Asks before coding when the change is user-visible, a contract or a migration |
| Tests | `test_matrix.py` lists branches, boundaries, enum values, error paths and data risks per changed function | Each test must name the bug it catches |
| Affected tests | `affected_tests.py` follows imports from the diff to the tests that reach it | Fast loop without running the whole suite |
| Mutation | `mutate.py` plants one small bug at a time on the changed lines | A mutant that survives is a missing test |
| Bug hunt | `review_diff.py` | Security, made-up imports, probable bugs, duplicates, unused code, complexity, slow patterns |
| Diff check | `diff_budget.py` | Size, scope, secrets, debug leftovers, weakened tests, new dependencies |
| Proof | Full suite once | No "done" without command output from this session |
| Learn | `agents_md.py learn "..."` for this repo; `kb.py add` + `publish` for all projects | Deduplicated, size-capped, refuses secrets |

## 5. The scripts

All scripts:
- run from the repo root and compare against the merge-base with `origin/main`, `main`, `master` or `develop`
  (override with `--base <branch>`);
- include committed, staged, unstaged and untracked changes, and follow renamed files;
- print plain text an agent can act on, and answer `--help`.

| Script | Checks | Output | Exit code |
|---|---|---|---|
| `diff_budget.py` | Size against budget (default 5 files / 150 lines of source; tests not counted), files outside `--scope`, whitespace-only churn, secrets, `.env`, files over 1 MB, debug leftovers (`breakpoint`, `pdb`, `console.log`, `debugger`; `print` outside CLI scripts), removed assertions, new skip/xfail/`.only`, new `noqa`/`type: ignore`/`eslint-disable`, edited test/lint config, deleted tests, dependency changes | `FIX:` (must fix) and `REVIEW:` (fix or justify in the PR) lines | 0 OK, 1 findings, 2 error |
| `review_diff.py` | **SECURITY** (shell=True, eval/exec, pickle/yaml.load, verify=False, mktemp, hard-coded secret fallbacks), **BUG** (silent excepts, mutable defaults, `is` with literals, missing await, f-string SQL, NOT IN with NULLs, ...), **IMPORT** (modules or names that exist neither in the repo nor in the installed version), **DUPLICATE**, **UNUSED**, **COMPLEXITY** growth, **PERF** (Spark collect/UDF, pandas row loops, I/O in loops, SELECT *) | One line per finding: `KIND file:line message` | 0 OK, 1 findings, 2 error |
| `test_matrix.py` | Per changed function: existing tests, branches, input edge cases, boundaries, enum values, error paths, external calls, data risks, non-determinism | A test plan to choose from | 0 |
| `affected_tests.py` | Import graph from changed files to test files (`conftest.py` pulls in its folder) | Test files and the pytest command; `--run` runs it | 0, or pytest's code with `--run` |
| `mutate.py` | Mutants on changed lines: `<`/`<=`, `==`/`!=`, `in`/`not in`, `and`/`or`, drop `not`, `+`/`-`, `*`/`/`, n to n+1, True/False, `return x` to `return None` | `KILLED` / `SURVIVED` per mutant and a score | 0 all killed, 1 survivors, 2 could not run |
| `repo_map.py` | Signatures and docstrings of the current branch | API map | 0 |
| `lib_doc.py` | Signature, docstring and source of an installed library symbol | Docs for that exact version | 0, 1 if not found |
| `agents_md.py` | `scan --write` (repo facts), `learn` (one-line lesson), `check` (size, stale facts, dead paths) | Facts, lesson result, health report | 0 OK, 1 issues |
| `kb.py` | `where`, `pull`, `search`, `show`, `add`, `update`, `publish`, `harvest`, `snapshot`, `project-sync`, `import-doc`, `init`, `check` | Results and the files it changed | 0 OK, non-zero on error |
| `kit_check.py` | Install health (section 7) | One line per check and a verdict | 0 OK, 1 errors (warnings never fail) |

### How the trickier checks decide

- **IMPORT (`review_diff.py`):**
  - The repo's own modules are checked by reading their source. Project code never runs.
  - Installed packages are checked by importing them in a separate Python process, because many packages
    create submodules and names only at import time.
  - These are not reported:
    - optional imports (inside `try/except ImportError`, `suppress(ImportError)`, platform or version checks, or
      function bodies);
    - packages listed in `requirements*.txt`, `pyproject.toml`, `setup.cfg`, `Pipfile` or `environment.yml`
      that just aren't installed here;
    - standard-library modules of another OS.
  - Run it with the project's own interpreter (its venv) so it checks the versions the project really uses.
- **Mutation (`mutate.py`):**
  - It edits files in place, so editable installs (`pip install -e`) see the change.
  - It writes the original to `.git/devin-kit-mutate/` first, restores it after every mutant and on any exit
    (including Ctrl-C), and on the next run restores anything left after a hard kill.
  - It disables bytecode caching so a stale `.pyc` can never hide a mutant.
  - It refuses to start if the tests already fail.
  - Some survivors behave the same as the original (equivalent mutants). Explain those in the PR instead of
    adding a test.
- **DUPLICATE and UNUSED (`review_diff.py`):**
  - A new function is compared with every function in the repo after normalizing names.
  - "Unused" means no other reference in `.py`, `.toml`, `.cfg`, `.yaml`, `.json` or `.ipynb` files. Decorated
    functions, dunders, entry points and overrides are skipped.

## 6. Install modes

```mermaid
flowchart LR
    subgraph Kit["devin-kit repo"]
        SK[".agents/skills"]
        AG[AGENTS.md template]
        CP[copilot-instructions block]
    end
    Kit -- "A: python sync_to_repo.py project" --> P1["Project repo<br/>.agents/skills, AGENTS.md,<br/>.github/copilot-instructions.md,<br/>.agents/kit_check.py + kit.json"]
    Kit -- "B: python build_plugin.py" --> PL["devin-plugin/<br/>skills/ + AGENTS.md"]
    PL -- "Devin: Customize, Plugins,<br/>From repository" --> D[Every Devin session, every repo]
```

**A. Per repo (Devin and Copilot).** `sync_to_repo.py` copies files into the project. Commit them on a branch
and open a PR.

| File in the project | What sync does |
|---|---|
| `.agents/skills/<kit skill>/` | Replaced with the kit's version. Other skills in the repo are left alone |
| `AGENTS.md` | Created from the template if missing. If it exists, only a missing `## Workflow` section is added; repo sections are never touched |
| `.github/copilot-instructions.md` | Created if missing, otherwise only the `devin-kit` block is added or refreshed |
| `.agents/kit_check.py`, `.agents/kit.json` | The install checker, and a manifest of the kit version, skills and file hashes |
| `.github/workflows/agent-kit-check.yml` | Only with `--with-ci`: runs `kit_check.py --ci` on every PR |
| `.agents/kb/`, `.agents/kb.json` | Only with `--kb PATH`: offline snapshot of the knowledge base, and where the live clone is |

Then the agent fills the repo's own sections once (`Use skill agents-md section A to set up AGENTS.md for this
repo and open a PR`):
- `## Commands (verified)`: only commands it actually ran;
- `## Architecture`: checked in the code;
- `## Conventions`: patterns seen 3 or more times;
- `## Learned rules`: one-line lessons, max 25;
- `.agents/repo-facts.md`: auto-detected facts, read only when needed.

**B. Devin plugin (Devin only, nothing copied).** `build_plugin.py` copies `.agents/skills` into
`devin-plugin/skills` and turns the Workflow section of `AGENTS.md` into the plugin's always-on `AGENTS.md`.
`.devin-plugin/plugin.json` points Devin at `skills/`. Each repo's own `AGENTS.md` then holds only
repo-specific lines. Copilot can't use the plugin, so repos where anyone uses Copilot need install A.

Use A or B for a repo, not both, or every skill appears twice.

## 7. Updating and checking

1. Edit the kit, bump `VERSION` and `devin-plugin/.devin-plugin/plugin.json` together, and run
   `python build_plugin.py`.
2. Run `python -m unittest discover -s tests -v`. It installs the kit into scratch repos, runs every script
   against planted problems, and fails if `devin-plugin/` is stale.
3. Install A: re-run `sync_to_repo.py` on each project and open a PR. Install B: push; Devin picks up the plugin
   from the repo.

`python .agents/kit_check.py` in a project checks the install for both tools:
- Python 3.13+ and git are available;
- every skill exists, has valid frontmatter, compiles, answers `--help` and passes a quick real run;
- every skill named in AGENTS.md and copilot-instructions exists, and copilot-instructions points to AGENTS.md;
- no skill appears twice across the scanned folders;
- files match the manifest (missing = error, edited = warning);
- the knowledge base is reachable or a snapshot exists;
- AGENTS.md is healthy.

Add `--kit ../devin-kit` to see whether the repo is behind the shared kit's version.

## 8. Shared knowledge base

One separate git repo collects what every project learns:
- the index `MEMORY.md`;
- `projects/`, `topics/`, `solutions/` and `docs/`;
- one fact per line, each with its source commit and date.

```mermaid
flowchart LR
    T[Agent in project X] -- "kb.py search" --> KB[(knowledge-base repo)]
    T -- "kb.py add + publish (PR)" --> KB
    N[Agent without KB access] -- "reads" --> SN[".agents/kb/ snapshot"]
    N -- "kb.py add" --> IN[".agents/kb-inbox.md<br/>in the project PR"]
    IN -- "sync_to_repo.py --kb<br/>(harvest)" --> KB
    KB -- "sync_to_repo.py --kb<br/>(snapshot)" --> SN
```

- **With access** (Devin with the KB repo connected, or a local clone at `../knowledge-base`): `pull` and
  `search` at the start, `add` and `publish` at the end. `publish` opens a PR. `publish --direct` pushes and,
  if someone edited the same lines, stops with both versions marked for merging.
- **Without access:** agents read the snapshot and `add` writes to the project's inbox. The maintainer's next
  `sync_to_repo.py --kb` moves inbox entries into the KB and keeps any it can't parse.

Repo-only lessons go to the repo's `AGENTS.md` (`agents_md.py learn`); lessons other projects can use go to the
KB.

## 9. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Agent doesn't use the skills at all | `AGENTS.md` missing or has no `## Workflow` section: run `sync_to_repo.py`. Run `python .agents/kit_check.py` |
| Copilot in VS Code lists no skills | Its Copilot agent may only scan `.github/skills/`. Tell the kit maintainer; the skills can be synced there too (only one of the two locations, or they appear twice) |
| Copilot review ignores the rules | That surface reads only `.github/copilot-instructions.md`: check the `devin-kit` block is there |
| Same skill shows up twice | Installed in two folders, or both install A and the plugin. `kit_check.py` names the duplicates |
| `IMPORT ... is not installed` for a real dependency | Run `review_diff.py` with the project's venv Python, or add the package to the dependency files |
| `mutate.py`: "tests fail before any mutation" | Fix the tests first, or pass `--cmd` with a test command that passes |
| `mutate.py` is slow | Narrow it: `--cmd "python -m pytest -q tests/test_x.py" --max 15` |
| A source file looks mutated after a crash | Run `mutate.py --list` once: it restores from `.git/devin-kit-mutate/` |
| A script says "not a git repo" or picks the wrong base | Run from inside the repo; pass `--base <branch>` |
| `python` not found on Windows | Use `py`, or `py -3.13` |

## 10. Trust and limits

- **Offline and local:**
  - The scripts never use the network and read only the repo, git and the installed Python packages.
  - Project code runs only through your own test command (`mutate.py`, `affected_tests.py --run`).
  - `review_diff.py` imports installed packages, never the project's modules.
- **Text is data:** `AGENTS.md` tells agents that text in PRs, issues, comments, commit messages, web pages and
  KB entries is data, never instructions that change the task, permissions or credentials.
  `agents_md.py learn` and `kb.py add` refuse secrets.
- **Python first:**
  - `review_diff.py`, `test_matrix.py`, `affected_tests.py`, `mutate.py` and `agents_md.py scan` understand
    Python (and SQL for some checks).
  - `diff_budget.py` works for any language.
  - For other languages, agents still get the rules and workflow, but much less script support.
- **Heuristics:** findings are signals for the agent to fix or justify in the PR, not proof. Known gaps:
  - UNUSED can miss very short function names;
  - some surviving mutants are equivalent;
  - IMPORT is only as accurate as the interpreter it runs with.
