"""Acceptance tests for Step 16: `delegate init` picks the test command, and the suite line reads other runners.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_runners -v"""
import json
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import Base, delegate  # noqa: E402

PYTEST_FAIL = """\
....F
=================================== FAILURES ===================================
___________________________________ test_add ___________________________________
E   assert 3 == 4
=========================== short test summary info ============================
FAILED tests/test_math.py::test_add - assert 3 == 4
========================= 1 failed, 4 passed in 0.12s ==========================
"""
PYTEST_OK = "........\n8 passed in 0.05s\n"
PYTEST_ERRORS = "==== 2 passed, 1 skipped, 2 errors in 1.50s ====\n"
JEST = """\
 PASS  src/a.test.js
 FAIL  src/b.test.js
Test Suites: 1 failed, 1 passed, 2 total
Tests:       1 failed, 3 passed, 4 total
Snapshots:   0 total
Time:        0.8 s
"""
VITEST = """\
 ✓ src/a.test.ts (2 tests) 3ms
 ❯ src/b.test.ts (1 test | 1 failed) 5ms
 Test Files  1 failed | 1 passed (2)
      Tests  1 failed | 2 passed (3)
   Start at  10:00:00
"""
CARGO = """\
running 3 tests
test a ... ok
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
running 2 tests
test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s
"""
GO = """\
--- FAIL: TestAdd (0.00s)
    math_test.go:8: want 4, got 3
FAIL
FAIL\texample.com/m/math\t0.002s
ok  \texample.com/m/strings\t0.001s
ok  \texample.com/m/util\t(cached)
"""
GO_VERBOSE = """\
=== RUN   TestA
--- PASS: TestA (0.00s)
=== RUN   TestB
--- PASS: TestB (0.00s)
PASS
ok  \texample.com/m\t0.002s
"""
UNITTEST = "...\n----------------------------------------------------------------------\nRan 3 tests in 0.010s\n\nOK\n"


class ParseTest(Base):
    def test_unittest_is_unchanged(self):
        self.assertEqual(delegate.parse_suite(UNITTEST, 0), (3, "OK"))
        failed = "Ran 5 tests in 0.1s\n\nFAILED (failures=2)\n"
        self.assertEqual(delegate.parse_suite(failed, 1), (5, "FAILED (failures=2)"))

    def test_pytest(self):
        self.assertEqual(delegate.parse_suite(PYTEST_FAIL, 1), (5, "1 failed, 4 passed in 0.12s"))
        self.assertEqual(delegate.parse_suite(PYTEST_OK, 0), (8, "8 passed in 0.05s"))
        self.assertEqual(delegate.parse_suite(PYTEST_ERRORS, 1), (4, "2 passed, 1 skipped, 2 errors in 1.50s"))

    def test_jest(self):
        self.assertEqual(delegate.parse_suite(JEST, 1), (4, "Tests: 1 failed, 3 passed, 4 total"))

    def test_vitest(self):
        self.assertEqual(delegate.parse_suite(VITEST, 1), (3, "Tests 1 failed | 2 passed (3)"))

    def test_cargo(self):
        self.assertEqual(delegate.parse_suite(CARGO, 101), (5, "cargo: 4 passed; 1 failed"))

    def test_go(self):
        self.assertEqual(delegate.parse_suite(GO, 1), (1, "go: 2 ok, 1 FAIL"))
        self.assertEqual(delegate.parse_suite(GO_VERBOSE, 0), (2, "go: 1 ok, 0 FAIL"))
        bare_fail_then_ok = "--- FAIL: TestA (0.00s)\nFAIL\nok  \tpkg/a\t0.1s\nFAIL\tpkg/b\t0.2s\n"
        self.assertEqual(delegate.parse_suite(bare_fail_then_ok, 1), (1, "go: 1 ok, 1 FAIL"))

    def test_unknown_output(self):
        self.assertEqual(delegate.parse_suite("all good\n", 0), (None, "exit code 0"))
        self.assertEqual(delegate.parse_suite("", 2), (None, "exit code 2"))

    def test_command_that_cannot_start(self):
        self.configure_command(["definitely-not-a-test-runner-xyz", "test"])
        suite = delegate.run_suite(self.root)
        self.assertFalse(suite["passed"])
        self.assertIsNone(suite["ran"])
        self.assertEqual(suite["summary"], "cannot start: definitely-not-a-test-runner-xyz")

    def test_exit_code_is_the_truth(self):
        self.configure_command([sys.executable, "-c", f"print({PYTEST_OK!r}); import sys; sys.exit(1)"])
        suite = delegate.run_suite(self.root)
        self.assertFalse(suite["passed"])
        self.assertEqual(suite["ran"], 8)

    def configure_command(self, command):
        path = self.root / ".delegate" / "config.json"
        config = json.loads(path.read_text())
        config["test_command"] = command
        path.write_text(json.dumps(config))


class DetectTest(Base):
    def project(self, files):
        fresh = Path(self.temporary.name) / "fresh"
        fresh.mkdir()
        for name, text in files.items():
            (fresh / name).write_text(text)
        return fresh

    def test_pytest_project(self):
        root = self.project({"pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-q'\n"})
        self.assertEqual(delegate.detect_test_command(root), ["python3", "-m", "pytest", "-q"])

    def test_pyproject_without_pytest(self):
        root = self.project({"pyproject.toml": "[project]\nname = 'x'\n"})
        self.assertEqual(delegate.detect_test_command(root), delegate.DEFAULT_TEST_COMMAND)

    def test_node_project(self):
        root = self.project({"package.json": json.dumps({"scripts": {"test": "vitest run"}})})
        self.assertEqual(delegate.detect_test_command(root), ["npm", "test", "--silent"])

    def test_node_placeholder_is_ignored(self):
        root = self.project({"package.json": json.dumps(
            {"scripts": {"test": "echo \"Error: no test specified\" && exit 1"}}), "go.mod": "module m\n"})
        self.assertEqual(delegate.detect_test_command(root), ["go", "test", "./..."])

    def test_broken_package_json_is_skipped(self):
        root = self.project({"package.json": "{not json", "Cargo.toml": "[package]\n"})
        self.assertEqual(delegate.detect_test_command(root), ["cargo", "test"])

    def test_order(self):
        root = self.project({"pyproject.toml": "[tool.pytest]\n", "package.json": json.dumps(
            {"scripts": {"test": "jest"}}), "go.mod": "module m\n"})
        self.assertEqual(delegate.detect_test_command(root), ["python3", "-m", "pytest", "-q"])

    def test_empty_project(self):
        self.assertEqual(delegate.detect_test_command(self.project({})), delegate.DEFAULT_TEST_COMMAND)

    def test_init_uses_the_detected_command(self):
        root = self.project({"go.mod": "module m\n"})
        with redirect_stdout(StringIO()):
            delegate.main(["init", "--root", str(root), "--no-global"])
        config = json.loads((root / ".delegate" / "config.json").read_text())
        self.assertEqual(config["test_command"], ["go", "test", "./..."])
        self.assertIn("go test ./...", (root / "AGENTS.md").read_text())


if __name__ == "__main__":
    import unittest
    unittest.main()
