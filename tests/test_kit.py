"""End-to-end self-test for the kit: install into scratch git repos and run every script. Stdlib only.

  python -m unittest discover -s tests -v
"""
import filecmp
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
PY = sys.executable
FAKE_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"  # built at runtime so this file holds no key-shaped literal


def run(*args, cwd):
    return subprocess.run([PY, *map(str, args)], cwd=cwd, capture_output=True, text=True)


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                   capture_output=True)


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def scratch_repo(tmp: str, files: dict[str, str]) -> Path:
    """A git repo on main with the kit installed and committed, now on branch feat."""
    repo = Path(tmp)
    git("init", "-q", "-b", "main", cwd=repo)
    for rel, text in files.items():
        write(repo, rel, text)
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "init", cwd=repo)
    r = run(KIT / "sync_to_repo.py", repo, "--with-ci", cwd=KIT)
    assert r.returncode == 0, r.stderr
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "kit", cwd=repo)
    git("checkout", "-qb", "feat", cwd=repo)
    return repo


BASE_FILES = {
    "src/calc.py": "def add(a, b):\n    return a + b\n",
    "tests/test_calc.py": "from src.calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    "src/big.py": "".join(f"def f{i}(x):\n    if x > {i}:\n        return x * {i}\n    return -x\n\n\n"
                          for i in range(12)),
    "web/__tests__/old.test.js": "test('a', () => { expect(1).toBe(1) })\n",
    ".github/copilot-instructions.md": "Team note: use tabs in Makefiles.\n",
    "requirements.txt": "declared-pkg>=1.0\n",
}


class KitInstallTest(unittest.TestCase):
    """One scratch repo with many planted problems; each test checks one script's verdict."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.repo = repo = scratch_repo(cls._tmp.name, BASE_FILES)
        with open(repo / "src" / "calc.py", "a", encoding="utf-8") as f:
            f.write('\n\ndef divide(a, b):\n    print("debug", a, b)\n    return a / b\n')
        git("mv", "src/big.py", "src/huge.py", cwd=repo)
        with open(repo / "src" / "huge.py", "a", encoding="utf-8") as f:
            f.write('print("dbg")\n')
        write(repo, "src/cli.py", 'import sys\n\nprint("usage:", sys.argv[0])\n')
        write(repo, "src/conf.py", f'KEY = "{FAKE_KEY}"  # noqa: E501\n')
        write(repo, "web/a.test.ts", "it.only('x', () => {})\nconsole.log('ok in a test')\n")
        write(repo, ".env", "TOKEN=abc\n")
        write(repo, "ruff.toml", "ignore = ['E501']\n")
        (repo / "web" / "__tests__" / "old.test.js").unlink()
        write(repo, "src/sec.py", "import os\nimport subprocess\nimport yaml_typo_pkg\n"
                                  "import declared_pkg\nfrom json import dumpz\nfrom json import dumps\n"
                                  "try:\n    import not_installed_optional\nexcept ImportError:\n    pass\n\n\n"
                                  "def go(cmd, data):\n"
                                  "    import lazy_optional_pkg\n"
                                  "    subprocess.run(cmd, shell=True)\n"
                                  "    pw = os.getenv('DB_PASSWORD') or 'hunter22'\n"
                                  "    return eval(data), pw, dumps(1)\n")
        write(repo, "src/pkg/__init__.py", "x = 1\n")
        write(repo, "src/pkg/compat.py", "import sys\n")
        write(repo, "src/use.py", "from pkg import x, y, __file__\nfrom pkg.compat.moves import thing\n"
                                  "from pkg.gone import z\n")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_sync_installs_manifest_and_copilot_block(self):
        manifest = json.loads((self.repo / ".agents" / "kit.json").read_text())
        self.assertEqual(manifest["version"], (KIT / "VERSION").read_text().strip())
        self.assertTrue((self.repo / ".github" / "workflows" / "agent-kit-check.yml").is_file())
        cop = (self.repo / ".github" / "copilot-instructions.md").read_text()
        self.assertIn("devin-kit:begin", cop)
        self.assertIn("Team note: use tabs in Makefiles.", cop)  # the repo's own text is kept
        again = run(KIT / "sync_to_repo.py", self.repo, "--dry-run", cwd=KIT)
        self.assertNotIn("copilot-instructions", again.stdout)  # second sync changes nothing

    def test_kit_check_passes(self):
        r = run(".agents/kit_check.py", "--ci", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_diff_budget(self):
        out = run(".agents/skills/minimal-change/scripts/diff_budget.py", "--scope", "src/*", "--scope", "web/*",
                  "--scope", "ruff.toml", "--scope", ".env", cwd=self.repo).stdout
        self.assertIn("debug leftovers in src/calc.py", out)
        self.assertIn("debug leftovers in src/huge.py", out)  # renamed file is still checked
        self.assertIn("(renamed from src/big.py)", out)
        self.assertNotIn("outside task scope", out)
        self.assertIn("possible secret in src/conf.py", out)
        self.assertIn(".env: environment files hold secrets", out)
        self.assertIn("new skip/xfail/only in web/a.test.ts", out)
        self.assertNotIn("debug leftovers in web/a.test.ts", out)  # console.log in a test is fine
        self.assertNotIn("debug leftovers in src/cli.py", out)  # print is the output of a CLI
        self.assertIn("T +2", out)  # JS test counted as a test, not source
        self.assertIn("new lint/type/coverage suppression in src/conf.py", out)
        self.assertIn("test/lint/type config changed in ruff.toml", out)
        self.assertIn("test file deleted: web/__tests__/old.test.js", out)

    def test_review_diff(self):
        out = run(".agents/skills/verify/scripts/review_diff.py", cwd=self.repo).stdout
        self.assertIn("UNUSED     src/calc.py", out)
        self.assertNotIn("src/huge.py", out)  # renamed file: its old functions are not "new"
        self.assertIn("shell=True", out)
        self.assertIn("eval() runs arbitrary code", out)
        self.assertIn("hard-coded fallback for DB_PASSWORD", out)
        self.assertIn("`yaml_typo_pkg` is not installed and not declared", out)
        self.assertNotIn("declared_pkg", out)  # in requirements.txt: missing here only
        self.assertNotIn("lazy_optional_pkg", out)  # imported inside a function: optional
        self.assertIn("`pkg` has no `y` (checked in src/pkg/__init__.py)", out)
        self.assertNotIn("__file__", out)
        self.assertNotIn("compat.moves", out)  # below a plain module: made at runtime
        self.assertIn("module `pkg.gone` does not exist in this repo", out)
        self.assertIn("`json` has no `dumpz`", out)
        self.assertNotIn("no `dumps`", out)
        self.assertNotIn("not_installed_optional", out)  # guarded by except ImportError

    def test_test_matrix(self):
        r = run(".agents/skills/verify/scripts/test_matrix.py", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("division by `b`", r.stdout)
        self.assertNotIn("huge.py:1 ", r.stdout)  # untouched functions of a renamed file are not planned

    def test_affected_tests(self):
        r = run(".agents/skills/verify/scripts/affected_tests.py", cwd=self.repo)
        self.assertIn("tests/test_calc.py", r.stdout)

    def test_repo_map_and_lib_doc(self):
        r = run(".agents/skills/codebase-docs/scripts/repo_map.py", "src", cwd=self.repo)
        self.assertIn("def divide(a, b)", r.stdout)
        r = run(".agents/skills/lib-docs/scripts/lib_doc.py", "json.dumps", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("installed: stdlib", r.stdout)


class AgentsMdTest(unittest.TestCase):
    def test_scan_learn_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = scratch_repo(tmp, BASE_FILES)
            s = ".agents/skills/agents-md/scripts/agents_md.py"
            self.assertEqual(run(s, "scan", "--write", cwd=repo).returncode, 0)
            self.assertTrue((repo / ".agents" / "repo-facts.md").is_file())
            r = run(s, "learn", "Use the add() helper in src/calc.py for sums; never reimplement it", cwd=repo)
            self.assertIn("added:", r.stdout)
            r = run(s, "learn", "Use the add() helper in src/calc.py for sums, never reimplement it!", cwd=repo)
            self.assertIn("similar rule exists", r.stdout)
            r = run(s, "learn", f"Deploy key is {FAKE_KEY}", cwd=repo)
            self.assertIn("refused", r.stdout)
            self.assertIn("AGENTS.md", run(s, "check", cwd=repo).stdout)


class KnowledgeHubTest(unittest.TestCase):
    def test_add_search_harvest_keeps_untagged_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb, proj = Path(tmp, "kb"), Path(tmp, "proj")
            proj.mkdir()
            tool = KIT / ".agents/skills/knowledge-hub/scripts/kb.py"
            self.assertEqual(run(tool, "init", kb, cwd=tmp).returncode, 0)
            r = run(tool, "--kb", kb, "add", "topics/spark", "Cache the small dimension table before a loop join",
                    cwd=tmp)
            self.assertIn("added to topics/spark", r.stdout)
            self.assertIn("topics/spark", run(tool, "--kb", kb, "search", "dimension table join", cwd=tmp).stdout)
            write(proj, ".agents/kb-inbox.md",
                  "# Knowledge inbox\n\n"
                  "- BigQuery retries 503 with backoff in recon.bq [file: topics/bigquery; source: p@1; added: 2026-12-01]\n"
                  "- Untagged note about pandas merge validate=one_to_one [source: p@1]\n")
            r = run(tool, "--kb", kb, "harvest", proj, cwd=tmp)
            self.assertIn("harvested 1 entry", r.stdout)
            inbox = (proj / ".agents" / "kb-inbox.md").read_text()
            self.assertIn("Untagged note", inbox)  # not deleted
            self.assertNotIn("BigQuery retries", inbox)
            self.assertIn("BigQuery retries", (kb / "topics" / "bigquery.md").read_text())


class MutateTest(unittest.TestCase):
    """mutate.py breaks changed lines, reports what the tests miss, and always restores the files."""

    def test_survivors_killed_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = scratch_repo(tmp, {"src/age.py": "", "tests/test_age.py": (
                "import sys\nimport unittest\nsys.path.insert(0, 'src')\nfrom age import is_adult\n\n\n"
                "class T(unittest.TestCase):\n    def test_far(self):\n"
                "        self.assertTrue(is_adult(30))\n        self.assertFalse(is_adult(3))\n")})
            src = repo / "src" / "age.py"
            write(repo, "src/age.py", "def is_adult(age):\n    print('checking', age)\n    return age >= 18\n")
            before = src.read_bytes()
            mutate = ".agents/skills/verify/scripts/mutate.py"
            cmd = f"{PY} -m unittest discover -s tests -q"
            listed = run(mutate, "--list", "--cmd", cmd, cwd=repo)
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertNotIn("print", listed.stdout)  # log/print arguments are not mutated
            r = run(mutate, "--cmd", cmd, cwd=repo)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("SURVIVED src/age.py:3  `age >= 18` -> `age > 18`", r.stdout)  # 18 itself is untested
            self.assertIn("KILLED   src/age.py:3  `return age >= 18` -> `return None`", r.stdout)
            self.assertEqual(src.read_bytes(), before)
            self.assertFalse((repo / ".git" / "devin-kit-mutate").exists())

            # a run killed mid-mutant leaves a backup; the next run puts the original back
            backup = repo / ".git" / "devin-kit-mutate"
            backup.mkdir()
            (backup / "1.orig").write_bytes(before)
            (backup / "index.json").write_text(json.dumps({"src/age.py": ["1.orig", 0]}), encoding="utf-8")
            src.write_text("def is_adult(age):\n    return None\n", encoding="utf-8")
            r = run(mutate, "--list", "--cmd", cmd, cwd=repo)
            self.assertIn("RESTORED src/age.py", r.stdout)
            self.assertEqual(src.read_bytes(), before)

            # once the boundary is tested, the mutant dies; failing tests stop it before any mutation
            with open(repo / "tests" / "test_age.py", "a", encoding="utf-8") as f:
                f.write("\n    def test_edge(self):\n        self.assertTrue(is_adult(18))\n"
                        "        self.assertFalse(is_adult(17))\n")
            r = run(mutate, "--cmd", cmd, cwd=repo)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("verdict: OK", r.stdout)
            r = run(mutate, "--cmd", f"{PY} -c \"raise SystemExit(1)\"", cwd=repo)
            self.assertEqual(r.returncode, 2)
            self.assertIn("tests fail before any mutation", r.stderr)


class PluginInSyncTest(unittest.TestCase):
    def test_plugin_version_matches_kit(self):
        plugin = json.loads((KIT / "devin-plugin" / ".devin-plugin" / "plugin.json").read_text())
        self.assertEqual(plugin["version"], (KIT / "VERSION").read_text().strip())

    def test_plugin_skills_match_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            ignore = shutil.ignore_patterns("__pycache__")
            shutil.copytree(KIT / ".agents", Path(tmp, ".agents"), ignore=ignore)
            shutil.copytree(KIT / "devin-plugin", Path(tmp, "devin-plugin"), ignore=ignore)
            for f in ("AGENTS.md", "build_plugin.py"):
                shutil.copy(KIT / f, Path(tmp, f))
            built = run(Path(tmp, "build_plugin.py"), cwd=tmp)
            self.assertEqual(built.returncode, 0, built.stderr)
            cmp = filecmp.dircmp(KIT / "devin-plugin", Path(tmp, "devin-plugin"), ignore=["__pycache__"])
            stale = []

            def walk(c, prefix=""):
                stale.extend(prefix + n for n in c.left_only + c.right_only + c.diff_files)
                for name, sub in c.subdirs.items():
                    walk(sub, f"{prefix}{name}/")
                for n in c.common_files:  # dircmp compares shallowly; compare bytes
                    if Path(c.left, n).read_bytes() != Path(c.right, n).read_bytes():
                        stale.append(prefix + n)
            walk(cmp)
            self.assertEqual(sorted(set(stale)), [], "devin-plugin is stale; run build_plugin.py")


if __name__ == "__main__":
    unittest.main()
