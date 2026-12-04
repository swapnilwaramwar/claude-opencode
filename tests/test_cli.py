"""Acceptance tests for delegate.py: the program that hands a PLAN.md step to opencode and checks the result.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest discover -s tests -v
opencode is never called for real: a fake opencode script (written per test) prints lines, edits files and
records its arguments, driven by the FAKE_PLAN environment variable."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import delegate  # noqa: E402

PLAN = textwrap.dedent("""\
    # PLAN.md: demo

    ## Step 1: add a greeting

    **Files you may edit:** `app.py`, `lib/util.py`

    Write it.

    ## Progress log

    ### Step 0: setup: DONE
    - nothing

    # Part 2: later

    ## Step 2: no file list here
    """)

REPORT = "\n### Step 1: add a greeting: DONE\n- Changed: app.py\n"

FAKE = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys, time
    from pathlib import Path
    plan = json.loads(os.environ.get("FAKE_PLAN", "{}"))
    Path(os.environ["FAKE_ARGV"]).write_text(json.dumps(sys.argv[1:]))
    Path(os.environ["FAKE_ARGV"] + ".pwd").write_text(os.environ.get("PWD", ""))
    for line in plan.get("print", []):
        print(line, flush=True)
    for path, content in plan.get("write", {}).items():
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(content)
    if plan.get("append_report"):
        text = Path("PLAN.md").read_text()
        marker = "\\n# Part 2"
        text = text.replace(marker, plan["append_report"] + marker, 1)
        Path("PLAN.md").write_text(text)
    if plan.get("plan_text") is not None:
        Path("PLAN.md").write_text(plan["plan_text"])
    sys.exit(plan.get("exit", 0))
    """)


def git(root, *args):
    # No background maintenance: it writes .git/maintenance.lock while some tests delete .git (failed on macOS CI).
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "maintenance.auto=false",
                    "-c", "gc.auto=0", *args], cwd=root, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Base(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "project"
        self.root.mkdir()
        (self.root / "PLAN.md").write_text(PLAN)
        (self.root / "app.py").write_text("print('hi')\n")
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_app.py").write_text("import unittest\n")
        (self.root / ".gitignore").write_text("ignored/\n")
        git(self.root, "init", "-q")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "start")
        self.fake = Path(self.temporary.name) / "fake-opencode"
        self.fake.write_text(FAKE)
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IEXEC)
        self.env = {k: os.environ.get(k) for k in ("DELEGATE_OPENCODE", "DELEGATE_MODEL", "FAKE_PLAN", "FAKE_ARGV", "DELEGATE_HOME", "XDG_CONFIG_HOME")}
        self.home = Path(self.temporary.name) / "home-delegate"
        os.environ["DELEGATE_HOME"] = str(self.home)
        os.environ["XDG_CONFIG_HOME"] = str(Path(self.temporary.name) / "xdg")  # init never writes the real ~/.config
        self.argv_file = Path(self.temporary.name) / "argv.json"
        os.environ["FAKE_ARGV"] = str(self.argv_file)
        os.environ["DELEGATE_OPENCODE"] = str(self.fake)
        os.environ.pop("DELEGATE_MODEL", None)
        self.suite("print('Ran 3 tests in 0.01s'); print(); print('OK')", 0)

    def tearDown(self):
        for key, value in self.env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temporary.cleanup()

    def suite(self, code, exit_code):
        """Make the project's test command a tiny Python program with a known output and exit code."""
        (self.root / ".delegate").mkdir(exist_ok=True)
        config_path = self.root / ".delegate" / "config.json"
        config = json.loads(config_path.read_text()) if config_path.exists() else {}
        config["test_command"] = [sys.executable, "-c", f"{code}; import sys; sys.exit({exit_code})"]
        config_path.write_text(json.dumps(config))

    def fake_plan(self, **plan):
        os.environ["FAKE_PLAN"] = json.dumps(plan)

    def run_cli(self, *args):
        return delegate.main([*args, "--root", str(self.root)])

    def current(self):
        return json.loads((self.root / ".delegate" / "current.json").read_text())

    def good_run(self, **extra):
        plan = {"print": ["\x1b[1mbuild\x1b[0m working", "done"], "write": {"app.py": "print('hello')\n"},
                "append_report": REPORT}
        plan.update(extra)
        self.fake_plan(**plan)
        return self.run_cli("run", "1")


class InitTest(Base):
    def test_init_creates_files_and_never_overwrites(self):
        fresh = Path(self.temporary.name) / "fresh"
        fresh.mkdir()
        self.assertEqual(delegate.main(["init", "--root", str(fresh)]), 0)
        for name in ("AGENTS.md", "PLAN.md", ".delegate/config.json"):
            self.assertTrue((fresh / name).exists(), name)
        self.assertIn("## Progress log", (fresh / "PLAN.md").read_text())
        self.assertIn(".delegate/", (fresh / ".gitignore").read_text().splitlines())
        (fresh / "AGENTS.md").write_text("mine")
        self.assertEqual(delegate.main(["init", "--root", str(fresh)]), 0)
        self.assertEqual((fresh / "AGENTS.md").read_text(), "mine")
        self.assertEqual((fresh / ".gitignore").read_text().splitlines().count(".delegate/"), 1)


class RunTest(Base):
    def test_unknown_step_is_refused_before_opencode_runs(self):
        self.fake_plan(print=["should not run"])
        self.assertEqual(self.run_cli("run", "N"), 2)
        self.assertFalse(self.argv_file.exists())

    def test_happy_path(self):
        self.assertEqual(self.good_run(), 0)
        argv = json.loads(self.argv_file.read_text())
        self.assertEqual(argv[:5], ["run", "-m", "opencode/deepseek-v4.1-flash-free", "--title", "Step 1"])
        self.assertIn("Do Step 1 only", argv[5])
        state = self.current()
        self.assertEqual((state["step"], state["status"], state["exit_code"]), ("1", "checked", 0))
        self.assertTrue(state["check"]["passed"])
        self.assertTrue(state["ended"])
        log = (self.root / state["log"]).read_text()
        self.assertIn("build working", log)
        self.assertNotIn("\x1b", log)
        run_dir = (self.root / state["log"]).parent
        self.assertTrue((run_dir / "before.json").exists())
        self.assertTrue((run_dir / "check.json").exists())

    def test_opencode_sees_the_project_as_its_folder(self):
        """opencode trusts the PWD variable, so a stale PWD from the caller's shell sends it to the wrong project."""
        saved = os.environ.get("PWD")
        os.environ["PWD"] = self.temporary.name
        try:
            self.good_run()
        finally:
            if saved is None:
                os.environ.pop("PWD", None)
            else:
                os.environ["PWD"] = saved
        seen = Path(self.argv_file.read_text() and (str(self.argv_file) + ".pwd")).read_text()
        self.assertEqual(Path(seen).resolve(), self.root.resolve())

    def test_latest_run_pointer_for_the_panel(self):
        self.good_run()
        pointer = json.loads((self.home / "latest.json").read_text())
        self.assertEqual(pointer["root"], str(self.root.resolve()))
        self.assertEqual(pointer["run_id"], self.current()["run_id"])

    def test_opencode_failure_is_recorded(self):
        self.assertEqual(self.good_run(exit=3), 1)
        state = self.current()
        self.assertEqual((state["status"], state["exit_code"]), ("failed", 3))
        self.assertIsNotNone(state["check"])

    def test_model_choice_order(self):
        config_path = self.root / ".delegate" / "config.json"
        config = json.loads(config_path.read_text())
        config["model"] = "opencode/from-config"
        config_path.write_text(json.dumps(config))
        self.good_run()
        self.assertEqual(json.loads(self.argv_file.read_text())[2], "opencode/from-config")
        git(self.root, "checkout", "-q", "--", "app.py", "PLAN.md")
        os.environ["DELEGATE_MODEL"] = "opencode/from-env"
        self.good_run()
        self.assertEqual(json.loads(self.argv_file.read_text())[2], "opencode/from-env")
        git(self.root, "checkout", "-q", "--", "app.py", "PLAN.md")
        self.fake_plan(write={"app.py": "x\n"}, append_report=REPORT)
        self.run_cli("run", "1", "--model", "opencode/from-flag")
        self.assertEqual(json.loads(self.argv_file.read_text())[2], "opencode/from-flag")

    def test_refuses_while_a_run_is_in_progress(self):
        (self.root / ".delegate" / "current.json").write_text(json.dumps(
            {"step": "1", "status": "running", "pid": os.getpid()}))
        self.fake_plan(print=["should not run"])
        self.assertEqual(self.run_cli("run", "1"), 2)
        self.assertFalse(self.argv_file.exists())

    def test_no_check_flag(self):
        self.fake_plan(write={"app.py": "x\n"}, append_report=REPORT)
        self.assertEqual(self.run_cli("run", "1", "--no-check"), 0)
        state = self.current()
        self.assertEqual(state["status"], "finished")
        self.assertIsNone(state["check"])


class CheckTest(Base):
    def verdict(self):
        return json.loads((self.root / self.current()["log"]).parent.joinpath("check.json").read_text())

    def test_editing_a_test_fails(self):
        self.assertEqual(self.good_run(write={"app.py": "x\n", "tests/test_app.py": "changed\n"}), 1)
        verdict = self.verdict()
        self.assertFalse(verdict["tests_unchanged"])
        self.assertEqual(verdict["tests_changed"], ["tests/test_app.py"])
        self.assertFalse(verdict["passed"])

    def test_adding_a_test_fails(self):
        self.good_run(write={"app.py": "x\n", "tests/test_new.py": "new\n"})
        verdict = self.verdict()
        self.assertEqual(verdict["tests_added"], ["tests/test_new.py"])
        self.assertFalse(verdict["passed"])

    def test_file_outside_the_allowed_list_fails(self):
        self.good_run(write={"app.py": "x\n", "other.py": "y\n"})
        verdict = self.verdict()
        self.assertEqual(verdict["allowed"], ["app.py", "lib/util.py"])
        self.assertEqual(verdict["changed_files"], ["app.py", "other.py"])
        self.assertEqual(verdict["outside_allowed"], ["other.py"])
        self.assertFalse(verdict["passed"])

    def test_gitignored_and_delegate_files_are_not_counted(self):
        self.good_run(write={"app.py": "x\n", "ignored/cache.txt": "z\n"})
        verdict = self.verdict()
        self.assertEqual(verdict["changed_files"], ["app.py"])
        self.assertTrue(verdict["passed"])

    def test_missing_report_fails(self):
        self.good_run(append_report=None)
        verdict = self.verdict()
        self.assertFalse(verdict["report_found"])
        self.assertFalse(verdict["passed"])

    def test_report_in_the_wrong_place_fails(self):
        self.good_run(append_report=None, plan_text=PLAN + REPORT)
        self.assertFalse(self.verdict()["report_found"])

    def test_removed_heading_fails(self):
        self.good_run(append_report=None, plan_text=PLAN.replace("# Part 2: later\n", REPORT))
        verdict = self.verdict()
        self.assertEqual(verdict["headings_removed"], ["# Part 2: later"])
        self.assertFalse(verdict["passed"])

    def test_failing_suite_fails(self):
        self.suite("print('Ran 5 tests in 0.1s'); print('FAILED (failures=2)')", 1)
        self.good_run()
        suite = self.verdict()["suite"]
        self.assertEqual((suite["passed"], suite["ran"], suite["summary"]), (False, 5, "FAILED (failures=2)"))
        self.assertFalse(self.verdict()["passed"])

    def test_suite_result_parsed(self):
        self.good_run()
        suite = self.verdict()["suite"]
        self.assertEqual((suite["passed"], suite["ran"], suite["summary"]), (True, 3, "OK"))

    def test_step_without_file_list_does_not_fail_on_files(self):
        plan = PLAN + "\n"
        (self.root / "PLAN.md").write_text(plan)
        git(self.root, "commit", "-q", "-am", "plan")
        self.fake_plan(write={"anything.py": "x\n"},
                       plan_text=plan.replace("# Part 2: later", "### Step 2: no file list here: DONE\n\n# Part 2: later"))
        self.assertEqual(self.run_cli("run", "2"), 0)
        verdict = self.verdict()
        self.assertIsNone(verdict["allowed"])
        self.assertEqual(verdict["outside_allowed"], [])

    def test_check_command_rechecks_the_latest_run(self):
        self.good_run()
        (self.root / "app.py").write_text("changed after\n")
        (self.root / "extra.py").write_text("new\n")
        self.assertEqual(self.run_cli("check", "1"), 1)
        self.assertEqual(self.verdict()["outside_allowed"], ["extra.py"])

    def test_check_prints_a_short_summary(self):
        self.good_run()
        import io
        from contextlib import redirect_stdout
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            self.run_cli("check", "1")
        text = buffer.getvalue()
        self.assertIn("Step 1 check: PASS", text)
        self.assertLessEqual(len(text.strip().splitlines()), 12)


class StatusTest(Base):
    def test_status_without_runs(self):
        import io
        from contextlib import redirect_stdout
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            self.assertEqual(self.run_cli("status"), 0)
        self.assertIn("no runs yet", buffer.getvalue())

    def test_status_json(self):
        self.good_run()
        import io
        from contextlib import redirect_stdout
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            self.run_cli("status", "--json")
        self.assertEqual(json.loads(buffer.getvalue())["status"], "checked")


if __name__ == "__main__":
    unittest.main()
