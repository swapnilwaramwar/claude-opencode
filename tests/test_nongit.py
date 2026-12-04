"""Acceptance tests for Step 5: the file checks still work in a folder that is not a git repository.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_nongit -v"""
import shutil
import sys
import unittest
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate  # noqa: E402


class NoGitTest(Base):
    def setUp(self):
        super().setUp()
        shutil.rmtree(self.root / ".git")

    def verdict(self):
        return self.current()["check"]

    def test_file_outside_the_allowed_list_is_caught(self):
        self.fake_plan(write={"app.py": "print('hello')\n", "extra.py": "x\n"}, append_report=REPORT)
        self.assertEqual(self.run_cli("run", "1"), 1)
        verdict = self.verdict()
        self.assertEqual(verdict["files_source"], "walk")
        self.assertEqual(verdict["changed_files"], ["app.py", "extra.py"])
        self.assertEqual(verdict["outside_allowed"], ["extra.py"])
        self.assertFalse(verdict["passed"])

    def test_an_allowed_change_passes(self):
        self.assertEqual(self.good_run(), 0)
        self.assertEqual(self.verdict()["changed_files"], ["app.py"])
        self.assertTrue(self.verdict()["passed"])

    def test_editing_a_test_is_still_caught(self):
        self.good_run(write={"app.py": "print('hello')\n", "tests/test_app.py": "cheated\n"})
        self.assertFalse(self.verdict()["tests_unchanged"])
        self.assertFalse(self.verdict()["passed"])

    def test_heavy_folders_are_not_walked(self):
        for folder in ("node_modules/pkg", ".venv/lib", "venv", "__pycache__", ".delegate/runs"):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
            (self.root / folder / "file.py").write_text("x\n")
        (self.root / "app.pyc").write_text("x\n")
        files = delegate.snapshot(self.root)["files"]
        self.assertIn("app.py", files)
        self.assertIn("PLAN.md", files)
        for path in files:
            self.assertFalse(path.startswith(("node_modules/", ".venv/", "venv/", "__pycache__/", ".delegate/")), path)
            self.assertFalse(path.endswith(".pyc"), path)

    def test_summary_says_it_walked_the_folder(self):
        self.good_run()
        with mock.patch("sys.stdout", new=StringIO()) as printed:
            delegate.main(["check", "1", "--root", str(self.root)])
        lines = printed.getvalue().splitlines()
        self.assertIn("files: no git repository, walked the folder", lines)
        self.assertLessEqual(len(lines), 12)


class GitStillUsedTest(Base):
    def test_git_projects_use_git(self):
        (self.root / "ignored").mkdir()
        (self.root / "ignored" / "big.py").write_text("x\n")
        snap = delegate.snapshot(self.root)
        self.assertEqual(snap["files_source"], "git")
        self.assertNotIn("ignored/big.py", snap["files"])
        self.assertNotIn("app.py", snap["files"], "a clean tracked file is not listed in git mode")


if __name__ == "__main__":
    unittest.main()
