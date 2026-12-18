"""Офлайн-тест rename_by_tags.py на пустых временных файлах.

Запуск из папки scripts: python -B -X utf8 -m unittest test_rename_by_tags
"""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rename_by_tags as r  # noqa: E402


def run(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = r.main([str(a) for a in args])
    return code, out.getvalue()


class RenameTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.v = self.d / "ролики с пробелом"
        self.v.mkdir()
        for name in ("Реакция один.MOV", "IMG_0002.mp4", "клип 3.mov"):
            (self.v / name).write_bytes(b"")
        self.map = self.d / "map.tsv"
        self.map.write_text("clip\tfile\nclip-0001\tРеакция один.MOV\nclip-0002\tIMG_0002.mp4\n"
                            "clip-0003\tклип 3.mov\n",
                            encoding="utf-8")
        self.prop = self.d / "proposal.tsv"

    def tearDown(self):
        self.tmp.cleanup()

    def names(self):
        return sorted(p.name for p in self.v.iterdir())

    def test_dry_run_apply_undo(self):
        self.prop.write_text("номер\tтеги\tуверенность\nclip-0001\tSHOCK\tok\n02\tLOL_NICE\tok\n3\tMEH\t?\n",
                             encoding="utf-8")
        before = self.names()
        code, out = run("--proposal", self.prop, "--map", self.map, "--dir", self.v)
        self.assertEqual(code, 0, out)
        self.assertIn("Реакция один_SHOCK.MOV", out)
        self.assertIn("пробный режим", out)
        self.assertIn("номер 3: проверьте", out)
        self.assertEqual(self.names(), before)

        code, out = run("--proposal", self.prop, "--map", self.map, "--dir", self.v, "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.names(), ["IMG_0002_LOL_NICE.mp4", "Реакция один_SHOCK.MOV", "клип 3.mov"])
        log = self.d / "proposal_undo.tsv"
        self.assertTrue(log.is_file())

        code, out = run("--proposal", self.prop, "--map", self.map, "--dir", self.v, "--apply")
        self.assertEqual(code, 1, out)  # журнал отката не перезаписывается

        renamed = self.names()
        code, out = run("--undo", log)
        self.assertEqual(code, 0, out)
        self.assertIn("пробный режим", out)
        self.assertEqual(self.names(), renamed)
        code, out = run("--undo", log, "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.names(), before)

    def test_collision_blocks_everything(self):
        (self.v / "клип 3_NICE.mov").write_bytes(b"")
        self.prop.write_text("1\tSHOCK\n3\tNICE\n", encoding="utf-8")
        before = self.names()
        code, out = run("--proposal", self.prop, "--map", self.map, "--dir", self.v, "--apply")
        self.assertEqual(code, 1, out)
        self.assertIn("имя уже занято", out)
        self.assertEqual(self.names(), before)

    def test_same_target_and_missing_file(self):
        self.map.write_text("1\tклип 3.mov\n2\tКЛИП 3.MOV\n4\tнет такого.mov\n", encoding="utf-8")
        self.prop.write_text("1\tNICE\n2\tNICE\n4\tLOL\n", encoding="utf-8")
        code, out = run("--proposal", self.prop, "--map", self.map, "--dir", self.v)
        self.assertEqual(code, 1, out)
        self.assertIn("файла нет", out)
        if sys.platform == "win32":  # регистронезависимая ФС: оба номера — один файл
            self.assertIn("коллизия", out)

    def test_bad_tag_unknown_number_relative_without_dir(self):
        self.prop.write_text("1\tШОК\n9\tLOL\n", encoding="utf-8")
        code, out = run("--proposal", self.prop, "--map", self.map, "--dir", self.v)
        self.assertEqual(code, 1, out)
        self.assertIn("недопустимый тег", out)
        self.assertIn("номера 9 нет", out)
        self.prop.write_text("1\tLOL\n", encoding="utf-8")
        code, out = run("--proposal", self.prop, "--map", self.map)
        self.assertEqual(code, 1, out)
        self.assertIn("--dir", out)

    def test_undo_refuses_when_old_name_taken(self):
        self.prop.write_text("1\tSHOCK\n", encoding="utf-8")
        log = self.d / "u.tsv"
        code, out = run("--proposal", self.prop, "--map", self.map, "--dir", self.v,
                        "--apply", "--undo-log", log)
        self.assertEqual(code, 0, out)
        (self.v / "Реакция один.MOV").write_bytes(b"")
        code, out = run("--undo", log, "--apply")
        self.assertEqual(code, 1, out)
        self.assertIn("исходное имя занято", out)
        self.assertIn("Реакция один_SHOCK.MOV", self.names())


if __name__ == "__main__":
    unittest.main()
