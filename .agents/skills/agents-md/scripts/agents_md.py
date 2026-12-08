#!/usr/bin/env python3
"""Create, refresh and grow a repo's AGENTS.md so every agent session starts with what earlier ones learned.

  agents_md.py scan              # print auto-detected repo facts (offline, reads files only)
  agents_md.py scan --write      # write facts to .agents/repo-facts.md (read on demand, NOT loaded every
                                 # session); create AGENTS.md if missing with a one-line pointer to it
  agents_md.py learn "RULE"      # append a one-line learned rule (deduped, dated)
  agents_md.py learn "RULE" --replace   # replace the most similar existing rule
  agents_md.py check             # size limits, stale facts, stale paths, duplicates, unfilled sections

Stdlib only (Python 3.13+). Never reads .env files or prints secret values.
"""
from __future__ import annotations

import argparse
import ast
import configparser
import datetime as dt
import difflib
import fnmatch
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path


for _stream in (sys.stdout, sys.stderr):  # never crash on a Windows console code page
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

FILE = "AGENTS.md"
FACTS_FILE = ".agents/repo-facts.md"  # on-demand file: keeps AGENTS.md (loaded every session) small
BEGIN = "<!-- BEGIN AUTO: repo-facts"
END = "<!-- END AUTO: repo-facts -->"
LEARNED = "## Learned rules"
FACTS_HEADING = "## Repo facts"
# Budgets for AGENTS.md (loaded every session). Devin auto-loads only the first 16 KiB; Sentry's agents-md skill caps files at 100 lines.
SOFT_BYTES, HARD_BYTES, SOFT_LINES, HARD_LINES = 8000, 16384, 80, 100
MAX_RULES, MAX_RULE_CHARS = 25, 160
SCRIPT = "agents_md.py"  # replaced in main() with the real path (repo-relative when the kit lives in the repo)
POINTER = (f"{FACTS_HEADING}\n- Auto-detected commands, fixtures, CI steps, env var names, generated and large files: "
           f"`{FACTS_FILE}`. Read it only when needed. Refresh with skill agents-md (`scan --write`).\n")
TEMPLATE = """# AGENTS.md

## Commands (verified)
<!-- fill: verify the candidate commands at the bottom, keep the ones that work -->

## Architecture
<!-- fill: 5-10 bullets verified in code: what each top-level package/dir does, main data flow -->

## Conventions
<!-- fill: patterns seen 3+ times in code that a linter does not enforce -->

{learned}
<!-- append with skill agents-md: learn "..." (max {maxr} rules) -->

{pointer}""".format(learned=LEARNED, maxr=MAX_RULES, pointer="{pointer}")

CONFIG_FILES = ("pyproject.toml", "setup.cfg", "setup.py", "requirements*.txt", "requirements/*.txt",
                "Makefile", "tox.ini", "pytest.ini", "noxfile.py", "Pipfile", "poetry.lock", "uv.lock",
                ".pre-commit-config.yaml", ".github/workflows/*", ".gitlab-ci.yml", "azure-pipelines.yml",
                "Jenkinsfile", "conftest.py", "*/conftest.py")
SLOW_MARKERS = {"slow", "integration", "integ", "e2e", "system", "external", "network", "live",
                "nightly", "manual", "cloud", "gcp", "azure", "aws", "db"}
BUILTIN_MARKS = {"parametrize", "skip", "skipif", "xfail", "usefixtures", "filterwarnings", "asyncio",
                 "anyio", "timeout", "django_db", "order", "dependency", "flaky"}
KEY_LIBS = ("pyspark", "delta-spark", "databricks-connect", "google-adk", "langchain", "langchain-core",
            "langgraph", "langfuse", "openai", "anthropic", "google-genai", "google-cloud-aiplatform",
            "vertexai", "litellm", "fastapi", "flask", "django", "streamlit", "sqlalchemy", "alembic",
            "pydantic", "pandas", "polars", "numpy", "apache-airflow", "dbt-core", "great-expectations",
            "google-cloud-bigquery", "google-cloud-storage", "azure-storage-blob", "pyodbc", "psycopg2",
            "psycopg2-binary", "trino", "snowflake-connector-python", "requests", "httpx", "celery",
            "pytest", "hypothesis")
AGENT_RULE_FILES = ("CLAUDE.md", ".cursorrules", ".cursor/rules", ".windsurfrules", ".windsurf/rules",
                    ".github/copilot-instructions.md", "GEMINI.md", ".clinerules", "CONVENTIONS.md")
SECRET_RE = re.compile(r"(?i)(password|passwd|secret|api[_-]?key|token|bearer)\s*[:=]\s*\S{6,}"
                       r"|AKIA[0-9A-Z]{16}|-----BEGIN|://[^/\s:@]+:[^@\s]+@")


# ---------- helpers ----------
def git(*args: str) -> str:
    try:
        r = subprocess.run(["git", *args], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""
    except OSError:
        return ""


def read(p: Path | str, limit: int = 400_000) -> str:
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def load_toml(p: Path) -> dict:
    if not p.is_file():
        return {}
    try:
        import tomllib  # 3.11+
    except ImportError:
        try:
            import tomli as tomllib  # type: ignore
        except ImportError:
            return {}
    try:
        return tomllib.loads(read(p))
    except Exception:
        return {}


def ini(p: Path) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read_string(read(p))
    except configparser.Error:
        pass
    return cp


def dig(d: dict, *keys, default=None):
    for k in keys:
        if not isinstance(d, dict) or k not in d:
            return default
        d = d[k]
    return d


def tracked_files() -> list[str]:
    out = git("ls-files")
    if out:
        return out.splitlines()
    files = []
    for r, dirs, fs in os.walk("."):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in {"venv", "node_modules", "__pycache__"}]
        files += [os.path.relpath(os.path.join(r, f)) for f in fs]
    return files


def short(items, n: int) -> str:
    items = list(items)
    return ", ".join(items[:n]) + (f" (+{len(items) - n} more)" if len(items) > n else "")


def dep_name(spec: str) -> str:
    return re.split(r"[<>=!~\[;@ (]", spec.strip(), maxsplit=1)[0].strip().lower().replace("_", "-")


# ---------- detection ----------
AGENT_DIRS = (".agents/", ".devin/", ".claude/", ".cursor/", ".windsurf/", ".codex/", ".github/skills/")


def detect(all_files: list[str]) -> dict:
    f = {}
    files = [p for p in all_files if not p.startswith(AGENT_DIRS)]  # don't describe the agent tooling itself
    fileset = set(all_files)
    pyproject = load_toml(Path("pyproject.toml"))
    setup_cfg = ini(Path("setup.cfg")) if Path("setup.cfg").is_file() else None
    tox = ini(Path("tox.ini")) if Path("tox.ini").is_file() else None

    # languages
    ext = Counter(Path(p).suffix.lower() for p in files)
    langs = [(e.lstrip("."), c) for e, c in ext.most_common() if e in
             {".py", ".sql", ".scala", ".java", ".ts", ".js", ".ipynb", ".sh", ".tf", ".go", ".yaml", ".yml", ".r"}]
    f["languages"] = ", ".join(f"{e} {c}" for e, c in langs[:7])

    # python version
    pyver = (dig(pyproject, "project", "requires-python") or dig(pyproject, "tool", "poetry", "dependencies", "python")
             or read(".python-version").strip() or read("runtime.txt").strip())
    f["python"] = str(pyver) if pyver else ""

    # dependencies
    deps: dict[str, str] = {}
    req_files = sorted(p for p in files if re.match(r"(.*/)?([\w.-]*requirements[\w.-]*\.txt|requirements/.*\.txt)$", p)
                       and p.count("/") <= 1)
    for rf in req_files:
        for line in read(rf).splitlines():
            line = line.split("#")[0].strip()
            if line and not line.startswith("-"):
                deps.setdefault(dep_name(line), line)
    for spec in dig(pyproject, "project", "dependencies", default=[]) or []:
        deps.setdefault(dep_name(spec), spec)
    for group in (dig(pyproject, "project", "optional-dependencies", default={}) or {}).values():
        for spec in group:
            deps.setdefault(dep_name(spec), spec)
    for section in ("dependencies", "dev-dependencies"):
        for name, val in (dig(pyproject, "tool", "poetry", section, default={}) or {}).items():
            if name != "python":
                deps.setdefault(name.lower(), f"{name} {val if isinstance(val, str) else ''}".strip())
    for name, val in (dig(pyproject, "tool", "poetry", "group", default={}) or {}).items():
        for dn, dv in (val.get("dependencies", {}) or {}).items():
            deps.setdefault(dn.lower(), f"{dn} {dv if isinstance(dv, str) else ''}".strip())
    if setup_cfg and setup_cfg.has_option("options", "install_requires"):
        for line in setup_cfg.get("options", "install_requires").splitlines():
            if line.strip():
                deps.setdefault(dep_name(line), line.strip())
    if not deps and Path("setup.py").is_file():
        for m in re.finditer(r"""["']([A-Za-z][\w.-]+\s*[<>=!~][^"']*)["']""", read("setup.py")):
            deps.setdefault(dep_name(m.group(1)), m.group(1))
    f["key_libs"] = [deps[k].replace(" ", "") for k in KEY_LIBS if k in deps]

    # install command
    install = []
    if "uv.lock" in fileset:
        install.append("uv sync")
    elif "poetry.lock" in fileset or dig(pyproject, "tool", "poetry"):
        install.append("poetry install")
    elif "Pipfile" in fileset:
        install.append("pipenv install --dev")
    if req_files and not install:
        main = [r for r in req_files if re.search(r"(^|/)requirements\.txt$", r)]
        dev = [r for r in req_files if re.search(r"dev|test", r)]
        install.append("pip install " + " ".join(f"-r {r}" for r in (main + dev)[:3] or req_files[:2]))
    if not install and (dig(pyproject, "project") or Path("setup.py").is_file()):
        extras = [e for e in (dig(pyproject, "project", "optional-dependencies", default={}) or {})
                  if e in ("dev", "test", "tests", "testing")]
        install.append(f"pip install -e '.[{extras[0]}]'" if extras else "pip install -e .")
    f["install"] = install
    f["pkg_manager"] = ("uv" if "uv.lock" in fileset else "poetry" if "poetry.lock" in fileset
                        else "pipenv" if "Pipfile" in fileset else "pip" if (req_files or pyproject) else "")
    f["req_files"] = req_files

    # pytest config
    pcfg = dig(pyproject, "tool", "pytest", "ini_options", default={}) or {}
    markers, testpaths, addopts = list(pcfg.get("markers", []) or []), pcfg.get("testpaths", []) or [], pcfg.get("addopts", "")
    for path, section in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        if Path(path).is_file():
            cp = ini(Path(path))
            if cp.has_section(section):
                markers += [m for m in cp.get(section, "markers", fallback="").splitlines() if m.strip()]
                testpaths = testpaths or cp.get(section, "testpaths", fallback="").split()
                addopts = addopts or cp.get(section, "addopts", fallback="")
    marker_names = [re.split(r"[:(]", m)[0].strip() for m in markers if re.split(r"[:(]", m)[0].strip()]
    test_files = [p for p in files if p.endswith(".py") and re.match(r"(test_.*|.*_test)\.py$", Path(p).name)]
    used = Counter()
    for tf in test_files[:800]:
        used.update(m for m in re.findall(r"pytest\.mark\.(\w+)", read(tf, 100_000)) if m not in BUILTIN_MARKS)
    for m, _ in used.most_common(10):
        if m not in marker_names:
            marker_names.append(m)
    f["markers"] = marker_names[:12]
    f["testpaths"] = testpaths if isinstance(testpaths, list) else str(testpaths).split()
    f["addopts"] = addopts if isinstance(addopts, str) else " ".join(addopts)

    def test_root(p: str) -> str:
        parts = Path(p).parts
        for i, x in enumerate(parts[:-1]):
            if x in ("tests", "test", "testing"):
                return "/".join(parts[: i + 1])
        return "/".join(parts[:-1]) or "."
    roots = Counter(test_root(t) for t in test_files)
    f["test_dirs"] = [f"{d}/ ({c})" for d, c in roots.most_common(5)]
    f["test_count"] = len(test_files)
    uses_pytest = bool("pytest" in deps or pcfg or Path("pytest.ini").is_file() or any(
        p.endswith("conftest.py") for p in files) or (test_files and "import pytest" in read(test_files[0])))
    f["test_runner"] = "pytest" if uses_pytest else ("unittest" if test_files else "")

    # fixtures from conftest.py
    fixtures = []
    conftests = sorted((p for p in files if Path(p).name == "conftest.py"),
                       key=lambda p: ("example" in p.lower() or "docs" in p.lower(), p.count("/"), p))
    for cf in conftests[:20]:
        try:
            tree = ast.parse(read(cf))
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in node.decorator_list:
                    target = d.func if isinstance(d, ast.Call) else d
                    name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
                    if name == "fixture" and not node.name.startswith("_"):
                        scope = ""
                        if isinstance(d, ast.Call):
                            for kw in d.keywords:
                                if kw.arg == "scope" and isinstance(kw.value, ast.Constant):
                                    scope = f"[{kw.value.value}]"
                        fixtures.append(f"{node.name}{scope} ({cf})")
    f["fixtures"] = fixtures

    # test commands
    tcmd = []
    if f["test_runner"] == "pytest":
        base = "python -m pytest -q" + ("" if f["testpaths"] else "")
        slow = [m for m in f["markers"] if m.lower() in SLOW_MARKERS]
        if slow:
            tcmd.append(("test (fast)", base + ' -m "' + " and ".join(f"not {m}" for m in slow) + '"'))
        tcmd.append(("test (all)", base))
        tcmd.append(("test (collect only, cheap check)", base + " --co"))
    elif f["test_runner"] == "unittest":
        tcmd.append(("test", "python -m unittest discover"))
    f["test_cmds"] = tcmd

    # lint / format / types
    lint, notes = [], []
    precommit = read(".pre-commit-config.yaml")
    hooks = re.findall(r"-\s*id:\s*([\w.-]+)", precommit)
    f["precommit"] = hooks[:15]
    ruff_cfg = dig(pyproject, "tool", "ruff") is not None or Path("ruff.toml").is_file() or Path(".ruff.toml").is_file()
    has = lambda name: name in deps or name in hooks  # noqa: E731
    if ruff_cfg or has("ruff") or "ruff-format" in hooks:
        lint.append("ruff check .")
        ll = dig(pyproject, "tool", "ruff", "line-length") or dig(load_toml(Path("ruff.toml")), "line-length")
        if ll:
            notes.append(f"ruff line-length {ll}")
        if not (dig(pyproject, "tool", "black") or has("black")):
            lint.append("ruff format --check .")
    if dig(pyproject, "tool", "black") is not None or has("black"):
        lint.append("black --check .")
        ll = dig(pyproject, "tool", "black", "line-length")
        if ll:
            notes.append(f"black line-length {ll}")
    if dig(pyproject, "tool", "isort") is not None or has("isort"):
        lint.append("isort --check-only .")
    if Path(".flake8").is_file() or (setup_cfg and setup_cfg.has_section("flake8")) or (tox and tox.has_section("flake8")) or has("flake8"):
        lint.append("flake8")
    if Path(".pylintrc").is_file() or dig(pyproject, "tool", "pylint") is not None or has("pylint"):
        lint.append("pylint <package>")
    if (dig(pyproject, "tool", "mypy") is not None or Path("mypy.ini").is_file()
            or (setup_cfg and setup_cfg.has_section("mypy")) or has("mypy")):
        lint.append("mypy <package>")
    if has("pre-commit") or precommit:
        lint.append("pre-commit run --files <changed files>")
    f["lint"], f["lint_notes"] = lint, notes

    # task runners
    targets = []
    mk = read("Makefile")
    for m in re.finditer(r"^([A-Za-z0-9][\w.-]*)\s*:(?!=)[^\n]*\n((?:\t[^\n]*\n?)*)", mk, re.M):
        name, recipe = m.group(1), [r.strip().lstrip("@-") for r in m.group(2).splitlines() if r.strip()]
        targets.append(f"`make {name}` -> {recipe[0][:80]}" if recipe and name in
                       {"test", "tests", "unit", "integration", "lint", "format", "fmt", "check", "typecheck",
                        "install", "setup", "dev", "build", "run", "ci"} else f"make {name}")
    f["make"] = targets[:14]
    if tox:
        envlist = tox.get("tox", "envlist", fallback="")
        f["tox"] = envlist.replace("\n", " ").strip()
    nox = read("noxfile.py")
    f["nox"] = re.findall(r"@nox\.session[^\n]*\n\s*def (\w+)", nox)

    # CI commands (source of truth for how the project is really checked)
    ci_files = [p for p in files if fnmatch.fnmatch(p, ".github/workflows/*.y*ml") or p in
                {".gitlab-ci.yml", "azure-pipelines.yml", "Jenkinsfile", ".circleci/config.yml",
                 "bitbucket-pipelines.yml", "cloudbuild.yaml", "cloudbuild.yml"}]
    kw = re.compile(r"\b(pytest|ruff|mypy|flake8|black|isort|pylint|tox|nox|make \w+|pip install|poetry (install|run)"
                    r"|uv (sync|run|pip)|python -m \w+|coverage run|pre-commit run|spark-submit|dbt \w+)\b"
                    r"|^(\./)?scripts/[\w.-]+|^bash \S+\.sh")
    ci_cmds = []
    for cf in ci_files:
        for line in read(cf).splitlines():
            s = line.strip().lstrip("-").strip()
            s = re.sub(r"^(run|script|command|cmd)\s*:\s*[|>]?", "", s).strip()
            if len(s) > 1 and s[0] == s[-1] and s[0] in "'\"":
                s = s[1:-1]
            if (s and kw.search(s) and not s.startswith(("#", "{", "["))
                    and not re.match(r"^[A-Za-z_][\w-]*\s*:(\s|$)", s)  # a YAML key, not a command
                    and "${{" not in s and "secrets." not in s and s not in ci_cmds):
                ci_cmds.append(s[:120])
    f["ci_files"], f["ci_cmds"] = ci_files, ci_cmds[:12]

    # layout
    pkgs = []
    for base in ("", "src/"):
        for p in sorted({Path(x).parts[0 if not base else 1] for x in files
                         if x.startswith(base) and len(Path(x).parts) > (1 if not base else 2)}):
            if f"{base}{p}/__init__.py" in fileset:
                n = sum(1 for x in files if x.startswith(f"{base}{p}/") and x.endswith(".py"))
                pkgs.append(f"{base}{p} ({n} .py)")
    f["src_layout"] = any(x.startswith("src/") for x in files)
    f["packages"] = [p for p in pkgs if not re.match(r"(src/)?tests?\b", p)]
    top_dirs = sorted({Path(x).parts[0] for x in files if len(Path(x).parts) > 1})
    notable = {"dags", "notebooks", "sql", "migrations", "alembic", "configs", "config", "conf", "scripts",
               "infra", "terraform", "docker", "helm", "k8s", "deploy", "docs", "data", "fixtures", "pipelines",
               "jobs", "agents", "prompts", "evals", "notebook", "resources", "schemas", "proto"}
    f["notable_dirs"] = [d + "/" for d in top_dirs if d.lower() in notable]

    # entry points
    eps = [f"{k} -> {v}" for k, v in {**(dig(pyproject, "project", "scripts", default={}) or {}),
                                     **(dig(pyproject, "tool", "poetry", "scripts", default={}) or {})}.items()]
    py_files = [p for p in files if p.endswith(".py")]
    mains = [p for p in py_files if not re.search(r"(^|/)tests?/|test_", p)
             and re.search(r"__name__\s*==\s*['\"]__main__['\"]", read(p, 200_000))]
    f["entry_points"], f["mains"] = eps, mains
    docker = read("Dockerfile")
    f["docker"] = [l.strip()[:100] for l in docker.splitlines() if l.strip().upper().startswith(("CMD", "ENTRYPOINT"))]
    f["notebooks"] = ext.get(".ipynb", 0)

    # env vars (names only)
    env = Counter()
    pat = re.compile(r"""os\.(?:environ(?:\.get)?\s*[\[(]|getenv\s*\()\s*["']([A-Z][A-Z0-9_]{2,})["']""")
    for p in py_files[:3000]:
        if not re.search(r"(^|/)(tests?|examples?|docs)/|(^|/)test_[^/]*$|_test\.py$|conftest\.py$", p):
            env.update(pat.findall(read(p, 200_000)))
    for ex in (".env.example", ".env.sample", ".env.template", ".env.dist", "env.example"):
        for line in read(ex).splitlines():
            m = re.match(r"\s*(?:export\s+)?([A-Z][A-Z0-9_]{2,})\s*=", line)
            if m:
                env[m.group(1)] += 1
    f["env_vars"] = [k for k, _ in env.most_common(20)]

    # generated files and big files (don't edit / don't open)
    gen = []
    for p in files:
        if re.search(r"(_pb2(_grpc)?\.py|\.pb\.go|_generated\.\w+|\.gen\.\w+)$", p):
            gen.append(p)
        elif p.endswith((".py", ".ts", ".js", ".sql")) and re.search(
                r"(?i)(do not edit|@generated|auto-?generated|autogenerated)", read(p, 600)):
            gen.append(p)
    gen_dirs = Counter(str(Path(g).parent) for g in gen)
    f["generated"] = [f"{d}/ ({c})" if c > 1 else next(g for g in gen if str(Path(g).parent) == d)
                      for d, c in gen_dirs.most_common(6)]
    big = []
    for p in files:
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        if size > 500_000:
            big.append((size, p))
    f["big_files"] = [f"{p} ({s // 1024} KB)" for s, p in sorted(big, reverse=True)[:6]]

    # docs and other agent rule files
    f["docs"] = [p for p in ("README.md", "README.rst", "CONTRIBUTING.md", "docs/") if p in fileset
                 or (p.endswith("/") and any(x.startswith(p) for x in files))]
    f["agent_rules"] = [r for r in AGENT_RULE_FILES if r in fileset or any(x.startswith(r + "/") for x in all_files)]
    return f


def render(f: dict) -> str:
    sha = git("rev-parse", "--short", "HEAD").strip() or "no-git"
    today = dt.date.today().isoformat()
    L = [f"{BEGIN} @ {sha} {today} | refresh: skill agents-md scan --write | do not edit inside -->",
         "## Repo facts (auto-detected, lowest priority)"]

    def add(label: str, value) -> None:
        if value:
            L.append(f"- {label}: {value if isinstance(value, str) else short(value, 8)}")

    add("Languages", f["languages"])
    add("Python", f["python"])
    add("Dependencies", f"{f['pkg_manager']}" + (f" ({short(f['req_files'], 4)})" if f["req_files"] else ""))
    add("Key libs (check APIs with skill lib-docs)", f["key_libs"])
    add("Layout", ("src layout; " if f["src_layout"] else "") + short(f["packages"], 6) if f["packages"] else "")
    add("Notable dirs", f["notable_dirs"])
    add("Entry points", f["entry_points"])
    add("__main__ scripts", f"{len(f['mains'])}: {short(f['mains'], 5)}" if f["mains"] else "")
    add("Docker", f["docker"])
    add("Notebooks", f"{f['notebooks']} .ipynb" if f["notebooks"] else "")
    add("Tests", (f"{f['test_runner']}, {f['test_count']} files in " + short(f["test_dirs"], 4)) if f["test_runner"] else "none found")
    add("Test markers", f["markers"])
    add("pytest addopts", f["addopts"].strip())
    add("Shared fixtures (reuse, don't recreate)", f["fixtures"])
    add("Lint/format/type", f["lint"])
    add("Style", f["lint_notes"])
    add("pre-commit hooks", f["precommit"])
    add("Make targets", f["make"])
    add("tox envs", f.get("tox", ""))
    add("nox sessions", f["nox"])
    add("CI files", f["ci_files"])
    if f["ci_cmds"]:
        L.append("- CI runs (source of truth): " + "; ".join(f"`{c}`" for c in f["ci_cmds"]))
    add("Env vars read by code (names only)", f["env_vars"])
    add("Generated files (never hand-edit)", f["generated"])
    add("Large files (don't open whole)", f["big_files"])
    add("Docs", f["docs"])
    add("Other agent rule files (merge valid rules into this file)", f["agent_rules"])
    L.append("### Candidate commands (verify, then copy working ones to \"Commands (verified)\")")
    for cmd in f["install"]:
        L.append(f"- install: `{cmd}`")
    for label, cmd in f["test_cmds"]:
        L.append(f"- {label}: `{cmd}`")
    for cmd in f["lint"]:
        L.append(f"- lint: `{cmd}`")
    L.append(END)
    return "\n".join(L)


# ---------- AGENTS.md editing ----------
def split_auto(text: str) -> tuple[str, str, str]:
    lines = text.splitlines(keepends=True)
    b = next((i for i, l in enumerate(lines) if l.startswith(BEGIN)), None)
    e = next((i for i, l in enumerate(lines) if l.strip() == END), None)
    if b is None or e is None or e < b:
        return text, "", ""
    return "".join(lines[:b]), "".join(lines[b:e + 1]), "".join(lines[e + 1:])


def ensure_pointer(text: str) -> str:
    before, old_auto, after = split_auto(text)  # migrate: drop a legacy in-file facts block
    text = (before.rstrip("\n") + "\n" + after.lstrip("\n")) if old_auto else text
    if LEARNED not in text:
        text = text.rstrip("\n") + f"\n\n{LEARNED}\n<!-- append with skill agents-md: learn \"...\" -->\n"
    if FACTS_HEADING not in text:
        text = text.rstrip("\n") + "\n\n" + POINTER
    return text


def cmd_scan(write: bool) -> int:
    block = render(detect(tracked_files()))
    if not write:
        print(block)
        return 0
    facts = Path(FACTS_FILE)
    facts.parent.mkdir(parents=True, exist_ok=True)
    facts.write_text(block + "\n", encoding="utf-8")
    path = Path(FILE)
    text = read(path) if path.is_file() else TEMPLATE.replace("{pointer}", POINTER)
    new = ensure_pointer(text)
    if new != text or not path.is_file():
        path.write_text(new, encoding="utf-8")
    print(f"wrote {FACTS_FILE} ({len(block.encode())} bytes, read on demand). "
          f"{FILE}: {len(new.encode())} bytes, {len(new.splitlines())} lines.\n")
    print(block)
    return 0


def learned_span(lines: list[str]) -> tuple[int, int]:
    start = next((i for i, l in enumerate(lines) if l.strip() == LEARNED), None)
    if start is None:
        return -1, -1
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].startswith("## ") or lines[i].startswith(BEGIN)), len(lines))
    return start, end


def norm(rule: str) -> str:
    rule = re.sub(r"\s*\[\d{4}-\d{2}-\d{2}\]\s*$", "", rule.strip().lstrip("-").strip())
    return re.sub(r"\s+", " ", rule.lower())


STOP = {"the", "a", "an", "to", "in", "of", "for", "and", "or", "with", "from", "on", "use", "run", "always",
        "never", "dont", "do", "not", "is", "are", "be", "it", "this", "that", "only", "when", "before", "after",
        "call", "calls", "instead", "otherwise", "must", "should", "need", "needs", "into", "than", "then"}


def similarity(a: str, b: str) -> float:
    """Near-identical text (char ratio >= .85) or same content words (overlap coefficient) => same rule."""
    a, b = norm(a), norm(b)
    ta = {w for w in re.findall(r"[\w./-]+", a) if w not in STOP and len(w) > 2}
    tb = {w for w in re.findall(r"[\w./-]+", b) if w not in STOP and len(w) > 2}
    overlap = len(ta & tb) / min(len(ta), len(tb)) if min(len(ta), len(tb)) >= 3 else 0.0
    char = difflib.SequenceMatcher(None, a, b).ratio()
    return max(char if char >= 0.85 else 0.0, overlap)


def cmd_learn(rule: str, replace: bool) -> int:
    rule = " ".join(rule.split()).strip().lstrip("-").strip()
    if len(rule) < 15:
        print("rule too short: say what to do and the concrete detail")
        return 1
    if len(rule) > MAX_RULE_CHARS:
        print(f"rule is {len(rule)} chars; max {MAX_RULE_CHARS}. Cut words, or move a procedure into a skill.")
        return 1
    if SECRET_RE.search(rule):
        print("refused: looks like it contains a secret/credential. Record the env var NAME instead.")
        return 1
    path = Path(FILE)
    if not path.is_file():
        path.write_text(TEMPLATE.replace("{pointer}", POINTER), encoding="utf-8")
    lines = read(path).splitlines(keepends=True)
    s, e = learned_span(lines)
    if s < 0:
        before, auto, after = split_auto("".join(lines))
        text = before.rstrip("\n") + f"\n\n{LEARNED}\n\n" + (auto + after if auto else "")
        lines = text.splitlines(keepends=True)
        s, e = learned_span(lines)
    rules = [(i, lines[i]) for i in range(s + 1, e) if lines[i].lstrip().startswith("- ")]
    best_i, best_r = None, 0.0
    for i, l in rules:
        r = similarity(l, rule)
        if r > best_r:
            best_i, best_r = i, r
    entry = f"- {rule} [{dt.date.today().isoformat()}]\n"
    if best_i is not None and (best_r >= 0.7 or (replace and best_r >= 0.4)):
        if not replace:
            print(f"similar rule exists ({best_r:.0%}): {lines[best_i].strip()}\n"
                  "not added. Re-run with --replace if the new rule is more correct.")
            return 0
        lines[best_i] = entry
        action = "replaced"
    else:
        if len(rules) >= MAX_RULES:
            print(f"REFUSED: {len(rules)} learned rules = cap {MAX_RULES}. First merge or delete rules "
                  f"(`python {SCRIPT} check` lists stale/similar ones), or move topic rules into a skill. "
                  "Or pass --replace to overwrite the most similar rule.")
            return 1
        if len("".join(lines).splitlines()) >= HARD_LINES:
            print(f"REFUSED: {FILE} already has {HARD_LINES}+ lines. Prune it first (skill agents-md, section C).")
            return 1
        insert_at = e
        while insert_at > s + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines.insert(insert_at, entry)
        action = "added"
    text = "".join(lines)
    path.write_text(text, encoding="utf-8")
    n = len(rules) + (action == "added")
    print(f"{action}: {entry.strip()}  ({n} rules, {len(text.encode())} bytes)")
    if n >= MAX_RULES - 3 or len(text.encode()) > SOFT_BYTES or len(text.splitlines()) > SOFT_LINES:
        print(f"WARN: {FILE} is near its budget ({n}/{MAX_RULES} rules, {len(text.splitlines())} lines). "
              "Merge overlapping rules soon (section C).")
    return 0


def cmd_check() -> int:
    path = Path(FILE)
    if not path.is_file():
        print(f"ERROR: no {FILE}. Run: python {SCRIPT} scan --write")
        return 1
    text = read(path)
    size, n_lines = len(text.encode()), len(text.splitlines())
    issues = []
    if size > HARD_BYTES or n_lines > HARD_LINES:
        issues.append(f"ERROR: {size} bytes / {n_lines} lines (max {HARD_LINES} lines; Devin auto-loads 16 KiB). Prune now.")
    elif size > SOFT_BYTES or n_lines > SOFT_LINES:
        issues.append(f"WARN: {size} bytes / {n_lines} lines > target {SOFT_LINES} lines; every session pays for these.")
    for line in text.splitlines():
        if line.strip().startswith("<!-- fill"):
            issues.append(f"TODO: unfilled section: {line.strip()[:80]}")
    if split_auto(text)[1]:
        issues.append(f"WARN: facts block is inside {FILE}; run scan --write to move it to {FACTS_FILE}")
    facts = read(FACTS_FILE)
    if not facts:
        issues.append(f"WARN: no {FACTS_FILE}. Run: python {SCRIPT} scan --write")
    else:
        m = re.search(r"repo-facts @ (\w+)", facts)
        sha = m.group(1) if m else ""
        if sha and sha != "no-git" and git("cat-file", "-t", sha).strip() == "commit":
            changed = git("diff", "--name-only", sha, "HEAD").splitlines()
            cfg = [c for c in changed if any(fnmatch.fnmatch(c, p) for p in CONFIG_FILES)]
            if cfg:
                issues.append(f"WARN: facts are stale (changed since {sha}: {short(cfg, 5)}). Run: scan --write")
        elif sha:
            issues.append(f"WARN: facts commit {sha} not found (rebased?). Run: scan --write")
    for tok in sorted(set(re.findall(r"`([^`\s]+)`", text))):
        cand = re.sub(r"(::\S+|:\d+)$", "", tok).removeprefix("./")
        if (cand.startswith(("-", "http://", "https://", "$", "~", "<", "@")) or any(c in cand for c in "*{}<>|=()")
                or "/" not in cand):  # bare file names (e.g. a script name) are not checked
            continue
        if not Path(cand).exists() and not git("ls-files", cand).strip():
            issues.append(f"WARN: path no longer exists (fix or delete the line): {tok}")
    lines = text.splitlines()
    s, e = learned_span([l + "\n" for l in lines])
    if s >= 0:
        rules = [l.strip() for l in lines[s + 1:e] if l.lstrip().startswith("- ")]
        if len(rules) >= MAX_RULES:
            issues.append(f"WARN: {len(rules)}/{MAX_RULES} learned rules; new ones will be refused until you merge")
        seen = set()
        for i in range(len(rules)):
            for j in range(i + 1, len(rules)):
                if similarity(rules[i], rules[j]) >= 0.6 and (i, j) not in seen:
                    seen.add((i, j))
                    issues.append(f"MERGE: similar rules -> one line: [{rules[i][:70]}] + [{rules[j][:70]}]")
    else:
        issues.append(f"WARN: no '{LEARNED}' section")
    print(f"{FILE}: {size} bytes, {n_lines} lines")
    for i in issues:
        print(i)
    print("check: OK" if not issues else f"check: {len(issues)} issue(s)")
    return 0 if not issues else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("scan")
    sp.add_argument("--write", action="store_true")
    lp = sub.add_parser("learn")
    lp.add_argument("rule")
    lp.add_argument("--replace", action="store_true")
    sub.add_parser("check")
    a = ap.parse_args()
    top = git("rev-parse", "--show-toplevel").strip()
    if top:
        os.chdir(top)
    global SCRIPT
    here = Path(__file__).resolve()
    try:
        SCRIPT = here.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        SCRIPT = str(here)
    if a.cmd == "scan":
        return cmd_scan(a.write)
    if a.cmd == "learn":
        return cmd_learn(a.rule, a.replace)
    return cmd_check()


if __name__ == "__main__":
    sys.exit(main())
