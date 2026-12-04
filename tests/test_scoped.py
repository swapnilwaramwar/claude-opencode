"""Acceptance tests for Step 11: the worker gets its step's text and its files, not the whole plan.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_scoped -v"""
import json
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate  # noqa: E402


class ScopedTest(Base):
    def run_args(self, step="1"):
        self.fake_plan(write={"app.py": "print('hello')\n"}, append_report=REPORT)
        with redirect_stdout(StringIO()):
            self.run_cli("run", step, "--no-check")
        return json.loads(self.argv_file.read_text())

    def prompt(self, args):
        return args[5]

    def test_step_text(self):
        text = delegate.step_text(self.root, "1")
        self.assertTrue(text.startswith("## Step 1: add a greeting"))
        self.assertIn("**Files you may edit:** `app.py`, `lib/util.py`", text)
        self.assertTrue(text.endswith("Write it."))
        self.assertNotIn("Progress log", text)
        self.assertIsNone(delegate.step_text(self.root, "9"))

    def test_prompt_holds_the_step_and_not_the_others(self):
        args = self.run_args()
        prompt = self.prompt(args)
        self.assertIn("Do Step 1 only", prompt)
        self.assertIn("## Step 1: add a greeting", prompt)
        self.assertIn("Write it.", prompt)
        self.assertNotIn("## Step 2", prompt)
        self.assertNotIn("Step 0: setup", prompt)
        self.assertNotIn("Read AGENTS.md and PLAN.md", prompt)

    def test_existing_allowed_files_are_attached_after_the_prompt(self):
        args = self.run_args()
        self.assertEqual(args[:5], ["run", "-m", delegate.DEFAULT_MODEL, "--title", "Step 1"])
        self.assertEqual(args[-3:], ["--print-logs", "--log-level", "ERROR"])
        # app.py exists, lib/util.py does not: only app.py is attached.
        self.assertEqual(args[6:-3], ["--file", "app.py"])

    def test_every_listed_file_in_order(self):
        (self.root / "lib").mkdir()
        (self.root / "lib" / "util.py").write_text("x = 1\n")
        args = self.run_args()
        self.assertEqual(args[6:-3], ["--file", "app.py", "--file", "lib/util.py"])

    def test_big_files_folders_and_escapes_are_skipped(self):
        plan = (self.root / "PLAN.md").read_text().replace(
            "`app.py`, `lib/util.py`", "`app.py`, `big.bin`, `lib`, `../outside.py`")
        (self.root / "PLAN.md").write_text(plan)
        (self.root / "big.bin").write_bytes(b"x" * 300_000)
        (self.root / "lib").mkdir()
        (self.root.parent / "outside.py").write_text("secret = 1\n")
        args = self.run_args()
        self.assertEqual(args[6:-3], ["--file", "app.py"])

    def test_at_most_ten_files(self):
        names = [f"m{index}.py" for index in range(12)]
        for name in names:
            (self.root / name).write_text("x = 1\n")
        plan = (self.root / "PLAN.md").read_text().replace(
            "`app.py`, `lib/util.py`", ", ".join(f"`{name}`" for name in names))
        (self.root / "PLAN.md").write_text(plan)
        args = self.run_args()
        files = args[6:-3][1::2]
        self.assertEqual(files, names[:10])

    def test_step_without_a_file_list_attaches_nothing(self):
        args = self.run_args("2")
        self.assertEqual(args[-3:], ["--print-logs", "--log-level", "ERROR"])
        self.assertNotIn("--file", args)
        self.assertIn("## Step 2: no file list here", self.prompt(args))


if __name__ == "__main__":
    import unittest
    unittest.main()
