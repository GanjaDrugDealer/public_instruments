"""Offline tests for deepseek.py: no network, no real key.

Run: python -B -X utf8 -m unittest discover -s scripts -p "test_*.py"
"""

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deepseek  # noqa: E402

FAKE_KEY = "sk-" + "offlinetest" * 2


class FakeOpener:
    def __init__(self, outcome):
        self.outcome = outcome
        self.timeout = None

    def open(self, request, timeout=None):
        self.timeout = timeout
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return io.BytesIO(json.dumps(self.outcome).encode("utf-8"))


def chat_reply(text, finish="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": finish}]}


class RunMixin:
    def run_cli(self, argv, outcome, stdin="Hello", env=None):
        opener = FakeOpener(outcome)
        stdout, stderr = io.StringIO(), io.StringIO()
        environ = {"DEEPSEEK_API_KEY": FAKE_KEY} if env is None else env
        code = 0
        with mock.patch.object(deepseek, "build_opener", lambda *a: opener), \
                mock.patch.dict(os.environ, environ, clear=True), \
                mock.patch.object(sys, "argv", ["deepseek.py", *argv]), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin)), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                deepseek.main()
            except SystemExit as exc:
                code = exc.code or 0
        return code, stdout.getvalue(), stderr.getvalue(), opener


class ChatTests(RunMixin, unittest.TestCase):
    def test_success(self):
        code, out, err, opener = self.run_cli(["chat"], chat_reply("API OK"))
        self.assertEqual((code, out.strip(), err), (0, "API OK", ""))
        self.assertEqual(opener.timeout, 180)

    def test_timeout_flag_and_billing_warning(self):
        code, out, err, opener = self.run_cli(["chat", "--timeout", "7"], TimeoutError("timed out"))
        self.assertEqual(code, 1)
        self.assertEqual(opener.timeout, 7)
        self.assertIn("7 s", err)
        self.assertIn("billed", err)
        self.assertIn("balance", err)

    def test_timeout_wrapped_in_urlerror(self):
        code, _, err, _ = self.run_cli(["chat"], URLError(TimeoutError("timed out")))
        self.assertEqual(code, 1)
        self.assertIn("billed", err)

    def test_models_default_timeout(self):
        code, out, _, opener = self.run_cli(["models"], {"data": [{"id": "b"}, {"id": "a"}]})
        self.assertEqual((code, out), (0, "a\nb\n"))
        self.assertEqual(opener.timeout, 20)

    def test_partial_answer_is_printed(self):
        code, out, err, _ = self.run_cli(["chat"], chat_reply("half of the answer", "length"))
        self.assertEqual(code, deepseek.EXIT_PARTIAL)
        self.assertEqual(out.strip(), "half of the answer")
        self.assertIn("finish_reason=length", err)

    def test_http_error_shows_server_message_without_key(self):
        body = json.dumps({"error": {"message": f"Insufficient Balance for {FAKE_KEY}"}}).encode()
        error = HTTPError("https://api.deepseek.com", 402, "Payment Required", {}, io.BytesIO(body))
        code, _, err, _ = self.run_cli(["chat"], error)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 402: Insufficient Balance", err)
        self.assertNotIn(FAKE_KEY, err)

    def test_http_error_body_is_truncated(self):
        body = ("x" * 5000).encode()
        error = HTTPError("https://api.deepseek.com", 500, "Server Error", {}, io.BytesIO(body))
        _, _, err, _ = self.run_cli(["models"], error)
        self.assertLess(len(err), deepseek.ERROR_BODY_LIMIT + 100)


class KeyFileTests(RunMixin, unittest.TestCase):
    def test_key_file_is_read_on_any_os(self):
        with tempfile.TemporaryDirectory() as folder:
            key_file = Path(folder) / "api-key.txt"
            key_file.write_text(FAKE_KEY + "\n", encoding="utf-8")
            env = {"DEEPSEEK_API_KEY_FILE": str(key_file), "LOCALAPPDATA": folder}
            for windows in (False, True):
                with self.subTest(windows=windows), \
                        mock.patch.object(deepseek, "IS_WINDOWS", windows), \
                        mock.patch.dict(os.environ, env, clear=True):
                    self.assertEqual(deepseek.read_api_key(), FAKE_KEY)

    def test_missing_key_message(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(deepseek, "IS_WINDOWS", False), \
                mock.patch.object(Path, "home", lambda: Path(folder)):
            code, _, err, _ = self.run_cli(["models"], {"data": []}, env={})
        self.assertEqual(code, 1)
        self.assertIn("DEEPSEEK_API_KEY", err)


if __name__ == "__main__":
    unittest.main()
