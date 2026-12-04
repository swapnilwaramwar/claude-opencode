"""Acceptance tests for Step 12: `delegate cancel` stops the running worker and still records the run.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_cancel -v
The run is a real `delegate.py run` process; the fake worker prints one line and then sleeps for a minute."""
import json
import os
import subprocess
import sys
import textwrap
import time
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPO, Base, delegate  # noqa: E402

SLEEPY_FAKE = textwrap.dedent("""\
    #!/usr/bin/env python3
    import time
    from pathlib import Path
    Path("app.py").write_text("print('half done')\\n")
    print("worker started", flush=True)
    time.sleep(60)
    """)


class CancelTest(Base):
    def setUp(self):
        super().setUp()
        self.fake.write_text(SLEEPY_FAKE)
        self.process = None

    def tearDown(self):
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        super().tearDown()

    def start_run(self, *extra):
        self.process = subprocess.Popen(
            [sys.executable, str(REPO / "delegate.py"), "run", "1", "--root", str(self.root), *extra],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=os.environ.copy())
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            path = self.root / ".delegate" / "current.json"
            if path.exists():
                try:
                    state = json.loads(path.read_text())
                    log = self.root / state["log"]
                    if log.exists() and "worker started" in log.read_text():
                        return
                except (ValueError, KeyError):
                    pass
            time.sleep(0.05)
        self.fail("the worker did not start within 10 s")

    def cancel(self, *extra):
        output = StringIO()
        with redirect_stdout(output):
            code = self.run_cli("cancel", *extra)
        return code, output.getvalue()

    def test_cancel_stops_the_worker_and_checks_the_run(self):
        self.start_run()
        started = time.monotonic()
        code, output = self.cancel()
        self.assertEqual(code, 0)
        self.assertIn("Cancelled Step 1", output)
        self.assertEqual(self.process.wait(timeout=20), 1)
        self.assertLess(time.monotonic() - started, 10)
        state = self.current()
        self.assertEqual(state["status"], "cancelled")
        self.assertEqual(state["stopped_because"], "cancelled")
        self.assertIsNotNone(state["check"], "a cancelled run is still checked")
        self.assertIn("app.py", state["check"]["changed_files"])
        self.assertIn("worker started", (self.root / state["log"]).read_text())
        self.assertFalse((self.root / ".delegate" / "cancel.json").exists())
        self.assertEqual(len(state["models_tried"]), 1, "a cancel never moves to a fallback model")

    def test_cancel_no_check(self):
        self.start_run()
        code, _ = self.cancel("--no-check")
        self.assertEqual(code, 0)
        self.process.wait(timeout=20)
        state = self.current()
        self.assertEqual(state["status"], "cancelled")
        self.assertIsNone(state["check"])

    def test_cancel_never_retries(self):
        self.start_run("--retries", "2")
        self.cancel()
        self.process.wait(timeout=20)
        self.assertEqual(len(self.current()["attempts"]), 1)
        self.assertFalse((self.root / ".delegate" / "runs" / self.current()["run_id"] / "attempt-2").exists())

    def test_status_shows_cancelled(self):
        self.start_run()
        self.cancel("--no-check")
        self.process.wait(timeout=20)
        output = StringIO()
        with redirect_stdout(output):
            self.run_cli("status")
        self.assertIn("status: cancelled", output.getvalue())
        self.assertIn("stopped: cancelled", output.getvalue())

    def test_cancel_without_a_run(self):
        code, output = self.cancel()
        self.assertEqual(code, 2)
        self.assertIn("No run in progress", output)

    def test_cancel_after_a_finished_run(self):
        self.fake.write_text("#!/bin/sh\necho done\n")
        with redirect_stdout(StringIO()):
            self.run_cli("run", "1", "--no-check")
        code, _ = self.cancel()
        self.assertEqual(code, 2)

    def test_stale_request_does_not_cancel_the_next_run(self):
        (self.root / ".delegate" / "cancel.json").write_text('{"requested": "old", "no_check": true}')
        self.fake.write_text("#!/bin/sh\necho done\n")
        with redirect_stdout(StringIO()):
            self.run_cli("run", "1", "--no-check")
        self.assertEqual(self.current()["status"], "finished")
        self.assertIsNone(self.current()["stopped_because"])


if __name__ == "__main__":
    import unittest
    unittest.main()
