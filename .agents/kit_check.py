#!/usr/bin/env python3
"""Check that the agent kit is installed correctly for BOTH Devin and GitHub Copilot in this repo.

  python .agents/kit_check.py          # human-readable report
  python .agents/kit_check.py --ci     # for CI / pre-merge: exit code 1 on any error (warnings never fail)
  python .agents/kit_check.py --kit ../devin-kit   # also say whether this repo is behind the shared kit

Checks (stdlib only, offline):
  1. Python >= 3.13 and git are available, and this is a git repo.
  2. Every kit skill exists in .agents/skills/<name>/SKILL.md (Devin and Copilot both read that folder),
     its frontmatter follows the Agent Skills spec (name = folder, lowercase-hyphen, <= 64 chars;
     description 1-1024 chars), its scripts compile, answer --help and pass a quick real run where one is
     known (SMOKE), its relative links resolve.
  3. Every skill named in AGENTS.md / copilot-instructions.md exists.
  4. .github/copilot-instructions.md exists and points Copilot to AGENTS.md.
  5. No skill name appears in two scanned folders (.github/skills, .claude/skills, .devin/skills, ...),
     which would show the same skill twice to Devin or Copilot.
  6. Files match the manifest written by sync_to_repo.py (.agents/kit.json): missing = error, edited = warning.
  7. The shared knowledge base (knowledge-hub) is reachable, or an offline snapshot exists; inbox size.
  8. AGENTS.md health via the agents-md skill (size, unfilled sections, stale facts).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):  # never crash on a Windows console code page
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

SKILL_ROOT = ".agents/skills"
OTHER_SKILL_DIRS = (".github/skills", ".claude/skills", ".devin/skills", ".cursor/skills", ".codex/skills",
                    ".cognition/skills", ".windsurf/skills", ".kiro/skills", ".codeium/skills")
# a cheap, read-only real run per script (--help alone misses runtime errors); {skill} = the skill's folder
SMOKE = {"lib_doc.py": ["json.dumps"], "repo_map.py": ["{skill}/scripts"],
         "test_matrix.py": ["{skill}/scripts/test_matrix.py"]}
MANIFEST = ".agents/kit.json"
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
errors: list[str] = []
warnings: list[str] = []


def err(msg: str) -> None:
    errors.append(msg)


def warn(msg: str) -> None:
    warnings.append(msg)


def frontmatter(text: str) -> dict:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    out = {}
    for line in text[3:end].splitlines():
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def check_skill(name: str, run_scripts: bool) -> str:
    folder = Path(SKILL_ROOT) / name
    md = folder / "SKILL.md"
    if not md.is_file():
        err(f"skill '{name}': {md.as_posix()} is missing (Devin and Copilot cannot load it)")
        return f"FAIL {name:<22} missing"
    text = md.read_text(encoding="utf-8", errors="replace")
    fm = frontmatter(text)
    status = "OK"
    if not fm:
        err(f"skill '{name}': SKILL.md has no '---' frontmatter block")
        return "FAIL"
    if fm.get("name") != name:
        err(f"skill '{name}': frontmatter name '{fm.get('name')}' must equal the folder name")
        status = "FAIL"
    if not NAME_RE.match(name) or len(name) > 64:
        err(f"skill '{name}': folder name must be lowercase letters, digits and single hyphens, max 64 chars")
        status = "FAIL"
    desc = fm.get("description", "")
    if not desc:
        err(f"skill '{name}': description is empty, so agents cannot tell when to use it")
        status = "FAIL"
    elif len(desc) > 1024:
        err(f"skill '{name}': description is {len(desc)} chars (max 1024)")
        status = "FAIL"
    # relative links in this skill's markdown files
    broken = 0
    for mdf in folder.rglob("*.md"):
        for target in re.findall(r"\]\(([^)\s]+)\)", mdf.read_text(encoding="utf-8", errors="replace")):
            if target.startswith(("http://", "https://", "#", "mailto:", "{")):
                continue
            path = target.split("#")[0]
            if path and not (mdf.parent / path).exists():
                broken += 1
                warn(f"skill '{name}': broken link {mdf.relative_to(folder).as_posix()} -> {target}")
    # scripts compile and run --help
    scripts = sorted((folder / "scripts").glob("*.py")) if (folder / "scripts").is_dir() else []
    for s in scripts:
        try:  # in-memory compile: no .pyc written, works on read-only checkouts
            compile(s.read_text(encoding="utf-8", errors="replace"), str(s), "exec")
        except SyntaxError as e:
            err(f"skill '{name}': {s.name} does not compile on Python {sys.version.split()[0]} (line {e.lineno}: {e.msg})")
            status = "FAIL"
            continue
        if run_scripts:
            runs = [["--help"]] + ([[x.format(skill=folder.as_posix()) for x in SMOKE[s.name]]] if s.name in SMOKE else [])
            for args in runs:
                try:
                    r = subprocess.run([sys.executable, str(s), *args], capture_output=True, text=True, timeout=30)
                    if r.returncode != 0:
                        err(f"skill '{name}': `{s.name} {' '.join(args)}` failed: "
                            f"{(r.stderr or r.stdout).strip().splitlines()[-1:]}")
                        status = "FAIL"
                        break
                except subprocess.TimeoutExpired:
                    warn(f"skill '{name}': `{s.name} {' '.join(args)}` took over 30s")
    detail = f"{len(scripts)} script(s) run" if scripts else "no scripts"
    if broken:
        detail += f", {broken} broken link(s)"
    return f"{status:<4} {name:<22} {detail}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ci", action="store_true", help="exit 1 on errors (warnings never fail)")
    ap.add_argument("--kit", help="path to the shared kit repo, to report if this repo is behind it")
    ap.add_argument("--no-run", action="store_true", help="only compile scripts, don't run --help")
    a = ap.parse_args()

    # 1. environment
    if sys.version_info < (3, 13):
        err(f"Python {sys.version.split()[0]} is too old; the kit needs 3.13+ (on Windows try `py -3.13`)")
    git = shutil.which("git")
    top = ""
    if not git:
        err("git is not on PATH; the scripts need it")
    else:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip()
        if not top:
            err("not inside a git repository")
    root = Path(top) if top else Path(__file__).resolve().parent.parent
    os.chdir(root)

    manifest = {}
    if Path(MANIFEST).is_file():
        try:
            manifest = json.loads(Path(MANIFEST).read_text(encoding="utf-8"))
        except ValueError:
            err(f"{MANIFEST} is not valid JSON; re-run sync_to_repo.py")
    found = sorted(p.parent.name for p in Path(SKILL_ROOT).glob("*/SKILL.md"))
    expected = sorted(set(manifest.get("skills", [])) | set(found))
    print(f"kit_check: kit {manifest.get('version', '(no manifest)')} | python {sys.version.split()[0]} | "
          f"git {'ok' if git else 'MISSING'} | repo {root.name}")

    # 2. skills
    print(f"skills in {SKILL_ROOT}/ (read by Devin and by Copilot):")
    if not expected:
        err(f"no skills found in {SKILL_ROOT}/; run sync_to_repo.py from the shared kit")
    for name in expected:
        print("  " + check_skill(name, not a.no_run))

    # 3. skills referenced by instruction files
    refs: dict[str, set[str]] = {}
    for f in ("AGENTS.md", ".github/copilot-instructions.md"):
        if Path(f).is_file():
            t = Path(f).read_text(encoding="utf-8", errors="replace")
            names = set(re.findall(r"skills?\s+`([a-z0-9][a-z0-9-]*)`", t))
            names |= set(re.findall(r"\.agents/skills/([a-z0-9][a-z0-9-]*)", t))
            names |= {n for n in re.findall(r"`([a-z0-9]+(?:-[a-z0-9]+)+)`", t) if n in expected or n in manifest.get("skills", [])}
            refs[f] = names
            for n in sorted(names - set(found)):
                err(f"{f} tells agents to use skill '{n}', but {SKILL_ROOT}/{n}/SKILL.md does not exist")
    if not Path("AGENTS.md").is_file():
        err("AGENTS.md is missing: Devin and Copilot get no repo rules (run sync_to_repo.py)")
    elif "## Workflow" not in Path("AGENTS.md").read_text(encoding="utf-8", errors="replace"):
        warn("AGENTS.md has no '## Workflow' section, so agents are never told to use the skills")
    print("instruction files: " + (", ".join(f"{f} -> {len(n)} skill(s)" for f, n in refs.items()) or "none"))

    # 4. Copilot pointer
    cop = Path(".github/copilot-instructions.md")
    if not cop.is_file():
        warn("no .github/copilot-instructions.md: Copilot chat in Visual Studio, JetBrains, Xcode, Eclipse and on "
             "github.com, and code review in the IDEs, read only this file, not AGENTS.md")
    elif "AGENTS.md" not in cop.read_text(encoding="utf-8", errors="replace"):
        warn(".github/copilot-instructions.md does not mention AGENTS.md; Copilot may miss the rules")
    vs = Path(".vscode/settings.json")
    if vs.is_file():
        txt = vs.read_text(encoding="utf-8", errors="replace")
        for key in re.findall(r'"([\w.]*(?:[Aa]gents[Mm]d|[Aa]gent[Ss]kills?|[Ii]nstructions[\w]*))"\s*:\s*false', txt):
            warn(f".vscode/settings.json sets {key} = false; Copilot in VS Code may ignore AGENTS.md or skills")

    # 5. duplicates across scanned skill folders
    seen: dict[str, list[str]] = {}
    for d in (SKILL_ROOT, *OTHER_SKILL_DIRS):
        for md in Path(d).glob("*/SKILL.md"):
            n = frontmatter(md.read_text(encoding="utf-8", errors="replace")).get("name") or md.parent.name
            seen.setdefault(n, []).append(d)
    dups = {n: ds for n, ds in seen.items() if len(ds) > 1}
    for n, ds in sorted(dups.items()):
        err(f"skill '{n}' exists in {', '.join(ds)}: Devin/Copilot will load it twice; keep only {SKILL_ROOT}")
    print(f"duplicates across {1 + len(OTHER_SKILL_DIRS)} skill folders: {len(dups) or 'none'}")

    # 6. integrity vs manifest
    files = manifest.get("files", {})
    missing = [p for p in files if not Path(p).is_file()]
    edited = [p for p in files if Path(p).is_file() and sha256(Path(p)) != files[p]]
    for p in missing:
        err(f"kit file missing: {p} (re-run sync_to_repo.py)")
    if edited:
        warn(f"{len(edited)} kit file(s) edited since sync (fine if intended; sync will overwrite them): "
             + ", ".join(edited[:5]) + (" ..." if len(edited) > 5 else ""))
    print(f"integrity vs {MANIFEST}: " + (f"{len(files)} files, {len(missing)} missing, {len(edited)} edited"
                                          if files else "no manifest (repo not installed with sync_to_repo.py)"))
    if a.kit:
        kv = Path(a.kit, "VERSION")
        if kv.is_file():
            latest = kv.read_text().strip()
            if latest != manifest.get("version"):
                warn(f"repo has kit {manifest.get('version')}, shared kit is {latest}: run sync_to_repo.py")
            print(f"shared kit version: {latest}")

    # 7. shared knowledge base
    kbtool = Path(SKILL_ROOT, "knowledge-hub", "scripts", "kb.py")
    if kbtool.is_file() and (Path(".agents/kb.json").is_file() or Path(".agents/kb").is_dir()):
        r = subprocess.run([sys.executable, str(kbtool), "where"], capture_output=True, text=True)
        first = (r.stdout.strip().splitlines() or ["?"])[0]
        print(first.replace("knowledge base:", "knowledge base (knowledge-hub):"))
        if r.returncode:
            warn("knowledge base not reachable and no snapshot: run sync_to_repo.py --kb <clone>, or clone the KB "
                 "next to this repo")
        inbox = Path(".agents/kb-inbox.md")
        n = sum(1 for l in inbox.read_text(encoding="utf-8").splitlines() if l.startswith("- ")) if inbox.is_file() else 0
        if n:
            print(f"knowledge inbox: {n} entr{'y' if n == 1 else 'ies'} waiting for `kb.py harvest`")

    # 8. AGENTS.md health
    am = Path(SKILL_ROOT, "agents-md", "scripts", "agents_md.py")
    if am.is_file() and Path("AGENTS.md").is_file():
        r = subprocess.run([sys.executable, str(am), "check"], capture_output=True, text=True)
        last = (r.stdout.strip().splitlines() or ["?"])[-1]
        print(f"AGENTS.md health: {last}")
        if r.returncode:
            kinds = [l.split(":")[0] for l in r.stdout.splitlines()[1:-1] if ":" in l]
            summary = ", ".join(f"{kinds.count(k)} {k}" for k in dict.fromkeys(kinds))
            warn(f"AGENTS.md needs attention ({summary}); run skill agents-md "
                 f"(details: python {am.as_posix()} check)")

    for w in warnings:
        print("WARN  " + w)
    for e in errors:
        print("ERROR " + e)
    verdict = "FAIL" if errors else "OK"
    print(f"verdict: {verdict} ({len(errors)} error(s), {len(warnings)} warning(s))")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
