"""Офлайн-тест peak_moments.py на синтетике ffmpeg lavfi (без реальных видео).

Запуск: python -B -X utf8 -m unittest test_peak_moments   (macOS: python3 -B ...)
Нужен ffmpeg/ffprobe в PATH (или $FFMPEG/$FFPROBE); иначе тест пропускается.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("peak_moments.py")
FFMPEG = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
HAVE = FFMPEG and (os.environ.get("FFPROBE") or shutil.which("ffprobe"))


def make(path, dur, jump_at=None, audio=True):
    """Тёмный кадр с тихим тоном; на [jump_at, jump_at+1] — яркая картинка и громко."""
    cmd = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
           f"color=c=black:s=160x120:r=10:d={dur}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=f=440:d={dur}"]
    if jump_at is not None:
        cmd += ["-f", "lavfi", "-i", f"testsrc=s=160x120:r=10:d={dur}"]
        a, b = jump_at, jump_at + 1
        fc = f"[0:v][2:v]overlay=enable='between(t,{a},{b})'[v]"
        fc += f";[1:a]volume='if(between(t,{a},{b}),1,0.02)':eval=frame[a]"
        cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]"]
    if not audio:
        cmd += ["-an"]
    cmd += ["-pix_fmt", "yuv420p", "-shortest", str(path)]
    subprocess.run(cmd, check=True, timeout=60)


def run(*args, env=None):
    return subprocess.run([sys.executable, "-B", str(SCRIPT), *map(str, args)],
                          capture_output=True, timeout=120, env=env)


def rows(text):
    lines = text.lstrip("\ufeff").strip().splitlines()
    head = lines[0].split(",")
    return [dict(zip(head, ln.split(","))) for ln in lines[1:]]


@unittest.skipUnless(HAVE, "нет ffmpeg/ffprobe")
class PeakMomentsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="peak-test-"))
        cls.jump = cls.tmp / "jump.mp4"
        cls.long = cls.tmp / "long.mp4"
        cls.mute = cls.tmp / "mute static.mp4"
        cls.cyr = cls.tmp / "ролик с пробелом.mp4"
        cls.short = cls.tmp / "short3.mp4"
        make(cls.jump, 10, jump_at=5)
        make(cls.long, 40, jump_at=25)
        make(cls.mute, 10, audio=False)
        make(cls.short, 3)
        shutil.copy(cls.jump, cls.cyr)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_jump_and_cyrillic_utf8_without_utf8_mode(self):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        env["PYTHONUTF8"] = "0"
        res = run("source", self.jump, self.cyr, env=env)
        self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", "replace"))
        out = res.stdout.decode("utf-8")            # упадёт, если вывод в cp1251
        self.assertNotIn("\r\r\n", out)
        got = rows(out)
        self.assertEqual(len(got), 2)
        self.assertTrue(got[1]["file"].endswith("ролик с пробелом.mp4"))
        for r in got:
            self.assertEqual(r["method"], "audio+motion")
            self.assertTrue(5.0 <= float(r["peak"]) <= 6.0, r)

    def test_cut_len(self):
        for length in (20, 30):
            res = run("source", self.long, "--cut-len", length)
            self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", "replace"))
            r = rows(res.stdout.decode("utf-8"))[0]
            self.assertAlmostEqual(float(r["cut_end"]) - float(r["cut_start"]), length, places=1)
            self.assertTrue(float(r["cut_start"]) <= float(r["peak"]) <= float(r["cut_end"]))

    def test_csv_into_missing_dir_and_curve_in_reaction(self):
        out = self.tmp / "nodir" / "sub" / "x.csv"
        res = run("source", self.jump, "--csv", out)
        self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", "replace"))
        self.assertEqual(rows(out.read_text(encoding="utf-8-sig"))[0]["method"], "audio+motion")
        res = run("reaction", self.jump, "--curve", self.tmp / "c.csv")
        self.assertEqual(res.returncode, 2)
        self.assertFalse((self.tmp / "c.csv").exists())

    def test_mute_static_is_none(self):
        res = run("source", self.mute)
        self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", "replace"))
        r = rows(res.stdout.decode("utf-8"))[0]
        self.assertEqual((r["method"], r["peak"]), ("none", ""))
        self.assertIn("method=none", res.stderr.decode("utf-8"))

    def test_short_reaction_is_error(self):
        res = run("reaction", self.short)
        self.assertEqual(res.returncode, 1)
        self.assertIn("короче", res.stderr.decode("utf-8"))

    def test_timeout(self):
        res = run("source", self.jump, "--timeout", "0.01")
        self.assertEqual(res.returncode, 1)
        self.assertIn("не уложился в срок", res.stderr.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
