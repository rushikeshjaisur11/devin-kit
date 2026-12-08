#!/usr/bin/env python3
"""Refresh devin-plugin/ from the repo payload (run after editing any skill or AGENTS.md). Stdlib only.

- devin-plugin/skills    <- .agents/skills
- devin-plugin/AGENTS.md <- the "## Workflow" section of AGENTS.md (always-on in every repo for plugin users),
                            minus the kit_check line, since plugin installs have no .agents/kit_check.py
"""
import shutil
from pathlib import Path

kit = Path(__file__).resolve().parent
src, dst = kit / ".agents" / "skills", kit / "devin-plugin" / "skills"
if dst.exists():
    shutil.rmtree(dst)
shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

t = (kit / "AGENTS.md").read_text(encoding="utf-8")
wf = t[t.index("## Workflow"):t.index("## Commands (verified)")].rstrip()
wf = wf.split("\nIf a skill named here is missing")[0].rstrip()
(kit / "devin-plugin" / "AGENTS.md").write_text(
    "# devin-kit rules (always on in every repo)\n\n"
    "Workflows are this plugin's skills; load the named skill when its step applies. `<skill>` in a skill means\n"
    "that skill's folder. Repo-specific commands, architecture, conventions and learned rules live in each repo's\n"
    "own AGENTS.md; if a repo has none, run skill agents-md section A first.\n\n" + wf + "\n", encoding="utf-8")
print(f"devin-plugin refreshed: skills = {', '.join(sorted(p.name for p in dst.iterdir()))}; AGENTS.md rebuilt")
