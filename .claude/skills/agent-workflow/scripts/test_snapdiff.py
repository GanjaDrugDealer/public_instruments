import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "snapdiff.py"


class SnapdiffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.env = dict(os.environ, SNAPDIFF_ROOT=str(self.base / "snapshots"),
                        PYTHONIOENCODING="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_tool(self, *args):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", str(SCRIPT), *args],
                              capture_output=True, text=True, encoding="utf-8",
                              env=self.env)

    def make_project(self, parent, text):
        proj = self.base / parent / "proj"
        proj.mkdir(parents=True)
        (proj / "a.txt").write_text(text, encoding="utf-8")
        return proj

    def test_help_exits_zero(self):
        res = self.run_tool("--help")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("snap", res.stdout)

    def test_bad_args_exit_two(self):
        self.assertEqual(self.run_tool().returncode, 2)
        self.assertEqual(self.run_tool("snapp", str(self.base)).returncode, 2)

    def test_same_named_projects_do_not_share_snapshots(self):
        first = self.make_project("one", "first\n")
        second = self.make_project("two", "second\n")
        self.assertEqual(self.run_tool("snap", str(first)).returncode, 0)
        res = self.run_tool("diff", str(second))
        self.assertEqual(res.returncode, 2, res.stdout)
        self.assertIn("сделай snap", res.stderr)

    def test_diff_reports_changes_and_clean_state(self):
        proj = self.make_project("one", "first\n")
        self.assertEqual(self.run_tool("snap", str(proj)).returncode, 0)
        self.assertEqual(self.run_tool("diff", str(proj)).returncode, 0)
        (proj / "a.txt").write_text("changed\n", encoding="utf-8")
        res = self.run_tool("diff", str(proj))
        self.assertEqual(res.returncode, 1)
        self.assertIn("~ a.txt", res.stdout)
        self.assertIn("+changed", res.stdout)

    def test_legacy_snapshot_gets_clear_message(self):
        proj = self.make_project("one", "x\n")
        (self.base / "snapshots" / "proj" / "2026-01-01_000000").mkdir(parents=True)
        res = self.run_tool("diff", str(proj))
        self.assertEqual(res.returncode, 2)
        self.assertIn("Старый снимок", res.stderr)


if __name__ == "__main__":
    unittest.main()
