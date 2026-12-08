#!/usr/bin/env python3
"""Find the pytest files affected by your change, so you run those instead of the whole suite.

Changed files = everything differing from merge-base(BASE, HEAD): commits, staged, unstaged
and untracked. They are mapped through the project's import graph (transitively) to test
files. conftest.py changes pull in every test below them. Non-.py changes (SQL, YAML, JSON
fixtures) are matched by file name mentioned in .py files. Stdlib only, offline.

  affected_tests.py                 # base auto-detected (origin/main, main, master, ...)
  affected_tests.py --base develop
  affected_tests.py --run           # also run pytest on the result
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import os
import subprocess
import sys
from collections import defaultdict, deque
from pathlib import Path


for _stream in (sys.stdout, sys.stderr):  # never crash on a Windows console code page
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

SKIP_DIRS = {"venv", "env", "node_modules", "__pycache__", "build", "dist", "site-packages"}
BASES = ("origin/main", "origin/master", "origin/develop", "main", "master", "develop")
TEST_GLOBS = ("test_*.py", "*_test.py")
JUNK_PARTS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".ipynb_checkpoints", ".tox"}


def is_junk(path: str) -> bool:
    p = Path(path)
    return p.suffix in (".pyc", ".pyo") or bool(JUNK_PARTS.intersection(p.parts))


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def pick_base(base: str | None) -> str:
    if base:
        return base
    for ref in BASES:
        if git("rev-parse", "--verify", "--quiet", ref).strip():
            return ref
    return "HEAD"


def changed_files(base: str) -> tuple[str, list[str]]:
    mb = git("merge-base", base, "HEAD").strip() or base
    files = set(git("diff", "--name-only", mb).splitlines())
    files |= set(git("ls-files", "--others", "--exclude-standard").splitlines())
    return mb, sorted(f for f in files if f.strip() and not is_junk(f))


def is_test(p: Path) -> bool:
    return any(fnmatch.fnmatch(p.name, g) for g in TEST_GLOBS)


def project_files(root: Path) -> list[Path]:
    out = []
    for r, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        out += [Path(r, f).relative_to(root) for f in files if f.endswith(".py")]
    return out


def module_names(rel: Path, root: Path) -> set[str]:
    """Every dotted name this file could be imported as."""
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return set()
    names = {".".join(parts[i:]) for i in range(len(parts)) if len(parts) - i >= 2}
    names.add(".".join(parts))
    # import root = first ancestor without __init__.py (how sys.path / pytest rootdir works)
    d, start = rel.parent, len(rel.parent.parts)
    while d.parts and (root / d / "__init__.py").exists():
        d, start = d.parent, start - 1
    names.add(".".join(parts[start:]) or parts[-1])
    return names


def own_package(rel: Path, root: Path) -> list[str]:
    best = min(module_names(rel, root), key=lambda n: n.count("."), default="")
    parts = best.split(".") if best else []
    return parts if rel.name == "__init__.py" else parts[:-1]


def imports_of(rel: Path, root: Path) -> set[str]:
    try:
        tree = ast.parse((root / rel).read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError):
        return set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                pkg = own_package(rel, root)
                keep = len(pkg) - (node.level - 1)
                base = pkg[:keep] if keep >= 0 else []
                base_name = ".".join(base + (node.module.split(".") if node.module else []))
            else:
                base_name = node.module or ""
            if base_name:
                found.add(base_name)
            for a in node.names:
                if a.name != "*":
                    found.add(f"{base_name}.{a.name}" if base_name else a.name)
    expanded = set()
    for name in found:  # importing a.b.c also executes a and a.b
        p = name.split(".")
        expanded |= {".".join(p[: i + 1]) for i in range(len(p))}
    return expanded


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", help="git ref to compare against (default: auto)")
    ap.add_argument("--run", action="store_true", help="run pytest on the affected tests")
    ap.add_argument("--full-suite-threshold", type=int, default=40,
                    help="suggest the full suite when more test files than this are affected")
    a = ap.parse_args()

    top = git("rev-parse", "--show-toplevel").strip()
    if not top:
        print("not a git repo", file=sys.stderr)
        return 2
    root = Path(top)
    os.chdir(root)

    base = pick_base(a.base)
    mb, changed = changed_files(base)
    files = project_files(root)
    by_name: dict[str, set[Path]] = defaultdict(set)
    for f in files:
        for n in module_names(f, root):
            by_name[n].add(f)

    rdeps: dict[Path, set[Path]] = defaultdict(set)
    for f in files:
        for name in imports_of(f, root):
            for target in by_name.get(name, ()):
                if target != f:
                    rdeps[target].add(f)

    seeds: set[Path] = set()
    deleted_names: set[str] = set()
    other: list[str] = []
    for c in changed:
        p = Path(c)
        if p.suffix == ".py":
            if (root / p).exists():
                seeds.add(p)
            else:
                deleted_names |= module_names(p, root)
        else:
            other.append(c)
            hits = git("grep", "-l", "-F", p.name, "--", "*.py").splitlines()
            seeds |= {Path(h) for h in hits[:50]}
    if deleted_names:
        seeds |= {f for f in files if imports_of(f, root) & deleted_names}

    reached, queue = set(seeds), deque(seeds)
    while queue:
        for dep in rdeps.get(queue.popleft(), ()):
            if dep not in reached:
                reached.add(dep)
                queue.append(dep)

    tests = {f for f in reached if is_test(f)}
    for f in reached:
        if f.name == "conftest.py":
            tests |= {t for t in files if is_test(t) and f.parent in t.parents}
    tests = sorted(tests)

    py_changed = [c for c in changed if c.endswith(".py")]
    print(f"base: {base} (merge-base {mb[:10]})")
    print(f"changed: {len(changed)} files ({len(py_changed)} .py, {len(other)} other)")
    if not changed:
        print("NO_CHANGES")
        return 0
    if not tests:
        print("NO_MAPPED_TESTS - no test imports the changed code. Add a focused test, "
              "or run the suite for the package you touched.")
        return 0

    print(f"affected test files ({len(tests)}):")
    for t in tests:
        print(f"  {t}")
    if len(tests) > a.full_suite_threshold:
        print(f"NOTE: >{a.full_suite_threshold} test files affected (shared code changed). "
              "Run the full suite once instead.")
    cmd = [sys.executable, "-m", "pytest", "-q", "-x", *map(str, tests)]
    print("run:\n  python -m " + " ".join(cmd[2:]))
    if a.run:
        return subprocess.call(cmd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
