#!/usr/bin/env python3
"""Copy this kit into a project repo so Devin and GitHub Copilot both pick it up.

  python sync_to_repo.py /path/to/project            # copy/update skills, add missing files
  python sync_to_repo.py /path/to/project --dry-run  # show what would change

What it does (nothing is committed; review with `git status` and open a PR):
- .agents/skills/<kit skills>  : replaced with this kit's version (only the kit's own skill folders;
                                 other skills in the repo are left alone)
- AGENTS.md                    : created from the kit template if missing; if it exists, only a missing
                                 "## Workflow" section is added at the top. Repo-specific sections are never touched.
- .github/copilot-instructions.md : created if missing; if it exists, the kit's block (between the
                                 devin-kit:begin/end markers) is added at the top or refreshed. Text outside
                                 the block is never touched. Several Copilot surfaces read only this file.
- .agents/kit_check.py + .agents/kit.json : the install check and a manifest (kit version, skills, file hashes)
                                 so `python .agents/kit_check.py` can tell Devin and Copilot users what is missing.
- --with-ci                    : also add .github/workflows/agent-kit-check.yml (runs kit_check on every PR).
- --kb PATH                    : a local clone of the shared knowledge-base repo. Moves the project's
                                 .agents/kb-inbox.md entries into it, refreshes projects/<repo>.md from AGENTS.md,
                                 copies an offline snapshot into .agents/kb/ (for people without KB access) and
                                 writes .agents/kb.json so agents find the live clone. Publish the KB changes
                                 afterwards with `kb.py --kb PATH publish`.
Stdlib only.
"""
from __future__ import annotations

import argparse
import filecmp
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parent
SKILLS = sorted(p.name for p in (KIT / ".agents" / "skills").iterdir() if (p / "SKILL.md").is_file())
BEGIN, END = "<!-- devin-kit:begin", "<!-- devin-kit:end -->"


def workflow_block(template: str) -> str:
    start = template.index("## Workflow")
    end = template.index("## Commands (verified)")
    return template[start:end].rstrip() + "\n\n"


def tree_differs(a: Path, b: Path) -> bool:
    if not b.exists():
        return True
    cmp = filecmp.dircmp(a, b, ignore=["__pycache__"])
    if cmp.left_only or cmp.right_only or cmp.diff_files or cmp.funny_files:
        return True
    return any(tree_differs(a / d, b / d) for d in cmp.common_dirs)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--with-ci", action="store_true", help="add a GitHub Actions workflow that runs kit_check on PRs")
    ap.add_argument("--kb", help="local clone of the shared knowledge-base repo")
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    if not (repo / ".git").exists():
        print(f"{repo} is not a git repo root", file=sys.stderr)
        return 2
    if repo == KIT:
        print("target is the kit itself", file=sys.stderr)
        return 2
    changes = []

    for name in SKILLS:
        src, dst = KIT / ".agents" / "skills" / name, repo / ".agents" / "skills" / name
        if tree_differs(src, dst):
            changes.append(f"{'update' if dst.exists() else 'add'} .agents/skills/{name}/")
            if not a.dry_run:
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    template = (KIT / "AGENTS.md").read_text(encoding="utf-8")
    agents = repo / "AGENTS.md"
    if not agents.exists():
        changes.append("create AGENTS.md (fill it with skill agents-md, section A)")
        if not a.dry_run:
            agents.write_text(template, encoding="utf-8")
    else:
        text = agents.read_text(encoding="utf-8")
        if "## Workflow" in text:  # kit-owned section: keep it identical to the kit so every repo gets updates
            start = text.index("## Workflow")
            nxt = text.find("\n## ", start + 1)
            current = text[start:] if nxt < 0 else text[start:nxt + 1]
            wanted = workflow_block(template)
            if current.rstrip() != wanted.rstrip():
                changes.append("update '## Workflow' section of AGENTS.md to the kit version")
                if not a.dry_run:
                    rest = "" if nxt < 0 else text[nxt + 1:]
                    agents.write_text(text[:start] + wanted + rest, encoding="utf-8")
        else:
            changes.append("add '## Workflow' section to existing AGENTS.md")
            if not a.dry_run:
                lines = text.splitlines(keepends=True)
                head = 1 if lines and lines[0].startswith("# ") else 0
                body = "".join(lines[head:]).lstrip("\n")
                agents.write_text("".join(lines[:head]) + "\n" + workflow_block(template) + body, encoding="utf-8")

    cop = repo / ".github" / "copilot-instructions.md"
    block = (KIT / ".github" / "copilot-instructions.md").read_text(encoding="utf-8")
    block = block[block.index(BEGIN):block.index(END) + len(END)] + "\n"
    if not cop.exists():
        changes.append("create .github/copilot-instructions.md")
        if not a.dry_run:
            cop.parent.mkdir(parents=True, exist_ok=True)
            cop.write_text(block, encoding="utf-8")
    else:
        text = cop.read_text(encoding="utf-8")
        if BEGIN in text and END in text:
            new = text[:text.index(BEGIN)] + block.rstrip("\n") + text[text.index(END) + len(END):]
        else:
            new = block + "\n" + text
        if new != text:
            changes.append("add or refresh the kit block in .github/copilot-instructions.md")
            if not a.dry_run:
                cop.write_text(new, encoding="utf-8")

    extras = [(".agents/kit_check.py", True)]
    if a.with_ci:
        extras.append((".github/workflows/agent-kit-check.yml", False))
    for rel, overwrite in extras:
        src, dst = KIT / rel, repo / rel
        if not dst.exists() or (overwrite and not filecmp.cmp(src, dst, shallow=False)):
            changes.append(f"{'update' if dst.exists() else 'add'} {rel}")
            if not a.dry_run:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)

    if not a.dry_run:
        files = {}
        for name in SKILLS:
            for f in sorted((repo / ".agents" / "skills" / name).rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    files[f.relative_to(repo).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
        files[".agents/kit_check.py"] = hashlib.sha256((repo / ".agents/kit_check.py").read_bytes()).hexdigest()
        manifest = {"version": (KIT / "VERSION").read_text().strip(), "skills": SKILLS, "files": files}
        mpath = repo / ".agents" / "kit.json"
        old = mpath.read_text(encoding="utf-8") if mpath.exists() else ""
        new = json.dumps(manifest, indent=1, sort_keys=True) + "\n"
        if old != new:
            mpath.write_text(new, encoding="utf-8")
            changes.append("write .agents/kit.json (manifest for kit_check)")

    if a.kb:
        kbdir = Path(a.kb).expanduser().resolve()
        tool = KIT / ".agents" / "skills" / "knowledge-hub" / "scripts" / "kb.py"
        if not (kbdir / "MEMORY.md").is_file():
            print(f"--kb {kbdir} is not a knowledge base (no MEMORY.md); create one with `kb.py init`", file=sys.stderr)
            return 2
        if a.dry_run:
            changes.append(f"knowledge base {kbdir.name}: harvest inbox, project-sync, snapshot, write .agents/kb.json")
        else:
            import subprocess
            for args in (["harvest", str(repo)], ["project-sync"], ["snapshot", str(repo)]):
                r = subprocess.run([sys.executable, str(tool), "--kb", str(kbdir), *args], cwd=repo,
                                   capture_output=True, text=True)
                line = ((r.stdout.strip() or r.stderr.strip()).splitlines() or ["done"])[-1]
                if not line.startswith(("no inbox entries", "snapshot up to date", "nothing to sync")) \
                        and "is up to date" not in line:
                    changes.append(f"kb {args[0]}: {line}")
            try:
                relpath = Path(os.path.relpath(kbdir, repo)).as_posix()
            except ValueError:  # different drive on Windows
                relpath = str(kbdir)
            cfg = {"paths": [relpath, f"~/repos/{kbdir.name}", f"../{kbdir.name}"], "repo": kbdir.name}
            cpath = repo / ".agents" / "kb.json"
            new = json.dumps(cfg, indent=1) + "\n"
            if not cpath.exists() or cpath.read_text(encoding="utf-8") != new:
                cpath.write_text(new, encoding="utf-8")
                changes.append("write .agents/kb.json")

    print(("would " if a.dry_run else "") + ("change:\n  " + "\n  ".join(changes) if changes else "nothing to change"))
    if changes and not a.dry_run:
        if a.kb:
            print(f"knowledge base: publish its changes with `python {KIT.name}/.agents/skills/knowledge-hub/scripts/kb.py"
                  f" --kb {a.kb} publish`")
        print("next: run `python .agents/kit_check.py` in the repo, review `git status`, commit on a branch, open a PR.\n"
              "Then in Devin or Copilot run skill agents-md section A once to fill AGENTS.md for this repo.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
