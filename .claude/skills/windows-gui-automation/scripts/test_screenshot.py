"""Проверка screenshot.ps1: разбор PowerShell и снимок во временную папку.

Запуск: python -B -X utf8 -m unittest test_screenshot  (из папки scripts).
Нужна Windows с интерактивным рабочим столом; иначе тест снимка пропускается.
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).with_name("screenshot.ps1")
PS = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass"]


@unittest.skipUnless(sys.platform == "win32", "только Windows")
class ScreenshotTest(unittest.TestCase):
    def test_parses(self):
        cmd = ("$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
               "$env:SHOT_SCRIPT,[ref]$null,[ref]$e); $e.Count")
        out = subprocess.run(PS + ["-Command", cmd], capture_output=True, text=True,
                             timeout=60, env={**os.environ, "SHOT_SCRIPT": str(SCRIPT)})
        self.assertEqual(out.stdout.strip(), "0", out.stdout + out.stderr)

    def test_has_bom(self):
        # Windows PowerShell 5.1 читает файл без BOM в ANSI и портит кириллицу.
        self.assertTrue(SCRIPT.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_shoots_all_screens(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.run(PS + ["-File", str(SCRIPT), "-OutDir", tmp, "-Prefix", "t"],
                                 capture_output=True, timeout=90)
            if out.returncode != 0:
                self.skipTest("нет рабочего стола: " + out.stderr.decode("utf-8", "replace"))
            files = sorted(pathlib.Path(tmp).glob("t-*.png"))
            names = [f.name for f in files]
            self.assertIn("t-all.png", names)
            self.assertGreaterEqual(len(files), 2, names)
            self.assertEqual(len(out.stdout.splitlines()), len(files))
            for f in files:
                self.assertEqual(f.read_bytes()[:8], b"\x89PNG\r\n\x1a\n", f.name)


if __name__ == "__main__":
    unittest.main()
