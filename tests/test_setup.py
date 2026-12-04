"""Acceptance tests for Step 7: `delegate init` also installs opencode's global rules, and `--version` works.

DO NOT EDIT (see AGENTS.md). Run: python3 -m unittest tests.test_setup -v"""
import os
import sys
import unittest
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import Base, delegate  # noqa: E402

TEMPLATE = Path(delegate.__file__).resolve().parent / "templates" / "opencode-AGENTS.md"


class SetupTest(Base):
    def setUp(self):
        super().setUp()
        self.saved_xdg = os.environ.get("XDG_CONFIG_HOME")
        self.config_home = Path(self.temporary.name) / "xdg"
        os.environ["XDG_CONFIG_HOME"] = str(self.config_home)
        self.rules = self.config_home / "opencode" / "AGENTS.md"
        self.fresh = Path(self.temporary.name) / "fresh"
        self.fresh.mkdir()

    def tearDown(self):
        if self.saved_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.saved_xdg
        super().tearDown()

    def init(self, *extra):
        with mock.patch("sys.stdout", new=StringIO()) as printed:
            code = delegate.main(["init", "--root", str(self.fresh), *extra])
        return code, printed.getvalue()

    def test_the_template_ships_with_the_program(self):
        text = TEMPLATE.read_text()
        self.assertIn("Never edit, add or delete anything in `tests/`", text)
        self.assertIn("Progress log", text)

    def test_init_installs_the_global_rules(self):
        code, printed = self.init()
        self.assertEqual(code, 0)
        self.assertEqual(self.rules.read_text(), TEMPLATE.read_text())
        self.assertIn(f"created {self.rules}", printed)

    def test_init_never_overwrites_the_global_rules(self):
        self.rules.parent.mkdir(parents=True)
        self.rules.write_text("my own rules")
        code, printed = self.init()
        self.assertEqual(code, 0)
        self.assertEqual(self.rules.read_text(), "my own rules")
        self.assertNotIn(str(self.rules), printed)

    def test_no_global_skips_it(self):
        self.init("--no-global")
        self.assertFalse(self.rules.exists())
        self.assertTrue((self.fresh / "AGENTS.md").exists())

    def test_without_xdg_it_goes_to_dot_config(self):
        os.environ.pop("XDG_CONFIG_HOME", None)
        home = Path(self.temporary.name) / "home"
        with mock.patch.object(Path, "home", return_value=home):
            self.init()
        self.assertTrue((home / ".config" / "opencode" / "AGENTS.md").exists())

    def test_version(self):
        self.assertEqual(delegate.VERSION, "0.2.0")
        with mock.patch("sys.stdout", new=StringIO()) as printed:
            code = delegate.main(["--version"])
        self.assertEqual(code, 0)
        self.assertIn("delegate 0.2.0", printed.getvalue())


if __name__ == "__main__":
    unittest.main()
