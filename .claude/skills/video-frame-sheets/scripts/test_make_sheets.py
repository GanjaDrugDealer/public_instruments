#!/usr/bin/env python3
"""Офлайн-тест листов кадров на синтетике lavfi (нужен ffmpeg в PATH или $FFMPEG).

Запуск из папки скилла: python -B -X utf8 -m unittest scripts/test_make_sheets.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
FF = os.environ.get("FFMPEG") or shutil.which("ffmpeg")


def ff(*args):
    subprocess.run([FF, "-v", "error", "-y", *args], check=True)


def run(script, *args, cwd=None):
    return subprocess.run([sys.executable, "-B", "-X", "utf8", str(HERE / script), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=cwd, env={**os.environ, "PYTHONUTF8": "1"})


@unittest.skipUnless(FF, "ffmpeg не найден")
class SheetsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="vfs-test-"))
        cls.clips = cls.tmp / "clips"
        cls.clips.mkdir()
        # 3 с — короче хвоста; 10 с — смена сцены на 5 с; одинаковые префиксы и «говорящие» имена
        ff("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=3", cls.clips / "IMG_0001_LOL.mp4")
        ff("-f", "lavfi", "-i", "color=c=red:size=160x120:rate=25:duration=5",
           "-f", "lavfi", "-i", "color=c=blue:size=160x120:rate=25:duration=5",
           "-filter_complex", "[0][1]concat=n=2:v=1", cls.clips / "IMG_0001_WOW.mkv")
        ff("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=4", cls.clips / "reaction_lol_01.webm")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def times(self, name, n=5, tail=5):
        r = run("motion-peaks.py", self.clips / name, n, tail)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [float(t) for t in r.stdout.split()]

    def test_short_clip_no_negative_no_duplicates(self):
        t = self.times("IMG_0001_LOL.mp4")
        self.assertTrue(t)
        self.assertTrue(all(0 <= x <= 3 for x in t), t)
        self.assertTrue(all(b - a >= 0.25 for a, b in zip(t, t[1:])), t)

    def test_scene_change_visible(self):
        t = self.times("IMG_0001_WOW.mkv")
        self.assertTrue(any(5.0 <= x <= 6.0 for x in t), t)
        self.assertEqual(len(t), len(set(t)))

    def test_no_args_shows_usage(self):
        r = run("motion-peaks.py")
        self.assertEqual(r.returncode, 2)
        self.assertIn("Запуск", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_sheets_blind_map_and_cleanup(self):
        out = self.tmp / "out"
        sheets = out / "sheets"
        sheets.mkdir(parents=True)
        (sheets / "sheet_9.jpg").write_bytes(b"old")
        (sheets / "keep.txt").write_text("чужой файл", encoding="utf-8")
        r = run("make-sheets.py", self.clips, 2, 3, "--tail", 0, "--out", out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for word in ("IMG_0001", "LOL", "WOW", "reaction"):
            self.assertNotIn(word, r.stdout + r.stderr)
            self.assertNotIn(word, (sheets / "index.txt").read_text(encoding="utf-8"))
        self.assertEqual(sorted(p.name for p in sheets.glob("sheet_*.jpg")), ["sheet_1.jpg", "sheet_2.jpg"])
        self.assertTrue((sheets / "keep.txt").exists())
        rows = (sheets / "map.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(rows[0], "clip\tfile")
        self.assertEqual(rows[1:], ["clip-0001\tIMG_0001_LOL.mp4", "clip-0002\tIMG_0001_WOW.mkv",
                                    "clip-0003\treaction_lol_01.webm"])

    def test_single_file(self):
        out = self.tmp / "one"
        r = run("make-sheets.py", self.clips / "IMG_0001_LOL.mp4", "--out", out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((out / "sheets" / "sheet_1.jpg").is_file())


if __name__ == "__main__":
    unittest.main()
