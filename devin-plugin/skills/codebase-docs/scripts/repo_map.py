#!/usr/bin/env python3
"""Compact, always-fresh map of a Python codebase, generated from the current code.

Stdlib only, works offline. Use it instead of opening many files or trusting stale docs.

  repo_map.py [PATH ...]            # public classes/functions with signatures + 1st doc line
  repo_map.py src/pkg --query recon # only files/symbols whose name or doc matches
  repo_map.py . --private           # include _private helpers
"""
from __future__ import annotations

import argparse
import ast
import os
import subprocess
from pathlib import Path
import sys


for _stream in (sys.stdout, sys.stderr):  # never crash on a Windows console code page
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

SKIP_DIRS = {
    "venv", "env", "node_modules", "__pycache__", "build", "dist", "site-packages",
    "migrations", "target", "htmlcov",
}
KEEP_DUNDER = {"__init__", "__call__"}


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return ""


def iter_py(paths: list[str]):
    for raw in paths:
        p = Path(raw)
        if p.is_file() and p.suffix == ".py":
            yield p
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted(
                d for d in dirs
                if d not in SKIP_DIRS and not d.startswith(".") and not d.endswith(".egg-info")
            )
            for f in sorted(files):
                if f.endswith(".py"):
                    yield Path(root) / f


def doc1(node) -> str:
    doc = ast.get_docstring(node)
    return doc.strip().splitlines()[0].strip()[:120] if doc else ""


def short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def signature(fn) -> str:
    kind = "async def" if isinstance(fn, ast.AsyncFunctionDef) else "def"
    ret = f" -> {ast.unparse(fn.returns)}" if fn.returns else ""
    decos = " ".join("@" + short(ast.unparse(d), 40) for d in fn.decorator_list)
    sig = short(f"{kind} {fn.name}({ast.unparse(fn.args)}){ret}", 180)
    return f"{decos} {sig}".strip()


def visible(name: str, private: bool) -> bool:
    return private or not name.startswith("_") or name in KEEP_DUNDER


def matches(q: str | None, *texts: str) -> bool:
    return q is None or any(q in t.lower() for t in texts if t)


def describe_file(path: Path, q: str | None, private: bool) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError as e:
        return [f"## {path}  [syntax error line {e.lineno}]"]

    file_hit = matches(q, str(path).lower(), doc1(tree).lower())
    q_eff = None if file_hit else q
    body: list[str] = []
    consts: list[str] = []
    is_entry = False

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and visible(node.name, private):
            if matches(q_eff, node.name.lower(), doc1(node).lower()):
                d = doc1(node)
                body.append(f"- {signature(node)}" + (f"  # {d}" if d else ""))
        elif isinstance(node, ast.ClassDef) and visible(node.name, private):
            methods = []
            for m in node.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and visible(m.name, private):
                    if matches(q_eff, m.name.lower(), doc1(m).lower(), node.name.lower()):
                        d = doc1(m)
                        methods.append(f"  - {signature(m)}" + (f"  # {d}" if d else ""))
            cls_hit = matches(q_eff, node.name.lower(), doc1(node).lower())
            if cls_hit or methods:
                bases = ", ".join(short(ast.unparse(b), 40) for b in node.bases)
                d = doc1(node)
                body.append(f"- class {node.name}({bases})" + (f"  # {d}" if d else ""))
                body.extend(methods)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name) and t.id.isupper() and matches(q_eff, t.id.lower()):
                    consts.append(t.id)
        elif isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            is_entry = True

    if not body and not consts and not (file_hit and q):
        return []
    header = f"## {path}" + ("  [entrypoint]" if is_entry else "")
    if doc1(tree):
        header += f"  - {doc1(tree)}"
    out = [header]
    if consts:
        out.append("- consts: " + ", ".join(consts[:12]) + (" ..." if len(consts) > 12 else ""))
    return out + body


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", default=["."])
    ap.add_argument("--query", "-q", help="case-insensitive filter on path, symbol name or docstring")
    ap.add_argument("--private", action="store_true", help="include _private symbols")
    ap.add_argument("--max-chars", type=int, default=20000)
    a = ap.parse_args()
    q = a.query.lower() if a.query else None

    sections, n_files = [], 0
    for f in iter_py(a.paths):
        n_files += 1
        lines = describe_file(f, q, a.private)
        if lines:
            sections.append("\n".join(lines))

    sha = git("rev-parse", "--short", "HEAD") or "no-git"
    branch = git("rev-parse", "--abbrev-ref", "HEAD") or "-"
    dirty = " +uncommitted" if git("status", "--porcelain") else ""
    head = (f"# repo map @ {sha} ({branch}{dirty}) | scanned {n_files} .py files, "
            f"{len(sections)} shown" + (f" | query={a.query!r}" if a.query else ""))
    text = head + "\n\n" + "\n\n".join(sections)
    if len(text) > a.max_chars:
        text = text[: a.max_chars] + "\n\n... [truncated: narrow PATH or add --query]"
    print(text)


if __name__ == "__main__":
    main()
