"""Offline tests: python -B -X utf8 -m unittest test_watch (run from this directory).

Telethon and the adapter are replaced by stubs; nothing connects to Telegram.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import watch


class FloodWaitError(Exception):
    def __init__(self, seconds):
        self.seconds = seconds


class UnauthorizedError(Exception):
    pass


class User:
    def __init__(self, username, bot=True):
        self.username, self.bot, self.id = username, bot, 1


class FakeClient:
    def __init__(self, plan):
        self.plan = plan

    async def connect(self):
        if self.plan.get("connect"):
            raise self.plan["connect"]

    async def get_entity(self, bot):
        if self.plan.get("entity_error"):
            raise self.plan["entity_error"]
        return self.plan["entity"]

    async def get_messages(self, peer, limit):
        return []

    async def disconnect(self):
        self.plan["disconnected"] = True


def install_stubs(folder, plan):
    (folder / "session").write_text("stub", encoding="utf-8")
    (folder / "api.json").write_text("{}", encoding="utf-8")
    common = types.ModuleType("common")
    common.API_FILE = folder / "api.json"
    common.SESSION_FILE = folder / "session"
    common.client = lambda *a, **k: FakeClient(plan)
    telethon = types.ModuleType("telethon")
    errors = types.ModuleType("telethon.errors")
    errors.FloodWaitError = FloodWaitError
    errors.UnauthorizedError = UnauthorizedError
    tl = types.ModuleType("telethon.tl")
    tl_types = types.ModuleType("telethon.tl.types")
    tl_types.User = User
    telethon.errors, telethon.tl, tl.types = errors, tl, tl_types
    sys.modules.update({"common": common, "telethon": telethon, "telethon.errors": errors,
                        "telethon.tl": tl, "telethon.tl.types": tl_types})


class StartupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.end = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=1)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: [sys.modules.pop(n, None) for n in list(sys.modules) if n == "common" or n.startswith("telethon")])

    def run_monitor(self, plan, bot="@approved_bot"):
        install_stubs(self.base, plan)
        with self.assertRaises(SystemExit) as caught:
            asyncio.run(watch.monitor(bot, self.end, self.base, self.base))
        return caught.exception.code, json.loads((self.base / "status.json").read_text(encoding="utf-8"))

    def test_startup_flood_wait_records_resume_time(self):
        for step in ("connect", "entity_error"):
            with self.subTest(step=step):
                (self.base / "status.json").unlink(missing_ok=True)
                plan = {step: FloodWaitError(600), "entity": User("approved_bot")}
                code, state = self.run_monitor(plan)
                self.assertEqual(code, watch.EXIT_TRANSIENT)
                self.assertEqual(state["phase"], "rate_limited")
                left = datetime.fromisoformat(state["resume_after_utc"]) - datetime.now(timezone.utc)
                self.assertTrue(590 < left.total_seconds() <= 602, left)
                self.assertTrue(plan["disconnected"])

    def test_wrong_target_is_permanent(self):
        for entity in (User("other_bot"), User("approved_bot", bot=False)):
            (self.base / "status.json").unlink(missing_ok=True)
            code, state = self.run_monitor({"entity": entity})
            self.assertEqual(code, watch.EXIT_PERMANENT)
            self.assertEqual(state["phase"], "failed")
            self.assertIn("target verification failed", state["current_error"])

    def test_unknown_username_and_unauthorized_are_permanent(self):
        for error in (ValueError("no user"), UnauthorizedError()):
            (self.base / "status.json").unlink(missing_ok=True)
            code, state = self.run_monitor({"entity_error": error})
            self.assertEqual(code, watch.EXIT_PERMANENT)
            self.assertEqual(state["phase"], "failed")

    def test_foreign_state_dir_is_permanent_and_untouched(self):
        foreign = json.dumps({"target": "@another_bot", "end_utc": self.end.isoformat(), "phase": "watching"})
        (self.base / "status.json").write_text(foreign, encoding="utf-8")
        install_stubs(self.base, {"entity": User("approved_bot")})
        with self.assertRaises(SystemExit) as caught:
            asyncio.run(watch.monitor("@approved_bot", self.end, self.base, self.base))
        self.assertEqual(caught.exception.code, watch.EXIT_PERMANENT)
        self.assertEqual((self.base / "status.json").read_text(encoding="utf-8"), foreign)

    def test_network_failure_at_start_stays_transient(self):
        code, state = self.run_monitor({"connect": ConnectionError()})
        self.assertEqual(code, watch.EXIT_TRANSIENT)
        self.assertEqual(state["current_error"], "ConnectionError")


class ClassifierAndSummaryTest(unittest.TestCase):
    def test_classifier_cases(self):
        for text, want in watch.SELF_TEST:
            with self.subTest(text=text):
                self.assertEqual(watch.classify(text), want)

    def test_summary_uses_istanbul_time_and_flags_stale_report(self):
        state = {"target": "@approved_bot", "phase": "watching", "end_utc": "2030-01-31T18:00:00+00:00",
                 "heartbeat_utc": "2030-01-31T10:00:00+00:00", "interval_seconds": 30, "polls": 5,
                 "read_failures": 1, "counts": {"error": 2},
                 "recent": [{"id": 7, "utc": "2030-01-31T09:00:00+00:00", "kind": "error"}]}
        fresh = watch.summary(state, now=datetime(2030, 1, 31, 10, 0, 30, tzinfo=timezone.utc))
        self.assertIn("Срок наблюдения: 31.01.2030 21:00:00 (Стамбул)", fresh)
        self.assertIn("error=2, completed=0", fresh)
        self.assertIn("7, 31.01.2030 12:00:00 (Стамбул)", fresh)
        self.assertNotIn("ВНИМАНИЕ", fresh)
        stale = watch.summary(state, now=datetime(2030, 1, 31, 11, 0, tzinfo=timezone.utc))
        self.assertIn("ВНИМАНИЕ", stale)


if __name__ == "__main__":
    unittest.main()
