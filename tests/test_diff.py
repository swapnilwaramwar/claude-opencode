"""Acceptance tests for Step 6: every run leaves a diff.patch of what the worker changed, measured from the files
as they were just before the run (not from the last commit), and `delegate diff STEP` prints it.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_diff -v"""
import shutil
import sys
import unittest
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate  # noqa: E402


class DiffTest(Base):
    def run_dir(self):
        return (self.root / self.current()["log"]).parent

    def patch(self):
        return (self.run_dir() / "diff.patch").read_text()

    def verdict(self):
        return self.current()["check"]

    def test_diff_shows_the_workers_change(self):
        self.good_run()
        patch = self.patch()
        self.assertIn("--- a/app.py", patch)
        self.assertIn("+++ b/app.py", patch)
        self.assertIn("-print('hi')", patch)
        self.assertIn("+print('hello')", patch)
        self.assertEqual(self.verdict()["diff_stat"], {"app.py": [1, 1]})
        self.assertEqual(self.verdict()["diff"], self.current()["log"].replace("opencode.log", "diff.patch"))

    def test_diff_starts_from_the_files_before_the_run_not_the_last_commit(self):
        (self.root / "app.py").write_text("print('claude')\n")
        self.good_run(write={"app.py": "print('worker')\n"})
        patch = self.patch()
        self.assertIn("-print('claude')", patch)
        self.assertIn("+print('worker')", patch)
        self.assertNotIn("print('hi')", patch)

    def test_untracked_file_from_before_the_run(self):
        (self.root / "lib").mkdir()
        (self.root / "lib" / "util.py").write_text("one = 1\n")
        self.good_run(write={"app.py": "print('hello')\n", "lib/util.py": "one = 1\ntwo = 2\n"})
        patch = self.patch()
        self.assertIn("+two = 2", patch)
        self.assertNotIn("+one = 1", patch)
        self.assertEqual(self.verdict()["diff_stat"]["lib/util.py"], [1, 0])

    def test_new_file_and_test_edit_are_in_the_diff(self):
        self.good_run(write={"app.py": "print('hello')\n", "extra.py": "brand new\n",
                             "tests/test_app.py": "import unittest\n# cheated\n"})
        patch = self.patch()
        self.assertIn("+brand new", patch)
        self.assertIn("+# cheated", patch)
        self.assertIn("b/tests/test_app.py", patch)

    def test_plan_md_is_not_in_the_diff(self):
        self.good_run()
        self.assertNotIn("PLAN.md", self.patch())

    def test_run_without_changes_leaves_an_empty_diff(self):
        self.fake_plan(append_report=REPORT)
        self.run_cli("run", "1")
        self.assertEqual(self.patch(), "")
        self.assertEqual(self.verdict()["diff_stat"], {})

    def test_summary_points_to_the_diff(self):
        self.good_run()
        with mock.patch("sys.stdout", new=StringIO()) as printed:
            delegate.main(["check", "1", "--root", str(self.root)])
        lines = printed.getvalue().splitlines()
        diff_lines = [line for line in lines if line.startswith("diff: ")]
        self.assertEqual(len(diff_lines), 1)
        self.assertIn("diff.patch", diff_lines[0])
        self.assertIn("+1 -1", diff_lines[0])
        self.assertLessEqual(len(lines), 12)

    def test_diff_command_prints_the_latest_patch(self):
        self.good_run()
        with mock.patch("sys.stdout", new=StringIO()) as printed:
            code = delegate.main(["diff", "1", "--root", str(self.root)])
        self.assertEqual(code, 0)
        self.assertIn("+print('hello')", printed.getvalue())

    def test_diff_command_without_a_run(self):
        with mock.patch("sys.stdout", new=StringIO()):
            self.assertEqual(delegate.main(["diff", "9", "--root", str(self.root)]), 2)

    def test_diff_without_git(self):
        shutil.rmtree(self.root / ".git")
        self.good_run()
        patch = self.patch()
        self.assertIn("-print('hi')", patch)
        self.assertIn("+print('hello')", patch)


if __name__ == "__main__":
    unittest.main()
