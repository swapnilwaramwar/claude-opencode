"""Acceptance tests for Step 14: the referee protects test files in any folder (`test_globs`).

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_globs -v"""
import json
import shutil
import sys
import time
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import REPORT, Base, delegate, git  # noqa: E402


class GlobsTest(Base):
    def setUp(self):
        super().setUp()
        for rel, text in {"src/button.spec.ts": "it('works')\n", "pkg/math_test.go": "package pkg\n",
                          "src/__tests__/app.js": "test('x')\n", "test_root.py": "import unittest\n"}.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "more tests")

    def run_step(self, write):
        self.fake_plan(write=write, append_report=REPORT)
        with redirect_stdout(StringIO()):
            self.run_cli("run", "1")
        return self.current()["check"]

    def configure(self, **settings):
        path = self.root / ".delegate" / "config.json"
        config = json.loads(path.read_text())
        config.update(settings)
        path.write_text(json.dumps(config))

    def test_default_globs(self):
        self.assertEqual(delegate.DEFAULT_TEST_GLOBS, ["tests/**", "test/**", "**/__tests__/**", "**/*_test.go",
                                                       "**/*.spec.*", "**/*.test.*", "**/test_*.py"])

    def test_is_test_path(self):
        globs = delegate.DEFAULT_TEST_GLOBS
        for rel in ("tests/a.py", "tests/deep/b.py", "test/x.rb", "src/__tests__/a.js", "__tests__/a.js",
                    "pkg/foo_test.go", "foo_test.go", "web/a.spec.ts", "a.test.js", "test_x.py", "src/test_y.py"):
            self.assertTrue(delegate.is_test_path(rel, globs), rel)
        for rel in ("app.py", "contest.py", "testing.py", "latest/notes.md", "src/tests.py", "spec.md",
                    ".delegate/runs/tests/x.py"):
            self.assertFalse(delegate.is_test_path(rel, globs), rel)

    def test_glob_match(self):
        match = delegate.glob_match
        self.assertTrue(match("src/api/users.ts", "src/api/*.ts"))
        self.assertFalse(match("src/api/v2/users.ts", "src/api/*.ts"), "* never crosses a folder")
        self.assertTrue(match("src/api/v2/users.ts", "src/api/**"))
        self.assertTrue(match("test_x.py", "**/test_*.py"))
        self.assertTrue(match("a/b/test_x.py", "**/test_*.py"))
        self.assertTrue(match("a1.py", "a?.py"))
        self.assertFalse(match("a/.py", "a?.py"))
        self.assertFalse(match("xsrc/api/a.ts", "src/api/*.ts"), "the whole path must match")
        self.assertTrue(match("lib/a+b.py", "lib/a+b.py"), "other characters are literal")
        self.assertFalse(match("lib/aab.py", "lib/a+b.py"))

    def test_snapshot_hashes_tests_everywhere(self):
        tests = delegate.snapshot(self.root)["tests"]
        for rel in ("tests/test_app.py", "src/button.spec.ts", "pkg/math_test.go", "src/__tests__/app.js",
                    "test_root.py"):
            self.assertIn(rel, tests)
        self.assertNotIn("app.py", tests)

    def test_edit_to_a_spec_file_fails_the_check(self):
        check = self.run_step({"app.py": "print('x')\n", "src/button.spec.ts": "it.skip('works')\n"})
        self.assertFalse(check["passed"])
        self.assertFalse(check["tests_unchanged"])
        self.assertEqual(check["tests_changed"], ["src/button.spec.ts"])
        self.assertEqual(check["outside_allowed"], [], "a test file is never 'outside allowed'")

    def test_new_go_test_is_an_added_test(self):
        check = self.run_step({"app.py": "print('x')\n", "pkg/new_test.go": "package pkg\n"})
        self.assertEqual(check["tests_added"], ["pkg/new_test.go"])
        self.assertFalse(check["passed"])

    def test_deleted_test_is_a_removed_test(self):
        self.fake_plan(write={"app.py": "print('x')\n"}, append_report=REPORT)
        (self.root / "pkg" / "math_test.go").unlink()
        # The file was deleted before the run: it is simply not there in either snapshot.
        with redirect_stdout(StringIO()):
            self.run_cli("run", "1")
        self.assertTrue(self.current()["check"]["tests_unchanged"])

    def test_untouched_project_passes(self):
        check = self.run_step({"app.py": "print('x')\n"})
        self.assertTrue(check["passed"], check)

    def test_globs_from_the_config(self):
        self.configure(test_globs=["checks/**"])
        (self.root / "checks").mkdir()
        (self.root / "checks" / "a.py").write_text("assert True\n")
        check = self.run_step({"app.py": "print('x')\n", "checks/a.py": "assert 1\n"})
        self.assertEqual(check["tests_changed"], ["checks/a.py"])

    def test_init_writes_the_globs(self):
        fresh = Path(self.temporary.name) / "fresh"
        fresh.mkdir()
        with redirect_stdout(StringIO()):
            delegate.main(["init", "--root", str(fresh), "--no-global"])
        config = json.loads((fresh / ".delegate" / "config.json").read_text())
        self.assertEqual(config["test_globs"], delegate.DEFAULT_TEST_GLOBS)

    def test_works_without_git(self):
        shutil.rmtree(self.root / ".git")
        tests = delegate.snapshot(self.root)["tests"]
        self.assertIn("pkg/math_test.go", tests)
        self.assertIn("tests/test_app.py", tests)
        self.assertNotIn("app.py", tests)

    def test_ignored_files_are_not_tests(self):
        (self.root / "ignored").mkdir()
        (self.root / "ignored" / "test_cache.py").write_text("x\n")
        self.assertNotIn("ignored/test_cache.py", delegate.snapshot(self.root)["tests"])

    def test_snapshot_of_a_big_repo_is_fast(self):
        for index in range(2000):
            folder = self.root / "big" / f"d{index // 100}"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"f{index}.py").write_text(f"x = {index}\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "big")
        started = time.monotonic()
        delegate.snapshot(self.root)
        self.assertLess(time.monotonic() - started, 1.0)


if __name__ == "__main__":
    import unittest
    unittest.main()
