"""Acceptance tests for Step 18: `delegate run N --worktree` runs a step in its own git worktree and merges it back.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_worktree -v
The fake worker reads its step from `--title "Step N"` and does what FAKE_PLAN["steps"][N] says. It can also edit
the main tree while it runs (FAKE_MAIN), the way Claude keeps working during a run."""
import json
import os
import shutil
import subprocess
import sys
import textwrap
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPO, REPORT, Base, delegate, git  # noqa: E402

REPORT_2 = "\n### Step 2: no file list here: DONE\n- Changed: lib/two.py\n"

WORKTREE_FAKE = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys, time
    from pathlib import Path
    plan = json.loads(os.environ.get("FAKE_PLAN", "{}"))
    args = sys.argv[1:]
    step = args[args.index("--title") + 1].split()[-1]
    todo = plan.get("steps", {}).get(step, {})
    Path(os.environ["FAKE_ARGV"] + "." + step + ".cwd").write_text(os.getcwd())
    for rel in todo.get("require", []):
        if not Path(rel).exists():
            print("missing " + rel, flush=True); sys.exit(3)
    for rel in todo.get("require_absent", []):
        if Path(rel).exists():
            print("unexpected " + rel, flush=True); sys.exit(3)
    for rel, text in todo.get("require_text", {}).items():
        if text not in Path(rel).read_text():
            print("no text in " + rel, flush=True); sys.exit(3)
    main = Path(os.environ["FAKE_MAIN"])
    for rel, text in todo.get("main_edits", {}).items():
        (main / rel).parent.mkdir(parents=True, exist_ok=True)
        (main / rel).write_text(text)
    if todo.get("main_plan_line"):
        plan_path = main / "PLAN.md"
        plan_path.write_text(plan_path.read_text().replace(
            "# PLAN.md: demo\\n", "# PLAN.md: demo\\n" + todo["main_plan_line"] + "\\n", 1))
    time.sleep(todo.get("sleep", 0))
    for rel, text in todo.get("write", {}).items():
        Path(rel).parent.mkdir(parents=True, exist_ok=True)
        Path(rel).write_text(text)
    if todo.get("report"):
        text = Path("PLAN.md").read_text()
        Path("PLAN.md").write_text(text.replace("\\n# Part 2", todo["report"] + "\\n# Part 2", 1))
    print("worker done", flush=True)
    """)


class WorktreeTest(Base):
    def setUp(self):
        super().setUp()
        self.fake.write_text(WORKTREE_FAKE)
        (self.root / "old.txt").write_text("old\n")
        # A real project ignores .delegate/ (delegate init does this); the worktrees live inside it.
        (self.root / ".gitignore").write_text("ignored/\n.delegate/\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "more")
        self.env["FAKE_MAIN"] = os.environ.get("FAKE_MAIN")
        os.environ["FAKE_MAIN"] = str(self.root)

    def steps(self, **steps):
        self.fake_plan(steps=steps)

    def run_worktree(self, step="1"):
        output = StringIO()
        with redirect_stdout(output):
            code = self.run_cli("run", step, "--worktree")
        return code, output.getvalue()

    def worktrees(self):
        listing = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=self.root,
                                 capture_output=True, text=True, check=True).stdout
        return [line for line in listing.splitlines() if line.startswith("worktree ")]

    def worker_cwd(self, step="1"):
        return Path(Path(str(self.argv_file) + f".{step}.cwd").read_text())

    def test_passing_step_is_merged_back(self):
        self.steps(**{"1": {"write": {"app.py": "print('worker')\n"}, "report": REPORT}})
        code, output = self.run_worktree()
        self.assertEqual(code, 0, output)
        self.assertIn("worktree: .delegate/worktrees/1-", output)
        self.assertIn("merged Step 1 from its worktree", output)
        self.assertEqual((self.root / "app.py").read_text(), "print('worker')\n")
        self.assertIn("### Step 1: add a greeting: DONE", (self.root / "PLAN.md").read_text())
        cwd = self.worker_cwd()
        self.assertNotEqual(cwd.resolve(), self.root.resolve(), "the worker ran in its own folder")
        self.assertFalse(cwd.exists(), "the worktree is removed after the merge")
        self.assertEqual(len(self.worktrees()), 1)
        runs = list((self.root / ".delegate" / "runs").glob("1-*"))
        self.assertEqual(len(runs), 1)
        self.assertTrue((runs[0] / "check.json").exists())
        self.assertFalse((self.root / ".delegate" / "current.json").exists(),
                         "a worktree run never writes the main tree's current.json")
        self.assertFalse((self.root / ".delegate" / "merge.lock").exists())

    def test_worktree_starts_with_claudes_uncommitted_work(self):
        (self.root / "tests" / "test_new.py").write_text("import unittest\n")
        plan = (self.root / "PLAN.md").read_text().replace("Write it.", "Write it. Extra note.")
        (self.root / "PLAN.md").write_text(plan)
        (self.root / "old.txt").unlink()
        self.steps(**{"1": {"require": ["tests/test_new.py"], "require_absent": ["old.txt"],
                            "require_text": {"PLAN.md": "Extra note."},
                            "write": {"app.py": "print('worker')\n"}, "report": REPORT}})
        code, output = self.run_worktree()
        self.assertEqual(code, 0, output)
        self.assertIn("Extra note.", (self.root / "PLAN.md").read_text())
        self.assertIn("### Step 1: add a greeting: DONE", (self.root / "PLAN.md").read_text())
        self.assertTrue((self.root / "tests" / "test_new.py").exists())
        self.assertFalse((self.root / "old.txt").exists())

    def test_failed_check_keeps_the_worktree(self):
        self.suite("print('Ran 3 tests in 0.01s'); print(); print('FAILED (failures=1)')", 1)
        self.steps(**{"1": {"write": {"app.py": "print('worker')\n"}, "report": REPORT}})
        code, output = self.run_worktree()
        self.assertEqual(code, 1)
        self.assertIn("not merged: the check did not pass; the worktree is kept", output)
        self.assertEqual((self.root / "app.py").read_text(), "print('hi')\n")
        self.assertNotIn("### Step 1: add a greeting: DONE", (self.root / "PLAN.md").read_text())
        self.assertTrue(self.worker_cwd().exists())
        self.assertEqual(len(self.worktrees()), 2)

    def test_concurrent_edits_elsewhere_are_kept(self):
        self.steps(**{"1": {"main_edits": {"lib/other.py": "z = 1\n"}, "main_plan_line": "Claude's note.",
                            "write": {"app.py": "print('worker')\n"}, "report": REPORT}})
        code, output = self.run_worktree()
        self.assertEqual(code, 0, output)
        self.assertEqual((self.root / "lib" / "other.py").read_text(), "z = 1\n")
        plan = (self.root / "PLAN.md").read_text()
        self.assertIn("Claude's note.", plan)
        self.assertIn("### Step 1: add a greeting: DONE", plan)
        self.assertEqual((self.root / "app.py").read_text(), "print('worker')\n")

    def test_conflict_changes_nothing(self):
        self.steps(**{"1": {"main_edits": {"app.py": "print('claude')\n"},
                            "write": {"app.py": "print('worker')\n"}, "report": REPORT}})
        code, output = self.run_worktree()
        self.assertEqual(code, 1)
        self.assertIn("not merged: conflict in app.py", output)
        self.assertEqual((self.root / "app.py").read_text(), "print('claude')\n")
        self.assertNotIn("### Step 1: add a greeting: DONE", (self.root / "PLAN.md").read_text(),
                         "nothing is written when any path conflicts")
        self.assertTrue(self.worker_cwd().exists())
        self.assertFalse((self.root / ".delegate" / "merge.lock").exists())

    def test_two_steps_at_the_same_time(self):
        self.fake_plan(steps={"1": {"sleep": 1, "write": {"app.py": "print('one')\n"}, "report": REPORT},
                              "2": {"sleep": 1, "write": {"lib/two.py": "two = 2\n"}, "report": REPORT_2}})
        command = [sys.executable, str(REPO / "delegate.py"), "run"]
        runs = [subprocess.Popen([*command, step, "--worktree", "--root", str(self.root)],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=os.environ.copy())
                for step in ("1", "2")]
        outputs = [run.communicate(timeout=60)[0] for run in runs]
        self.assertEqual([run.returncode for run in runs], [0, 0], outputs)
        plan = (self.root / "PLAN.md").read_text()
        self.assertIn("### Step 1: add a greeting: DONE", plan)
        self.assertIn("### Step 2: no file list here: DONE", plan)
        self.assertEqual((self.root / "app.py").read_text(), "print('one')\n")
        self.assertEqual((self.root / "lib" / "two.py").read_text(), "two = 2\n")
        self.assertEqual(len(self.worktrees()), 1)

    def test_needs_git(self):
        shutil.rmtree(self.root / ".git")
        self.steps(**{"1": {"report": REPORT}})
        code, output = self.run_worktree()
        self.assertEqual(code, 2)
        self.assertIn("--worktree needs a git repository", output)

    def test_normal_run_is_unchanged(self):
        self.steps(**{"1": {"write": {"app.py": "print('worker')\n"}, "report": REPORT}})
        with redirect_stdout(StringIO()):
            code = self.run_cli("run", "1")
        self.assertEqual(code, 0)
        self.assertEqual(self.worker_cwd().resolve(), self.root.resolve())
        self.assertFalse((self.root / ".delegate" / "worktrees").exists())


if __name__ == "__main__":
    import unittest
    unittest.main()
