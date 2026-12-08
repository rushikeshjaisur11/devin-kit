#!/usr/bin/env python3
"""Prove your tests catch bugs: break the changed code on purpose and check that a test fails.

Each mutant is one small bug on a line you changed (non-test .py files only):
  `<` -> `<=`, `==` -> `!=`, `in` -> `not in`, `is` -> `is not`, `and` -> `or`, drop a `not`,
  `+` -> `-`, `*` -> `/`, `+=` -> `-=`, int n -> n + 1, True <-> False, `return x` -> `return None`.
The tests run once per mutant. KILLED = a test failed (good). SURVIVED = all tests still pass, so
that bug would ship: add a test that fails for it, or say in the PR why the mutant is equivalent.

Files are changed in place (so editable installs see them) and always restored, also on Ctrl-C;
a backup is kept under .git/ and restored on the next run if the process was killed.
Run it with the project's interpreter (its venv). Tests must pass before it starts.

  mutate.py                          # tests: the affected tests from affected_tests.py (pytest)
  mutate.py --cmd "python -m pytest -q tests/test_calc.py"
  mutate.py --list                   # show the mutants, run nothing
  mutate.py --base develop --max 40
Exit 0 = every mutant killed, 1 = survivors, 2 = could not run.
"""
from __future__ import annotations

import argparse
import ast
import copy
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path


for _stream in (sys.stdout, sys.stderr):  # never crash on a Windows console code page
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

BASES = ("origin/main", "origin/master", "origin/develop", "main", "master", "develop")
SKIP_DIRS = {"venv", ".venv", "env", "node_modules", "site-packages", "migrations"}
LOG_CALLS = {"print", "debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
        ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.And: ast.Or, ast.Or: ast.And,
        ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult, ast.FloorDiv: ast.Mult}
PRIORITY = {"compare": 0, "bool": 1, "not": 2, "return": 3, "math": 4, "const": 5}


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


def is_test(path: str) -> bool:
    p = Path(path)
    return (p.name.startswith("test_") or p.stem.endswith("_test") or p.name == "conftest.py"
            or bool({"tests", "test"} & set(p.parts[:-1])))


def added_lines(mb: str, path: str, untracked: bool) -> set[int]:
    if untracked:
        return set(range(1, len(Path(path).read_text(encoding="utf-8", errors="replace").splitlines()) + 1))
    out = set()
    for m in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", git("diff", "-U0", "-M", mb, "--", path), re.M):
        start, count = int(m.group(1)), int(m.group(2)) if m.group(2) is not None else 1
        out.update(range(start, start + count))
    return out


# ---------- finding mutants ----------
def skipped_nodes(tree: ast.AST) -> set[int]:
    """ids of nodes where a mutation means nothing: annotations, docstrings, log/print arguments, __main__ guard."""
    out: set[int] = set()

    def cover(node):
        if node is not None:
            out.update(id(n) for n in ast.walk(node))
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cover(n.returns)
            for arg in (*n.args.posonlyargs, *n.args.args, *n.args.kwonlyargs, n.args.vararg, n.args.kwarg):
                cover(arg.annotation if arg else None)
        elif isinstance(n, ast.AnnAssign):
            cover(n.annotation)
        elif isinstance(n, ast.Call):
            f = n.func
            if (f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else "") in LOG_CALLS:
                cover(n)
        elif isinstance(n, ast.Compare) and "__name__" in ast.unparse(n):
            cover(n)
        elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets):
            cover(n)
    return out


def candidates(tree: ast.AST, lines: set[int]) -> list[tuple[int, int, str, str]]:
    """(walk index, line, kind, op) for every mutation on the given lines."""
    skip, out = skipped_nodes(tree), []
    for i, n in enumerate(ast.walk(tree)):
        line = getattr(n, "lineno", None)
        if line not in lines or id(n) in skip:
            continue
        if isinstance(n, ast.Compare):
            out += [(i, line, "compare", str(k)) for k, op in enumerate(n.ops) if type(op) in SWAP]
        elif isinstance(n, ast.BoolOp):
            out.append((i, line, "bool", "swap"))
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            out.append((i, line, "not", "drop"))
        elif isinstance(n, ast.Return) and n.value is not None and not (
                isinstance(n.value, ast.Constant) and n.value.value is None):
            out.append((i, line, "return", "none"))
        elif isinstance(n, (ast.BinOp, ast.AugAssign)) and type(n.op) in SWAP:
            out.append((i, line, "math", "swap"))
        elif isinstance(n, ast.Constant) and type(n.value) in (int, bool):
            out.append((i, line, "const", "flip"))
    return out


def replace(tree: ast.AST, old: ast.AST, new: ast.AST) -> None:
    for parent in ast.walk(tree):
        for field, value in ast.iter_fields(parent):
            if value is old:
                setattr(parent, field, new)
                return
            if isinstance(value, list) and any(v is old for v in value):
                value[[id(v) for v in value].index(id(old))] = new
                return


def apply(tree: ast.AST, idx: int, kind: str, op: str) -> tuple[str, str, str]:
    """Mutate a copy of `tree`; return (new source, before, after)."""
    t = copy.deepcopy(tree)
    node = list(ast.walk(t))[idx]
    before = ast.unparse(node)
    if kind == "compare":
        k = int(op)
        node.ops[k] = SWAP[type(node.ops[k])]()
    elif kind in ("bool", "math"):
        node.op = SWAP[type(node.op)]()
    elif kind == "not":
        replace(t, node, node.operand)
        node = node.operand
    elif kind == "return":
        node.value = ast.Constant(value=None)
    elif isinstance(node.value, bool):
        node.value = not node.value
    else:
        node.value = node.value + 1
    after = ast.unparse(node)
    return ast.unparse(ast.fix_missing_locations(t)) + "\n", before, after


def spread(found: list[tuple], limit: int) -> list[tuple]:
    """Up to `limit` mutants: the strongest kind on each line first, then the next round."""
    by_line: dict[tuple[str, int], list[tuple]] = {}
    for c in sorted(found, key=lambda c: PRIORITY[c[3]]):
        by_line.setdefault((c[0], c[2]), []).append(c)
    out, rnd = [], 0
    while len(out) < limit and any(len(v) > rnd for v in by_line.values()):
        layer, room = [v[rnd] for _, v in sorted(by_line.items()) if len(v) > rnd], limit - len(out)
        out += layer if len(layer) <= room else [layer[k * len(layer) // room] for k in range(room)]  # even spread
        rnd += 1
    return sorted(out, key=lambda c: (c[0], c[2]))


# ---------- running ----------
class Restorer:
    """Keeps originals in .git/devin-kit-mutate/ until they are back in place."""

    def __init__(self, git_dir: str):
        self.dir = Path(git_dir) / "devin-kit-mutate"
        self.saved: dict[str, tuple[bytes, float]] = {}

    def recover(self) -> list[str]:
        index = self.dir / "index.json"
        if not index.is_file():
            return []
        done = []
        for path, (blob, mtime) in json.loads(index.read_text(encoding="utf-8")).items():
            Path(path).write_bytes((self.dir / blob).read_bytes())
            os.utime(path, (mtime, mtime))
            done.append(path)
        self.clear()
        return done

    def save(self, path: str) -> None:
        if path in self.saved:
            return
        self.saved[path] = (Path(path).read_bytes(), os.stat(path).st_mtime)
        self.dir.mkdir(parents=True, exist_ok=True)
        blob = f"{len(self.saved)}.orig"
        (self.dir / blob).write_bytes(self.saved[path][0])
        index = self.dir / "index.json"
        data = json.loads(index.read_text(encoding="utf-8")) if index.is_file() else {}
        data[path] = [blob, self.saved[path][1]]
        index.write_text(json.dumps(data), encoding="utf-8")

    def restore(self, path: str) -> None:
        data, mtime = self.saved[path]
        Path(path).write_bytes(data)
        os.utime(path, (mtime, mtime))

    def restore_all(self) -> None:
        for path in self.saved:
            self.restore(path)
        self.clear()

    def clear(self) -> None:
        if self.dir.is_dir():
            for f in self.dir.iterdir():
                f.unlink()
            self.dir.rmdir()


def default_cmd(base: str) -> list[str]:
    script = Path(__file__).with_name("affected_tests.py")
    out = subprocess.run([sys.executable, str(script), "--base", base], capture_output=True, text=True).stdout
    tests = re.findall(r"^  (\S+\.py)$", out.split("affected test files", 1)[-1], re.M) if "affected test files" in out else []
    return [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests]


def run_tests(cmd: list[str], timeout: float | None) -> tuple[str, float]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")  # a cached .pyc must never hide a mutant
    t0 = time.monotonic()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return ("pass" if r.returncode == 0 else "fail:" + (r.stdout + r.stderr)[-2000:]), time.monotonic() - t0
    except subprocess.TimeoutExpired:
        return "timeout", time.monotonic() - t0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base")
    ap.add_argument("--cmd", help="test command (default: pytest on the affected tests)")
    ap.add_argument("--max", type=int, default=30, help="most mutants to run (spread over the changed lines)")
    ap.add_argument("--list", action="store_true", help="list the mutants without running tests")
    a = ap.parse_args()

    top = git("rev-parse", "--show-toplevel").strip()
    if not top:
        print("not a git repo", file=sys.stderr)
        return 2
    os.chdir(top)
    restorer = Restorer(git("rev-parse", "--absolute-git-dir").strip())
    for p in restorer.recover():
        print(f"RESTORED {p} from an interrupted earlier run")

    base = pick_base(a.base)
    mb = git("merge-base", base, "HEAD").strip() or base
    untracked = set(git("ls-files", "--others", "--exclude-standard").splitlines())
    changed = sorted(set(git("diff", "--name-only", "--diff-filter=AMR", mb).splitlines()) | untracked)
    files = [p for p in changed if p.endswith(".py") and not is_test(p) and Path(p).is_file()
             and not SKIP_DIRS & set(Path(p).parts)]
    trees, found = {}, []
    for p in files:
        try:
            trees[p] = ast.parse(Path(p).read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        found += [(p, *c) for c in candidates(trees[p], added_lines(mb, p, p in untracked))]
    chosen = spread(found, a.max)
    cmd = shlex.split(a.cmd, posix=os.name != "nt") if a.cmd else default_cmd(base)
    print(f"base: {base} (merge-base {mb[:10]}) | {len(files)} changed source files, {len(found)} mutants on "
          f"changed lines, running {len(chosen)}")
    print("tests: " + " ".join(cmd))
    if not chosen:
        print("verdict: OK (nothing to mutate on the changed lines)")
        return 0
    if a.list:
        for p, idx, line, kind, op in chosen:
            _, before, after = apply(trees[p], idx, kind, op)
            print(f"MUTANT   {p}:{line}  `{before[:60]}` -> `{after[:60]}`")
        return 0

    status, took = run_tests(cmd, None)
    if status != "pass":
        print("tests fail before any mutation; fix them first (or pass --cmd):\n" + status[5:], file=sys.stderr)
        return 2
    timeout = max(10.0, 3 * took + 5)
    print(f"baseline: tests pass in {took:.1f}s (timeout per mutant {timeout:.0f}s)")

    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    survivors = killed = 0
    try:
        for p, idx, line, kind, op in chosen:
            src, before, after = apply(trees[p], idx, kind, op)
            restorer.save(p)
            Path(p).write_text(src, encoding="utf-8")
            mtime = restorer.saved[p][1] + 7  # never equal to the original: no stale bytecode
            os.utime(p, (mtime, mtime))
            status, _ = run_tests(cmd, timeout)
            restorer.restore(p)
            what = f"{p}:{line}  `{before[:60]}` -> `{after[:60]}`"
            if status == "pass":
                survivors += 1
                print(f"SURVIVED {what}: no test fails; add one that does, or say in the PR why it is equivalent")
            else:
                killed += 1
                print(f"KILLED   {what}" + ("  (timeout)" if status == "timeout" else ""))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 2
    finally:
        restorer.restore_all()
    total = killed + survivors
    print(f"score: {killed}/{total} killed ({killed * 100 // total}%)")
    print("verdict: OK" if not survivors else f"verdict: {survivors} survivor(s): add tests that fail for them, "
          "or justify each in the PR")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
