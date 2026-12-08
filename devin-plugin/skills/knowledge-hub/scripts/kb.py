#!/usr/bin/env python3
"""Shared knowledge base (KB) across projects, in the AgentMemoryRepo format. Offline, stdlib only.

The KB is its own git repo (e.g. `knowledge-base`) with:
  MEMORY.md            short entry point; "## Index" lists [[links]] to every file
  projects/<name>.md   what each project is, its commands, architecture, conventions, learned rules
  topics/<topic>.md    cross-project knowledge (spark, bigquery, adk, testing, ...)
  solutions/<name>.md  reusable solutions with code pointers (repo:path#symbol)
  docs/<name>.md       imported documentation (internal docs, library docs saved where there is internet)
Entries are one bullet per line with metadata at the end: `- text [source: repo@sha; added: YYYY-MM-DD]`.
Links are `[[path]]` from the KB root, without `.md`.

Finding the KB (first match wins): --kb PATH, env AGENT_KB, `.agents/kb.json` "paths" (relative to the
project root, `~` allowed; e.g. ../knowledge-base for Copilot users, ~/repos/knowledge-base for Devin),
then the read-only snapshot `.agents/kb/` that sync_to_repo.py copies into each project.

  kb.py where                                   # which KB is used (live repo or snapshot)
  kb.py pull                                    # get the latest shared knowledge (live repo only)
  kb.py search "spark skew join" [-n 8]         # best matching lines, with file:line
  kb.py show topics/spark                       # one file (capped); follow [[links]] from here
  kb.py add topics/spark "Salt keys before joining skewed tables; see [[solutions/salted-join]]"
  kb.py update topics/spark --match "Salt keys" "new text"     (or --remove)
  kb.py project-sync                            # from a project repo: refresh projects/<name>.md in the KB
  kb.py import-doc path/to/guide.md --as docs/payments-api
  kb.py harvest /path/to/project                # move a project's inbox entries into the KB (maintainers)
  kb.py snapshot /path/to/project               # copy the relevant KB subset into <project>/.agents/kb/
  kb.py init /path/to/knowledge-base            # create a new KB repo skeleton
  kb.py check                                   # broken links, duplicates, missing metadata, MEMORY.md size
  kb.py publish                                 # commit KB changes on a branch, push, open a PR (gh if present)
  kb.py publish --direct                        # commit, rebase on the default branch and push to it

When the KB is not writable here (snapshot only, e.g. a vendor without access), `add` writes to the
project's `.agents/kb-inbox.md`; it travels with the project PR and `harvest` moves it into the KB.
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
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

INBOX = ".agents/kb-inbox.md"
SNAPSHOT = ".agents/kb"
CONFIG = ".agents/kb.json"
MAX_BULLET, MAX_MEMORY_LINES, MAX_SHOW_LINES = 300, 80, 150
SNAPSHOT_BUDGET = 400_000  # bytes copied into a project
SECRET_RE = re.compile(r"(?i)(password|passwd|secret|api[_-]?key|token|bearer)\s*[:=]\s*\S{6,}"
                       r"|AKIA[0-9A-Z]{16}|-----BEGIN|://[^/\s:@]+:[^@\s]+@")
LINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
META_RE = re.compile(r"\s*\[(?:[a-z_]+:[^\]]*)\]\s*$")
STOP = {"the", "a", "an", "to", "in", "of", "for", "and", "or", "with", "on", "is", "are", "how", "what", "do", "use",
        "when", "has", "have", "more", "than", "over", "under", "see", "one", "before", "after", "into", "from", "it",
        "its", "this", "that", "not", "never", "always", "instead", "only", "then", "be", "by", "as", "at", "any"}


def stem(w: str) -> str:
    for suf in ("ing", "ies", "es", "ed", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w
SECTIONS = ("Commands (verified)", "Architecture", "Conventions", "Learned rules")


# ---------- helpers ----------
def git(cwd: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else ""
    except OSError:
        return ""


def project_root() -> Path:
    top = git(Path.cwd(), "rev-parse", "--show-toplevel")
    return Path(top) if top else Path.cwd()


def today() -> str:
    return dt.date.today().isoformat()


def read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def is_kb(p: Path) -> bool:
    return (p / "MEMORY.md").is_file()


def locate(explicit: str | None) -> tuple[Path | None, str]:
    """(kb_root, mode) where mode is 'live' (a KB checkout you can edit) or 'snapshot' (read-only copy)."""
    root = project_root()
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit).expanduser())
    if os.environ.get("AGENT_KB"):
        cands.append(Path(os.environ["AGENT_KB"]).expanduser())
    cfg = read(root / CONFIG)
    if cfg:
        try:
            for p in json.loads(cfg).get("paths", []):
                q = Path(p).expanduser()
                cands.append(q if q.is_absolute() else root / q)
        except ValueError:
            pass
    for c in cands:
        if is_kb(c):
            return c.resolve(), "live"
    if is_kb(root / SNAPSHOT):
        return (root / SNAPSHOT).resolve(), "snapshot"
    if is_kb(root):  # running inside the KB repo itself
        return root.resolve(), "live"
    return None, "none"


def need_kb(explicit: str | None, live: bool = False) -> tuple[Path, str]:
    kb, mode = locate(explicit)
    if kb is None:
        sys.exit("no knowledge base found: set AGENT_KB, add paths to .agents/kb.json, "
                 "or run sync_to_repo.py --kb <kb repo> to get a snapshot")
    if live and mode != "live":
        sys.exit(f"this needs the live KB repo, but only the read-only snapshot {kb} is available")
    return kb, mode


def resolve(kb: Path, ref: str) -> Path:
    ref = ref.strip().strip("[]").removesuffix(".md")
    p = kb / f"{ref}.md"
    return p if p.exists() or "." not in Path(ref).name else kb / ref


def rel(kb: Path, p: Path) -> str:
    return p.relative_to(kb).with_suffix("").as_posix() if p.suffix == ".md" else p.relative_to(kb).as_posix()


def md_files(kb: Path) -> list[Path]:
    return sorted(p for p in kb.rglob("*.md") if ".git" not in p.parts)


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", META_RE.sub("", text.strip().lstrip("-* ").strip()).lower())


def similar(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    ta = {stem(w) for w in re.findall(r"[\w./-]+", a) if w not in STOP and len(w) > 2}
    tb = {stem(w) for w in re.findall(r"[\w./-]+", b) if w not in STOP and len(w) > 2}
    overlap = len(ta & tb) / min(len(ta), len(tb)) if min(len(ta), len(tb)) >= 4 else 0.0
    char = difflib.SequenceMatcher(None, a, b).ratio()
    return max(char if char >= 0.85 else 0.0, overlap)


def source_tag() -> str:
    root = project_root()
    sha = git(root, "rev-parse", "--short", "HEAD")
    return f"{root.name}@{sha}" if sha else root.name


def ensure_index(kb: Path, target: Path) -> bool:
    """Add [[target]] to MEMORY.md ## Index if missing. Returns True if added."""
    mem = kb / "MEMORY.md"
    text = read(mem)
    link = f"[[{rel(kb, target)}]]"
    if link in text:
        return False
    if "## Index" not in text:
        text = text.rstrip("\n") + "\n\n## Index\n"
    text = text.rstrip("\n") + f"\n- {link}\n"
    write(mem, text)
    return True


# ---------- commands ----------
def cmd_where(a) -> int:
    kb, mode = locate(a.kb)
    if kb is None:
        print("knowledge base: NONE (set AGENT_KB, .agents/kb.json paths, or sync a snapshot)")
        return 1
    head = git(kb, "rev-parse", "--short", "HEAD") if mode == "live" else ""
    files = md_files(kb)
    print(f"knowledge base: {kb} ({mode}{', HEAD ' + head if head else ''}) | {len(files)} files")
    if mode == "snapshot":
        print(f"read-only copy; `add` goes to {INBOX} and reaches the KB through the project PR")
    return 0


def cmd_search(a) -> int:
    kb, mode = need_kb(a.kb)
    terms = [t for t in re.findall(r"[\w./-]+", a.query.lower()) if t not in STOP]
    if not terms:
        sys.exit("give a few content words")
    hits = []
    for f in md_files(kb):
        path = rel(kb, f)
        pboost = sum(0.5 for t in terms if t in path.lower())
        if a.project and not (path.startswith(f"projects/{a.project}") or a.project in read(f).lower()):
            continue
        in_code = False
        for i, line in enumerate(read(f).splitlines(), 1):
            if line.strip().startswith("```"):
                in_code = not in_code
            low = line.lower()
            found = [t for t in terms if t in low]
            if not found or not line.strip():
                continue
            score = len(found) + pboost + (1.0 if len(found) == len(terms) else 0) - (0.3 if in_code else 0)
            if len(found) >= min(2, len(terms)) or pboost:
                hits.append((score, path, i, line.strip()))
    hits.sort(key=lambda h: (-h[0], h[1], h[2]))
    print(f"# kb search {a.query!r} in {kb.name} ({mode}): {len(hits)} matching lines, top {min(a.n, len(hits))}")
    for score, path, i, line in hits[: a.n]:
        print(f"{path}:{i}  {line[:220]}")
    if hits:
        print("next: `kb.py show <path>` for context; follow [[links]] in the lines above")
    return 0


def cmd_show(a) -> int:
    kb, _ = need_kb(a.kb)
    p = resolve(kb, a.ref)
    if not p.is_file():
        close = difflib.get_close_matches(a.ref, [rel(kb, f) for f in md_files(kb)], n=5, cutoff=0.4)
        sys.exit(f"not found: {a.ref}. Close: {close}")
    lines = read(p).splitlines()
    if a.grep:
        lines = [l for l in lines if a.grep.lower() in l.lower() or l.startswith("#")]
    print(f"# {rel(kb, p)} ({len(lines)} lines)")
    print("\n".join(lines[:MAX_SHOW_LINES]))
    if len(lines) > MAX_SHOW_LINES:
        print(f"... [{len(lines) - MAX_SHOW_LINES} more lines: use --grep <word>]")
    return 0


def check_bullet(text: str) -> str:
    text = " ".join(text.split()).lstrip("-* ").strip()
    if len(text) < 15:
        sys.exit("entry too short: say the fact and the concrete detail")
    if len(text) > MAX_BULLET:
        sys.exit(f"entry is {len(text)} chars (max {MAX_BULLET}). Split it, or put long content in "
                 f"docs/ or solutions/ and add a one-line pointer with a [[link]]")
    if SECRET_RE.search(text):
        sys.exit("refused: looks like a secret or credential. Record the env var NAME instead.")
    return text


def cmd_add(a) -> int:
    text = check_bullet(a.text)
    target = a.file.strip().strip("[]").removesuffix(".md")
    if not re.match(r"^(projects|topics|solutions|docs)/[a-z0-9][a-z0-9._-]*$", target):
        sys.exit("file must be projects/<name>, topics/<topic>, solutions/<name> or docs/<name> "
                 "(lowercase, hyphens)")
    meta = f"[source: {a.source or source_tag()}; added: {today()}]"
    kb, mode = locate(a.kb)
    if kb is not None:  # duplicate check against everything we can see
        best = (0.0, "", "")
        for f in md_files(kb):
            for line in read(f).splitlines():
                if line.lstrip().startswith(("- ", "* ")):
                    s = similar(line, text)
                    if s > best[0]:
                        best = (s, rel(kb, f), line.strip())
        if best[0] >= 0.75:
            print(f"similar entry exists ({best[0]:.0%}) in {best[1]}: {best[2][:200]}\n"
                  "not added. Use `kb.py update` to change it if yours is more correct.")
            return 0
    if mode != "live" or a.inbox:
        inbox = project_root() / INBOX
        body = read(inbox) or ("# Knowledge inbox\nEntries waiting to be moved into the shared knowledge base "
                               "(`kb.py harvest`). One line each.\n\n")
        write(inbox, body.rstrip("\n") + f"\n- {text} [file: {target}; source: {a.source or source_tag()}; "
                                         f"added: {today()}]\n")
        why = "--inbox" if a.inbox else f"KB not writable here ({mode})"
        print(f"{why}: added to {INBOX}. Commit it with your project PR; `harvest` moves it into the KB.")
        return 0
    p = kb / f"{target}.md"
    body = read(p) or f"# {target.split('/')[-1].replace('-', ' ').title()}\n\n"
    write(p, body.rstrip("\n") + f"\n- {text} {meta}\n")
    added_index = ensure_index(kb, p)
    print(f"added to {target}{' (new file, linked from MEMORY.md)' if added_index else ''} in {kb}")
    print("next: `kb.py publish` (branch + PR) when you are done adding")
    return 0


def cmd_update(a) -> int:
    kb, _ = need_kb(a.kb, live=True)
    p = resolve(kb, a.file)
    lines = read(p).splitlines(keepends=True)
    idx = [i for i, l in enumerate(lines) if a.match.lower() in l.lower() and l.lstrip().startswith(("- ", "* "))]
    if len(idx) != 1:
        sys.exit(f"--match must hit exactly one entry in {rel(kb, p)}; it hit {len(idx)}")
    if a.remove:
        removed = lines.pop(idx[0])
        print(f"removed: {removed.strip()[:200]}")
    else:
        text = check_bullet(a.text or "")
        lines[idx[0]] = f"- {text} [source: {a.source or source_tag()}; added: {today()}]\n"
        print(f"updated: {lines[idx[0]].strip()[:200]}")
    write(p, "".join(lines))
    return 0


def agents_sections(text: str) -> dict[str, list[str]]:
    out, cur = {}, None
    for line in text.splitlines():
        if line.startswith("## "):
            cur = line[3:].strip() if line[3:].strip() in SECTIONS else None
            if cur:
                out[cur] = []
        elif cur and line.strip() and not line.strip().startswith("<!--"):
            out[cur].append(line.rstrip())
    return out


def cmd_project_sync(a) -> int:
    kb, _ = need_kb(a.kb, live=True)
    root = project_root()
    name = a.name or root.name.lower()
    secs = agents_sections(read(root / "AGENTS.md"))
    facts = [l for l in read(root / ".agents/repo-facts.md").splitlines() if l.startswith("- ")][:12]
    p = kb / "projects" / f"{name}.md"
    old = read(p)
    if not any(secs.values()) and not facts and not old:
        print(f"nothing to sync yet for {name}: fill AGENTS.md first (skill agents-md, section A)")
        return 0
    notes = ""
    if "## Notes" in old:  # hand- or agent-written entries survive every sync
        notes = old[old.index("## Notes"):]
    sha = git(root, "rev-parse", "--short", "HEAD")
    out = [f"# {name}", f"Synced from {name}@{sha or '?'} on {today()} by `kb.py project-sync`; edit `## Notes` only.", ""]
    for s in SECTIONS:
        if secs.get(s):
            out += [f"## {s}", *secs[s], ""]
    if facts:
        out += ["## Facts (auto-detected)", *facts, ""]
    out.append(notes.rstrip() if notes else "## Notes\n<!-- cross-project knowledge about this project: kb.py add projects/"
               + name + " \"...\" -->")
    new = "\n".join(out).rstrip() + "\n"
    if new == old:
        print(f"projects/{name} is up to date")
        return 0
    write(p, new)
    ensure_index(kb, p)
    print(f"{'updated' if old else 'created'} projects/{name} in {kb} ({sum(len(v) for v in secs.values())} lines "
          f"from AGENTS.md, {len(facts)} facts). Commit it in the KB repo.")
    return 0


def cmd_import_doc(a) -> int:
    kb, _ = need_kb(a.kb, live=True)
    src = Path(a.path)
    target = a.as_.strip().removesuffix(".md")
    if not target.startswith(("docs/", "solutions/")):
        sys.exit("--as must start with docs/ or solutions/")
    files = sorted(src.rglob("*.md")) + sorted(src.rglob("*.txt")) if src.is_dir() else [src]
    if not files:
        sys.exit("nothing to import (.md/.txt)")
    for f in files:
        text = read(f)
        if SECRET_RE.search(text):
            print(f"skipped {f}: looks like it contains a secret")
            continue
        dest = kb / (f"{target}.md" if len(files) == 1 else f"{target}/{f.stem.lower().replace(' ', '-')}.md")
        header = f"<!-- imported from {f.name} on {today()} by {source_tag()} -->\n"
        write(dest, header + text)
        ensure_index(kb, dest if len(files) == 1 else dest.parent / "index.md")
        print(f"imported {f} -> {rel(kb, dest)} ({len(text)} chars)")
    if len(files) > 1:
        idx = kb / target / "index.md"
        write(idx, f"# {target}\n\n" + "\n".join(f"- [[{rel(kb, p)}]]" for p in sorted((kb / target).glob("*.md"))
                                                    if p.name != "index.md") + "\n")
    return 0


def cmd_harvest(a) -> int:
    kb, _ = need_kb(a.kb, live=True)
    proj = Path(a.project).resolve()
    inbox = proj / INBOX
    lines = [l for l in read(inbox).splitlines() if l.startswith("- ")]
    if not lines:
        print(f"no inbox entries in {proj.name}")
        return 0
    moved = skipped = 0
    keep = []  # entries without a [file: ...] tag stay in the inbox for a person to fix
    for line in lines:
        m = re.search(r"\[file: ([^;\]]+);\s*(.*)\]\s*$", line)
        if not m:
            keep.append(line)
            continue
        target, meta = m.group(1).strip(), m.group(2).strip()
        text = line[2:m.start()].strip()
        p = kb / f"{target}.md"
        if any(similar(x, text) >= 0.75 for x in read(p).splitlines() if x.startswith("- ")):
            skipped += 1
            continue
        body = read(p) or f"# {target.split('/')[-1].replace('-', ' ').title()}\n\n"
        write(p, body.rstrip("\n") + f"\n- {text} [{meta}]\n")
        ensure_index(kb, p)
        moved += 1
    header = read(inbox).split("\n- ")[0].rstrip("\n") + "\n"  # keep the header, drop moved entries
    write(inbox, header + ("\n" + "\n".join(keep) + "\n" if keep else ""))
    print(f"harvested {moved} entr{'y' if moved == 1 else 'ies'} from {proj.name} into {kb.name}"
          f"{f', skipped {skipped} duplicate(s)' if skipped else ''}"
          f"{f'; {len(keep)} entr(ies) without [file: ...] left in {INBOX}: add the tag and harvest again' if keep else ''}"
          ". Commit both repos.")
    return 0


def cmd_snapshot(a) -> int:
    kb, _ = need_kb(a.kb, live=True)
    proj = Path(a.project).resolve()
    name = (a.name or proj.name).lower()
    want = {kb / "MEMORY.md", kb / "projects" / f"{name}.md"}
    for sub in ("topics", "solutions"):
        want |= set((kb / sub).rglob("*.md")) if (kb / sub).is_dir() else set()
    # docs only when linked from what we already ship (keeps the snapshot small)
    frontier = list(want)
    while frontier:
        f = frontier.pop()
        for ref in LINK_RE.findall(read(f)):
            p = resolve(kb, ref)
            if p.is_file() and p not in want:
                want.add(p)
                frontier.append(p)
    want = {p for p in want if p.is_file()}
    total = sum(p.stat().st_size for p in want)
    if total > SNAPSHOT_BUDGET:
        print(f"WARN: snapshot is {total // 1024} KB (> {SNAPSHOT_BUDGET // 1024} KB). Prune the KB or split docs.")
    dest = proj / SNAPSHOT
    current = {q.relative_to(dest).as_posix(): q.read_bytes() for q in dest.rglob("*.md")
               if q.is_file() and q.name != "README.md"} if dest.exists() else {}
    wanted = {p.relative_to(kb).as_posix(): p.read_bytes() for p in want}
    if current == wanted:
        print(f"snapshot up to date ({len(want)} files)")
        return 0
    if dest.exists():
        shutil.rmtree(dest)
    for p in sorted(want):
        out = dest / p.relative_to(kb)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, out)
    write(dest / "README.md", f"Read-only copy of the shared knowledge base `{kb.name}` "
          f"@{git(kb, 'rev-parse', '--short', 'HEAD') or '?'} ({today()}). Do not edit here: "
          f"use `kb.py add`, which writes to {INBOX} when the live KB is not available.\n")
    print(f"snapshot: {len(want)} files ({total // 1024} KB) -> {dest}")
    return 0


def cmd_init(a) -> int:
    kb = Path(a.path)
    if is_kb(kb):
        sys.exit(f"{kb} already has MEMORY.md")
    for sub in ("projects", "topics", "solutions", "docs"):
        (kb / sub).mkdir(parents=True, exist_ok=True)
        write(kb / sub / ".gitkeep", "")
    write(kb / "MEMORY.md", "# Knowledge base\n\nShared knowledge for AI agents and people across our projects. "
          "Agents: search with `kb.py search`, add with `kb.py add`; keep this file short.\n\n"
          "- One fact per bullet, ending with `[source: repo@sha; added: YYYY-MM-DD]`.\n"
          "- Link with `[[path]]` (from the root, no `.md`); keep each fact in one place.\n"
          "- Never store secrets, hosts or credentials; store env var names.\n\n## Index\n")
    write(kb / "README.md", "# Knowledge base\n\nFormat: AgentMemoryRepo (https://github.com/AgentMemoryRepo/agentmemoryrepo).\n"
          "Folders: `projects/` per project (synced from each repo's AGENTS.md + `## Notes`), `topics/` "
          "cross-project knowledge, `solutions/` reusable code with pointers, `docs/` imported documentation.\n"
          "Changes go through pull requests. Run `kb.py check` in CI.\n")
    write(kb / "tools" / "kb.py", Path(__file__).read_text(encoding="utf-8"))  # KB carries its own tool
    write(kb / ".github" / "workflows" / "kb-check.yml",
          "name: kb-check\non:\n  pull_request:\njobs:\n  check:\n    runs-on: ubuntu-latest\n    steps:\n"
          "      - uses: actions/checkout@v4\n      - uses: actions/setup-python@v5\n        with:\n"
          "          python-version: \"3.13\"\n      - run: python tools/kb.py --kb . check\n")
    print(f"created knowledge base skeleton in {kb} (with tools/kb.py and a CI check). "
          "Next: git init, commit, push, and connect the repo to Devin so it is cloned under ~/repos/.")
    return 0


def cmd_check(a) -> int:
    kb, mode = need_kb(a.kb)
    issues = []
    mem = read(kb / "MEMORY.md").splitlines()
    if len(mem) > MAX_MEMORY_LINES:
        issues.append(f"WARN MEMORY.md has {len(mem)} lines (> {MAX_MEMORY_LINES}); it is read every session")
    linked = set()
    bullets: list[tuple[str, str]] = []
    for f in md_files(kb):
        path = rel(kb, f)
        in_code = False
        for i, line in enumerate(read(f).splitlines(), 1):
            if line.strip().startswith("```"):
                in_code = not in_code
            if in_code:
                continue
            for ref in LINK_RE.findall(re.sub(r"`[^`]*`", "", line)):  # ignore examples in inline code
                linked.add(ref.strip().removesuffix(".md"))
                if not resolve(kb, ref).exists():
                    issues.append(f"WARN broken link {path}:{i} -> [[{ref}]]")
            if line.startswith("- ") and not path.startswith(("docs/", "MEMORY")) and "[[" not in line[:4]:
                if not re.search(r"\[(?:[^\]]*\b)?added: \d{4}-\d{2}-\d{2}", line) and not path.startswith("projects/"):
                    issues.append(f"WARN {path}:{i} entry has no [source: ...; added: ...] metadata")
                bullets.append((path, line))
    for f in md_files(kb):
        r = rel(kb, f)
        if r not in linked and r not in {"MEMORY", "README"} and not r.endswith("/index") and mode == "live":
            issues.append(f"WARN {r} is not linked from anywhere (add it to MEMORY.md ## Index)")
    seen: dict[str, str] = {}
    for path, line in bullets:
        key = norm(line)
        if key in seen:
            issues.append(f"WARN duplicate entry in {path} and {seen[key]}: {line[:80]}")
        seen.setdefault(key, path)
    for i in issues:
        print(i)
    print(f"kb check ({kb.name}, {mode}): {'OK' if not issues else f'{len(issues)} issue(s)'}")
    return 1 if issues else 0


def kb_git(kb: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    ident = []
    if not git(kb, "config", "user.email"):  # sandboxes often have no git identity
        ident = ["-c", f"user.name={os.environ.get('KB_GIT_NAME', 'agent-kb')}",
                 "-c", f"user.email={os.environ.get('KB_GIT_EMAIL', 'agent-kb@users.noreply.local')}"]
    r = subprocess.run(["git", *ident, *args], cwd=kb, capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise SystemExit(f"git {' '.join(args)} failed: {' | '.join(msg[-3:])}")
    return r


def default_branch(kb: Path) -> str:
    ref = git(kb, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    if ref:
        return ref.rsplit("/", 1)[-1]
    for b in ("main", "master"):
        if git(kb, "rev-parse", "--verify", "--quiet", f"origin/{b}") or git(kb, "rev-parse", "--verify", "--quiet", b):
            return b
    return git(kb, "rev-parse", "--abbrev-ref", "HEAD") or "main"


def cmd_pull(a) -> int:
    kb, _ = need_kb(a.kb, live=True)
    if not git(kb, "rev-parse", "--git-dir"):
        sys.exit(f"{kb} is not a git checkout")
    if not git(kb, "remote"):
        print("no remote configured; nothing to pull")
        return 0
    before = git(kb, "rev-parse", "--short", "HEAD")
    r = kb_git(kb, "pull", "--rebase", "--autostash", check=False)
    if r.returncode != 0:
        kb_git(kb, "rebase", "--abort", check=False)
        sys.exit("pull failed (offline, no access, or a conflict): " + (r.stderr or r.stdout).strip()[-300:]
                 + "\nwork with the local copy; it may be out of date")
    after = git(kb, "rev-parse", "--short", "HEAD")
    changed = git(kb, "diff", "--name-only", before, after).splitlines() if before != after else []
    print(f"kb {kb.name}: {before} -> {after}, {len(changed)} file(s) changed")
    return 0


def cmd_publish(a) -> int:
    kb, _ = need_kb(a.kb, live=True)
    if not git(kb, "rev-parse", "--git-dir"):
        sys.exit(f"{kb} is not a git checkout")
    raw = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=kb,
                         capture_output=True, text=True).stdout
    changed, toks, i = [], raw.split("\0"), 0
    while i < len(toks):  # entries are "XY path"; a rename or copy entry is followed by its old path
        e, i = toks[i], i + 1
        if len(e) > 3 and e[2] == " ":
            changed.append(e[3:])
            if "R" in e[:2] or "C" in e[:2]:
                i += 1
    if not changed:
        print("nothing to publish")
        return 0
    for f in changed:
        p = kb / f.strip('"')
        if p.is_file() and SECRET_RE.search(read(p)):
            sys.exit(f"refused: {f} looks like it contains a secret; remove it before publishing")
        if p.is_file() and re.search(r"^(<<<<<<<|>>>>>>>) ", read(p), re.M):
            sys.exit(f"refused: {f} still has conflict markers; keep one version and delete the markers first")
    src = project_root().name if project_root() != kb else "kb"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")
    msg = a.message or f"kb: update from {src} ({len(changed)} file(s))"
    body = "\n".join(f"- {c}" for c in changed[:30])
    base = default_branch(kb)
    has_remote = bool(git(kb, "remote"))
    if a.direct:
        kb_git(kb, "add", "-A")
        kb_git(kb, "commit", "-q", "-m", msg, "-m", body)
        if has_remote:
            r = kb_git(kb, "pull", "--rebase", "origin", base, check=False)
            if r.returncode != 0:  # someone changed the same lines: take theirs, re-apply ours with markers
                kb_git(kb, "rebase", "--abort", check=False)
                kb_git(kb, "reset", "-q", "--soft", "HEAD~1")
                kb_git(kb, "stash", "-q")
                kb_git(kb, "pull", "-q", "--ff-only", "origin", base, check=False)
                kb_git(kb, "stash", "pop", check=False)
                both = git(kb, "diff", "--name-only", "--diff-filter=U").splitlines()
                if both:
                    kb_git(kb, "reset", "-q", check=False)  # leave the files with markers, nothing staged
                    kb_git(kb, "stash", "drop", "-q", check=False)
                sys.exit("conflict: a newer edit changed the same lines in " + (", ".join(both) or "the KB") +
                         ". Both versions are in the file between <<<<<<< and >>>>>>>. Keep the correct facts "
                         "(merge them if both are true), delete the markers, then run `kb.py publish --direct` again.")
            r = kb_git(kb, "push", "origin", f"HEAD:{base}", check=False)
            if r.returncode != 0:
                sys.exit("push failed: " + (r.stderr or r.stdout).strip()[-300:] +
                         "\nno write access? use `kb.py publish` (PR) or `kb.py add --inbox` from the project")
        print(f"published {len(changed)} file(s) to {base}" + ("" if has_remote else " (local only: no remote)"))
        return 0
    branch = f"kb/{re.sub(r'[^a-z0-9-]+', '-', src.lower())}-{stamp}"
    start = git(kb, "rev-parse", "--abbrev-ref", "HEAD")
    kb_git(kb, "checkout", "-q", "-b", branch)
    kb_git(kb, "add", "-A")
    kb_git(kb, "commit", "-q", "-m", msg, "-m", body)
    if not has_remote:
        print(f"committed on local branch {branch} (no remote configured)")
        return 0
    r = kb_git(kb, "push", "-u", "origin", branch, check=False)
    if r.returncode != 0:
        sys.exit("push failed: " + (r.stderr or r.stdout).strip()[-300:] +
                 f"\nthe commit is on local branch {branch}. No write access? use `kb.py add --inbox` in the project")
    pr = ""
    if shutil.which("gh"):
        r = subprocess.run(["gh", "pr", "create", "--base", base, "--head", branch, "--title", msg, "--body",
                            f"Knowledge update from {src}.\n\n{body}"], cwd=kb, capture_output=True, text=True)
        pr = r.stdout.strip() if r.returncode == 0 else ""
    kb_git(kb, "checkout", "-q", start if start and start != "HEAD" else base, check=False)
    print(f"pushed branch {branch}" + (f"; PR: {pr}" if pr else f"; open a PR from {branch} into {base}"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kb", help="path to the knowledge base (overrides AGENT_KB and .agents/kb.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("where")
    s = sub.add_parser("search"); s.add_argument("query"); s.add_argument("-n", type=int, default=8)
    s.add_argument("--project")
    s = sub.add_parser("show"); s.add_argument("ref"); s.add_argument("--grep")
    s = sub.add_parser("add"); s.add_argument("file"); s.add_argument("text"); s.add_argument("--source")
    s.add_argument("--inbox", action="store_true", help="write to the project inbox even if the KB is writable")
    s = sub.add_parser("update"); s.add_argument("file"); s.add_argument("text", nargs="?")
    s.add_argument("--match", required=True); s.add_argument("--remove", action="store_true"); s.add_argument("--source")
    s = sub.add_parser("project-sync"); s.add_argument("--name")
    s = sub.add_parser("import-doc"); s.add_argument("path"); s.add_argument("--as", dest="as_", required=True)
    s = sub.add_parser("harvest"); s.add_argument("project")
    s = sub.add_parser("snapshot"); s.add_argument("project"); s.add_argument("--name")
    s = sub.add_parser("init"); s.add_argument("path")
    sub.add_parser("check")
    sub.add_parser("pull")
    s = sub.add_parser("publish"); s.add_argument("--direct", action="store_true"); s.add_argument("-m", "--message")
    a = ap.parse_args()
    return {"where": cmd_where, "search": cmd_search, "show": cmd_show, "add": cmd_add, "update": cmd_update,
            "project-sync": cmd_project_sync, "import-doc": cmd_import_doc, "harvest": cmd_harvest,
            "snapshot": cmd_snapshot, "init": cmd_init, "check": cmd_check, "pull": cmd_pull,
            "publish": cmd_publish}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
