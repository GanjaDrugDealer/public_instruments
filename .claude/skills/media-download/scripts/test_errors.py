"""Offline checks of download.py diagnostics: fake yt-dlp/ffprobe and a 127.0.0.1 server.

Run: python -B -X utf8 -m unittest discover -s <folder of this file> -p test_errors.py
"""
import contextlib
import http.server
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import download  # noqa: E402

FAKE_YTDLP = r'''
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
url = args[-1]
opt = lambda name: args[args.index(name) + 1] if name in args else None
if url.endswith("/error"):
    print("WARNING: unrelated noise", file=sys.stderr)
    print("ERROR: [generic] Unable to download webpage: HTTP Error 404: Not Found "
          "(https://media.example/watch?token=SECRET123)", file=sys.stderr)
    sys.exit(1)
folder, journal = Path(opt("-P")), opt("--download-archive")
for name in (["good", "bad"] if url.endswith("/playlist") else ["good"]):
    path = folder / (name + ".mp4")
    path.write_bytes(name.encode())
    print(json.dumps({"filepath": str(path), "extractor_key": "Generic", "id": name,
                      "width": 160, "height": 90, "acodec": "aac", "format_id": "0",
                      "resolution": "160x90", "fps": 10}), flush=True)
    with open(journal, "a", encoding="utf-8") as j:
        j.write("generic " + name + "\n")
if url.endswith("/slow"):
    time.sleep(60)
'''

FAKE_FFPROBE = r'''
import json, sys
from pathlib import Path
if Path(sys.argv[-1]).read_bytes().startswith(b"bad"):
    print("Invalid data found when processing input", file=sys.stderr)
    sys.exit(1)
print(json.dumps({"streams": [
    {"codec_type": "video", "width": 160, "height": 90, "avg_frame_rate": "10/1"},
    {"codec_type": "audio"}]}))
'''


class Handler(http.server.BaseHTTPRequestHandler):
    agents = []

    def do_GET(self):
        Handler.agents.append(self.headers.get("User-Agent", ""))
        if self.path == "/data.bin":
            body, kind = b"\x00binary payload", "application/octet-stream"
        elif self.path == "/page.html":
            body, kind = b"<html>login</html>", "text/html"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class DownloadErrors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, text in (("yt.py", FAKE_YTDLP), ("probe.py", FAKE_FFPROBE)):
            (self.dir / name).write_text(text, encoding="utf-8")
        self.tools = {"yt-dlp": [sys.executable, "-B", str(self.dir / "yt.py")],
                      "ffmpeg": [sys.executable],
                      "ffprobe": [sys.executable, "-B", str(self.dir / "probe.py")],
                      "deno": None}

    def run_main(self, *args, fake=True):
        out, err = io.StringIO(), io.StringIO()
        patch = mock.patch.object(download, "resolve_tools", return_value=self.tools) if fake \
            else contextlib.nullcontext()
        with patch, mock.patch.object(sys, "argv", ["download.py", *map(str, args)]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = download.main()
        return code, out.getvalue(), err.getvalue()

    def test_ytdlp_reason_without_url_secrets(self):
        code, _, err = self.run_main("fetch", "--out", self.dir / "o", self.base + "/error")
        self.assertEqual(code, 1)
        self.assertIn("yt-dlp exit code 1", err)
        self.assertIn("HTTP Error 404: Not Found", err)
        self.assertIn("https://media.example/...", err)
        self.assertNotIn("SECRET123", err)
        self.assertNotIn("noise", err)

    def test_missing_tools_checked_once_before_loop(self):
        empty = self.dir / "empty"
        empty.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(empty)}):
            code, out, err = self.run_main("fetch", "--bin", empty, "--out", self.dir / "o",
                                           self.base + "/a", self.base + "/b", fake=False)
        self.assertEqual(code, 2)
        self.assertIn("missing tools: yt-dlp, ffmpeg, ffprobe", err)
        self.assertNotIn("failed #", err)
        self.assertFalse((self.dir / "o").exists())

    def test_bin_falls_back_to_path(self):
        empty, onpath = self.dir / "empty", self.dir / "onpath"
        empty.mkdir()
        onpath.mkdir()
        tool = onpath / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
        tool.write_bytes(b"")
        tool.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": str(onpath)}):
            found = download.binary(empty, "yt-dlp")
        self.assertEqual(Path(found).resolve(), tool.resolve())

    def test_failed_item_does_not_block_journal(self):
        out_dir = self.dir / "series"
        code, out, err = self.run_main("fetch", "--playlist", "--out", out_dir, self.base + "/playlist")
        self.assertEqual(code, 1)
        journal = (out_dir / ".media-archive.txt").read_text(encoding="utf-8").split()
        self.assertEqual(journal, ["generic", "good"])
        self.assertIn("ffprobe exit code 1: Invalid data", err)
        self.assertIn("1 of 2 files failed verification", err)
        self.assertIn("processed 1", out)

    def test_timeout_stops_tool_and_keeps_finished_items(self):
        out_dir = self.dir / "slow"
        start = time.monotonic()
        code, _, err = self.run_main("fetch", "--timeout", 3, "--out", out_dir, self.base + "/slow")
        self.assertLess(time.monotonic() - start, 30)
        self.assertEqual(code, 1)
        self.assertIn("yt-dlp timed out after 3 s", err)
        self.assertIn("generic good", (out_dir / ".media-archive.txt").read_text(encoding="utf-8"))

    def test_file_reasons_and_user_agent(self):
        code, _, err = self.run_main("file", "--out", self.dir / "x.bin", self.base + "/missing")
        self.assertEqual(code, 1)
        self.assertIn("HTTP Error 404", err)
        code, _, err = self.run_main("file", "--out", self.dir / "y.bin", self.base + "/page.html")
        self.assertEqual(code, 1)
        self.assertIn("web page (text/html)", err)
        self.assertFalse((self.dir / "y.bin").exists())
        self.assertIn("media-download", Handler.agents[-1])

    def test_file_without_hard_links(self):
        dest = self.dir / "exfat" / "data.bin"
        with mock.patch.object(download.os, "link", side_effect=OSError("no hard links")):
            code, out, _ = self.run_main("file", "--out", dest, self.base + "/data.bin")
        self.assertEqual(code, 0)
        self.assertEqual(dest.read_bytes(), b"\x00binary payload")
        self.assertIn("saved", out)


if __name__ == "__main__":
    unittest.main()
