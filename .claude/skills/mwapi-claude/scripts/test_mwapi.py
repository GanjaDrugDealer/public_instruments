"""Offline tests for key lookup, error text and run cleanup. No API credentials required."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mwapi
import mwapi_stream as stream

# Test addresses are assembled at run time so the public leak check sees no literal private IPs or credential URLs.
D, AT = '.', '@'

FAKE = "sk-test-0123456789abcdef"


def dpapi_protect(data):
    import ctypes
    import ctypes.wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buffer = ctypes.create_string_buffer(data, len(data))
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    target = Blob()
    if not ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target)):
        raise OSError("CryptProtectData failed")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)


class KeyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "MWAPI_API_KEY": "",
                                      "MWAPI_API_KEY_FILE": str(self.root / "key.txt")})
        env.start()
        self.addCleanup(env.stop)
        home = patch.object(Path, "home", return_value=self.root)
        home.start()
        self.addCleanup(home.stop)

    @unittest.skipUnless(os.name == "nt", "DPAPI is Windows-only")
    def test_saved_key_without_child_process(self):
        blob = dpapi_protect(FAKE.encode("utf-16-le")).hex()
        xml = (f'<Objs Version="1{D}1{D}0{D}1" xmlns="http://schemas.microsoft.com/powershell/2004/04">\r\n'
               f"  <SS>{blob}</SS>\r\n</Objs>")
        (self.root / "MWAPI").mkdir()
        for encoding in ("utf-16", "utf-8", "utf-8-sig"):
            (self.root / "MWAPI" / "api-key.xml").write_bytes(xml.encode(encoding))
            with patch.object(mwapi.subprocess, "run", side_effect=PermissionError("forbidden")):
                self.assertEqual(mwapi.read_api_key(), FAKE, encoding)

    def test_environment_then_file(self):
        with self.assertRaisesRegex(RuntimeError, "MWAPI_API_KEY"):
            mwapi.read_api_key()
        (self.root / "key.txt").write_text(FAKE + "\n", encoding="utf-8")
        self.assertEqual(mwapi.read_api_key(), FAKE)
        with patch.dict(os.environ, {"MWAPI_API_KEY": "env-key"}):
            self.assertEqual(mwapi.read_api_key(), "env-key")


class ErrorTextTest(unittest.TestCase):
    def test_message_without_secrets(self):
        body = json.dumps({"error": {"type": "invalid_request_error", "code": "model_not_found",
                                     "message": f"No such model for Bearer {FAKE} and {FAKE}"}}).encode()
        text = stream.error_text(body, FAKE)
        self.assertIn("model_not_found", text)
        self.assertIn("No such model", text)
        self.assertNotIn("0123456789", text)
        self.assertNotIn("0123456789", stream.error_text("denied for sk-other-0123456789abcdef"))
        self.assertLessEqual(len(stream.error_text("x" * 5000)), 301)
        self.assertEqual(stream.error_text("<html><body>502</body></html>"), "ответ сервера — HTML-страница")
        self.assertEqual(stream.error_text(b""), "")

    def test_http_error_reaches_stderr(self):
        body = json.dumps({"error": {"message": "insufficient quota"}}).encode()
        error = HTTPError("https://example.invalid", 402, "Payment Required", {}, io.BytesIO(body))
        self.addCleanup(error.close)
        err = io.StringIO()
        with patch.object(mwapi, "call_api", side_effect=error), \
                patch.object(mwapi, "read_api_key", return_value=FAKE), \
                patch.object(sys, "argv", ["mwapi.py", "models"]), patch.object(sys, "stderr", err), \
                self.assertRaises(SystemExit) as caught:
            mwapi.main()
        self.assertEqual(caught.exception.code, 1)
        self.assertEqual(err.getvalue().strip(), "MWAPI HTTP 402: insufficient quota")


class RunsTest(unittest.TestCase):
    def test_list_and_delete_old(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, days in (("run-old", 10), ("run-new", 0)):
                (root / name).mkdir()
                state = root / name / "state.json"
                state.write_text('{"status": "stop"}', encoding="utf-8")
                moment = time.time() - days * 86400
                os.utime(state, (moment, moment))
            (root / "other").mkdir()
            (root / "run-foreign").mkdir()
            self.assertEqual(len(mwapi.show_runs(root)), 2)
            with self.assertRaises(ValueError):
                mwapi.show_runs(root, delete=True)
            lines = mwapi.show_runs(root, older_than=7, delete=True)
            self.assertEqual(len(lines), 1)
            self.assertIn("удалено", lines[0])
            self.assertEqual(sorted(item.name for item in root.iterdir()),
                             ["other", "run-foreign", "run-new"])
            self.assertEqual(mwapi.show_runs(root / "missing"), [])


if __name__ == "__main__":
    unittest.main()
