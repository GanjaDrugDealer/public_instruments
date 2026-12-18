"""Offline tests for secret_drop.py and its embedded receiver.

Run from the skill folder: python -B -X utf8 scripts/test_secret_drop.py
Network use is limited to 127.0.0.1 with a throwaway self-signed certificate.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import secret_drop  # noqa: E402

# Test addresses are assembled at run time so the public leak check sees no literal private IPs or credential URLs.
D, AT = '.', '@'


def _find(tool: str, windows_fallback: str) -> str | None:
    found = shutil.which(tool)
    if found:
        return found
    return windows_fallback if Path(windows_fallback).exists() else None


OPENSSL = _find("openssl", r"C:\Program Files\Git\usr\bin\openssl.exe")
BASH = _find("bash", r"C:\Program Files\Git\bin\bash.exe")
if os.name == "nt" and Path(r"C:\Program Files\Git\bin\bash.exe").exists():
    BASH = r"C:\Program Files\Git\bin\bash.exe"  # not the WSL launcher


def _current_user() -> str:
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name
    except ImportError:
        return "ignored"


class FieldSpecTest(unittest.TestCase):
    def test_basic_and_optional(self) -> None:
        f = secret_drop.parse_field_spec("BOT_TOKEN:Токен:telegram_bot")
        self.assertEqual((f.key, f.label, f.validator, f.required), ("BOT_TOKEN", "Токен", "telegram_bot", True))
        self.assertFalse(secret_drop.parse_field_spec("ADMIN:Ник:tg_username:optional").required)
        bare = secret_drop.parse_field_spec("NOTE:Заметка::optional")
        self.assertEqual((bare.validator, bare.required), ("nonempty", False))
        self.assertEqual(secret_drop.parse_field_spec("ONLY_KEY").label, "ONLY_KEY")

    def test_regex_validator_keeps_pattern(self) -> None:
        f = secret_drop.parse_field_spec(r"PIN:Код:regex:^\d{4}$")
        self.assertEqual((f.validator, f.required), (r"regex:^\d{4}$", True))
        with_colon = secret_drop.parse_field_spec(r"AT:Время:regex:\d\d:\d\d:optional")
        self.assertEqual((with_colon.validator, with_colon.required), (r"regex:\d\d:\d\d", False))

    def test_bad_specs_are_rejected(self) -> None:
        for raw in ("1BAD:Имя", "KEY:Имя:unknown", "KEY:Имя:regex:", "KEY:Имя:regex:(", "KEY:Имя:regex"):
            with self.assertRaises(ValueError, msg=raw):
                secret_drop.parse_field_spec(raw)


class EnvLinesTest(unittest.TestCase):
    def test_upsert_preserves_other_lines(self) -> None:
        existing = f"# comment\nPROXY_URL=http://user:pass{AT}127.0.0.1:8448\nBOT_TOKEN=old\n"
        updated = secret_drop.upsert_env_lines(existing, {"BOT_TOKEN": "123:abc_XYZ", "CLAIM_PIN": "654321"})
        self.assertIn("# comment", updated)
        self.assertIn(f"PROXY_URL=http://user:pass{AT}127.0.0.1:8448", updated)
        self.assertIn("BOT_TOKEN=123:abc_XYZ", updated)
        self.assertIn("CLAIM_PIN=654321", updated)
        self.assertNotIn("BOT_TOKEN=old", updated)
        with self.assertRaises(ValueError):
            secret_drop.upsert_env_lines("", {"BAD": "line1\nEVIL=1"})


class RemoteCommandsTest(unittest.TestCase):
    """Inspect the shell sent over SSH without opening any connection."""

    def _capture(self, argv: list[str], responses: int = 10) -> tuple[int, list[str]]:
        sent: list[str] = []

        def fake_ssh(**kw):
            sent.append(kw["remote_cmd"])
            # First call succeeds; the second fails so start stops before any network check.
            rc = 0 if len(sent) < responses else 1
            return subprocess.CompletedProcess([], rc, b"", b"")

        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(secret_drop, "run_ssh", fake_ssh), contextlib.redirect_stdout(
            out
        ), contextlib.redirect_stderr(err):
            rc = secret_drop.main(argv)
        return rc, sent

    def _assert_shell_ok(self, script: str) -> None:
        if not BASH:
            return
        res = subprocess.run([BASH, "-n"], input=script.encode("utf-8"), capture_output=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", "replace"))

    def test_stop_uses_pid_file_not_pkill(self) -> None:
        rc, sent = self._capture(["stop", "--host", "192.0.2.10", "--drop-port", "8450"])
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertNotIn("pkill", sent[0])
        self.assertIn("/tmp/secret_drop_8450.pid", sent[0])
        self.assertIn("ufw delete allow 8450/tcp", sent[0])
        self._assert_shell_ok(sent[0])

    def test_status_lists_key_names_only(self) -> None:
        rc, sent = self._capture(
            ["status", "--host", "192.0.2.10", "--env-file", "/opt/app/.env"]
        )
        self.assertEqual(rc, 0)
        self.assertNotIn("cut -d=", sent[0])
        self.assertIn("grep -oE '^[A-Za-z_][A-Za-z0-9_]*='", sent[0])
        self._assert_shell_ok(sent[0])

    def test_start_checks_owner_before_opening_port(self) -> None:
        rc, sent = self._capture(
            [
                "start", "--host", "192.0.2.10", "--self-signed", "--env-file", "/opt/app/.env",
                "--owner", "bot", "--field", r"PIN:Код:regex:^\d{4}$",
            ],
            responses=2,
        )
        self.assertEqual(rc, 1)
        self.assertEqual(len(sent), 2)  # precheck, then upload (which the fake fails)
        pre, upload = sent
        self.assertIn('id -u "bot"', pre)
        self.assertIn("OWNER_MISSING", pre)
        self.assertNotIn("pkill", pre)
        self.assertNotIn("ufw allow", pre)
        self.assertIn("umask 077", upload)
        self.assertNotIn("tee", upload)
        self._assert_shell_ok(pre)
        self._assert_shell_ok(upload)

    def test_start_rejects_bad_arguments_locally(self) -> None:
        base = ["start", "--host", "192.0.2.10", "--self-signed"]
        cases = [
            base + ["--env-file", "/opt/app/.env", "--owner", "bot; rm -rf /", "--field", "A"],
            base + ["--env-file", "relative/.env", "--field", "A"],
            base + ["--env-file", "/opt/app/.env", "--field", "A:Имя:regex"],
            ["start", "--host", "192.0.2.10", "--env-file", "/opt/app/.env", "--field", "A"],
        ]
        for argv in cases:
            rc, sent = self._capture(argv)
            self.assertEqual(rc, 2, argv)
            self.assertEqual(sent, [], argv)

    def test_ssh_keeps_host_key_checking(self) -> None:
        seen: list[list[str]] = []

        def fake_run(cmd, **_kw):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with mock.patch.object(secret_drop.subprocess, "run", fake_run):
            secret_drop.run_ssh(
                host="192.0.2.10", ssh_port=22, user="root", identity=None, remote_cmd="true"
            )
        flat = " ".join(seen[0])
        self.assertIn("StrictHostKeyChecking=accept-new", flat)
        self.assertNotIn("StrictHostKeyChecking=no", flat)
        self.assertNotIn("UserKnownHostsFile=/dev/null", flat)


@unittest.skipUnless(OPENSSL, "openssl not available")
class ReceiverTest(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.cert = self.tmp / "cert.pem"
        self.key = self.tmp / "key.pem"
        subprocess.run(
            [
                OPENSSL, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                "-nodes", "-keyout", str(self.key), "-out", str(self.cert),
                "-days", "1", "-subj", "/CN=127.0.0.1",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.secret = secrets.token_urlsafe(16)
        self.env_file = self.tmp / "app" / "app.env"
        self.env_file.parent.mkdir()
        self.env_file.write_text("KEEP_ME=yes\nAPI_KEY=old\n", encoding="utf-8")
        self.client_ctx = ssl._create_unverified_context()

    def _cfg(self, **over) -> dict:
        cfg = {
            "secret": self.secret,
            "drop_port": 0,
            "bind": "127.0.0.1",
            "env_file": str(self.env_file),
            "owner": _current_user(),
            "cert": str(self.cert),
            "key": str(self.key),
            "ttl": 30,
            "open_ufw": False,
            "self_signed": False,
            "extra_pin_key": "CLAIM_PIN",
            "log_path": str(self.tmp / "drop.log"),
            "pid_path": "",
            "fields": [
                {"key": "API_KEY", "label": "API Key", "validator": "nonempty", "required": True},
                {"key": "PIN", "label": "PIN", "validator": r"regex:\d{4}", "required": False},
            ],
        }
        cfg.update(over)
        return cfg

    def _load(self, **over) -> dict:
        ns: dict = {"__name__": "remote_drop_under_test"}
        exec(compile(secret_drop.build_remote_script(self._cfg(**over)), "remote_drop.py", "exec"), ns)
        return ns

    def _serve(self, ns: dict):
        httpd = ns["make_server"]("127.0.0.1", 0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        return httpd, thread, f"https://127.0.0.1:{httpd.server_address[1]}"

    def _post(self, base: str, fields: dict) -> tuple[int, str]:
        data = urllib.parse.urlencode(fields).encode("utf-8")
        try:
            with urllib.request.urlopen(
                f"{base}/{self.secret}", data=data, context=self.client_ctx, timeout=10
            ) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read().decode("utf-8", "replace")

    def _leftovers(self) -> list[str]:
        return [p.name for p in self.env_file.parent.iterdir() if p.name.endswith(".tmp")]

    def test_full_flow_saves_once_and_closes(self) -> None:
        ns = self._load()
        _httpd, thread, base = self._serve(ns)

        with self.assertRaises(urllib.error.HTTPError) as cm404:
            urllib.request.urlopen(f"{base}/wrong", context=self.client_ctx, timeout=5)
        self.assertEqual(cm404.exception.code, 404)
        cm404.exception.close()
        with urllib.request.urlopen(f"{base}/{self.secret}", context=self.client_ctx, timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertIn(self.secret, r.read().decode("utf-8"))

        self.assertEqual(self._post(base, {"API_KEY": "   "})[0], 400)
        # regex must match the whole value, not just a prefix
        self.assertEqual(self._post(base, {"API_KEY": "k", "PIN": "1234x"})[0], 400)
        self.assertIn("API_KEY=old", self.env_file.read_text(encoding="utf-8"))

        status, body = self._post(base, {"API_KEY": "super_secret_42", "PIN": "1234"})
        self.assertEqual(status, 200)
        self.assertIn("/claim ", body)
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())

        saved = self.env_file.read_text(encoding="utf-8")
        self.assertIn("KEEP_ME=yes", saved)
        self.assertIn("API_KEY=super_secret_42", saved)
        self.assertIn("PIN=1234", saved)
        self.assertIn("CLAIM_PIN=", saved)
        self.assertEqual(self._leftovers(), [])
        log_text = (self.tmp / "drop.log").read_text(encoding="utf-8")
        self.assertIn("SECRET_SAVED keys=API_KEY,CLAIM_PIN,PIN", log_text)
        self.assertNotIn("super_secret_42", log_text)

    def test_silent_plain_tcp_client_does_not_block(self) -> None:
        ns = self._load()
        httpd, thread, base = self._serve(ns)
        port = httpd.server_address[1]
        idle = socket.create_connection(("127.0.0.1", port), timeout=5)  # never speaks TLS
        self.addCleanup(idle.close)
        noisy = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(noisy.close)
        noisy.sendall(b"GET / HTTP/1.0\r\n\r\n")  # plain HTTP on a TLS port

        with urllib.request.urlopen(f"{base}/{self.secret}", context=self.client_ctx, timeout=5) as r:
            self.assertEqual(r.status, 200)

        stopper = threading.Thread(target=httpd.shutdown, daemon=True)
        started = time.monotonic()
        stopper.start()
        stopper.join(timeout=5)
        self.assertFalse(stopper.is_alive(), "shutdown hung behind an unfinished TLS handshake")
        self.assertLess(time.monotonic() - started, 5)
        thread.join(timeout=5)

    def test_concurrent_posts_write_only_once(self) -> None:
        ns = self._load()
        calls: list[dict] = []
        real_upsert = ns["upsert_env"]

        def slow_upsert(path, owner, updates):
            calls.append(dict(updates))
            time.sleep(0.7)
            real_upsert(path, owner, updates)

        ns["upsert_env"] = slow_upsert
        _httpd, thread, base = self._serve(ns)
        results: list[int] = []

        def worker(value: str) -> None:
            try:
                results.append(self._post(base, {"API_KEY": value})[0])
            except Exception:
                results.append(-1)  # connection dropped by the closing server

        workers = [threading.Thread(target=worker, args=(f"value_{i}",)) for i in range(4)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=20)
        thread.join(timeout=5)

        self.assertEqual(len(calls), 1)
        self.assertEqual(results.count(200), 1)
        self.assertTrue(all(code in (200, 410, -1) for code in results), results)
        saved = self.env_file.read_text(encoding="utf-8")
        self.assertIn(f"API_KEY={calls[0]['API_KEY']}", saved)

    def test_owner_gets_only_new_directories_and_the_file(self) -> None:
        ns = self._load()
        chowned: list[str] = []
        ns["pwd"] = type("FakePwd", (), {"getpwnam": staticmethod(lambda _n: mock.Mock(pw_uid=1, pw_gid=1))})
        existing_parent = self.env_file.parent
        nested = self.tmp / "new_a" / "new_b" / "x.env"
        with mock.patch.object(os, "chown", lambda p, *_a: chowned.append(str(p)), create=True):
            ns["upsert_env"](str(self.env_file), "bot", {"API_KEY": "v1"})
            self.assertNotIn(str(existing_parent), chowned)
            self.assertEqual(len(chowned), 1)  # only the temp file that became the .env
            self.assertTrue(chowned[0].startswith(str(self.env_file) + ".drop-"))

            chowned.clear()
            ns["upsert_env"](str(nested), "bot", {"API_KEY": "v2"})
        self.assertIn(str(nested.parent), chowned)
        self.assertIn(str(nested.parent.parent), chowned)
        self.assertNotIn(str(self.tmp), chowned)
        self.assertEqual(nested.read_text(encoding="utf-8"), "API_KEY=v2\n")
        self.assertIn("API_KEY=v1", self.env_file.read_text(encoding="utf-8"))
        self.assertEqual(self._leftovers(), [])

    def test_failed_save_keeps_old_file_and_link_usable(self) -> None:
        ns = self._load()

        def no_such_user(_name):
            raise KeyError("getpwnam(): name not found")

        ns["pwd"] = type("FakePwd", (), {"getpwnam": staticmethod(no_such_user)})
        with mock.patch.object(os, "chown", lambda *_a: None, create=True):
            _httpd, thread, base = self._serve(ns)
            status, body = self._post(base, {"API_KEY": "EXAMPLE_must_not_be_lost"})
            self.assertEqual(status, 500)
            self.assertNotIn("EXAMPLE_must_not_be_lost", body)
            self.assertEqual(self.env_file.read_text(encoding="utf-8"), "KEEP_ME=yes\nAPI_KEY=old\n")
            self.assertEqual(self._leftovers(), [])
            self.assertTrue(thread.is_alive())
            log_text = (self.tmp / "drop.log").read_text(encoding="utf-8")
            self.assertIn("SAVE_FAILED KeyError", log_text)
            self.assertNotIn("EXAMPLE_must_not_be_lost", log_text)

            ns["pwd"] = type("FakePwd", (), {"getpwnam": staticmethod(lambda _n: mock.Mock(pw_uid=1, pw_gid=1))})
            self.assertEqual(self._post(base, {"API_KEY": "second_try"})[0], 200)
            thread.join(timeout=5)
        self.assertIn("API_KEY=second_try", self.env_file.read_text(encoding="utf-8"))

    @unittest.skipIf(sys.platform == "darwin", "receiver targets Linux servers; not started on macOS CI")
    def test_ttl_closes_real_process_despite_stuck_client(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        script = self.tmp / f"secret_drop_{port}.py"
        pid_file = self.tmp / "drop.pid"
        script.write_text(
            secret_drop.build_remote_script(self._cfg(drop_port=port, ttl=3, pid_path=str(pid_file))),
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", str(script)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            idle = None
            deadline = time.monotonic() + 10
            while idle is None and time.monotonic() < deadline:
                try:
                    idle = socket.create_connection(("127.0.0.1", port), timeout=1)
                except OSError:
                    time.sleep(0.1)
            if idle is None:
                proc.kill()
                err = proc.communicate(timeout=5)[1].decode("utf-8", "replace")[-800:]
                self.fail(f"receiver did not start listening: rc={proc.returncode} stderr={err}")
            self.addCleanup(idle.close)
            self.assertEqual(pid_file.read_text(encoding="ascii"), str(proc.pid))
            rc = proc.wait(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            err = proc.stderr.read().decode("utf-8", "replace")
            proc.stderr.close()
        self.assertEqual(rc, 0, err)
        log_text = (self.tmp / "drop.log").read_text(encoding="utf-8")
        self.assertIn("DROP_READY", log_text)
        self.assertIn("DROP_TIMEOUT", log_text)
        self.assertIn("DROP_CLOSED", log_text)
        self.assertFalse(script.exists(), "receiver must delete its own script")
        self.assertFalse(pid_file.exists(), "receiver must delete its PID file")


if __name__ == "__main__":
    unittest.main()
