"""Offline tests: python -B -X utf8 -m unittest test_messages (from this folder). No network, no SSH."""
import asyncio
import contextlib
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import messages
import project

PEER = -100123
UTILS = {"telethon.utils": Obj(get_peer_id=lambda e: PEER)}


def item(id, text="sample", chat=PEER):
    return Obj(chat_id=chat, id=id, date=datetime(2026, 1, 1, 21, 30, tzinfo=timezone.utc), sender_id=5,
               out=False, reply_to_msg_id=None, media=None, raw_text=text)


def client(entity=None, history=()):
    async def iterate(entity, limit, search=None):
        for m in history[:limit]:
            yield m
    return Obj(get_entity=AsyncMock(return_value=entity or Obj(broadcast=True, username="sample")),
               get_messages=AsyncMock(return_value=item(7)), send_message=AsyncMock(return_value=item(8)),
               iter_messages=MagicMock(side_effect=iterate))


def run(coro):
    with patch.dict(sys.modules, UTILS):
        return asyncio.run(coro)


class Perform(unittest.TestCase):
    def test_post(self):
        with patch.object(sys, "argv", ["test", "post", "https://t.me/sample/7"]):
            opts = messages.arguments()
        result = run(messages.perform(client(), opts))
        self.assertEqual(result["messages"][0]["id"], 7)
        self.assertEqual(result["messages"][0]["date"], "2026-01-02T00:30:00+03:00")

    def test_post_requires_public_channel(self):
        c = client(Obj(broadcast=False, username="sample"))
        with self.assertRaises(ValueError):
            run(messages.perform(c, dict(action="post", target="sample", id=7)))

    def test_read_search_and_order(self):
        c = client(history=[item(3), item(2), item(1)])
        result = run(messages.perform(c, messages.arguments(["read", "@sample", "--search", "дата", "--limit", "2"])))
        self.assertEqual([m["id"] for m in result["messages"]], [2, 3])
        self.assertEqual(c.iter_messages.call_args.kwargs, dict(limit=2, search="дата"))

    def test_read_id_must_match(self):
        c = client()
        c.get_messages.return_value = item(9)
        with self.assertRaises(ValueError):
            run(messages.perform(c, dict(action="read", target="sample", id=7, limit=10)))
        c.get_messages.return_value = item(7, chat=-1)
        with self.assertRaises(ValueError):
            run(messages.perform(c, dict(action="read", target="sample", id=7, limit=10)))

    def test_bot_refused(self):
        c = client(Obj(bot=True, username="sample_bot"))
        with self.assertRaises(ValueError) as e:
            run(messages.perform(c, dict(action="send", target="sample_bot", text="x", confirm=PEER, reply=None)))
        self.assertIn("telegram-bot-control", str(e.exception))
        c.send_message.assert_not_called()

    def test_send_peer_mismatch_then_reply(self):
        c = client()
        opts = dict(action="send", target="sample", text="test", confirm=1, reply=7)
        with self.assertRaises(ValueError):
            run(messages.perform(c, opts))
        c.send_message.assert_not_called()
        self.assertEqual(messages.outcome(ValueError("x"), opts)[0], 2)
        opts["confirm"] = PEER
        run(messages.perform(c, opts))
        c.send_message.assert_awaited_once_with(c.get_entity.return_value, "test",
                                                reply_to=7, parse_mode=None, link_preview=False)

    def test_error_after_send_is_unknown(self):
        c = client()
        c.send_message.side_effect = ConnectionError("reset")
        opts = dict(action="send", target="sample", text="test", confirm=PEER, reply=None)
        with self.assertRaises(ConnectionError) as e:
            run(messages.perform(c, opts))
        code, text = messages.outcome(e.exception, opts)
        self.assertEqual(code, 5)
        self.assertIn("reset", text)


class LocalCli(unittest.TestCase):
    def cli(self, argv, env):
        err = io.StringIO()
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(err):
            code = messages.main(argv)
        return code, err.getvalue()

    def test_missing_telethon_is_explained(self):
        with patch.dict(sys.modules, {"telethon": None}):
            code, err = self.cli(["read", "@sample"], {})
        self.assertEqual(code, 2)
        self.assertIn("Telethon", err)
        self.assertIn("Ничего не отправлено", err)
        self.assertNotIn("verify delivery", err)

    def test_missing_variables_are_named(self):
        with patch.dict(sys.modules, {"telethon": Obj(TelegramClient=None)}):
            code, err = self.cli(["read", "@sample"], {})
        self.assertEqual(code, 2)
        for name in ("TG_SESSION", "TG_API_ID", "TG_API_HASH"):
            self.assertIn(name, err)


class ProjectCli(unittest.TestCase):
    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        (Path(self.tmp.name) / "main.py").write_text("", encoding="utf-8")
        self.env = dict(TG_BOT_PROJECT=self.tmp.name, TG_BOT_REMOTE_USER="svc", TG_BOT_REMOTE_APP="/srv/sample/app")

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def cli(self, argv, run=None, env=None, stdin=b""):
        run = run or MagicMock(return_value=subprocess.CompletedProcess([], 0, b'{"peer": 1}', b""))
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, self.env if env is None else env, clear=True), \
                patch.object(project, "transport", return_value=("bash", "ssh.sh")), \
                patch.object(project.subprocess, "run", run), patch.object(sys, "stdin", Obj(buffer=io.BytesIO(stdin))), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = project.main(argv)
        return code, out.getvalue(), err.getvalue(), run

    def test_missing_variables_are_named(self):
        code, _, err, run = self.cli(["read", "@sample"], env={})
        self.assertEqual(code, 2)
        for name in ("TG_BOT_PROJECT", "TG_BOT_REMOTE_USER", "TG_BOT_REMOTE_APP"):
            self.assertIn(name, err)
        run.assert_not_called()

    def test_command_and_program(self):
        code, out, _, run = self.cli(["send", "@sample", "--confirm", "-100123"], stdin="привет".encode())
        self.assertEqual((code, out.strip()), (0, '{"peer": 1}'))
        self.assertEqual(run.call_args.args[0], ["bash", "ssh.sh", "sudo -n -u svc /srv/sample/venv/bin/python -X utf8 -"])
        program = run.call_args.kwargs["input"].decode()
        compile(program, "remote", "exec")
        self.assertIn("'/srv/sample/app'", program)
        self.assertIn("привет", program)

    def test_remote_error_shows_stderr_tail(self):
        stderr = "\n".join(f"line {i}" for i in range(40)) + "\nRPCError: CHAT_WRITE_FORBIDDEN"
        run = MagicMock(return_value=subprocess.CompletedProcess([], 1, b"", stderr.encode()))
        code, _, err, _ = self.cli(["send", "@sample", "--confirm", "1"], run=run, stdin=b"x")
        self.assertEqual(code, 1)
        self.assertIn("CHAT_WRITE_FORBIDDEN", err)
        self.assertNotIn("line 5\n", err)
        self.assertIn("read", err)

    def test_ssh_failure_and_timeout(self):
        run = MagicMock(return_value=subprocess.CompletedProcess([], 255, b"", b"Connection refused"))
        code, _, err, _ = self.cli(["read", "@sample"], run=run)
        self.assertEqual(code, 4)
        self.assertIn("Connection refused", err)
        run = MagicMock(side_effect=subprocess.TimeoutExpired("ssh", project.TIMEOUT))
        code, _, err, _ = self.cli(["send", "@sample", "--confirm", "1"], run=run, stdin=b"x")
        self.assertEqual(code, 3)
        self.assertIn("неизвестен", err)


if __name__ == "__main__":
    unittest.main()
