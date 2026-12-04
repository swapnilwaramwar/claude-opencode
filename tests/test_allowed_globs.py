"""Acceptance tests for Step 15: glob patterns in the "Files you may edit" line.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_allowed_globs -v"""
import json
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate  # noqa: E402


class AllowedGlobsTest(Base):
    def setUp(self):
        super().setUp()
        plan = (self.root / "PLAN.md").read_text().replace(
            "`app.py`, `lib/util.py`", "`app.py`, `src/api/*.ts`, `lib/**`, `docs/v?.md`")
        (self.root / "PLAN.md").write_text(plan)

    def check(self, write):
        self.fake_plan(write=write, append_report=REPORT)
        with redirect_stdout(StringIO()):
            self.run_cli("run", "1")
        return self.current()["check"]

    def test_is_allowed(self):
        allowed = ["app.py", "src/api/*.ts", "lib/**", "docs/v?.md"]
        for rel in ("app.py", "src/api/users.ts", "lib/a.py", "lib/deep/b.py", "docs/v2.md"):
            self.assertTrue(delegate.is_allowed(rel, allowed), rel)
        for rel in ("src/api/v2/users.ts", "src/api/users.js", "other.py", "docs/v10.md", "app.pyc"):
            self.assertFalse(delegate.is_allowed(rel, allowed), rel)

    def test_matching_files_are_allowed(self):
        verdict = self.check({"app.py": "x\n", "src/api/users.ts": "u\n", "lib/deep/b.py": "b\n"})
        self.assertEqual(verdict["outside_allowed"], [])
        self.assertTrue(verdict["passed"], verdict)
        self.assertEqual(verdict["allowed"], ["app.py", "src/api/*.ts", "lib/**", "docs/v?.md"])

    def test_star_never_crosses_a_folder(self):
        verdict = self.check({"app.py": "x\n", "src/api/v2/users.ts": "u\n"})
        self.assertEqual(verdict["outside_allowed"], ["src/api/v2/users.ts"])
        self.assertFalse(verdict["passed"])

    def test_patterns_are_not_attached(self):
        (self.root / "src" / "api").mkdir(parents=True)
        (self.root / "src" / "api" / "users.ts").write_text("u\n")
        self.fake_plan(append_report=REPORT)
        with redirect_stdout(StringIO()):
            self.run_cli("run", "1", "--no-check")
        args = json.loads(self.argv_file.read_text())
        self.assertEqual(args[6:-3], ["--file", "app.py"])


if __name__ == "__main__":
    import unittest
    unittest.main()
