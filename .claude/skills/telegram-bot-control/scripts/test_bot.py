"""Offline test: python -B -X utf8 -m unittest test_bot (from this folder). No network."""
import asyncio
from datetime import datetime, timezone
import unittest
from unittest.mock import AsyncMock, MagicMock

import bot


class Entity:
    bot = True
    id = 42


def messages(*items):
    async def iterate(entity, limit):
        for item in items:
            yield item
    return iterate


class ReadBot(unittest.TestCase):
    def client(self, *items):
        client = AsyncMock()
        client.get_entity.return_value = Entity()
        client.iter_messages = messages(*items)
        return client

    def test_only_bot_messages_with_istanbul_time(self):
        date = datetime(2026, 1, 1, 21, 30, tzinfo=timezone.utc)
        client = self.client(MagicMock(id=6, sender_id=7, out=True, date=date, raw_text="/status"),
                             MagicMock(id=5, sender_id=42, out=False, date=date, raw_text="ok"))
        rows = asyncio.run(bot.read_bot(client, Entity, "sample_bot", 4))
        self.assertEqual(rows, [{"message_id": 5, "time": "2026-01-02T00:30:00+03:00"}])
        rows = asyncio.run(bot.read_bot(client, Entity, "sample_bot", 4, show_text=True))
        self.assertEqual(rows[0]["text"], "ok")
        client.disconnect.assert_awaited()

    def test_rejects_non_bot_and_unauthorized(self):
        client = self.client()
        client.get_entity.return_value = MagicMock(bot=False)
        with self.assertRaises(bot.ReadError):
            asyncio.run(bot.read_bot(client, Entity, "sample_bot", 4))
        client.is_user_authorized.return_value = False
        with self.assertRaises(bot.ReadError):
            asyncio.run(bot.read_bot(client, Entity, "sample_bot", 4))

    def test_username_must_be_a_bot_name(self):
        self.assertEqual(bot.bot_name("@sample_bot"), "sample_bot")
        with self.assertRaises(Exception):
            bot.bot_name("https://t.me/sample_bot")


if __name__ == "__main__":
    unittest.main()
