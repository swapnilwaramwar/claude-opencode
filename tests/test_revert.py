"""Acceptance tests for Step 13: `delegate revert STEP` undoes a worker's edits and nothing else.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_revert -v"""
import json
import os
import shutil
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate  # noqa: E402


class RevertTest(Base):
    def run_step(self, **plan):
        plan.setdefault("append_report", REPORT)
        self.fake_plan(**plan)
        with redirect_stdout(StringIO()):
            self.run_cli("run", "1")

    def revert(self):
        output = StringIO()
        with redirect_stdout(output):
            code = self.run_cli("revert", "1")
        return code, output.getvalue()

    def test_worker_edit_of_a_clean_file_comes_back_from_git(self):
        self.run_step(write={"app.py": "print('worker')\n"})
        code, output = self.revert()
        self.assertEqual(code, 0)
        self.assertEqual((self.root / "app.py").read_text(), "print('hi')\n")
        self.assertIn("restored app.py", output)
        self.assertIn("Reverted Step 1: 1 restored, 0 deleted, 0 skipped", output)

    def test_claude_edit_before_the_run_is_kept(self):
        (self.root / "app.py").write_text("print('claude was here')\n")
        self.run_step(write={"app.py": "print('worker')\n"})
        self.revert()
        self.assertEqual((self.root / "app.py").read_text(), "print('claude was here')\n")

    def test_new_files_are_deleted_with_their_empty_folders(self):
        self.run_step(write={"lib/util.py": "x = 1\n", "app.py": "print('worker')\n"})
        code, output = self.revert()
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "lib" / "util.py").exists())
        self.assertFalse((self.root / "lib").exists(), "an emptied folder is removed")
        self.assertTrue(self.root.exists())
        self.assertIn("deleted lib/util.py", output)
        self.assertIn("1 restored, 1 deleted", output)

    def test_plan_and_tests_are_never_touched(self):
        self.run_step(write={"app.py": "print('worker')\n", "tests/test_app.py": "import os\n"})
        plan_after_run = (self.root / "PLAN.md").read_text()
        self.revert()
        self.assertEqual((self.root / "tests" / "test_app.py").read_text(), "import os\n")
        self.assertEqual((self.root / "PLAN.md").read_text(), plan_after_run)
        self.assertIn("### Step 1: add a greeting", plan_after_run)

    def test_file_deleted_before_the_run_stays_deleted(self):
        (self.root / "app.py").unlink()
        self.run_step(write={"app.py": "print('worker')\n"})
        code, output = self.revert()
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "app.py").exists())
        self.assertIn("deleted app.py", output)

    def test_works_without_git(self):
        shutil.rmtree(self.root / ".git")
        (self.root / "notes.txt").write_text("mine\n")
        self.run_step(write={"app.py": "print('worker')\n", "extra.py": "y = 2\n"})
        code, _ = self.revert()
        self.assertEqual(code, 0)
        self.assertEqual((self.root / "app.py").read_text(), "print('hi')\n")
        self.assertFalse((self.root / "extra.py").exists())
        self.assertEqual((self.root / "notes.txt").read_text(), "mine\n")

    def test_refuses_during_a_run(self):
        (self.root / ".delegate" / "current.json").write_text(
            json.dumps({"step": "1", "status": "running", "pid": os.getpid()}))
        code, output = self.revert()
        self.assertEqual(code, 2)
        self.assertIn("A run is in progress", output)

    def test_no_run(self):
        code, output = self.revert()
        self.assertEqual(code, 2)
        self.assertIn("No run found for Step 1", output)

    def test_no_check(self):
        self.fake_plan(write={"app.py": "print('worker')\n"})
        with redirect_stdout(StringIO()):
            self.run_cli("run", "1", "--no-check")
        code, output = self.revert()
        self.assertEqual(code, 2)
        self.assertIn('run "delegate check 1" first', output)
        self.assertEqual((self.root / "app.py").read_text(), "print('worker')\n")


if __name__ == "__main__":
    import unittest
    unittest.main()
