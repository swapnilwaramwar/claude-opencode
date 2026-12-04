"""Acceptance tests for Step 17: the worker command comes from a preset or an argv template (`runner`).

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_runner_presets -v
The custom template points at a fake worker that records every call, one JSON line each."""
import json
import os
import sys
import textwrap
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate  # noqa: E402

RECORDING_FAKE = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    plan = json.loads(os.environ.get("FAKE_PLAN", "{}"))
    with open(os.environ["FAKE_ARGV"], "a") as handle:
        handle.write(json.dumps(sys.argv[1:]) + "\\n")
    print("custom worker", flush=True)
    Path("app.py").write_text(plan.get("app", "print('fixed')\\n"))
    text = Path("PLAN.md").read_text()
    if "### Step 1: add a greeting" not in text:
        Path("PLAN.md").write_text(text.replace("\\n# Part 2", plan["report"] + "\\n# Part 2", 1))
    """)


class RunnerTest(Base):
    def setUp(self):
        super().setUp()
        self.fake.write_text(RECORDING_FAKE)

    def configure(self, **settings):
        path = self.root / ".delegate" / "config.json"
        config = json.loads(path.read_text())
        config.update(settings)
        path.write_text(json.dumps(config))

    def calls(self):
        return [json.loads(line) for line in self.argv_file.read_text().splitlines()]

    def run_quietly(self, *extra):
        output = StringIO()
        with redirect_stdout(output):
            code = self.run_cli("run", "1", *extra)
        return code, output.getvalue()

    def test_presets(self):
        self.assertEqual(delegate.RUNNER_PRESETS["codex"],
                         ["codex", "exec", "-m", "{model}", "--sandbox", "workspace-write", "{prompt}"])
        self.assertEqual(delegate.RUNNER_PRESETS["gemini"],
                         ["gemini", "-m", "{model}", "--approval-mode", "auto_edit", "-p", "{prompt}"])

    def test_resolve_runner(self):
        self.assertEqual(delegate.resolve_runner(self.root), "opencode")
        self.configure(runner="opencode")
        self.assertEqual(delegate.resolve_runner(self.root), "opencode")
        self.configure(runner="codex")
        self.assertEqual(delegate.resolve_runner(self.root), delegate.RUNNER_PRESETS["codex"])
        self.configure(runner=["x", "{prompt}"])
        self.assertEqual(delegate.resolve_runner(self.root), ["x", "{prompt}"])
        for bad in ("aider-nope", ["x", "no prompt here"], 7, ["x", 3]):
            self.configure(runner=bad)
            with self.assertRaises(ValueError):
                delegate.resolve_runner(self.root)

    def test_custom_template_runs_the_worker(self):
        self.configure(runner=[str(self.fake), "go", "--model={model}", "--name", "{title}", "{prompt}"])
        self.fake_plan(report=REPORT)
        code, _ = self.run_quietly("--model", "acme/coder-free")
        self.assertEqual(code, 0)
        args = self.calls()[0]
        self.assertEqual(args[:4], ["go", "--model=acme/coder-free", "--name", "Step 1"])
        self.assertIn("Do Step 1 only", args[4])
        self.assertEqual(len(args), 5, "no --file, --print-logs or --session for a custom runner")
        state = self.current()
        self.assertEqual(state["runner"], "custom")
        self.assertTrue(state["check"]["passed"])

    def test_braces_in_the_prompt_are_safe(self):
        plan = (self.root / "PLAN.md").read_text().replace("Write it.", "Write {it} with {model} braces.")
        (self.root / "PLAN.md").write_text(plan)
        self.configure(runner=[str(self.fake), "{prompt}"])
        self.fake_plan(report=REPORT)
        code, _ = self.run_quietly()
        self.assertEqual(code, 0)
        self.assertIn("Write {it} with {model} braces.", self.calls()[0][0])

    def test_custom_runner_retries_without_a_session(self):
        suite = ("import pathlib, sys; ok = 'fixed' in pathlib.Path('app.py').read_text(); "
                 "print('Ran 1 test in 0.01s'); print(); print('OK' if ok else 'FAILED (failures=1)'); "
                 "sys.exit(0 if ok else 1)")
        self.configure(runner=[str(self.fake), "{prompt}"], retries=1, test_command=[sys.executable, "-c", suite])
        self.fake_plan(report=REPORT, app="print('broken')\n")
        code, _ = self.run_quietly()
        calls = self.calls()
        self.assertEqual(len(calls), 2, "one run and one retry, and no `session list` call")
        self.assertIn("The check of Step 1 failed", calls[1][0])
        self.assertEqual(code, 1)

    def test_bad_runner_refuses_before_starting(self):
        self.configure(runner="no-such-preset")
        self.fake_plan(report=REPORT)
        code, output = self.run_quietly()
        self.assertEqual(code, 2)
        self.assertIn('Bad "runner" in .delegate/config.json', output)
        self.assertFalse(self.argv_file.exists(), "nothing was started")

    def test_opencode_is_unchanged(self):
        self.fake_plan(report=REPORT)
        code, _ = self.run_quietly()
        self.assertEqual(code, 0)
        args = self.calls()[0]
        self.assertEqual(args[:5], ["run", "-m", delegate.DEFAULT_MODEL, "--title", "Step 1"])
        self.assertEqual(args[-3:], ["--print-logs", "--log-level", "ERROR"])
        self.assertEqual(self.current()["runner"], "opencode")

    def test_codex_preset_starts_codex(self):
        # A fake `codex` first on PATH: the real one is never started (it would spend the user's quota).
        bin_dir = Path(self.temporary.name) / "bin"
        bin_dir.mkdir()
        (bin_dir / "codex").write_text(RECORDING_FAKE)
        (bin_dir / "codex").chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{old_path}"
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        self.configure(runner="codex")
        self.fake_plan(report=REPORT)
        code, _ = self.run_quietly("--model", "gpt-free")
        self.assertEqual(code, 0)
        args = self.calls()[0]
        self.assertEqual(args[:5], ["exec", "-m", "gpt-free", "--sandbox", "workspace-write"])
        self.assertIn("Do Step 1 only", args[5])
        self.assertEqual(self.current()["runner"], "codex")


if __name__ == "__main__":
    import unittest
    unittest.main()
