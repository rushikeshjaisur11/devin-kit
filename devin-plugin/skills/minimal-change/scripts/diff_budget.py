#!/usr/bin/env python3
"""Measure the current change against a size budget and flag non-minimal patterns.

Compares the working tree (commits + staged + unstaged + untracked) with merge-base(BASE, HEAD).
Exit 0 = OK, 1 = REVIEW (over budget or something to clean up). Stdlib only, offline.
Also flags: secrets in added lines, .env files, files over 1 MB, debug leftovers, removed assertions,
new skip/xfail/.only, new lint/type suppressions, edited test/lint/coverage config, new dependencies.

  diff_budget.py                                # defaults: 5 source files, 150 source lines
  diff_budget.py --max-files 3 --max-lines 80
  diff_budget.py --scope 'src/recon/*' --scope 'tests/*'   # flag files outside the task scope
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path


for _stream in (sys.stdout, sys.stderr):  # never crash on a Windows console code page
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

BASES = ("origin/main", "origin/master", "origin/develop", "main", "master", "develop")
DEP_FILES = ("requirements*.txt", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile*",
             "poetry.lock", "uv.lock", "environment*.yml", "package.json", "pom.xml", "build.gradle*")
CHECK_CONFIGS = (".flake8", "ruff.toml", ".ruff.toml", ".pylintrc", "pylintrc", "mypy.ini", ".coveragerc",
                 "pytest.ini", "tox.ini", "setup.cfg", ".eslintrc*", "eslint.config.*",
                 "jest.config.*", "vitest.config.*", "tsconfig*.json", ".pre-commit-config.yaml")
CODE_EXT = (".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
DEBUG_RE = re.compile(r"^\s*(print\(|breakpoint\(\)|import pdb|pdb\.set_trace|console\.log|debugger;?\s*$)")
SKIP_RE = re.compile(r"pytest\.mark\.(skip|xfail)|@unittest\.skip|\.skip\(|\.only\(|\b(fdescribe|fit|xdescribe|xit)\(")
ASSERT_RE = re.compile(r"\bassert|\bexpect\(|\.should\b")
SUPPRESS_RE = re.compile(r"#\s*(noqa|type:\s*ignore|pragma:\s*no\s*cover|pylint:\s*disable)"
                         r"|eslint-disable|@ts-(ignore|nocheck|expect-error)")
SECRET_RE = re.compile(
    r"AKIA[0-9A-Z]{16}|\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|\bsk-[A-Za-z0-9_-]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|(?i:(password|passwd|secret|api[_-]?key|access[_-]?key|token)['\"]?\s*[:=]\s*['\"][^'\"\s]{8,}['\"])"
    r"|://[^/\s:@'\"]+:[^@\s'\"]{3,}@")
BIG_FILE = 1_000_000  # bytes; larger files bloat the repo and every clone
JUNK_PARTS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".ipynb_checkpoints", ".tox"}


def is_junk(path: str) -> bool:
    p = Path(path)
    return p.suffix in (".pyc", ".pyo") or bool(JUNK_PARTS.intersection(p.parts))


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


KNOWLEDGE = ("AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md")
KNOWLEDGE_DIRS = (".agents/", ".devin/", ".github/skills/", ".github/instructions/")


def is_knowledge(path: str) -> bool:
    """Agent rules/skills/facts: expected workflow output, not counted against the code budget."""
    return path in KNOWLEDGE or path.startswith(KNOWLEDGE_DIRS)


def is_test(path: str) -> bool:
    p = Path(path)
    return (p.name.startswith("test_") or p.stem.endswith("_test") or p.name == "conftest.py"
            or bool({"tests", "test", "__tests__", "spec"} & set(p.parts[:-1]))
            or ".test." in p.name or ".spec." in p.name)


def numstat(*extra: str, ref: str) -> tuple[dict[str, tuple[int, int]], dict[str, str]]:
    """({new path: (added, deleted)}, {new path: old path} for renames)."""
    out, renamed = {}, {}
    toks = git("diff", "--numstat", "-z", "-M", *extra, ref).split("\0")
    i = 0
    while i < len(toks) and toks[i]:
        add, dele, path = toks[i].split("\t", 2)
        i += 1
        if not path:  # rename: old and new path follow as separate fields
            old, path = toks[i], toks[i + 1]
            renamed[path] = old
            i += 2
        out[path] = (int(add) if add != "-" else 0, int(dele) if dele != "-" else 0)
    return out, renamed


def diff_lines(ref: str, path: str, old: str | None, sign: str) -> list[str]:
    paths = [old, path] if old else [path]
    diff = git("diff", "-U0", "-M", ref, "--", *paths).splitlines()
    return [l[1:] for l in diff if l.startswith(sign) and not l.startswith(sign * 3)]


def added_lines(ref: str, path: str, untracked: bool, old: str | None = None) -> list[str]:
    if untracked:
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
    return diff_lines(ref, path, old, "+")


def removed_lines(ref: str, path: str, old: str | None = None) -> list[str]:
    return diff_lines(ref, path, old, "-")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base")
    ap.add_argument("--max-files", type=int, default=5, help="max non-test files changed")
    ap.add_argument("--max-lines", type=int, default=150, help="max non-test lines added+removed")
    ap.add_argument("--scope", action="append", default=[], help="glob(s) the task is allowed to touch")
    a = ap.parse_args()

    top = git("rev-parse", "--show-toplevel").strip()
    if not top:
        print("not a git repo", file=sys.stderr)
        return 2
    os.chdir(top)

    base = a.base or next((r for r in BASES if git("rev-parse", "--verify", "--quiet", r).strip()), "HEAD")
    mb = git("merge-base", base, "HEAD").strip() or base
    stats, renamed = numstat(ref=mb)
    stats_w, _ = numstat("-w", ref=mb)
    new_files = set(git("diff", "--name-only", "--diff-filter=A", mb).splitlines())
    untracked = {u for u in git("ls-files", "--others", "--exclude-standard").splitlines() if not is_junk(u)}
    for u in untracked:
        try:
            stats[u] = (len(Path(u).read_text(encoding="utf-8", errors="replace").splitlines()), 0)
        except OSError:
            stats[u] = (0, 0)
        stats_w[u] = stats[u]
    new_files |= untracked

    know = {p: s for p, s in stats.items() if is_knowledge(p)}
    src = {p: s for p, s in stats.items() if not is_test(p) and p not in know}
    tst = {p: s for p, s in stats.items() if is_test(p) and p not in know}
    src_lines = sum(a_ + d for a_, d in src.values())
    tst_lines = sum(a_ + d for a_, d in tst.values())

    fix, review = [], []
    ws_only = [p for p, s in stats.items() if sum(s) and sum(stats_w.get(p, (0, 0))) == 0]
    if ws_only:
        fix.append("whitespace/format-only changes (revert with `git checkout " + mb[:10] + " -- <file>`): "
                   + ", ".join(ws_only))
    for p in stats:
        if is_knowledge(p):
            continue
        if not Path(p).is_file():  # deleted
            if is_test(p) and p.endswith(CODE_EXT):
                review.append(f"test file deleted: {p} - say in the PR why its cases are no longer needed")
            continue
        name = Path(p).name
        if name.startswith(".env") and not name.endswith((".example", ".sample", ".template", ".dist")):
            fix.append(f"{p}: environment files hold secrets; don't commit it (add it to .gitignore)")
        if os.path.getsize(p) > BIG_FILE:
            review.append(f"{p} is {os.path.getsize(p) // 1024} KB; large files bloat every clone (keep it out of git?)")
        added = added_lines(mb, p, p in untracked, renamed.get(p))
        secrets = [l.strip()[:60] for l in added if SECRET_RE.search(l)]
        if secrets:
            msg = f"possible secret in {p}: {secrets[:2]} - remove it, rotate it if real, read it from an env var"
            (review if is_test(p) else fix).append(msg)
        if any(fnmatch.fnmatch(name, g) for g in CHECK_CONFIGS):
            review.append(f"test/lint/type config changed in {p}: make sure no check was loosened or disabled")
        if not p.endswith(CODE_EXT):
            continue
        if not is_test(p):
            cli = re.search(r"__main__|argparse|sys\.argv", Path(p).read_text(encoding="utf-8", errors="replace"))
            dbg = [l.strip() for l in added if DEBUG_RE.match(l) and not (cli and "print(" in l)]  # CLI output
            if dbg:
                fix.append(f"debug leftovers in {p}: {dbg[:3]}")
        else:
            gone = [l.strip() for l in removed_lines(mb, p, renamed.get(p)) if ASSERT_RE.search(l)]
            if gone and p not in untracked:
                review.append(f"assertions removed from {p} ({len(gone)}) - make sure tests were not weakened")
            skips = [l.strip() for l in added if SKIP_RE.search(l)]
            if skips:
                review.append(f"new skip/xfail/only in {p}: {skips[:2]}")
        suppress = [l.strip() for l in added if SUPPRESS_RE.search(l)]
        if suppress:
            review.append(f"new lint/type/coverage suppression in {p}: {suppress[:2]} - fix the cause instead?")
        todo = [l.strip() for l in added if re.search(r"(#|//)\s*(TODO|FIXME|XXX)", l)]
        if todo:
            review.append(f"new TODO/FIXME in {p}: {todo[:2]}")
    deps = [p for p in stats if any(fnmatch.fnmatch(Path(p).name, g) for g in DEP_FILES)]
    if deps:
        review.append("dependency/build files changed (is a new dependency really needed?): " + ", ".join(deps))
    new_src = sorted(p for p in new_files if not is_test(p) and not is_knowledge(p))
    if new_src:
        review.append("new non-test files (could an existing module hold this?): " + ", ".join(new_src))
    if a.scope:
        outside = [p for p in stats if not is_knowledge(p) and not any(fnmatch.fnmatch(p, g) for g in a.scope)]
        if outside:
            fix.append("outside task scope: " + ", ".join(outside))

    over = len(src) > a.max_files or src_lines > a.max_lines
    print(f"base: {base} (merge-base {mb[:10]})")
    print(f"source: {len(src)} files, {src_lines} lines changed (budget {a.max_files} files / {a.max_lines} lines)")
    print(f"tests:  {len(tst)} files, {tst_lines} lines changed")
    if know:
        print(f"agent knowledge (not counted): {len(know)} files")
    for p, (ad, de) in sorted(stats.items(), key=lambda kv: -sum(kv[1])):
        kind = "K" if p in know else "T" if is_test(p) else "S"
        note = "  (new)" if p in new_files else f"  (renamed from {renamed[p]})" if p in renamed else ""
        print(f"  {kind} +{ad:<4} -{de:<4} {p}{note}")
    if over:
        fix.append("OVER BUDGET: remove anything not required by the task, or justify each extra file in the PR")
    for m in fix:
        print("FIX:    " + m)
    for m in review:
        print("REVIEW: " + m)
    verdict = "OK" if not fix and not review else "REVIEW"
    print(f"verdict: {verdict}")
    return 0 if verdict == "OK" else 1


if __name__ == "__main__":
    sys.exit(main())
