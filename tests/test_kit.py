"""End-to-end self-test for the kit: install into a scratch git repo and run every script. Stdlib only.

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


def run(*args, cwd):
    return subprocess.run([PY, *map(str, args)], cwd=cwd, capture_output=True, text=True)


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                   capture_output=True)


class KitInstallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.repo = repo = Path(cls._tmp.name)
        git("init", "-q", "-b", "main", cwd=repo)
        (repo / "src").mkdir()
        (repo / "tests").mkdir()
        (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        (repo / "tests" / "test_calc.py").write_text(
            "from src.calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
        git("add", "-A", cwd=repo)
        git("commit", "-qm", "init", cwd=repo)
        cls.sync = run(KIT / "sync_to_repo.py", repo, "--with-ci", cwd=KIT)
        git("add", "-A", cwd=repo)
        git("commit", "-qm", "kit", cwd=repo)
        git("checkout", "-qb", "feat", cwd=repo)
        with open(repo / "src" / "calc.py", "a") as f:
            f.write('\n\ndef divide(a, b):\n    print("debug", a, b)\n    return a / b\n')

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_sync_installs_manifest(self):
        self.assertEqual(self.sync.returncode, 0, self.sync.stderr)
        manifest = json.loads((self.repo / ".agents" / "kit.json").read_text())
        self.assertEqual(manifest["version"], (KIT / "VERSION").read_text().strip())
        self.assertTrue((self.repo / ".github" / "workflows" / "agent-kit-check.yml").is_file())

    def test_kit_check_passes(self):
        r = run(".agents/kit_check.py", "--ci", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_diff_budget_flags_debug_print(self):
        r = run(".agents/skills/minimal-change/scripts/diff_budget.py", cwd=self.repo)
        self.assertIn("debug leftovers", r.stdout)

    def test_review_diff_flags_unused_function(self):
        r = run(".agents/skills/verify/scripts/review_diff.py", cwd=self.repo)
        self.assertIn("divide()", r.stdout)

    def test_test_matrix_flags_division(self):
        r = run(".agents/skills/verify/scripts/test_matrix.py", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("division by `b`", r.stdout)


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
