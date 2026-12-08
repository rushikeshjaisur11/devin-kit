#!/usr/bin/env python3
"""Docs for the *installed* version of a Python library - offline, no internet needed.

  lib_doc.py pandas                          # installed + pinned version, location, public API
  lib_doc.py pandas.DataFrame.merge          # signature, docstring, file:line
  lib_doc.py google.adk.agents.LlmAgent --source   # source code
  lib_doc.py pyspark --find window           # grep def/class names in the package (no import)
"""
from __future__ import annotations

import argparse
import difflib
import importlib
import importlib.metadata as md
import importlib.util
import inspect
import os
import re
import signal
import subprocess
import sys
import warnings
from pathlib import Path


for _stream in (sys.stdout, sys.stderr):  # never crash on a Windows console code page
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n... [truncated, {len(text) - limit} more chars]"


def resolve(target: str):
    parts = target.split(".")
    for i in range(len(parts), 0, -1):
        modname = ".".join(parts[:i])
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                obj = importlib.import_module(modname)
        except ImportError:
            continue
        for attr in parts[i:]:
            if not hasattr(obj, attr):
                names = [n for n in dir(obj) if not n.startswith("_")]
                close = difflib.get_close_matches(attr, names, n=8, cutoff=0.5)
                raise SystemExit(f"'{attr}' not found on {getattr(obj, '__name__', obj)!s} in the INSTALLED "
                                 f"version. Close matches: {close or 'none'}. Do not use APIs from memory.")
            obj = getattr(obj, attr)
        return obj
    raise SystemExit(f"cannot import '{parts[0]}'. Not installed? Check requirements and `pip list`.")


def versions(top: str) -> list[str]:
    try:
        dists = md.packages_distributions().get(top, [])
    except Exception:
        dists = []
    out = []
    for d in dict.fromkeys(dists):
        try:
            out.append(f"{d}=={md.version(d)}")
        except md.PackageNotFoundError:
            pass
    return out


def pinned(dist_names: list[str]) -> list[str]:
    try:
        root = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                                   text=True).stdout.strip() or ".")
    except OSError:
        root = Path(".")
    files = [*root.glob("requirements*.txt"), *root.glob("*/requirements*.txt"), root / "pyproject.toml",
             root / "setup.cfg", root / "setup.py"]
    hits = []
    for f in files:
        if not f.is_file():
            continue
        for n, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
            for d in dist_names:
                if re.search(rf"(?i)(^|[\s\"'\[]){re.escape(d)}\s*([<>=!~\[;]|$)", line.strip()):
                    hits.append(f"{f.relative_to(root)}:{n}: {line.strip()}")
    return hits


def where(obj) -> str:
    try:
        f = inspect.getsourcefile(obj) or inspect.getfile(obj)
        try:
            line = inspect.getsourcelines(obj)[1]
            return f"{f}:{line}" if line else f
        except (OSError, TypeError):
            return f
    except TypeError:
        return "(built-in)"


def sig(obj) -> str:
    try:
        return str(inspect.signature(obj))
    except (TypeError, ValueError):
        return "(signature unavailable)"


def show_module(mod, limit: int) -> None:
    names = getattr(mod, "__all__", None) or [n for n in dir(mod) if not n.startswith("_")]
    groups: dict[str, list[str]] = {"classes": [], "functions": [], "submodules": [], "other": []}
    for n in names:
        o = getattr(mod, n, None)
        key = ("classes" if inspect.isclass(o) else "functions" if callable(o) and not inspect.isclass(o)
               else "submodules" if inspect.ismodule(o) else "other")
        groups[key].append(n)
    doc = (inspect.getdoc(mod) or "").strip()
    print(clip("\n".join(doc.splitlines()[:15]), limit // 3) if doc else "(no module docstring)")
    for k, v in groups.items():
        if v:
            print(f"\n{k} ({len(v)}): " + ", ".join(v[:80]) + (" ..." if len(v) > 80 else ""))


def show_class(cls, limit: int) -> None:
    print(f"class {cls.__name__}{sig(cls)}")
    print(f"bases: {', '.join(b.__name__ for b in cls.__mro__[1:4])}")
    print(clip(inspect.getdoc(cls) or "(no docstring)", limit // 2))
    print("\npublic methods/properties:")
    for n, m in inspect.getmembers(cls):
        if n.startswith("_"):
            continue
        if isinstance(inspect.getattr_static(cls, n, None), property):
            print(f"  .{n}  [property]")
        elif callable(m):
            d = (inspect.getdoc(m) or "").strip().splitlines()
            print(f"  .{n}{sig(m)}" + (f"  # {d[0][:90]}" if d else ""))


def find(target: str, word: str, limit: int) -> None:
    spec = importlib.util.find_spec(target)
    if spec is None:
        raise SystemExit(f"'{target}' not installed")
    roots = list(spec.submodule_search_locations or []) or [os.path.dirname(spec.origin or "")]
    if "." not in target:  # same distribution may ship private siblings, e.g. pytest -> _pytest
        try:
            pd = md.packages_distributions()
            dists = set(pd.get(target, []))
            for name, ds in pd.items():
                if name != target and dists & set(ds):
                    sib = importlib.util.find_spec(name)
                    if sib and sib.submodule_search_locations:
                        roots += list(sib.submodule_search_locations)
        except Exception:
            pass
    pat = re.compile(rf"^\s*(?:async\s+)?(def|class)\s+\w*{re.escape(word)}\w*", re.I)
    hits = []
    for r in roots:
        for dirpath, dirs, files in os.walk(r):
            dirs[:] = [d for d in dirs if d not in ("tests", "test", "__pycache__")]
            for f in files:
                if f.endswith((".py", ".pyi")):
                    p = Path(dirpath, f)
                    for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
                        if pat.match(line):
                            hits.append(f"{p.relative_to(Path(r).parent)}:{n}: {line.strip()[:140]}")
    print(clip("\n".join(hits[:80]) or "no matches", limit) + (f"\n({len(hits)} total)" if len(hits) > 80 else ""))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="package or dotted path, e.g. pandas or pandas.DataFrame.merge")
    ap.add_argument("--source", action="store_true", help="print source code")
    ap.add_argument("--find", metavar="WORD", help="list def/class names containing WORD (no import)")
    ap.add_argument("--max-chars", type=int, default=6000)
    a = ap.parse_args()

    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    top = a.target.split(".")[0]
    vers = versions(top) or (["stdlib"] if top in sys.stdlib_module_names else [])
    print(f"# {a.target} | installed: {', '.join(vers) or 'unknown'} | python {sys.version.split()[0]}")
    pins = pinned([v.split("==")[0] for v in vers] or [top])
    if pins:
        print("pinned: " + " | ".join(pins[:4]))
    if a.find:
        find(a.target, a.find, a.max_chars)
        return
    obj = resolve(a.target)
    print(f"location: {where(obj)}\n")
    if a.source:
        try:
            print(clip(inspect.getsource(obj), a.max_chars))
        except (OSError, TypeError):
            print("(source unavailable - compiled/built-in)")
    elif inspect.ismodule(obj):
        show_module(obj, a.max_chars)
    elif inspect.isclass(obj):
        show_class(obj, a.max_chars)
    else:
        print(f"{a.target.split('.')[-1]}{sig(obj)}\n")
        print(clip(inspect.getdoc(obj) or "(no docstring)", a.max_chars))


if __name__ == "__main__":
    main()
