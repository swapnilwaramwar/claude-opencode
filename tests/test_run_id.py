"""Acceptance tests for Step 3: every run gets its own folder, even two runs of one step in the same instant.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_run_id -v
The clock is frozen, so both runs see the same time: only the -2 suffix can keep them apart."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import Base, delegate  # noqa: E402

FROZEN = delegate.datetime(2026, 12, 4, 17, 0, 0, 123456, tzinfo=delegate.timezone.utc)


class FrozenClock(delegate.datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN


class RunIdTest(Base):
    def frozen(self):
        return mock.patch.object(delegate, "datetime", FrozenClock)

    def runs(self):
        return self.root / ".delegate" / "runs"

    def test_run_id_has_microseconds(self):
        with self.frozen():
            self.good_run()
        run_id = self.current()["run_id"]
        self.assertEqual(run_id, "1-20261204T170000123456")
        self.assertTrue((self.runs() / run_id / "before.json").exists())

    def test_two_runs_in_the_same_instant_get_their_own_folders(self):
        with self.frozen():
            self.good_run()
            first = self.current()["run_id"]
            first_log = (self.runs() / first / "opencode.log").read_text()
            self.good_run(print=["second run"])
            second = self.current()["run_id"]
            self.good_run(print=["third run"])
            third = self.current()["run_id"]
        self.assertEqual(first, "1-20261204T170000123456")
        self.assertEqual(second, "1-20261204T170000123456-2")
        self.assertEqual(third, "1-20261204T170000123456-3")
        self.assertEqual((self.runs() / first / "opencode.log").read_text(), first_log)
        self.assertIn("second run", (self.runs() / second / "opencode.log").read_text())
        for run_id in (first, second, third):
            self.assertTrue((self.runs() / run_id / "before.json").exists(), run_id)
        self.assertEqual(json.loads((self.home / "latest.json").read_text())["run_id"], third)
        self.assertEqual(self.current()["log"], f".delegate/runs/{third}/opencode.log")

    def test_new_run_dir_returns_the_folder_it_made(self):
        with self.frozen():
            run_id, run_dir = delegate.new_run_dir(self.root, "7")
            again_id, again_dir = delegate.new_run_dir(self.root, "7")
        self.assertEqual(run_id, "7-20261204T170000123456")
        self.assertEqual(Path(run_dir), self.runs() / run_id)
        self.assertTrue(Path(run_dir).is_dir())
        self.assertEqual(again_id, "7-20261204T170000123456-2")
        self.assertTrue(Path(again_dir).is_dir())

    def test_check_uses_the_newest_run_after_a_suffix(self):
        with self.frozen():
            self.good_run()
            self.good_run()
        for check_file in self.runs().glob("*/check.json"):
            check_file.unlink()
        self.run_cli("check", "1")
        self.assertTrue((self.runs() / "1-20261204T170000123456-2" / "check.json").exists())
        self.assertFalse((self.runs() / "1-20261204T170000123456" / "check.json").exists())

    def test_new_names_sort_after_old_second_precision_names(self):
        old = "1-20261204T170000"
        (self.runs() / old).mkdir(parents=True)
        (self.runs() / old / "before.json").write_text(json.dumps(delegate.snapshot(self.root)))
        with self.frozen():
            self.good_run()
        for check_file in self.runs().glob("*/check.json"):
            check_file.unlink()
        self.run_cli("check", "1")
        self.assertTrue((self.runs() / "1-20261204T170000123456" / "check.json").exists())
        self.assertFalse((self.runs() / old / "check.json").exists())


if __name__ == "__main__":
    unittest.main()
