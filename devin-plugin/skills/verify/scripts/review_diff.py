#!/usr/bin/env python3
"""Review only the code you changed for probable bugs, wasted code and slow patterns. Offline, stdlib only.

Checks on changed Python (and SQL) vs merge-base(BASE, HEAD), including uncommitted and untracked files:
  DUPLICATE   new function is identical/similar to an existing one -> reuse it
  UNUSED      new function/class is referenced nowhere -> speculative code
  COMPLEXITY  touched function is too branchy or too long, or got much worse
  BUG         mutable default args, silent excepts, `is` with literals, missing awaits on asyncio, etc.
  PERF        PySpark collect/toPandas/UDF/actions in loops, pandas row loops, I/O per loop iteration, SELECT *

  review_diff.py                 # base auto: origin/main, main, master, ...
  review_diff.py --base develop --max-complexity 12
Exit 0 = nothing found, 1 = findings to fix or justify in the PR.
"""
from __future__ import annotations

import argparse
import ast
import copy
import difflib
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
SKIP_PARTS = {"__pycache__", ".agents", ".devin", ".claude", "venv", ".venv", "node_modules", "site-packages"}
LOOPS = (ast.For, ast.AsyncFor, ast.While)
COMPS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
SPARK_ACTIONS = {"count", "collect", "toPandas", "show", "take", "first", "head", "foreach", "save", "saveAsTable"}
IO_ATTRS = {"execute", "read_sql", "read_sql_query", "read_sql_table", "query", "get_item", "put_item", "sql"}
HTTP_MODULES = {"requests", "httpx", "urllib3", "session", "client", "s3", "bq", "bigquery"}
HTTP_VERBS = {"get", "post", "put", "patch", "delete", "request", "head"}


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def is_test(path: str) -> bool:
    p = Path(path)
    return p.name.startswith("test_") or p.stem.endswith("_test") or "tests" in p.parts or p.name == "conftest.py"


def added_lines(mb: str, path: str, untracked: bool) -> set[int]:
    if untracked:
        return set(range(1, len(Path(path).read_text(errors="replace").splitlines()) + 1))
    out = set()
    for m in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", git("diff", "-U0", mb, "--", path), re.M):
        start, count = int(m.group(1)), int(m.group(2)) if m.group(2) is not None else 1
        out.update(range(start, start + count))
    return out


def functions(tree: ast.AST) -> list[tuple[str, ast.AST, list[str]]]:
    """(qualified name, node, base class names of the enclosing class)"""
    out = []

    def visit(node, prefix, bases):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                q = prefix + ch.name
                out.append((q, ch, bases))
                visit(ch, q + ".", [])
            elif isinstance(ch, ast.ClassDef):
                visit(ch, prefix + ch.name + ".", [ast.unparse(b) for b in ch.bases])
            else:
                visit(ch, prefix, bases)
    visit(tree, "", [])
    return out


def complexity(fn: ast.AST) -> int:
    c, stack = 1, list(ast.iter_child_nodes(fn))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(n, (ast.If, ast.IfExp, ast.ExceptHandler, *LOOPS)):
            c += 1
        elif isinstance(n, ast.BoolOp):
            c += len(n.values) - 1
        elif isinstance(n, ast.comprehension):
            c += 1 + len(n.ifs)
        elif type(n).__name__ == "match_case":
            c += 1
        stack.extend(ast.iter_child_nodes(n))
    return c


class _Norm(ast.NodeTransformer):
    def visit_Name(self, n):
        return ast.copy_location(ast.Name(id="v", ctx=n.ctx), n)

    def visit_arg(self, n):
        n.arg, n.annotation = "a", None
        return n

    def visit_Constant(self, n):
        return ast.copy_location(ast.Constant(value="s" if isinstance(n.value, str) else n.value), n)


def fingerprint(fn: ast.AST) -> list[str]:
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
        body = body[1:]  # drop docstring
    mod = _Norm().visit(ast.Module(body=copy.deepcopy(body), type_ignores=[]))
    return re.findall(r"\w+", ast.dump(mod, annotate_fields=False))


def call_name(node: ast.Call) -> tuple[str, str]:
    """(receiver text, attr/func name)"""
    f = node.func
    if isinstance(f, ast.Attribute):
        return ast.unparse(f.value), f.attr
    if isinstance(f, ast.Name):
        return "", f.id
    return "", ""


class Scanner(ast.NodeVisitor):
    def __init__(self, path: str, added: set[int], spark: bool, pandas: bool, test: bool):
        self.path, self.added, self.spark, self.pandas, self.test = path, added, spark, pandas, test
        self.loop, self.async_depth, self.found = 0, 0, []

    def hit(self, node, kind, msg):
        if getattr(node, "lineno", 0) in self.added:
            self.found.append((kind, f"{self.path}:{node.lineno}", msg))

    def _loop(self, node, header):
        for h in header:
            self.visit(h)
        self.loop += 1
        for s in node.body:
            self.visit(s)
        self.loop -= 1
        for s in getattr(node, "orelse", []):
            self.visit(s)

    def visit_For(self, n):
        self._loop(n, [n.iter])

    visit_AsyncFor = visit_For

    def visit_While(self, n):
        self._loop(n, [n.test])

    def _comp(self, n):
        self.loop += 1
        self.generic_visit(n)
        self.loop -= 1

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comp

    def visit_FunctionDef(self, n):
        saved, self.loop = self.loop, 0
        for d in n.args.defaults + [x for x in n.args.kw_defaults if x is not None]:
            if isinstance(d, (ast.List, ast.Dict, ast.Set)) or (isinstance(d, ast.Call) and call_name(d)[1] in {"list", "dict", "set"}):
                self.hit(n, "BUG", f"mutable default argument in {n.name}(); use None and create inside")
        for d in n.decorator_list:
            name = ast.unparse(d)
            if not isinstance(d, ast.Call) and re.search(r"(^|\.)udf$", name):  # @udf(...) is caught in visit_Call
                self.hit(n, "PERF", f"@udf on {n.name}: Python UDFs serialize every row; use pyspark.sql.functions built-ins if possible")
        is_async = isinstance(n, ast.AsyncFunctionDef)
        self.async_depth += is_async
        self.generic_visit(n)
        self.async_depth -= is_async
        self.loop = saved

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ExceptHandler(self, n):
        broad = n.type is None or (isinstance(n.type, ast.Name) and n.type.id in {"Exception", "BaseException"})
        silent = all(isinstance(s, (ast.Pass, ast.Continue)) or
                     (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)) for s in n.body)
        if broad and silent:
            self.hit(n, "BUG", "broad except that silently swallows errors; catch the specific error or log and re-raise")
        elif n.type is None:
            self.hit(n, "BUG", "bare `except:` also catches KeyboardInterrupt/SystemExit; catch specific exceptions")
        self.generic_visit(n)

    def visit_Compare(self, n):
        for op, right in zip(n.ops, n.comparators):
            if (isinstance(op, (ast.Is, ast.IsNot)) and isinstance(right, ast.Constant)
                    and not any(right.value is v for v in (None, True, False, ...))):
                self.hit(n, "BUG", f"`is` comparison with literal {right.value!r}; use ==")
            if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(right, ast.Constant) and right.value is None:
                self.hit(n, "BUG", "`== None`; use `is None` (pandas/Spark: use isna()/isNull())")
        self.generic_visit(n)

    def visit_Attribute(self, n):
        if n.attr == "rdd" and self.spark:
            self.hit(n, "PERF", ".rdd bypasses the Catalyst optimizer; use DataFrame functions")
        self.generic_visit(n)

    def visit_Constant(self, n):
        if isinstance(n.value, str):
            self._sql(n, n.value)

    def _sql(self, node, text):
        if re.search(r"(?is)\bselect\s+\*\s+from\b", text):
            self.hit(node, "PERF", "SELECT * reads every column; list the columns you need")
        if re.search(r"(?is)\bnot\s+in\s*\(\s*select\b", text):
            self.hit(node, "BUG", "NOT IN (subquery) returns no rows if the subquery has a NULL; use NOT EXISTS / left anti join")

    def visit_Call(self, n):
        recv, name = call_name(n)
        in_loop = self.loop > 0
        if self.spark:
            if name in {"collect", "toPandas"} and not n.args:
                self.hit(n, "PERF", f"{name}() pulls all rows to the driver; filter/aggregate/limit first or write out")
            if name in {"udf"} or recv.endswith("udf"):
                self.hit(n, "PERF", "Python UDF serializes every row; check pyspark.sql.functions built-ins first")
            if in_loop and name in SPARK_ACTIONS:
                self.hit(n, "PERF", f"Spark action .{name}() inside a loop launches a job per iteration; restructure or cache")
            if in_loop and name == "withColumn":
                self.hit(n, "PERF", "withColumn in a loop grows the plan each time; use one select(...) or withColumns({...})")
            if name in {"repartition", "coalesce"} and n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value == 1:
                self.hit(n, "PERF", f"{name}(1) forces one partition on one executor; only for tiny outputs")
            if name == "crossJoin":
                self.hit(n, "PERF", "crossJoin multiplies row counts; confirm both sides are tiny")
        if self.pandas or self.spark:
            if name in {"iterrows", "itertuples"}:
                self.hit(n, "PERF", f".{name}() is a Python row loop; vectorize (column ops, merge, np.where)")
            if name == "apply" and any(k.arg == "axis" and isinstance(k.value, ast.Constant) and k.value.value in (1, "columns")
                                       for k in n.keywords):
                self.hit(n, "PERF", "row-wise .apply(axis=1) is a Python loop; vectorize")
            if in_loop and name in {"concat", "append"} and recv in {"pd", "pandas"}:
                self.hit(n, "PERF", "pd.concat in a loop is quadratic; collect frames in a list and concat once")
        if in_loop and not self.test:
            if name in IO_ATTRS and recv:
                self.hit(n, "PERF", f".{name}() inside a loop = one round trip per item (N+1); batch it (executemany, IN (...), bulk API)")
            if name in HTTP_VERBS and recv.split(".")[-1].lower() in HTTP_MODULES:
                self.hit(n, "PERF", f"{recv}.{name}() inside a loop = one network call per item; batch or use a session/bulk endpoint")
            if recv == "re" and name == "compile":
                self.hit(n, "PERF", "re.compile inside a loop; hoist it to module level")
        if name == "sleep" and recv == "time" and not self.test:
            self.hit(n, "BUG", "time.sleep in non-test code: use retries with backoff or wait for a condition")
        if self.async_depth and recv in {"requests", "time"} and name in HTTP_VERBS | {"sleep"}:
            self.hit(n, "BUG", f"blocking {recv}.{name}() inside async def blocks the event loop; use async client / asyncio.sleep")
        if name in {"sql", "execute", "read_sql", "read_sql_query"} and n.args and isinstance(n.args[0], ast.JoinedStr):
            self.hit(n, "BUG", "SQL built with an f-string: injection risk and no plan reuse; use bind parameters")
        if name in {"open"} and not recv and not any(k.arg == "encoding" for k in n.keywords) and len(n.args) < 4:
            mode = n.args[1].value if len(n.args) > 1 and isinstance(n.args[1], ast.Constant) else "r"
            if "b" not in str(mode):
                self.hit(n, "BUG", "open() without encoding= depends on the machine locale; pass encoding='utf-8'")
        self.generic_visit(n)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base")
    ap.add_argument("--max-complexity", type=int, default=10)
    ap.add_argument("--max-lines", type=int, default=60, help="max lines for a new/grown function")
    ap.add_argument("--similar", type=float, default=0.88, help="near-duplicate threshold 0-1")
    a = ap.parse_args()

    top = git("rev-parse", "--show-toplevel").strip()
    if not top:
        print("not a git repo", file=sys.stderr)
        return 2
    os.chdir(top)
    base = a.base or next((r for r in BASES if git("rev-parse", "--verify", "--quiet", r).strip()), "HEAD")
    mb = git("merge-base", base, "HEAD").strip() or base
    untracked = set(git("ls-files", "--others", "--exclude-standard").splitlines())
    changed = [p for p in set(git("diff", "--name-only", "--diff-filter=AMR", mb).splitlines()) | untracked
               if p.endswith((".py", ".sql")) and not SKIP_PARTS.intersection(Path(p).parts) and Path(p).is_file()]
    findings: list[tuple[str, str, str]] = []

    # index every function in the repo (for duplicate detection)
    repo_py = [p for p in git("ls-files").splitlines() + sorted(untracked)
               if p.endswith(".py") and not SKIP_PARTS.intersection(Path(p).parts)]
    index: list[tuple[str, str, int, list[str]]] = []
    for p in repo_py[:6000]:
        try:
            tree = ast.parse(Path(p).read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, ValueError, OSError):
            continue
        for q, fn, _ in functions(tree):
            if len(fn.body) >= 2 and not q.split(".")[-1].startswith("test"):
                fp = fingerprint(fn)
                if len(fp) >= 40:
                    index.append((p, q, fn.lineno, fp))

    touched_total = new_total = 0
    for path in sorted(changed):
        added = added_lines(mb, path, path in untracked)
        if not added:
            continue
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        if path.endswith(".sql"):
            sc = Scanner(path, added, False, False, False)
            for i, line in enumerate(text.splitlines(), 1):
                node = ast.Constant(value=line)
                node.lineno = i
                sc._sql(node, line)
            findings += sc.found
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError as e:
            findings.append(("BUG", f"{path}:{e.lineno}", f"syntax error: {e.msg}"))
            continue
        spark = "pyspark" in text
        pandas = bool(re.search(r"^\s*(import pandas|from pandas)", text, re.M))
        sc = Scanner(path, added, spark, pandas, is_test(path))
        sc.visit(tree)
        findings += sc.found

        base_src = git("show", f"{mb}:{path}")
        base_fns = {}
        if base_src:
            try:
                base_fns = {q: fn for q, fn, _ in functions(ast.parse(base_src))}
            except SyntaxError:
                pass
        for q, fn, bases in functions(tree):
            span = set(range(fn.lineno, (fn.end_lineno or fn.lineno) + 1))
            if not span & added:
                continue
            touched_total += 1
            is_new = q not in base_fns
            new_total += is_new
            loc = f"{path}:{fn.lineno}"
            cx, length = complexity(fn), (fn.end_lineno or fn.lineno) - fn.lineno + 1
            old = base_fns.get(q)
            old_cx = complexity(old) if old else 0
            old_len = ((old.end_lineno or old.lineno) - old.lineno + 1) if old else 0
            if cx > a.max_complexity and (is_new or cx >= old_cx + 2):
                findings.append(("COMPLEXITY", loc, f"{q}() complexity {cx}" + (f" (was {old_cx})" if old else "")
                                 + "; split it or simplify the branching"))
            if length > a.max_lines and (is_new or length >= old_len + 20):
                findings.append(("COMPLEXITY", loc, f"{q}() is {length} lines" + (f" (was {old_len})" if old else "")
                                 + "; extract a step only if it is reused or testable on its own"))
            if not is_new or is_test(path):
                continue
            name = q.split(".")[-1]
            # duplicate of an existing function?
            if len(fn.body) >= 2:
                fp = fingerprint(fn)
                if len(fp) >= 40:
                    best = None
                    for p2, q2, l2, fp2 in index:
                        if p2 == path and q2 == q:
                            continue
                        if fp2 == fp:
                            best = (1.0, p2, q2, l2)
                            break
                        if abs(len(fp2) - len(fp)) > 0.3 * len(fp):
                            continue
                        sm = difflib.SequenceMatcher(None, fp, fp2, autojunk=False)
                        if sm.real_quick_ratio() >= a.similar and sm.quick_ratio() >= a.similar:
                            r = sm.ratio()
                            if r >= a.similar and (best is None or r > best[0]):
                                best = (r, p2, q2, l2)
                    if best:
                        r, p2, q2, l2 = best
                        what = "identical (after renaming) to" if r == 1.0 else f"{r:.0%} similar to"
                        findings.append(("DUPLICATE", loc, f"new {q}() is {what} {q2}() at {p2}:{l2}; reuse or extend it"))
            # unused?
            if (name.startswith("__") or name in {"main", "setup", "teardown"} or fn.decorator_list
                    or (bases and "." in q)):
                continue  # dunder, entry points, decorated (routes/fixtures/tools), overrides in subclasses
            refs = git("grep", "--untracked", "-n", "-w", name, "--", "*.py", "*.toml", "*.cfg", "*.yaml", "*.yml",
                       "*.json", "*.ipynb").splitlines()
            others = [r for r in refs if not r.startswith(f"{path}:{fn.lineno}:")]
            if not others:
                findings.append(("UNUSED", loc, f"new {q}() is not called anywhere; delete it or wire it in"))

    order = {"BUG": 0, "DUPLICATE": 1, "UNUSED": 2, "PERF": 3, "COMPLEXITY": 4}
    findings = sorted(set(findings), key=lambda f: (order.get(f[0], 9), f[1]))
    print(f"base: {base} (merge-base {mb[:10]}) | {len(changed)} changed .py/.sql files, "
          f"{touched_total} touched functions ({new_total} new)")
    for kind, loc, msg in findings:
        print(f"{kind:<10} {loc}  {msg}")
    print("verdict: OK" if not findings else f"verdict: {len(findings)} finding(s): fix, or justify each in the PR")
    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
