"""Acceptance tests for Step 4: a watchdog stops a worker that hangs, and a normal run is not slowed down.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_watchdog -v
Every test has a 30-second alarm, so a missing watchdog fails the test instead of hanging the suite."""
import json
import os
import signal
import sys
import textwrap
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import Base, delegate  # noqa: E402

SLOW_FAKE = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, subprocess, sys, time
    from pathlib import Path
    plan = json.loads(os.environ.get("FAKE_PLAN", "{}"))
    record = os.environ["FAKE_ARGV"]
    Path(record).write_text(json.dumps(sys.argv[1:]))
    if plan.get("read_stdin"):
        Path(record + ".stdin").write_text(repr(sys.stdin.read()))
    if plan.get("grandchild"):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        Path(record + ".child").write_text(str(child.pid))
    for line in plan.get("print", []):
        print(line, flush=True)
    if plan.get("close_output"):
        os.close(1)
        os.close(2)
    if plan.get("chatter"):
        while True:
            print("still working", flush=True)
            time.sleep(0.2)
    time.sleep(plan.get("sleep", 0))
    sys.exit(0)
    """)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class WatchdogTest(Base):
    def setUp(self):
        super().setUp()
        self.fake.write_text(SLOW_FAKE)

        def too_slow(signum, frame):
            raise TimeoutError("delegate run did not stop the worker within 30 seconds")

        self.old_alarm = signal.signal(signal.SIGALRM, too_slow)
        signal.alarm(30)

    def tearDown(self):
        signal.alarm(0)
        signal.signal(signal.SIGALRM, self.old_alarm)
        super().tearDown()

    def configure(self, **settings):
        path = self.root / ".delegate" / "config.json"
        config = json.loads(path.read_text())
        config.update(settings)
        path.write_text(json.dumps(config))

    def timed_run(self, *extra):
        started = time.monotonic()
        code = self.run_cli("run", "1", *extra)
        return code, time.monotonic() - started

    def test_prompt_says_the_worker_runs_unattended(self):
        self.assertIn("Do Step {step} only", delegate.PROMPT)
        self.assertIn("unattended", delegate.PROMPT)

    def test_idle_worker_is_stopped(self):
        self.configure(idle_seconds=0.5, timeout_seconds=60)
        self.fake_plan(print=["partial work"], sleep=40)
        code, seconds = self.timed_run()
        self.assertEqual(code, 1)
        self.assertLess(seconds, 12)
        state = self.current()
        self.assertEqual(state["status"], "timed_out")
        self.assertEqual(state["stopped_because"], "idle")
        self.assertIsNotNone(state["exit_code"])
        self.assertIsNotNone(state["check"], "a stopped run is still checked")
        self.assertIn("partial work", (self.root / state["log"]).read_text())

    def test_overall_timeout_stops_a_chatty_worker(self):
        self.configure(idle_seconds=60, timeout_seconds=1)
        self.fake_plan(chatter=True)
        code, seconds = self.timed_run()
        self.assertEqual(code, 1)
        self.assertLess(seconds, 12)
        self.assertEqual(self.current()["stopped_because"], "timeout")
        self.assertIn("still working", (self.root / self.current()["log"]).read_text())

    def test_flags_override_the_config(self):
        self.configure(idle_seconds=60, timeout_seconds=60)
        self.fake_plan(sleep=40)
        code, seconds = self.timed_run("--idle", "0.5")
        self.assertEqual((code, self.current()["stopped_because"]), (1, "idle"))
        self.assertLess(seconds, 12)
        self.fake_plan(chatter=True)
        code, seconds = self.timed_run("--timeout", "0.8")
        self.assertEqual((code, self.current()["stopped_because"]), (1, "timeout"))
        self.assertLess(seconds, 12)

    def test_worker_that_closes_its_output_but_keeps_running(self):
        self.configure(idle_seconds=0.5, timeout_seconds=60)
        self.fake_plan(print=["bye"], close_output=True, sleep=40)
        code, seconds = self.timed_run()
        self.assertEqual((code, self.current()["stopped_because"]), (1, "idle"))
        self.assertLess(seconds, 12)

    def test_grandchildren_are_stopped_too(self):
        self.configure(idle_seconds=0.5, timeout_seconds=60)
        self.fake_plan(grandchild=True, sleep=40)
        self.timed_run()
        child = int(Path(str(self.argv_file) + ".child").read_text())
        deadline = time.monotonic() + 5
        while alive(child) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(child), "the worker's own child process is still running")

    def test_worker_gets_no_input(self):
        read_end, write_end = os.pipe()
        saved_stdin = os.dup(0)
        os.dup2(read_end, 0)
        try:
            self.configure(idle_seconds=3, timeout_seconds=60)
            self.fake_plan(read_stdin=True, print=["done"])
            code, seconds = self.timed_run()
        finally:
            os.dup2(saved_stdin, 0)
            os.close(saved_stdin)
            os.close(read_end)
            os.close(write_end)
        self.assertEqual(Path(str(self.argv_file) + ".stdin").read_text(), "''")
        self.assertIsNone(self.current()["stopped_because"])
        self.assertLess(seconds, 3)

    def test_normal_run_is_not_slowed_down(self):
        self.configure(idle_seconds=600, timeout_seconds=1800)
        self.fake_plan(print=["quick"])
        code, seconds = self.timed_run("--no-check")
        self.assertEqual(code, 0)
        self.assertLess(seconds, 1.5)
        state = self.current()
        self.assertEqual(state["status"], "finished")
        self.assertIsNone(state["stopped_because"])

    def test_init_writes_the_limits(self):
        fresh = Path(self.temporary.name) / "fresh"
        fresh.mkdir()
        delegate.main(["init", "--root", str(fresh)])
        config = json.loads((fresh / ".delegate" / "config.json").read_text())
        self.assertEqual((config["timeout_seconds"], config["idle_seconds"]), (1800, 600))

    def test_status_shows_why_it_stopped(self):
        self.configure(idle_seconds=0.5, timeout_seconds=60)
        self.fake_plan(sleep=40)
        self.timed_run("--no-check")
        from io import StringIO
        from unittest import mock
        with mock.patch("sys.stdout", new=StringIO()) as printed:
            delegate.main(["status", "--root", str(self.root)])
        self.assertIn("stopped: idle", printed.getvalue())


if __name__ == "__main__":
    unittest.main()
