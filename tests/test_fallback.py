"""Acceptance tests for Step 9: a provider error stops the worker at once, and the run moves to a fallback model.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_fallback -v
The fake worker reads its -m argument and behaves as FAKE_PLAN["models"][model] says. A 30-second alarm turns a
missing feature into a failure instead of a hang."""
import json
import signal
import sys
import textwrap
import time
import unittest
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate  # noqa: E402

PRIMARY = "opencode/deepseek-v4.1-flash-free"
FALLBACK = "opencode/nemotron-3.5-super-vl-free"

MODEL_FAKE = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys, time
    from pathlib import Path
    plan = json.loads(os.environ.get("FAKE_PLAN", "{}"))
    args = sys.argv[1:]
    model = args[args.index("-m") + 1]
    with open(os.environ["FAKE_ARGV"], "a") as record:
        record.write(json.dumps(args) + "\\n")
    behaviour = plan.get("models", {}).get(model, "good")

    def provider_error(text):
        sys.stderr.write('timestamp=2026-12-04T18:01:26.898Z level=ERROR run=1 message="stream error" '
                         'providerID=opencode modelID=' + model + ' small=false agent=build mode=primary '
                         'error.error="AI_APICallError: ' + text + '"\\n')
        sys.stderr.flush()
        time.sleep(40)

    print("> build . " + model, flush=True)
    if behaviour == "quota":
        provider_error("Free usage limit reached. Subscribe to keep going.")
    elif behaviour == "balance":
        provider_error("Your balance is empty. Add balance.")
    elif behaviour == "partial_then_quota":
        Path("app.py").write_text("print('half done')\\n")
        provider_error("Free usage limit reached.")
    elif behaviour == "openrouter_privacy":
        sys.stderr.write("Error: 0 endpoints out of 1 requested are available matching your guardrail "
                         "restrictions and data policy. We removed them for the following reasons\\n")
        sys.stderr.flush()
        sys.exit(1)
    elif behaviour == "prints_code_about_errors":
        print('+    "Free usage limit reached",', flush=True)
        print('     if "stream error" not in line: # Your balance is empty, rate limit', flush=True)
        print("| Provider errors | a quota, balance, key or rate-limit error stops the worker |", flush=True)
    elif behaviour == "title_error_then_good":
        sys.stderr.write('level=ERROR message="stream error" modelID=gpt-5.4-nano small=true agent=title '
                         'error.error="AI_APICallError: Your balance is empty."\\n')
        sys.stderr.flush()
    if behaviour in ("good", "title_error_then_good", "prints_code_about_errors"):
        Path("app.py").write_text("print('hello')\\n")
        text = Path("PLAN.md").read_text()
        Path("PLAN.md").write_text(text.replace("\\n# Part 2", plan["report"] + "\\n# Part 2", 1))
    sys.exit(0)
    """)


class FallbackTest(Base):
    def setUp(self):
        super().setUp()
        self.fake.write_text(MODEL_FAKE)

        def too_slow(signum, frame):
            raise TimeoutError("the provider error was not acted on within 30 seconds")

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

    def models(self, **behaviour_by_model):
        self.fake_plan(models={k.replace("__", "/"): v for k, v in behaviour_by_model.items()}, report=REPORT)

    def attempts(self):
        return [json.loads(line) for line in self.argv_file.read_text().splitlines()]

    def timed_run(self, *extra):
        started = time.monotonic()
        code = self.run_cli("run", "1", *extra)
        return code, time.monotonic() - started

    def log(self):
        return (self.root / self.current()["log"]).read_text()

    def test_default_fallback_is_nemotron(self):
        self.assertEqual(delegate.DEFAULT_FALLBACK_MODELS, [FALLBACK])

    def test_opencode_gets_its_error_log(self):
        self.models()
        self.timed_run()
        args = self.attempts()[0]
        self.assertEqual(args[:5], ["run", "-m", PRIMARY, "--title", "Step 1"])
        self.assertIn("Do Step 1 only", args[5])
        self.assertEqual(args[-3:], ["--print-logs", "--log-level", "ERROR"])

    def test_quota_error_switches_to_the_fallback_at_once(self):
        self.fake_plan(models={PRIMARY: "quota"}, report=REPORT)
        code, seconds = self.timed_run()
        self.assertEqual(code, 0)
        self.assertLess(seconds, 10)
        self.assertEqual([args[2] for args in self.attempts()], [PRIMARY, FALLBACK])
        state = self.current()
        self.assertEqual(state["models_tried"], [PRIMARY, FALLBACK])
        self.assertEqual(state["model"], FALLBACK)
        self.assertEqual(state["status"], "checked")
        self.assertIsNone(state["stopped_because"])
        self.assertIsNone(state["provider_error"])
        self.assertTrue(state["check"]["passed"])
        log = self.log()
        self.assertIn(f"--- delegate: {PRIMARY} failed (Free usage limit reached); switching to {FALLBACK} ---", log)
        self.assertIn(f"> build . {FALLBACK}", log, "the second attempt appends to the same log")

    def test_normal_run_tries_one_model(self):
        self.models()
        code, seconds = self.timed_run()
        self.assertEqual(code, 0)
        self.assertEqual(self.current()["models_tried"], [PRIMARY])
        self.assertIsNone(self.current()["provider_error"])
        self.assertLess(seconds, 3)

    def test_title_helper_error_is_harmless(self):
        self.fake_plan(models={PRIMARY: "title_error_then_good"}, report=REPORT)
        code, _ = self.timed_run()
        self.assertEqual(code, 0)
        self.assertEqual(self.current()["models_tried"], [PRIMARY])

    def test_openrouter_endpoint_error_switches_too(self):
        """OpenRouter's privacy filter makes opencode print 'Error: 0 endpoints ...' and exit 1 at once."""
        self.fake_plan(models={PRIMARY: "openrouter_privacy"}, report=REPORT)
        code, seconds = self.timed_run()
        self.assertEqual(code, 0)
        self.assertLess(seconds, 10)
        self.assertEqual(self.current()["models_tried"], [PRIMARY, FALLBACK])
        self.assertIn(f"--- delegate: {PRIMARY} failed (0 endpoints out of); switching to {FALLBACK} ---", self.log())

    def test_code_that_mentions_the_errors_is_not_an_error(self):
        """A worker that edits delegate.py prints these texts in diffs: only real log lines count."""
        self.fake_plan(models={PRIMARY: "prints_code_about_errors"}, report=REPORT)
        code, _ = self.timed_run()
        self.assertEqual(code, 0)
        self.assertEqual(self.current()["models_tried"], [PRIMARY])
        self.assertIsNone(self.current()["provider_error"])

    def test_known_provider_messages_are_recognised(self):
        log = 'timestamp=2026-12-04T19:41:58Z level=ERROR message="stream error" agent=build error.error="AI_APICallError: '
        self.assertEqual(delegate.find_provider_error(
            log + '[Google AI Studio] google/gemma-4-31b-it:free is temporarily rate-limited upstream."'), "rate-limited")
        self.assertEqual(delegate.find_provider_error(log + 'Free usage limit reached."'), "Free usage limit reached")
        self.assertIsNone(delegate.find_provider_error('    "rate-limited",  # a line of code, not a log line'))

    def test_every_model_failing_stops_quickly(self):
        self.fake_plan(models={PRIMARY: "quota", FALLBACK: "balance"}, report=REPORT)
        code, seconds = self.timed_run()
        self.assertEqual(code, 1)
        self.assertLess(seconds, 15)
        state = self.current()
        self.assertEqual(state["models_tried"], [PRIMARY, FALLBACK])
        self.assertEqual((state["status"], state["stopped_because"]), ("provider_error", "provider_error"))
        self.assertEqual(state["provider_error"], "Your balance is empty")
        self.assertIsNotNone(state["check"], "a stopped run is still checked")

    def test_no_fallback_after_the_worker_changed_files(self):
        self.fake_plan(models={PRIMARY: "partial_then_quota"}, report=REPORT)
        code, seconds = self.timed_run()
        self.assertEqual(code, 1)
        self.assertLess(seconds, 10)
        self.assertEqual(self.current()["models_tried"], [PRIMARY])
        self.assertEqual(self.current()["stopped_because"], "provider_error")
        self.assertEqual(len(self.attempts()), 1)

    def test_no_fallback_flag(self):
        self.fake_plan(models={PRIMARY: "quota"}, report=REPORT)
        code, seconds = self.timed_run("--no-fallback")
        self.assertEqual(code, 1)
        self.assertLess(seconds, 10)
        self.assertEqual(self.current()["models_tried"], [PRIMARY])

    def test_fallback_list_from_the_config(self):
        self.configure(fallback_models=["opencode/other-free"])
        self.fake_plan(models={PRIMARY: "quota"}, report=REPORT)
        self.timed_run()
        self.assertEqual(self.current()["models_tried"], [PRIMARY, "opencode/other-free"])
        self.configure(fallback_models=[])
        self.argv_file.unlink()
        code, _ = self.timed_run()
        self.assertEqual((code, self.current()["models_tried"]), (1, [PRIMARY]))

    def test_init_writes_the_fallback_list(self):
        fresh = Path(self.temporary.name) / "fresh"
        fresh.mkdir()
        with mock.patch("sys.stdout", new=StringIO()):
            delegate.main(["init", "--no-global", "--root", str(fresh)])
        config = json.loads((fresh / ".delegate" / "config.json").read_text())
        self.assertEqual(config["fallback_models"], [FALLBACK])

    def test_status_shows_the_models_and_the_error(self):
        self.fake_plan(models={PRIMARY: "quota", FALLBACK: "quota"}, report=REPORT)
        self.timed_run("--no-check")
        with mock.patch("sys.stdout", new=StringIO()) as printed:
            delegate.main(["status", "--root", str(self.root)])
        text = printed.getvalue()
        self.assertIn(f"models tried: {PRIMARY}, {FALLBACK}", text)
        self.assertIn("provider error: Free usage limit reached", text)


if __name__ == "__main__":
    unittest.main()
