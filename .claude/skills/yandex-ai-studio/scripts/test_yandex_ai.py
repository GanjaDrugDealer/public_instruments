"""Offline tests: no yc login, no network. Run: python -B -X utf8 -m unittest test_yandex_ai"""

import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yandex_ai  # noqa: E402

FAKE_TOKEN = "t1." + "A" * 40
OK_BODY = {
    "status": "completed",
    "output": [
        {"type": "reasoning", "content": []},
        {"type": "message", "content": [{"type": "output_text", "text": "API OK"}]},
    ],
}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def http_error(code):
    return HTTPError("https://example.invalid", code, "err", {}, io.BytesIO(b"{}"))


class FakeOpener:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return FakeResponse(json.dumps(outcome).encode("utf-8"))


def ask(opener, **kwargs):
    tokens = iter([FAKE_TOKEN, FAKE_TOKEN.replace("A", "B")])
    kwargs.setdefault("model", "test-model")
    with mock.patch.object(yandex_ai, "build_opener", return_value=opener), mock.patch.object(
        yandex_ai, "get_iam_token", side_effect=lambda **_: next(tokens)
    ):
        return yandex_ai.ask_model("hi", folder_id="b1gfolder", **kwargs)


class AskTests(unittest.TestCase):
    def test_parses_last_message(self):
        opener = FakeOpener([OK_BODY])
        self.assertEqual(ask(opener), "API OK")
        request, timeout = opener.requests[0]
        self.assertEqual(timeout, yandex_ai.TIMEOUT)
        self.assertEqual(json.loads(request.data)["model"], "gpt://b1gfolder/test-model/latest")

    def test_timeout_override(self):
        opener = FakeOpener([OK_BODY])
        ask(opener, timeout=120)
        self.assertEqual(opener.requests[0][1], 120)

    def test_retries_once_on_401_with_fresh_token(self):
        opener = FakeOpener([http_error(401), OK_BODY])
        self.assertEqual(ask(opener), "API OK")
        auth = [r.get_header("Authorization") for r, _ in opener.requests]
        self.assertEqual(len(auth), 2)
        self.assertNotEqual(auth[0], auth[1])

    def test_second_401_fails_without_token_in_message(self):
        with self.assertRaises(yandex_ai.YandexAIError) as ctx:
            ask(FakeOpener([http_error(401), http_error(401)]))
        self.assertIn("HTTP 401", str(ctx.exception))
        self.assertNotIn("AAAA", str(ctx.exception))

    def test_incomplete_status_is_error(self):
        with self.assertRaises(yandex_ai.YandexAIError):
            ask(FakeOpener([{"status": "incomplete", "output": []}]))

    def test_timeout_message(self):
        with self.assertRaises(yandex_ai.YandexAIError) as ctx:
            ask(FakeOpener([TimeoutError("timed out")]), timeout=7)
        self.assertIn("--timeout", str(ctx.exception))


class YcErrorTests(unittest.TestCase):
    def test_shows_last_stderr_line_and_masks_token(self):
        result = subprocess.CompletedProcess(
            [], 1, stdout="", stderr=f"noise\nERROR: session expired, token {FAKE_TOKEN}\n"
        )
        with mock.patch.object(yandex_ai, "yc_command", return_value=["yc"]), mock.patch.object(
            yandex_ai.subprocess, "run", return_value=result
        ):
            with self.assertRaises(yandex_ai.YandexAIError) as ctx:
                yandex_ai.yc_read(("iam", "create-token"))
        message = str(ctx.exception)
        self.assertIn("session expired", message)
        self.assertNotIn("AAAA", message)


if __name__ == "__main__":
    unittest.main()
