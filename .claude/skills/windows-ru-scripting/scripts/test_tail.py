"""Офлайн-тест tail.py: python -B -X utf8 scripts/test_tail.py"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tail  # noqa: E402

SCRIPT = Path(__file__).resolve().with_name("tail.py")
MIXED = (
    "Сборка начата\r\n".encode("cp866")
    + "Готово ✓\n".encode("utf-8")
    + "Файл не найден\r\n".encode("cp866")
)


class DecodeLinesTest(unittest.TestCase):
    def test_mixed_cp866_and_utf8_keeps_both(self):
        self.assertEqual(
            tail.decode_lines(MIXED),
            ["Сборка начата", "Готово ✓", "Файл не найден"],
        )

    def test_plain_utf8_decode_would_lose_cp866_lines(self):
        # Исходный дефект: decode("utf-8", errors="replace") терял строки cmd.
        self.assertIn("\ufffd", MIXED.decode("utf-8", errors="replace"))
        self.assertNotIn("\ufffd", "\n".join(tail.decode_lines(MIXED)))

    def test_fallback_cp1251(self):
        data = "Привет\r\n".encode("cp1251")
        self.assertEqual(tail.decode_lines(data, "cp1251"), ["Привет"])

    def test_utf16_and_utf8_bom(self):
        self.assertEqual(tail.decode_lines("Привет\r\n".encode("utf-16")), ["Привет"])
        self.assertEqual(tail.decode_lines(b"\xef\xbb\xbf" + "Привет".encode("utf-8")), ["Привет"])


class CommandLineTest(unittest.TestCase):
    def run_tail(self, *args, cwd):
        env = dict(os.environ)
        env.pop("PYTHONUTF8", None)
        env.pop("PYTHONIOENCODING", None)
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=cwd, env=env, capture_output=True, timeout=30,
        )

    def test_stdout_is_utf8_and_cwd_stays_empty(self):
        with tempfile.TemporaryDirectory() as logs, tempfile.TemporaryDirectory() as cwd:
            log = Path(logs) / "лог сборки.log"
            log.write_bytes(MIXED)
            result = self.run_tail(str(log), "2", cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.decode("utf-8"), "Готово ✓\nФайл не найден\n")
            self.assertEqual(os.listdir(cwd), [])

    def test_out_file(self):
        with tempfile.TemporaryDirectory() as logs:
            log = Path(logs) / "build.log"
            out = Path(logs) / "хвост.txt"
            log.write_bytes(MIXED)
            result = self.run_tail(str(log), "--out", str(out), cwd=logs)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, b"")
            self.assertEqual(out.read_bytes().decode("utf-8").splitlines()[0], "Сборка начата")

    def test_missing_file_returns_2(self):
        with tempfile.TemporaryDirectory() as cwd:
            result = self.run_tail(str(Path(cwd) / "нет.log"), cwd=cwd)
            self.assertEqual(result.returncode, 2)

    def test_help_returns_0(self):
        with tempfile.TemporaryDirectory() as cwd:
            self.assertEqual(self.run_tail("--help", cwd=cwd).returncode, 0)


if __name__ == "__main__":
    unittest.main()
