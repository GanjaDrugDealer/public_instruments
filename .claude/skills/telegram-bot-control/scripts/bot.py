"""Read bounded metadata or explicitly requested text from one Telegram bot."""
import argparse
import asyncio
from datetime import timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys


ISTANBUL = timezone(timedelta(hours=3))


class ReadError(RuntimeError):
    """Fixed diagnostic safe to show."""


def bot_name(value):
    if not re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,30}bot", value, re.I):
        raise argparse.ArgumentTypeError("Use an explicit public bot username, not a link.")
    return value.lstrip("@")


def local_config():
    api_id = os.environ.get("TELEGRAM_API_ID", "")
    api_hash = os.environ.get("TELEGRAM_API_HASH", "")
    session = Path(os.environ.get("TELEGRAM_SESSION_FILE", "")).expanduser()
    if not re.fullmatch(r"[1-9]\d{0,14}", api_id) or not re.fullmatch(r"[A-Fa-f0-9]{32}", api_hash):
        raise ReadError("Set valid Telegram API credentials in this process.")
    if session.suffix != ".session" or not session.is_file() or session.is_symlink():
        raise ReadError("Supply an existing local Telegram session file.")
    return str(session), int(api_id), api_hash


async def read_bot(client, user_type, username, limit, show_text=False):
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise ReadError("Session is not authorized; manual sign-in is required.")
        entity = await client.get_entity(username)
        if not isinstance(entity, user_type) or not entity.bot:
            raise ReadError("Target is not a bot account.")
        output = []
        async for message in client.iter_messages(entity, limit=min(limit * 4, 80)):
            if message.sender_id != entity.id or getattr(message, "out", False):
                continue
            row = {
                "message_id": message.id,
                "time": message.date.astimezone(ISTANBUL).isoformat() if message.date else None,
            }
            if show_text:
                row["text"] = (message.raw_text or "")[:2000]
            output.append(row)
            if len(output) >= limit:
                break
        return output
    finally:
        await client.disconnect()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bot", type=bot_name)
    parser.add_argument("--limit", type=int, choices=range(1, 21), default=4, metavar="1..20")
    parser.add_argument("--show-text", action="store_true")
    args = parser.parse_args(argv)
    try:
        from telethon import TelegramClient
        from telethon.tl.types import User
    except ImportError:
        print("Install Telethon 1.x from its official package.", file=sys.stderr)
        return 1
    async def run():
        client = TelegramClient(
            *local_config(), receive_updates=False, timeout=10,
            connection_retries=0, request_retries=0, flood_sleep_threshold=0,
        )
        return await asyncio.wait_for(
            read_bot(client, User, args.bot, args.limit, show_text=args.show_text), timeout=28,
        )

    try:
        output = asyncio.run(run())
        print(json.dumps(output, ensure_ascii=True))
    except ReadError as error:
        print(error, file=sys.stderr)
        return 1
    except Exception:
        print("Could not read the approved bot. Check session, username or Telegram limits.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
