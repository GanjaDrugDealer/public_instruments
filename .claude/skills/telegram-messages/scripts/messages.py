"""Read a Telegram conversation or send one explicitly authorized message (local Telethon session).

Environment: TG_SESSION (existing .session file), TG_API_ID, TG_API_HASH; Telethon 1.x installed.
Exit codes: 0 ok; 2 bad arguments or settings, nothing sent; 1 failed before sending;
3 timeout; 4 transport unavailable (project.py); 5 send outcome unknown - check history first.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import sys

TIMEOUT = 40


async def perform(client, opts):
    from datetime import timezone, timedelta
    from telethon.utils import get_peer_id
    target = opts["target"]
    entity = await client.get_entity(int(target) if target.lstrip("-").isdigit() else target)
    peer_id = get_peer_id(entity)
    if getattr(entity,"bot",False):
        raise ValueError("Адресат - бот: используй telegram-bot-control")
    if opts["action"]=="post":
        if not getattr(entity,"broadcast",False) or (getattr(entity,"username","") or "").lower()!=target.lower():
            raise ValueError("Нужен публичный канал из ссылки")
    def message(m):
        if not m or m.chat_id!=peer_id:
            raise ValueError("Сообщение не найдено в этом чате")
        return dict(id=m.id, sender=m.sender_id, outgoing=m.out, reply_to=m.reply_to_msg_id,
                    date=m.date.astimezone(timezone(timedelta(hours=3))).isoformat(),
                    timezone="Europe/Istanbul", text=m.raw_text,
                    media=type(m.media).__name__ if m.media else None)
    if opts["action"]=="send":
        if opts.get("confirm")!=peer_id or not opts["text"].strip():
            raise ValueError(f"--confirm не совпал с peer адресата ({peer_id}) или пустой текст")
        reply = opts.get("reply")
        if reply is not None:
            parent = await client.get_messages(entity,ids=reply)
            if message(parent)["id"]!=reply:
                raise ValueError("Исходное сообщение для ответа не найдено")
        opts["sending"] = True
        sent = await client.send_message(entity,opts["text"],reply_to=reply,parse_mode=None,link_preview=False)
        items = [message(sent)]
    elif opts.get("id"):
        items = [message(await client.get_messages(entity,ids=opts["id"]))]
        if items[0]["id"]!=opts["id"]:
            raise ValueError("Сообщение с этим id не найдено")
    else:
        items = [message(m) async for m in client.iter_messages(entity,limit=opts["limit"],
                                                               search=opts.get("search"))]
        items.reverse()
    return dict(peer=peer_id,username=getattr(entity,"username",None),
                title=getattr(entity,"title",None) or getattr(entity,"first_name",None),messages=items)


def outcome(error, opts):
    """Return (exit code, text for stderr): was anything sent, and is a retry safe."""
    reason = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
    if opts.get("sending"):
        return 5, (f"Исход отправки неизвестен ({reason}). Сначала прочитай историю (read), "
                   "повторяй, только если сообщения там нет.")
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return 3, "Таймаут до отправки: ничего не отправлено. Проверь сеть и доступ, затем повтори."
    if isinstance(error, ValueError):
        return 2, f"{error}. Ничего не отправлено."
    return 1, f"Сбой до отправки ({reason}). Ничего не отправлено; повтор безопасен после устранения причины."


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="action",required=True)
    for action in ("post","read","send"):
        cmd = sub.add_parser(action)
        cmd.add_argument("target")
        if action=="read":
            cmd.add_argument("--limit",type=int,choices=range(1,51),default=10,metavar="1..50")
            group = cmd.add_mutually_exclusive_group()
            group.add_argument("--id",type=int)
            group.add_argument("--search")
        if action=="send":
            cmd.add_argument("--confirm",type=int,required=True,help="Signed peer ID returned by read")
            cmd.add_argument("--reply",type=int)
    a = p.parse_args(argv)
    if a.action=="post":
        match = re.fullmatch(r"https://t\.me/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})/([1-9]\d*)/?",a.target)
        if not match:
            p.error("Expected public post URL")
        a.target,a.id = match[1],int(match[2])
    elif not re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,31}|-?[1-9]\d*|me",a.target):
        p.error("Expected username or peer ID")
    if a.action=="send":
        a.text = sys.stdin.buffer.read().decode("utf-8-sig").rstrip("\r\n")
        if not a.text.strip() or len(a.text)>4096:
            p.error("Expected one message on stdin")
    return vars(a)


async def local(opts):
    try:
        from telethon import TelegramClient
    except ImportError:
        raise ValueError("Не установлен Telethon 1.x: локальная сессия недоступна. "
                         "Основной путь - scripts/project.py (серверный клиент)") from None
    missing = [n for n in ("TG_SESSION","TG_API_ID","TG_API_HASH") if not os.environ.get(n,"").strip()]
    if missing:
        raise ValueError("Не заданы переменные окружения: "+", ".join(missing))
    session = Path(os.environ["TG_SESSION"])
    if not session.is_file() or session.suffix!=".session":
        raise ValueError("TG_SESSION: нужен существующий файл .session")
    if not os.environ["TG_API_ID"].strip().isdigit():
        raise ValueError("TG_API_ID: нужно число")
    c = TelegramClient(str(session),int(os.environ["TG_API_ID"]),os.environ["TG_API_HASH"],
                       flood_sleep_threshold=0,request_retries=0)
    await c.connect()
    try:
        if not await c.is_user_authorized():
            raise ValueError("Сессия не авторизована")
        print(json.dumps(await perform(c,opts),ensure_ascii=False))
    finally:
        await c.disconnect()


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    opts = arguments(argv)
    try:
        asyncio.run(asyncio.wait_for(local(opts),TIMEOUT))
    except Exception as error:
        code, text = outcome(error, opts)
        print(text, file=sys.stderr)
        return code
    return 0


if __name__=="__main__":
    sys.exit(main())
