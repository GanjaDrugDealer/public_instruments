#!/usr/bin/env python3
"""Офлайн-тесты montage.py. Запуск из папки скилла: python -B -X utf8 -m unittest scripts/test_montage.py
Сборка проверяется на синтетике ffmpeg (lavfi) во временной папке; без ffmpeg эти тесты пропускаются."""
import csv
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import montage  # noqa: E402

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


class PlanTest(unittest.TestCase):
    def test_layout_auto(self):
        self.assertEqual(montage.plan_layout(1920, 1080)["layout"], "horizontal")
        self.assertEqual(montage.plan_layout(1080, 1920)["layout"], "vertical")
        geo = montage.plan_layout(1920, 1080)
        self.assertEqual((geo["src_h"], geo["src_y"]), (606, 656))

    def test_layout_no_room(self):
        with self.assertRaises(montage.Stop):
            montage.plan_layout(1080, 1920, "horizontal")

    def test_ad_modes(self):
        self.assertEqual(montage.plan_ad(10, None, 2, 3.5), ("middle", 3.25, 6.75, 0.0))
        self.assertEqual(montage.plan_ad(10, 6, 2, 3.5), ("pre_peak_pause", 4.0, 7.5, 3.5))
        self.assertEqual(montage.plan_ad(10, 1, 2, 3.5)[1], 0.3)
        with self.assertRaises(montage.Stop):
            montage.plan_ad(10, 12, 2, 3.5)

    def test_banner_is_repeatable_and_above_ui(self):
        for size in ((1920, 1080), (1080, 1920)):
            geo = montage.plan_layout(*size)
            a, b = montage.plan_banner(geo, 1200, 400, 7), montage.plan_banner(geo, 1200, 400, 7)
            self.assertEqual(a, b)
            self.assertLessEqual(a["cy"] + a["h"] / 2, montage.H - montage.UI_BOTTOM + 40)

    def test_status_csv_keeps_columns(self):
        with tempfile.TemporaryDirectory() as d:
            row = dict.fromkeys(montage.FIELDS, "")
            row.update(source="a;b.mp4", status="failed_check", reason="раз; два\nтри")
            path = Path(d) / "status.csv"
            montage.write_status(path, [row])
            with open(path, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f, delimiter=";"))
            self.assertEqual([len(r) for r in rows], [len(montage.FIELDS)] * 2)
            self.assertEqual(rows[1][2], "раз; два\nтри")


@unittest.skipUnless(FFMPEG, "нет ffmpeg в PATH")
class BuildTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name) / "проба с пробелом"
        (cls.dir / "in").mkdir(parents=True)

        def make(name, video, audio, seconds):
            cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", video]
            if audio:
                cmd += ["-f", "lavfi", "-i", audio]
            cmd += ["-t", str(seconds), "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(cls.dir / name)]
            subprocess.run(cmd, check=True, timeout=110, stdin=subprocess.DEVNULL)

        make("in/широкий.mp4", "testsrc2=s=640x360:r=30", "sine=f=440", 6)
        make("in/высокий.mp4", "testsrc2=s=360x640:r=30", "sine=f=330", 5)
        make("реакция.mp4", "testsrc2=s=480x640:r=30,noise=alls=30:allf=t", None, 8)
        make("короткая.mp4", "testsrc2=s=480x640:r=30,noise=alls=30:allf=t", None, 2)
        make("баннер.mp4", "color=c=orange:s=600x200:r=30", "sine=f=880", 1.5)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=600x200",
                        "-frames:v", "1", str(cls.dir / "баннер.png")], check=True, timeout=60,
                       stdin=subprocess.DEVNULL)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_cli(self, *args):
        return montage.main([*map(str, args), "--preset", "ultrafast", "--timeout", "100"])

    def test_pause_before_peak(self):
        out = self.dir / "out1"
        code = self.run_cli(self.dir / "in/широкий.mp4", "--reaction", self.dir / "реакция.mp4",
                            "--banner", self.dir / "баннер.mp4", "--peak", 4, "--out-dir", out)
        self.assertEqual(code, 0)
        self.assertTrue((out / "широкий_montage.mp4").is_file())
        self.assertFalse((out / "широкий_montage.part.mp4").exists())

    def test_reaction_too_short(self):
        out = self.dir / "out2"
        code = self.run_cli(self.dir / "in/широкий.mp4", "--reaction", self.dir / "короткая.mp4",
                            "--banner", self.dir / "баннер.mp4", "--out-dir", out)
        self.assertEqual(code, 3)
        self.assertFalse(out.exists())

    def test_missing_banner(self):
        code = self.run_cli(self.dir / "in/широкий.mp4", "--reaction", self.dir / "реакция.mp4",
                            "--banner", self.dir / "нет.mp4", "--out-dir", self.dir / "out3")
        self.assertEqual(code, 1)

    def test_batch_with_image_banner(self):
        out = self.dir / "out4"
        code = self.run_cli(self.dir / "in", "--reaction", self.dir, "--banner", self.dir / "баннер.png",
                            "--ad-len", 1.5, "--out-dir", out)
        with open(out / "status.csv", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f, delimiter=";"))
        self.assertEqual([r["status"] for r in rows], ["ok", "ok"], rows)
        self.assertEqual({r["layout"] for r in rows}, {"vertical", "horizontal"})
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
