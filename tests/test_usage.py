"""Acceptance tests for Step 19: every run records its time, turns, tokens and cost.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_usage -v
The fake opencode answers `session list` and `export <id>` like the real one (shapes taken from opencode 1.19.3)."""
import json
import sys
import textwrap
import time
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate  # noqa: E402

USAGE_FAKE = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys, time
    from pathlib import Path
    plan = json.loads(os.environ.get("FAKE_PLAN", "{}"))
    args = sys.argv[1:]
    with open(os.environ["FAKE_ARGV"], "a") as handle:
        handle.write(json.dumps(args) + "\\n")
    here = os.environ.get("PWD", "")
    now = int(time.time() * 1000)
    if args[:2] == ["session", "list"]:
        sessions = [{"id": "ses_old", "title": "Step 1", "created": now - 86400000, "directory": here}]
        for name in plan.get("sessions", ["ses_a"]):
            sessions.append({"id": name, "title": "Step 1", "created": now - 200, "directory": here})
        print(json.dumps(sessions))
        sys.exit(0)
    if args[:1] == ["export"]:
        time.sleep(plan.get("export_sleep", 0))
        if plan.get("export_fails"):
            sys.exit(1)
        def assistant(total, inp, out, cost):
            return {"info": {"role": "assistant", "cost": cost,
                             "tokens": {"total": total, "input": inp, "output": out, "reasoning": 0,
                                        "cache": {"write": 0, "read": 0}}}, "parts": []}
        messages = [{"info": {"role": "user"}, "parts": []},
                    assistant(1000, 900, 100, 0.001), assistant(2000, 1800, 200, 0.002)]
        if args[1] == "ses_old":
            messages = [assistant(999999, 0, 0, 9.0)]
        text = "Exporting session: " + args[1] + "\\n" + json.dumps({"info": {"id": args[1]}, "messages": messages})
        import stat
        if not stat.S_ISREG(os.fstat(1).st_mode):
            text = text[:100]  # like opencode 1.19.3, which cuts its export at 64 KB on a pipe
        print(text)
        sys.exit(0)
    print("> build", flush=True)
    Path("app.py").write_text("print('hello')\\n")
    text = Path("PLAN.md").read_text()
    Path("PLAN.md").write_text(text.replace("\\n# Part 2", plan["report"] + "\\n# Part 2", 1))
    """)


class UsageTest(Base):
    def setUp(self):
        super().setUp()
        self.fake.write_text(USAGE_FAKE)
        self.configure(usage=True)

    def configure(self, **settings):
        path = self.root / ".delegate" / "config.json"
        config = json.loads(path.read_text())
        config.update(settings)
        path.write_text(json.dumps(config))

    def calls(self):
        return [json.loads(line) for line in self.argv_file.read_text().splitlines()]

    def run_quietly(self, *extra, **plan):
        self.fake_plan(report=REPORT, **plan)
        with redirect_stdout(StringIO()):
            return self.run_cli("run", "1", *extra)

    def status(self, *extra):
        output = StringIO()
        with redirect_stdout(output):
            self.run_cli("status", *extra)
        return output.getvalue()

    def test_usage_is_recorded(self):
        self.assertEqual(self.run_quietly(), 0)
        state = self.current()
        self.assertEqual(state["usage"], {"sessions": 1, "turns": 2, "tokens": 3000, "input": 2700, "output": 300,
                                          "cost": 0.003})
        self.assertIsInstance(state["elapsed_seconds"], float)
        self.assertGreaterEqual(state["elapsed_seconds"], 0)
        run_dir = self.root / ".delegate" / "runs" / state["run_id"]
        self.assertEqual(json.loads((run_dir / "usage.json").read_text()), state["usage"])
        exports = [args for args in self.calls() if args[:1] == ["export"]]
        self.assertEqual(exports, [["export", "ses_a"]], "the old session of the same step is not counted")

    def test_every_session_of_the_run_is_summed(self):
        self.run_quietly(sessions=["ses_a", "ses_b"])
        usage = self.current()["usage"]
        self.assertEqual((usage["sessions"], usage["turns"], usage["tokens"]), (2, 4, 6000))
        self.assertEqual(usage["cost"], 0.006)

    def test_failed_export_gives_no_usage(self):
        self.assertEqual(self.run_quietly(export_fails=True), 0)
        self.assertIsNone(self.current()["usage"])

    def test_collection_overlaps_the_check(self):
        self.suite("import time; time.sleep(1.2); print('Ran 3 tests in 1.2s'); print(); print('OK')", 0)
        started = time.monotonic()
        self.assertEqual(self.run_quietly(export_sleep=1.0), 0)
        seconds = time.monotonic() - started
        self.assertLess(seconds, 2.0, "the export ran after the check instead of during it")
        self.assertEqual(self.current()["usage"]["turns"], 2)

    def test_no_check_still_collects(self):
        self.run_quietly("--no-check")
        self.assertEqual(self.current()["usage"]["turns"], 2)

    def test_template_runner_has_no_usage(self):
        self.configure(runner=[str(self.fake), "work", "{prompt}"])
        self.assertEqual(self.run_quietly(), 0)
        self.assertIsNone(self.current()["usage"])
        self.assertFalse([args for args in self.calls() if args[:1] in (["export"], ["session"])])

    def test_collect_usage_directly(self):
        self.fake_plan(report=REPORT)
        since = int(time.time() * 1000)
        self.assertEqual(delegate.collect_usage(self.root, "1", since)["tokens"], 3000)
        self.assertIsNone(delegate.collect_usage(self.root, "4", since))

    def test_status_shows_usage(self):
        self.run_quietly()
        output = self.status()
        self.assertIn("usage: 2 turns, 3000 tokens (2700 in, 300 out), $0.00", output)
        self.assertRegex(output, r"elapsed: \d+(\.\d)?s")

    def test_usage_is_opt_in(self):
        """Without "usage": true a run makes no extra opencode calls (Step 10: a passing run pays nothing)."""
        self.configure(usage=False)
        self.assertEqual(self.run_quietly(), 0)
        self.assertEqual([args[:1] for args in self.calls()], [["run"]])
        self.assertIsNone(self.current()["usage"])
        self.assertIsInstance(self.current()["elapsed_seconds"], float, "the time is always recorded")

    def test_init_turns_usage_on(self):
        fresh = Path(self.temporary.name) / "fresh"
        fresh.mkdir()
        with redirect_stdout(StringIO()):
            delegate.main(["init", "--root", str(fresh), "--no-global"])
        self.assertIs(json.loads((fresh / ".delegate" / "config.json").read_text())["usage"], True)

    def test_status_all_totals_per_step(self):
        self.run_quietly()
        self.run_quietly()
        output = self.status("--all")
        self.assertIn("Step 1: 2 runs, last PASS, 4 turns, 6000 tokens, $0.01", output)


if __name__ == "__main__":
    import unittest
    unittest.main()
