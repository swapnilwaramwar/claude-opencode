"""Acceptance tests for Step 10: a bounded auto-retry when only the suite or the report failed.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_retry -v
The fake worker records every call. On `session list` it prints sessions as JSON; on `run` it does what
FAKE_PLAN["attempts"][n] says, where n counts the `run` calls so far. The project's test suite passes only when
app.py contains "fixed". A 30-second alarm turns a hang into a failure."""
import json
import signal
import sys
import textwrap
import time
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate  # noqa: E402

RETRY_FAKE = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys, time
    from pathlib import Path
    plan = json.loads(os.environ.get("FAKE_PLAN", "{}"))
    args = sys.argv[1:]
    record = Path(os.environ["FAKE_ARGV"])
    with open(record, "a") as handle:
        handle.write(json.dumps(args) + "\\n")
    if args[:2] == ["session", "list"]:
        now = int(time.time() * 1000)
        here = os.environ.get("PWD", "")
        sessions = [
            {"id": "ses_other_project", "title": "Step 1", "created": now, "directory": "/somewhere/else"},
            {"id": "ses_old_run", "title": "Step 1", "created": now - 86400000, "directory": here},
            {"id": "ses_other_step", "title": "Step 7", "created": now, "directory": here},
            {"id": "ses_this_run", "title": "Step 1", "created": now - 500, "directory": here},
        ]
        print(json.dumps([] if plan.get("no_sessions") else sessions))
        sys.exit(0)
    runs = sum(1 for line in record.read_text().splitlines() if json.loads(line)[:1] == ["run"])
    attempts = plan.get("attempts", [])
    behaviour = attempts[min(runs, len(attempts)) - 1] if attempts else "good"
    print("> build attempt " + str(runs), flush=True)

    def report():
        text = Path("PLAN.md").read_text()
        if "### Step 1: add a greeting" not in text:
            Path("PLAN.md").write_text(text.replace("\\n# Part 2", plan["report"] + "\\n# Part 2", 1))

    if behaviour == "good":
        Path("app.py").write_text("print('fixed')\\n")
        report()
    elif behaviour == "broken":
        Path("app.py").write_text("print('broken')\\n")
        report()
    elif behaviour == "fix":
        Path("app.py").write_text("print('fixed')\\n")
    elif behaviour == "no_report":
        Path("app.py").write_text("print('fixed')\\n")
    elif behaviour == "report":
        report()
    elif behaviour == "broken_and_edit_test":
        Path("app.py").write_text("print('broken')\\n")
        Path("tests/test_app.py").write_text("import unittest  # made easier\\n")
        report()
    elif behaviour == "broken_and_outside":
        Path("app.py").write_text("print('broken')\\n")
        Path("other.py").write_text("x = 1\\n")
        report()
    sys.exit(0)
    """)

# The project's suite: 100 lines of noise, then OK only when app.py says "fixed".
SUITE = (
    "import pathlib, sys\n"
    "text = pathlib.Path('app.py').read_text()\n"
    "for number in range(1, 101): print('noise-%03d' % number)\n"
    "ok = 'fixed' in text\n"
    "print('KeyError: greeting' if not ok else 'all good')\n"
    "print('Ran 2 tests in 0.01s'); print()\n"
    "print('OK' if ok else 'FAILED (failures=1)')\n"
    "sys.exit(0 if ok else 1)\n"
)


class RetryTest(Base):
    def setUp(self):
        super().setUp()
        self.fake.write_text(RETRY_FAKE)
        config_path = self.root / ".delegate" / "config.json"
        config = json.loads(config_path.read_text())
        config["test_command"] = [sys.executable, "-c", SUITE]
        config["fallback_models"] = []
        config_path.write_text(json.dumps(config))

        def too_slow(signum, frame):
            raise TimeoutError("the run did not finish within 30 seconds")

        self.old_alarm = signal.signal(signal.SIGALRM, too_slow)
        signal.alarm(30)

    def tearDown(self):
        signal.alarm(0)
        signal.signal(signal.SIGALRM, self.old_alarm)
        super().tearDown()

    def attempts(self, *behaviours, **extra):
        self.fake_plan(attempts=list(behaviours), report=REPORT, **extra)

    def calls(self):
        if not self.argv_file.exists():
            return []
        return [json.loads(line) for line in self.argv_file.read_text().splitlines()]

    def run_calls(self):
        return [args for args in self.calls() if args[:1] == ["run"]]

    def prompt_of(self, args):
        return args[args.index("--print-logs") - 1]

    def run_dir(self):
        return self.root / ".delegate" / "runs" / self.current()["run_id"]

    def quiet_run(self, *extra):
        with redirect_stdout(StringIO()):
            return self.run_cli("run", "1", *extra)

    # --- defaults and the passing path ---

    def test_default_is_no_retry(self):
        self.assertEqual(delegate.DEFAULT_RETRIES, 0)
        self.attempts("broken", "fix")
        self.assertEqual(self.quiet_run(), 1)
        self.assertEqual(len(self.run_calls()), 1)
        state = self.current()
        self.assertEqual(state["retries"], 0)
        self.assertEqual(state["attempts"], [{"attempt": 1, "log": state["log"], "passed": False, "failed": ["suite"]}])

    def test_passing_run_pays_nothing(self):
        self.attempts("good")
        started = time.monotonic()
        self.assertEqual(self.quiet_run("--retries", "2"), 0)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.calls()[0][:1], ["run"])
        self.assertEqual(len(self.calls()), 1, "no session list and no retry on a passing run")
        self.assertFalse((self.run_dir() / "attempt-2").exists())
        self.assertEqual(len(self.current()["attempts"]), 1)

    def test_init_writes_retries(self):
        fresh = Path(self.temporary.name) / "fresh"
        fresh.mkdir()
        with redirect_stdout(StringIO()):
            delegate.main(["init", "--root", str(fresh), "--no-global"])
        config = json.loads((fresh / ".delegate" / "config.json").read_text())
        self.assertEqual(config["retries"], 0)

    # --- the retry itself ---

    def test_failing_suite_is_retried_in_the_same_session(self):
        self.attempts("broken", "fix")
        self.assertEqual(self.quiet_run("--retries", "1"), 0)
        runs = self.run_calls()
        self.assertEqual(len(runs), 2)
        second = runs[1]
        self.assertNotIn("--continue", second)
        self.assertNotIn("-c", second)
        self.assertEqual(second[second.index("--session") + 1], "ses_this_run")
        self.assertEqual(second[:5], ["run", "-m", runs[0][2], "--title", "Step 1"])
        self.assertEqual(second[-3:], ["--print-logs", "--log-level", "ERROR"])
        prompt = self.prompt_of(second)
        self.assertIn("The check of Step 1 failed", prompt)
        self.assertIn("- suite: FAILED (failures=1)", prompt)
        self.assertIn("KeyError: greeting", prompt)
        state = self.current()
        self.assertEqual(state["status"], "checked")
        self.assertTrue(state["check"]["passed"])
        self.assertEqual([a["attempt"] for a in state["attempts"]], [1, 2])
        self.assertEqual([a["passed"] for a in state["attempts"]], [False, True])
        self.assertEqual(state["attempts"][0]["failed"], ["suite"])
        self.assertEqual(state["attempts"][1]["failed"], [])

    def test_every_attempt_keeps_its_own_files(self):
        self.attempts("broken", "fix")
        self.quiet_run("--retries", "1")
        run_dir = self.run_dir()
        attempt = run_dir / "attempt-2"
        for name in ("opencode.log", "before.json", "check.json"):
            self.assertTrue((attempt / name).exists(), name)
        self.assertIn("print('broken')", (attempt / "before" / "app.py").read_text(),
                      "attempt 2 starts from what attempt 1 left")
        self.assertIn("> build attempt 1", (run_dir / "opencode.log").read_text())
        log = (attempt / "opencode.log").read_text()
        self.assertTrue(log.startswith("--- delegate: check failed (suite); retry 1 of 1 ---"), log[:200])
        self.assertIn("> build attempt 2", log)
        state = self.current()
        self.assertEqual(state["log"], (attempt / "opencode.log").relative_to(self.root).as_posix())
        self.assertEqual(state["attempts"][1]["log"], state["log"])
        self.assertTrue(json.loads((attempt / "check.json").read_text())["passed"])
        whole_run = json.loads((run_dir / "check.json").read_text())
        self.assertTrue(whole_run["passed"])
        self.assertIn("app.py", whole_run["changed_files"])
        self.assertIn("print('fixed')", (run_dir / "diff.patch").read_text())

    def test_missing_report_is_retried(self):
        self.attempts("no_report", "report")
        self.assertEqual(self.quiet_run("--retries", "1"), 0)
        self.assertEqual(len(self.run_calls()), 2)
        prompt = self.prompt_of(self.run_calls()[1])
        self.assertIn('- report: no "### Step 1" report in the Progress log of PLAN.md', prompt)
        self.assertNotIn("- suite:", prompt)
        self.assertEqual(self.current()["attempts"][0]["failed"], ["report"])

    def test_prompt_holds_only_the_tail_of_the_test_output(self):
        self.attempts("broken", "fix")
        self.quiet_run("--retries", "1")
        prompt = self.prompt_of(self.run_calls()[1])
        self.assertIn("noise-100", prompt)
        self.assertNotIn("noise-050", prompt)
        self.assertNotIn("## Step 1: add a greeting", prompt, "the retry prompt does not resend the plan")

    def test_suite_tail_is_in_the_check(self):
        self.attempts("broken")
        self.quiet_run()
        tail = self.current()["check"]["suite"]["tail"]
        self.assertEqual(len(tail.splitlines()), 40)
        self.assertTrue(tail.splitlines()[-1].startswith("FAILED"))

    def test_retries_stop_at_the_cap(self):
        self.attempts("broken", "broken", "broken", "broken")
        self.assertEqual(self.quiet_run("--retries", "2"), 1)
        self.assertEqual(len(self.run_calls()), 3)
        state = self.current()
        self.assertEqual([a["attempt"] for a in state["attempts"]], [1, 2, 3])
        self.assertFalse(state["check"]["passed"])
        self.assertTrue((self.run_dir() / "attempt-3" / "opencode.log").exists())
        self.assertFalse((self.run_dir() / "attempt-4").exists())
        self.assertTrue((self.run_dir() / "attempt-3" / "opencode.log").read_text()
                        .startswith("--- delegate: check failed (suite); retry 2 of 2 ---"))

    def test_retries_from_the_config(self):
        path = self.root / ".delegate" / "config.json"
        config = json.loads(path.read_text())
        config["retries"] = 1
        path.write_text(json.dumps(config))
        self.attempts("broken", "fix")
        self.assertEqual(self.quiet_run(), 0)
        self.assertEqual(len(self.run_calls()), 2)
        self.assertEqual(self.current()["retries"], 1)

    def test_flag_beats_the_config(self):
        path = self.root / ".delegate" / "config.json"
        config = json.loads(path.read_text())
        config["retries"] = 3
        path.write_text(json.dumps(config))
        self.attempts("broken", "fix")
        self.assertEqual(self.quiet_run("--retries", "0"), 1)
        self.assertEqual(len(self.run_calls()), 1)

    def test_no_session_found_retries_in_a_fresh_session(self):
        self.attempts("broken", "fix", no_sessions=True)
        self.assertEqual(self.quiet_run("--retries", "1"), 0)
        second = self.run_calls()[1]
        self.assertNotIn("--session", second)
        self.assertNotIn("--continue", second)
        self.assertIn("The check of Step 1 failed", self.prompt_of(second))

    # --- never retry what Claude must review ---

    def test_edited_test_is_never_retried(self):
        self.attempts("broken_and_edit_test", "fix")
        self.assertEqual(self.quiet_run("--retries", "2"), 1)
        self.assertEqual(len(self.run_calls()), 1)
        self.assertEqual(self.current()["attempts"][0]["failed"], ["tests_unchanged", "suite"])

    def test_file_outside_the_list_is_never_retried(self):
        self.attempts("broken_and_outside", "fix")
        self.assertEqual(self.quiet_run("--retries", "2"), 1)
        self.assertEqual(len(self.run_calls()), 1)
        self.assertEqual(self.current()["attempts"][0]["failed"], ["outside_allowed", "suite"])

    def test_no_check_never_retries(self):
        self.attempts("broken", "fix")
        self.quiet_run("--retries", "2", "--no-check")
        self.assertEqual(len(self.run_calls()), 1)
        self.assertEqual(self.current()["attempts"], [])

    # --- helpers and status ---

    def test_failed_checks_order(self):
        verdict = {"tests_unchanged": False, "outside_allowed": ["x.py"], "suite": {"passed": False},
                   "report_found": False, "headings_removed": ["## Step 1"]}
        self.assertEqual(delegate.failed_checks(verdict),
                         ["tests_unchanged", "outside_allowed", "suite", "report", "headings"])
        clean = {"tests_unchanged": True, "outside_allowed": [], "suite": {"passed": True},
                 "report_found": True, "headings_removed": []}
        self.assertEqual(delegate.failed_checks(clean), [])

    def test_find_session_picks_this_run(self):
        self.attempts()
        since = int(time.time() * 1000)
        self.assertEqual(delegate.find_session(self.root, "1", since), "ses_this_run")
        self.assertEqual(self.calls()[-1][:4], ["session", "list", "--format", "json"])
        self.assertIsNone(delegate.find_session(self.root, "3", since))

    def test_find_session_survives_a_broken_opencode(self):
        self.fake.write_text("#!/bin/sh\necho 'not json'\nexit 1\n")
        self.assertIsNone(delegate.find_session(self.root, "1", 0))

    def test_status_counts_attempts(self):
        self.attempts("broken", "fix")
        self.quiet_run("--retries", "1")
        output = StringIO()
        with redirect_stdout(output):
            self.run_cli("status")
        self.assertIn("attempts: 2", output.getvalue())


if __name__ == "__main__":
    import unittest
    unittest.main()
