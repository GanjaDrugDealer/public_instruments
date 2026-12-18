"""Offline checks: no Chrome, no network, no real proxy. Run: python -B -X utf8 -m unittest test_offline"""
import asyncio as aio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE/"browser.py"


def run(*args, env=None, cwd=None):
    base = {k: v for k, v in os.environ.items() if k not in ("CLEAN_IP_CONFIG", "PROXY_CHROME_BIN")}
    base.update(env or {})
    p = subprocess.run([sys.executable, "-B", "-X", "utf8", str(SCRIPT), *args], env=base, cwd=cwd,
                       capture_output=True, text=True, encoding="utf-8", timeout=30)
    return p.returncode, p.stdout + p.stderr


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)
        self.env = dict(PROXY_CHROME_HOME=str(self.dir/"home"), HOME=str(self.dir),
                        USERPROFILE=str(self.dir))

    def tearDown(self):
        self.tmp.cleanup()

    def test_status_not_running(self):
        code, out = run("status", env=self.env)
        self.assertEqual(code, 1)
        self.assertIn("not running", out)

    def test_missing_config_named(self):
        code, out = run("start", env=dict(self.env, CLEAN_IP_CONFIG=str(self.dir/"none.json")))
        self.assertEqual(code, 1)
        self.assertIn("file not found", out)
        self.assertIn("(CLEAN_IP_CONFIG)", out)

    def test_project_fallback_like_clean_ip(self):
        (self.dir/"data").mkdir()
        (self.dir/"data"/"home_proxy.json").write_text("{broken", encoding="utf-8")
        code, out = run("start", env=self.env, cwd=self.dir)
        self.assertIn("project fallback", out)
        self.assertIn("not valid JSON", out)

    def test_explicit_config_and_secret_not_printed(self):
        conf = self.dir/"p.json"
        conf.write_text(json.dumps(dict(host="h.example", port=1080, username="u",
                                        password="EXAMPLE_VALUE_NOT_PRINTED")), encoding="utf-8")
        code, out = run("start", "--config", str(conf),
                        env=dict(self.env, PROXY_CHROME_BIN=str(self.dir/"no-chrome.exe")))
        self.assertEqual(code, 1)
        self.assertIn("PROXY_CHROME_BIN", out)
        self.assertNotIn("EXAMPLE_VALUE_NOT_PRINTED", out)

    def test_open_rejects_internal(self):
        d = "."
        for url in (f"http://10{d}0{d}0{d}1/", "http://127.0.0.1:8080/", "http://router.local/",
                    "http://[::1]/", "http://2130706433/", "file:///etc/hosts"):
            code, out = run("open", url, env=self.env)
            self.assertEqual(code, 2, url)
            self.assertIn("public HTTP(S) URL required", out)

    def test_text_needs_id(self):
        code, out = run("text", env=self.env)
        self.assertEqual(code, 2)


class Unit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ["PROXY_CHROME_HOME"] = self.tmp.name
        sys.path.insert(0, str(HERE))
        import browser
        self.b = browser

    def tearDown(self):
        sys.path.remove(str(HERE))
        self.tmp.cleanup()

    def test_check_url_public(self):
        self.assertIsNone(self.b.check_url("https://example.org/a?b=1"))
        self.assertEqual(self.b.check_url("http://box.internal/"), "non_public_host")

    def test_chrome_not_found(self):
        saved = {k: os.environ.get(k) for k in ("PROXY_CHROME_BIN", "ProgramFiles",
                                                "ProgramFiles(x86)", "LOCALAPPDATA")}
        try:
            for k in saved:
                os.environ.pop(k, None)
            self.b.shutil.which = lambda name: None
            if Path("/Applications/Google Chrome.app").exists():
                self.skipTest("Chrome is installed in the fixed macOS path")
            with self.assertRaises(self.b.Fail) as caught:
                self.b.chrome()
            self.assertIn("PROXY_CHROME_BIN", str(caught.exception))
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_devtools_timeout_closes_own_child(self):
        b = self.b
        root = Path(self.tmp.name)
        b.ROOT, b.PROFILE = root, root/"profile"
        b.PORT, b.STATE = b.PROFILE/"DevToolsActivePort", root/"bridge.json"
        b.HEALTH, b.START_ERROR = root/"health.txt", root/"start-error.txt"
        b.DEVTOOLS_WAIT = 1
        conf = root/"p.json"
        conf.write_text(json.dumps(dict(host="h.example", port=1080)), encoding="utf-8")
        b.chrome = lambda: sys.executable
        children = []
        original = aio.create_subprocess_exec
        async def fake(*args):
            child = await original(sys.executable, "-c", "import time; time.sleep(60)")
            children.append(child)
            return child
        b.aio.create_subprocess_exec = fake
        try:
            aio.run(b.serve(True, str(conf)))
        finally:
            b.aio.create_subprocess_exec = original
        self.assertIsNotNone(children[0].returncode)
        self.assertIn("DevTools", b.START_ERROR.read_text(encoding="utf-8"))
        self.assertFalse(b.STATE.exists())


if __name__ == "__main__":
    unittest.main()
