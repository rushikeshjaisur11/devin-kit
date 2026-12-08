#!/usr/bin/env python3
"""Edge-case and test-case planner for the functions you changed. Offline, stdlib only.

For each changed (or named) function it prints: which tests already reference it, the minimum
number of cases (branches), input edge cases inferred from parameter types/names, boundary values
and enum values found in the code, error paths, data risks (joins, groupBy, division, indexing)
and non-determinism. Use it to choose the smallest set of tests that covers every risk.

  test_matrix.py                              # functions touched vs base (auto: origin/main, main, ...)
  test_matrix.py src/recon/core.py            # every function in a file
  test_matrix.py src/recon/core.py::Reconciler.diff
"""
from __future__ import annotations

import argparse
import ast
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
SKIP_PARTS = {"__pycache__", ".agents", ".devin", ".claude", "venv", ".venv", "site-packages"}

EDGE = {
    "str": '"", "   ", mixed case, leading/trailing spaces, unicode (accents, emoji), very long',
    "int": "0, 1, -1, very large",
    "float": "0.0, negative, NaN, inf, rounding (0.1+0.2, .5 cases)",
    "decimal": "0, negative, scale/rounding, very large",
    "bool": "True and False",
    "seq": "empty, one item, duplicates, unsorted, contains None, large",
    "dict": "empty, missing key, extra key, None values",
    "date": "month end, Feb 29, year boundary, timezone naive vs aware, DST change day",
    "df": "empty (with schema), nulls in key columns, duplicate keys, missing/extra column (schema drift), wrong dtype, one row",
    "path": "missing file, empty file, path with spaces, relative vs absolute, no permission",
    "dep": "dependency raises / times out (mock it); returns empty",
    "none": "None",
    "bytes": "b\"\", non-UTF-8 bytes, large",
    "callable": "callable that raises",
}
NAME_HINTS = [
    (r"(^|_)(df|frame|dataframe|sdf|pdf)$|_df$", "df"),
    (r"(^|_)(spark|conn|connection|session|client|cursor|engine|db|bq|s3|api|http)$", "dep"),
    (r"(path|file|filename|dir|folder)$", "path"),
    (r"(date|day|_at|_ts|timestamp|time|dt|start|end)$", "date"),
    (r"^(is_|has_|should_|enable|disable|dry_run|force|strict|verbose)", "bool"),
    (r"(count|num|n|size|limit|offset|idx|index|page|retries|max_\w+|min_\w+|threshold|days|hours)$", "int"),
    (r"(amount|price|rate|ratio|pct|percent|score|weight|tolerance)$", "float"),
    (r"(ids|keys|rows|items|records|values|names|tables|cols|columns|list)$", "seq"),
    (r"(map|mapping|config|cfg|options|params|kwargs|lookup)$", "dict"),
    (r"(name|text|label|code|key|id|sql|query|query_str|msg|message|prefix|suffix|pattern|url|status|mode)$", "str"),
]
ANNOT = [
    (r"DataFrame", "df"), (r"\b(str)\b", "str"), (r"\b(int)\b", "int"), (r"\b(float)\b", "float"),
    (r"Decimal", "decimal"), (r"\bbool\b", "bool"), (r"\b(bytes|bytearray)\b", "bytes"),
    (r"\b(date|datetime|Timestamp)\b", "date"), (r"\b(Path|PathLike)\b", "path"),
    (r"\b(list|List|Sequence|Iterable|set|Set|tuple|Tuple|frozenset)\b", "seq"),
    (r"\b(dict|Dict|Mapping|MutableMapping)\b", "dict"), (r"Callable", "callable"),
    (r"SparkSession|Connection|Session|Client|Engine|Cursor", "dep"),
]


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def is_test(path: str) -> bool:
    p = Path(path)
    return (p.name.startswith("test_") or p.stem.endswith("_test") or p.name == "conftest.py"
            or bool({"tests", "test", "__tests__", "spec"} & set(p.parts[:-1]))
            or ".test." in p.name or ".spec." in p.name)


def renames(mb: str) -> dict[str, str]:
    """{new path: old path} for files renamed since mb."""
    toks, out, i = git("diff", "--name-status", "-z", "-M", mb).split("\0"), {}, 0
    while i < len(toks) and toks[i]:
        if toks[i][0] in "RC":
            out[toks[i + 2]] = toks[i + 1]
            i += 3
        else:
            i += 2
    return out


def functions(tree):
    out = []

    def visit(node, prefix):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append((prefix + ch.name, ch))
                visit(ch, prefix + ch.name + ".")
            elif isinstance(ch, ast.ClassDef):
                visit(ch, prefix + ch.name + ".")
            else:
                visit(ch, prefix)
    visit(tree, "")
    return out


def complexity(fn) -> int:
    c, stack = 1, list(ast.iter_child_nodes(fn))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(n, (ast.If, ast.IfExp, ast.ExceptHandler, ast.For, ast.AsyncFor, ast.While)):
            c += 1
        elif isinstance(n, ast.BoolOp):
            c += len(n.values) - 1
        elif isinstance(n, ast.comprehension):
            c += 1 + len(n.ifs)
        elif type(n).__name__ == "match_case":
            c += 1
        stack.extend(ast.iter_child_nodes(n))
    return c


def kinds_for(arg: ast.arg, default) -> list[str]:
    kinds = []
    ann = ast.unparse(arg.annotation) if arg.annotation is not None else ""
    for pat, k in ANNOT:
        if ann and re.search(pat, ann) and k not in kinds:
            kinds.append(k)
    if not kinds:
        for pat, k in NAME_HINTS:
            if re.search(pat, arg.arg.lower()):
                kinds.append(k)
                break
    if ("Optional" in ann or "None" in ann or (isinstance(default, ast.Constant) and default.value is None)) and "none" not in kinds:
        kinds.append("none")
    return kinds


def own_nodes(fn):
    """walk fn without descending into nested defs/classes"""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield n
        stack.extend(ast.iter_child_nodes(n))


def analyze(fn) -> dict:
    nums, enums, raises, risks, nondet, deps = set(), {}, [], [], [], set()
    for n in own_nodes(fn):
        if isinstance(n, ast.Compare):
            left = ast.unparse(n.left)[:30]
            for op, right in zip(n.ops, n.comparators):
                if isinstance(right, ast.Constant) and isinstance(right.value, (int, float)) and not isinstance(right.value, bool):
                    v = right.value
                    nums.add((left, type(op).__name__, v))
                if isinstance(right, ast.Constant) and isinstance(right.value, str) and isinstance(op, (ast.Eq, ast.NotEq)):
                    enums.setdefault(left, set()).add(right.value)
                if isinstance(op, (ast.In, ast.NotIn)) and isinstance(right, (ast.Tuple, ast.List, ast.Set)):
                    vals = [e.value for e in right.elts if isinstance(e, ast.Constant)]
                    if vals:
                        enums.setdefault(left, set()).update(map(str, vals))
        elif isinstance(n, ast.Raise) and n.exc is not None:
            exc = n.exc.func if isinstance(n.exc, ast.Call) else n.exc
            raises.append(f"{ast.unparse(exc)} (line {n.lineno})")
        elif isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Div, ast.FloorDiv, ast.Mod)):
            if not isinstance(n.right, ast.Constant):
                risks.append(f"division by `{ast.unparse(n.right)[:30]}` -> test it = 0 (line {n.lineno})")
        elif isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, int):
            risks.append(f"`{ast.unparse(n)[:30]}` -> empty sequence IndexError (line {n.lineno})")
        elif isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            recv = ast.unparse(f.value) if isinstance(f, ast.Attribute) else ""
            if name in {"join", "merge"} and recv not in {"os.path", "''", '""', "' '", "str", "\"\\n\"", "'\\n'"} and not recv.startswith(("'", '"')):
                how = next((ast.unparse(k.value) for k in n.keywords if k.arg == "how"), None) or (
                    ast.unparse(n.args[2]) if len(n.args) > 2 else "inner (default)")
                risks.append(f"{name} (how={how}) -> null keys, duplicate keys (row explosion), no matches (line {n.lineno})")
            elif name in {"groupBy", "groupby", "agg"}:
                risks.append(f"{name} -> null group keys, empty input, single group (line {n.lineno})")
            elif name in {"int", "float", "Decimal", "strptime", "fromisoformat", "to_datetime", "loads", "parse"} :
                risks.append(f"{name}() -> invalid/empty input format (line {n.lineno})")
            elif name in {"round"}:
                risks.append(f"round() -> .5 cases (Python rounds half to even) (line {n.lineno})")
            elif name in {"sorted", "sort", "sort_values", "orderBy"}:
                risks.append(f"{name} -> ties/equal keys, None values, stability (line {n.lineno})")
            elif name in {"dropDuplicates", "drop_duplicates", "distinct"}:
                risks.append(f"{name} -> which duplicate survives? (line {n.lineno})")
            elif name in {"fillna", "na", "coalesce", "isNull", "isna", "dropna"}:
                risks.append(f"{name} -> rows that are all-null / partially null (line {n.lineno})")
            if name in {"now", "today", "utcnow", "time", "random", "randint", "choice", "uuid4", "current_timestamp", "current_date"}:
                nondet.append(f"{recv + '.' if recv else ''}{name}() (line {n.lineno}) -> inject or freeze it in tests")
            if name in {"execute", "read_sql", "sql", "get", "post", "put", "request", "urlopen", "open", "table", "load",
                        "read_csv", "read_parquet", "save", "saveAsTable", "write", "insert", "upload", "download"} and recv:
                deps.add(f"{recv}.{name}")
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.While)):
            risks.append(f"loop (line {n.lineno}) -> 0, 1 and many iterations")
    return {"nums": nums, "enums": enums, "raises": raises, "risks": risks, "nondet": nondet, "deps": deps}


def boundaries(nums) -> list[str]:
    out = []
    for left, op, v in sorted(nums, key=lambda x: (x[0], str(x[2]))):
        step = 1 if isinstance(v, int) else 0.01
        vals = sorted({v - step, v, v + step})
        out.append(f"`{left}` {op} {v} -> {', '.join(str(round(x, 4)) for x in vals)}")
    return out


def tests_referencing(name: str) -> list[str]:
    hits = git("grep", "--untracked", "-l", "-w", name, "--", "*.py").splitlines()
    out = []
    for p in hits:
        if not is_test(p):
            continue
        try:
            tree = ast.parse(Path(p).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for q, fn in functions(tree):
            if q.split(".")[-1].startswith("test") and any(
                    (isinstance(n, ast.Name) and n.id == name) or (isinstance(n, ast.Attribute) and n.attr == name)
                    for n in ast.walk(fn)):
                out.append(f"{p}::{q}")
    return out


def changed_targets(base: str | None) -> list[tuple[str, str | None]]:
    base = base or next((r for r in BASES if git("rev-parse", "--verify", "--quiet", r).strip()), "HEAD")
    mb = git("merge-base", base, "HEAD").strip() or base
    untracked = set(git("ls-files", "--others", "--exclude-standard").splitlines())
    renamed = renames(mb)
    files = [p for p in set(git("diff", "--name-only", "-M", "--diff-filter=AMR", mb).splitlines()) | untracked
             if p.endswith(".py") and not is_test(p) and not SKIP_PARTS.intersection(Path(p).parts) and Path(p).is_file()]
    targets = []
    for p in sorted(files):
        if p in untracked:
            added = None
        else:
            added = set()
            diff = git("diff", "-U0", "-M", mb, "--", *([renamed[p], p] if p in renamed else [p]))
            for m in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, re.M):
                s, c = int(m.group(1)), int(m.group(2)) if m.group(2) is not None else 1
                added.update(range(s, s + c))
        try:
            tree = ast.parse(Path(p).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for q, fn in functions(tree):
            span = set(range(fn.lineno, (fn.end_lineno or fn.lineno) + 1))
            if added is None or span & added:
                targets.append((p, q))
    print(f"# test matrix: functions changed vs {base} (merge-base {mb[:10]})")
    return targets


def report(path: str, qual: str | None) -> list[str]:
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError) as e:
        return [f"## {path}: cannot parse ({e})"]
    out = []
    for q, fn in functions(tree):
        if qual and q != qual:
            continue
        if q.split(".")[-1].startswith("_") and not q.split(".")[-1].startswith("__init__") and qual is None and len(fn.body) < 3:
            continue
        a = analyze(fn)
        cx = complexity(fn)
        sig = ast.unparse(fn.args)
        ret = f" -> {ast.unparse(fn.returns)}" if fn.returns else ""
        out.append(f"\n## {path}:{fn.lineno}  {q}({sig[:120]}){ret}")
        refs = tests_referencing(fn.name)
        out.append(f"- existing tests: {', '.join(refs[:6]) + (' ...' if len(refs) > 6 else '') if refs else 'NONE'}")
        out.append(f"- branches: complexity {cx} -> at least {cx} case(s) to cover every path")
        args = fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs
        defaults = [None] * (len(fn.args.posonlyargs + fn.args.args) - len(fn.args.defaults)) + list(fn.args.defaults) + list(fn.args.kw_defaults)
        inputs = []
        for arg, d in zip(args, defaults):
            if arg.arg in {"self", "cls"}:
                continue
            ks = kinds_for(arg, d)
            if ks:
                inputs.append(f"  - {arg.arg}: " + " | ".join(EDGE[k] for k in ks))
        if inputs:
            out.append("- inputs:")
            out += inputs
        b = boundaries(a["nums"])
        if b:
            out.append("- boundaries from code: " + "; ".join(b[:6]))
        for left, vals in list(a["enums"].items())[:4]:
            out.append(f"- values `{left}` is compared to: {', '.join(sorted(vals)[:8])} -> each one + an unexpected value")
        if a["raises"]:
            out.append("- error paths (assert each raises): " + "; ".join(a["raises"][:6]))
        if a["deps"]:
            out.append("- external calls (mock; test failure + empty result): " + ", ".join(sorted(a["deps"])[:6]))
        if a["risks"]:
            seen, uniq = set(), []
            for r in a["risks"]:
                key = r.split(" (line")[0]
                if key not in seen:
                    seen.add(key)
                    uniq.append(r)
            out.append("- data/logic risks: " + "; ".join(uniq[:8]))
        if a["nondet"]:
            out.append("- non-deterministic: " + "; ".join(a["nondet"][:4]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("targets", nargs="*", help="file.py or file.py::Qualified.name (default: changed functions)")
    ap.add_argument("--base")
    a = ap.parse_args()
    top = git("rev-parse", "--show-toplevel").strip()
    if top:
        os.chdir(top)
    if a.targets:
        targets = [(t.split("::")[0], t.split("::")[1] if "::" in t else None) for t in a.targets]
        print("# test matrix")
    else:
        targets = changed_targets(a.base)
    if not targets:
        print("no changed non-test functions")
        return 0
    lines = []
    for path, qual in targets:
        lines += report(path, qual)
    print("\n".join(lines).strip() or "no functions found")
    print("\nPick the smallest set of tests that covers: every branch, each boundary, each error path, "
          "each data risk that real data can hit. Skip cases the caller's contract makes impossible.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
