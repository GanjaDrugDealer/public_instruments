import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).absolute().parent.parent
SPEC = importlib.util.spec_from_file_location("public_skills", PROJECT / "scripts" / "skills.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

class CatalogTests(unittest.TestCase):
    def test_project_catalog_is_sorted_and_valid(self):
        index = tool.validate(tool.work_blobs())
        self.assertIn("telegram-watch-report", [entry["id"] for entry in index])
        self.assertEqual(index, sorted(index, key=lambda x: (x["category"], x["id"])))

    def test_check_does_not_repeat_matched_values(self):
        token = "78123456" + ":" + "Aa0_" * 9
        private_ip = ".".join(("172", "16", "10", "77"))
        rows = tool.leak_findings("doc.md", "\n".join((token, private_ip, "192.0.2.3")))
        self.assertEqual(rows, ["doc.md:1: Telegram token", "doc.md:2: non-example IPv4 address"])
        self.assertNotIn(token, str(rows))

    def test_disallows_data_paths_and_hidden_credentials(self):
        for path in (".env", "docs/.env.local", "src/a.key", "data/client.md",
                     ".claude/skills/demo/secrets/note.md", "docs/../README.md"):
            with self.subTest(path=path):
                self.assertFalse(tool.filename_allowed(path))
        self.assertTrue(tool.filename_allowed(".env.example"))

    def test_catalog_cannot_forget_or_duplicate_skill(self):
        items = list(tool.work_blobs())
        extra = (".claude/skills/not-in-catalog/SKILL.md",
                 b"---\nname: not-in-catalog\ndescription: hidden\n---\n")
        with self.assertRaisesRegex(tool.PolicyError, "must be explicitly cataloged"):
            tool.validate([*items, extra])
        with self.assertRaisesRegex(tool.PolicyError, "case-colliding"):
            tool.validate([*items, ("README.md", b"duplicate")])

class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.location = self.root / "isolated"
        self.entries = [{"id": "test-item"}]
        self.src = self.root / tool.SKILLS / "test-item"
        self.src.mkdir(parents=True)
        self.source_note = self.src / "SKILL.md"
        self.source_note.write_text("before", encoding="utf-8")
        patcher = patch.object(tool, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_install(self, *, apply, path=None, entries=None):
        with contextlib.redirect_stdout(io.StringIO()):
            tool.install(self.entries if entries is None else entries, "codex",
                         self.location if path is None else path, apply=apply)

    def test_plan_is_read_only_install_is_idempotent_and_updates_follow_source(self):
        self.run_install(apply=False)
        self.assertFalse(self.location.exists())
        self.run_install(apply=True)
        target = self.location / "test-item"
        self.assertEqual(tool.destination_state(target, self.src), "linked")
        self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), "before")
        self.source_note.write_text("after", encoding="utf-8")
        self.run_install(apply=True)
        self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), "after")

    def test_no_partial_changes_when_any_path_is_unmanaged(self):
        self.location.mkdir()
        (self.root / tool.SKILLS / "test-other").mkdir()
        target = self.location / "test-item"
        target.mkdir()
        note = target / "keep.md"
        note.write_text("owner file", encoding="utf-8")
        with self.assertRaisesRegex(tool.PolicyError, "unmanaged"):
            self.run_install(apply=True, entries=[{"id": "test-other"}, *self.entries])
        self.assertEqual(note.read_text(encoding="utf-8"), "owner file")
        self.assertFalse(os.path.lexists(self.location / "test-other"))

    def test_refuses_link_in_destination_parents(self):
        foreign = self.root / "foreign"
        foreign.mkdir()
        tool.link(self.location, foreign)
        with self.assertRaisesRegex(tool.PolicyError, "contains a link"):
            self.run_install(apply=True, path=self.location / "nested")
        self.assertFalse((foreign / "nested").exists())

    def test_refuses_existing_foreign_link(self):
        self.location.mkdir()
        foreign = self.root / "foreign"
        foreign.mkdir()
        foreign_note = foreign / "keep.md"
        foreign_note.write_text("untouched", encoding="utf-8")
        tool.link(self.location / "test-item", foreign)
        with self.assertRaisesRegex(tool.PolicyError, "unmanaged"):
            self.run_install(apply=True)
        self.assertEqual(foreign_note.read_text(encoding="utf-8"), "untouched")

    def test_candidate_fails_if_canonical_skill_is_a_link(self):
        foreign = self.root / "outside"
        foreign.mkdir()
        folder = self.root / tool.SKILLS / "foreign"
        tool.link(folder, foreign)
        with self.assertRaisesRegex(tool.PolicyError, "contains a link"):
            self.run_install(apply=True, entries=[{"id": "foreign"}])

class GitPolicyTests(unittest.TestCase):
    def test_incoming_range_catches_added_then_removed_secret(self):
        contents = list(tool.work_blobs())
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            def git(*args):
                return subprocess.run(
                    ["git", "-C", str(root), *args], check=True,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                ).stdout.decode("utf-8", "replace").strip()
            git("init", "--initial-branch=main")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.org")
            for name, blob in contents:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(blob)
            git("add", "--all")
            git("commit", "-m", "baseline")
            baseline = git("rev-parse", "HEAD")
            note = root / "README.md"
            original = note.read_bytes()
            token = "84123456" + ":" + "Bc9_" * 9
            note.write_bytes(original + ("\n" + token + "\n").encode())
            git("add", "README.md")
            git("commit", "-m", "intermediate")
            note.write_bytes(original)
            git("add", "README.md")
            git("commit", "-m", "restored")
            with patch.object(tool, "ROOT", root):
                self.assertTrue(tool.validate(tool.git_blobs(ref="HEAD")))
                with self.assertRaisesRegex(tool.PolicyError, r"commit .*README.md:.*Telegram token") as err:
                    tool.check_range(*tool.commit_range(f"{baseline}..HEAD"))
                self.assertNotIn(token, str(err.exception))

if __name__ == "__main__":
    unittest.main()
