"""Publication inventory needs only paths from the source Git tree."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location(
    "public_skill_cli", Path(__file__).resolve().parents[1] / "scripts" / "skills.py")
CLI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLI)


class CoverageTests(unittest.TestCase):
    def test_inventory_uses_only_tracked_top_level_ids(self):
        with tempfile.TemporaryDirectory() as work:
            source = Path(work).resolve()
            def git(*args):
                subprocess.run(["git", "-C", str(source), *args], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            git("init")
            for folder in ("shared/alpha", "vendor/claude/beta",
                           "vendor/shared/alpha", "shared/alpha/references/nested"):
                path = source / "skills" / folder / "SKILL.md"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"Binary or tracked text is not part of inventory.\\0")
            git("add", "skills")
            git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                "commit", "-m", "Fixture")
            folder = source / "skills" / "shared" / "not-tracked"
            folder.mkdir()
            (folder / "SKILL.md").write_text("not tracked", encoding="utf-8")
            self.assertEqual(CLI.source_skill_ids(source), {"alpha", "beta"})
            with self.assertRaises(CLI.PolicyError):
                CLI.source_skill_ids(source / "skills")
