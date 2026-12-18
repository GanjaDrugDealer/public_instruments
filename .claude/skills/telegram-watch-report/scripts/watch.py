"""Read-only watch for one explicitly approved Telegram bot.

Exit codes: 0 - finished or summary printed; 1 - transient failure, safe to
restart (rate limit, network); 2 - permanent failure, do not restart (wrong
arguments, wrong target, foreign state directory, unauthorized session).
"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import time

INTERVAL = 30
MAX_BATCH = 100
EXIT_TRANSIENT = 1
EXIT_PERMANENT = 2
ISTANBUL = timezone(timedelta(hours=3))

CODE = r"(?:429|50[0234])"
ERROR = re.compile(
    r"(\bошиб(?:ка|ки|ку|кой|ке|ок|кам|ками|ках)\b|\bсбо(?:й|я|ю|ем|е|и|ев|ям|ями|ях)\b"
    r"|не удалось|не добав|не опублик|не смог|traceback|\berrors?\b|failed|fatal|exception"
    r"|timed? out|timeout|rate.limit|quota"
    # A bare number is not an error: the code needs a marker next to it.
    r"|\b(?:HTTP|код\w*|code|status|статус\w*)\W{0,3}" + CODE + r"\b"
    r"|\b" + CODE + r"\s+(?:too many|internal server|bad gateway|service unavailable|gateway time))",
    re.I)
NORMAL = re.compile(
    r"(без\s+(?:ошибок|сбоев)|(?:ошибок|сбоев)\s+нет|нет\s+(?:ошибок|сбоев)"
    r"|(?<![\d.,])0\s+(?:ошибок|сбоев|errors)\b|\b(?:ошибок|сбоев|errors)\s*[:=\-\u2013\u2014]?\s*0(?![\d.,]*\d)"
    r"|no errors|error-free)", re.I)
COMPLETE = re.compile(r"(опубликован|заверш[её]н|готово|успешно|completed|published)", re.I)


def classify(text):
    if ERROR.search(NORMAL.sub(" ", text)):
        return "error"
    if COMPLETE.search(text):
        return "completed"
    return "other"


SELF_TEST = [
    ("Ошибка публикации", "error"),
    ("Опубликовано без ошибок", "completed"),
    ("HTTP 429: quota", "error"),
    ("Новая заметка", "other"),
    ("Готово: 0 ошибок", "completed"),
    ("Ошибок: 0. Опубликовано", "completed"),
    ("Готово, ошибок - 0", "completed"),
    ("Done. Errors: 0, published", "completed"),
    ("Просмотров: 1500", "other"),
    ("Опубликовано 429 постов", "completed"),
    ("Очередь: 502 поста", "other"),
    ("Готово: 10 ошибок", "error"),
    ("Ошибок: 3", "error"),
    ("Ошибок: 0, но сбой сети при загрузке", "error"),
    ("Ошибка 429", "error"),
    ("Сервер вернул код 502", "error"),
    ("status: 503", "error"),
    ("429 Too Many Requests", "error"),
    ("Не удалось опубликовать пост", "error"),
    ("Error: connection reset", "error"),
    ("Traceback (most recent call last)", "error"),
]


class ReconnectRequired(Exception):
    pass


class Permanent(Exception):
    """Restarting will not help; the reason is safe to print."""


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def save(base, state):
    state["heartbeat_utc"] = utc()
    temp = base / "status.tmp"
    temp.write_text(json.dumps(state, ensure_ascii=True), encoding="utf-8")
    os.replace(temp, base / "status.json")


def istanbul(value):
    if not value:
        return "нет"
    return datetime.fromisoformat(value).astimezone(ISTANBUL).strftime("%d.%m.%Y %H:%M:%S") + " (Стамбул)"


def summary(state, now=None):
    now = now or datetime.now(timezone.utc)
    counts = state.get("counts", {})
    lines = [
        "Бот: %s" % state.get("target"),
        "Фаза: %s" % state.get("phase"),
        "Срок наблюдения: %s" % istanbul(state.get("end_utc")),
        "Запущен: %s" % istanbul(state.get("started_utc")),
        "Последнее успешное чтение: %s" % istanbul(state.get("last_success_utc")),
        "Последняя отметка сборщика: %s" % istanbul(state.get("heartbeat_utc")),
        "Опросов: %s, сбоев чтения: %s" % (state.get("polls", 0), state.get("read_failures", 0)),
        "Сигналы: error=%s, completed=%s, other=%s" % (
            counts.get("error", 0), counts.get("completed", 0), counts.get("other", 0)),
    ]
    if state.get("current_error"):
        lines.append("Текущий сбой: %s" % state["current_error"])
    if state.get("resume_after_utc"):
        lines.append("Пауза лимита до: %s" % istanbul(state["resume_after_utc"]))
    errors = [r for r in state.get("recent", []) if r.get("kind") == "error"]
    if errors:
        lines.append("Последние сигналы error (id, время): " + "; ".join(
            "%s, %s" % (r["id"], istanbul(r["utc"])) for r in errors[-10:]))
    # A stale heartbeat means the report says nothing about the bot itself.
    waiting = state.get("resume_after_utc") or state.get("heartbeat_utc")
    if state.get("phase") not in ("finished", "failed") and waiting:
        age = (now - datetime.fromisoformat(waiting)).total_seconds()
        if age > 3 * state.get("interval_seconds", INTERVAL) + 60:
            lines.append("ВНИМАНИЕ: отметка устарела на %d с - сборщик не пишет, данные неполные." % age)
    return "\n".join(lines)


async def monitor(bot, end, base, client_dir):
    deadline = end.timestamp()
    state_path = base / "status.json"
    state = None
    c = None
    try:
        if state_path.exists():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
                mismatch = state["target"] != bot or state["end_utc"] != end.isoformat()
            except (ValueError, KeyError, TypeError):
                state = None
                raise Permanent("status.json is unreadable; use a new private state directory")
            if mismatch:
                state = None  # do not overwrite a report of another watch
                raise Permanent("Use a new private state directory for each watch")
        else:
            state = dict(target=bot, end_utc=end.isoformat(), interval_seconds=INTERVAL, started_utc=utc(),
                         phase="starting", cursor=None, polls=0, read_failures=0, counts={}, recent=[], baseline=None)
        sys.path.insert(0, str(client_dir))
        try:
            from common import API_FILE, SESSION_FILE, client
            import telethon.errors as tl_errors
            from telethon.tl.types import User
        except ImportError as e:
            raise Permanent("adapter or Telethon import failed: %s" % e.name)
        FloodWaitError = tl_errors.FloodWaitError
        Unauthorized = getattr(tl_errors, "UnauthorizedError", ())
        c = client(SESSION_FILE.read_text(encoding="utf-8").strip(), json.loads(API_FILE.read_text(encoding="utf-8")),
                   receive_updates=False, flood_sleep=0)
        transient_failures = 0
        if time.time() >= deadline:
            state["phase"] = "finished"; save(base, state); return
        if state.get("phase") == "rate_limited" and state.get("resume_after_utc"):
            resume = datetime.fromisoformat(state["resume_after_utc"]).timestamp()
            await asyncio.sleep(max(0, min(resume, deadline) - time.time()))
            if time.time() >= deadline:
                state["phase"] = "finished"; save(base, state); return
        try:
            await asyncio.wait_for(c.connect(), timeout=15)
            try:
                peer = await asyncio.wait_for(c.get_entity(bot), timeout=15)
            except ValueError:
                raise Permanent("target not found")
            if not isinstance(peer, User) or not peer.bot or (peer.username or "").lower() != bot[1:]:
                raise Permanent("target verification failed")
            if state["cursor"] is None:
                rows = await asyncio.wait_for(c.get_messages(peer, limit=1), timeout=12)
                state["cursor"] = rows[0].id if rows else 0
                state["baseline"] = {"read": len(rows), "date_utc": rows[0].date.isoformat() if rows else None}
        except FloodWaitError as e:
            # The restarted process sleeps until resume_after_utc before it touches Telegram again.
            state["phase"] = "rate_limited"
            state["read_failures"] += 1
            state["current_error"] = "telegram_rate_limit"
            state["resume_after_utc"] = datetime.fromtimestamp(
                time.time() + max(INTERVAL, e.seconds + 1), timezone.utc).isoformat(timespec="seconds")
            save(base, state)
            raise SystemExit(EXIT_TRANSIENT)
        except Unauthorized:
            raise Permanent("session is not authorized")
        state["phase"] = "watching"
        save(base, state)
        while time.time() < deadline:
            delay = INTERVAL
            try:
                async def collect():
                    return [m async for m in c.iter_messages(peer, min_id=state["cursor"], reverse=True, limit=MAX_BATCH)]
                rows = await asyncio.wait_for(collect(), timeout=18)
                counts = Counter(state["counts"])
                for m in rows:
                    if m.id <= state["cursor"]: continue
                    state["cursor"] = m.id
                    if m.out or m.sender_id != peer.id or m.date.timestamp() >= deadline: continue
                    label = classify(m.raw_text or "")
                    counts[label] += 1
                    state["recent"].append(dict(id=m.id, utc=m.date.isoformat(), kind=label, seen_utc=utc()))
                state["counts"] = dict(counts)
                state["recent"] = state["recent"][-50:]
                transient_failures = 0
                state.pop("resume_after_utc", None)
                state["polls"] += 1
                state["phase"] = "watching"
                state["last_success_utc"] = utc()
                state.pop("current_error", None)
            except FloodWaitError as e:
                delay = max(INTERVAL, e.seconds + 1)
                state["phase"] = "rate_limited"
                state["read_failures"] += 1
                state["current_error"] = "telegram_rate_limit"
                state["resume_after_utc"] = datetime.fromtimestamp(time.time() + delay, timezone.utc).isoformat(timespec="seconds")
                transient_failures = 0
            # asyncio.TimeoutError is a separate class before Python 3.11.
            except (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError) as e:
                state["phase"] = "degraded"
                state["read_failures"] += 1
                state["current_error"] = type(e).__name__
                transient_failures += 1
                delay = 60
                if transient_failures >= 2:
                    state["reconnects"] = state.get("reconnects", 0) + 1
                    raise ReconnectRequired() from e
            save(base, state)
            await asyncio.sleep(min(delay, max(0, deadline - time.time())))
        state["phase"] = "finished"
        save(base, state)
    except ReconnectRequired:
        state["phase"] = "restarting"; state["current_error"] = "connection_retry"; save(base, state)
        raise SystemExit(EXIT_TRANSIENT)
    except Permanent as e:
        if state is not None:
            state["phase"] = "failed"; state["current_error"] = "permanent: %s" % e; save(base, state)
        print("permanent failure, do not restart: %s" % e, file=sys.stderr)
        raise SystemExit(EXIT_PERMANENT)
    except Exception as e:
        state["phase"] = "failed"; state["current_error"] = type(e).__name__; save(base, state)
        print("transient failure: %s" % type(e).__name__, file=sys.stderr)
        raise SystemExit(EXIT_TRANSIENT)
    finally:
        if c is not None:
            await c.disconnect()


def main():
    parser = argparse.ArgumentParser(
        description="Read-only watch for one explicitly approved Telegram bot",
        epilog="Exit codes: 0 finished; 1 transient failure, restart is safe; 2 permanent failure, do not restart.")
    parser.add_argument("--self-test", action="store_true", help="check the classifier offline and exit")
    parser.add_argument("--summary", metavar="STATUS_JSON",
                        help="print a short report with Istanbul time (UTC+3) from status.json; '-' reads stdin")
    parser.add_argument("--bot", help="one bot username, for example @approved_bot")
    parser.add_argument("--end-utc", help="end of the watch, ISO 8601 with offset; Istanbul time is written with +03:00")
    parser.add_argument("--state-dir", type=Path, help="private directory (mode 0700) for status.json")
    parser.add_argument("--client-dir", type=Path, help="directory of the approved Telethon adapter common.py")
    args = parser.parse_args()
    if args.self_test:
        bad = [(text, want, classify(text)) for text, want in SELF_TEST if classify(text) != want]
        for text, want, got in bad:
            print("FAIL %r: want %s, got %s" % (text, want, got), file=sys.stderr)
        if bad:
            raise SystemExit(1)
        print("classifier_self_test=pass cases=%d" % len(SELF_TEST))
        return
    if args.summary:
        try:
            raw = sys.stdin.buffer.read().decode("utf-8-sig") if args.summary == "-" else Path(args.summary).read_text(encoding="utf-8-sig")
            state = json.loads(raw)
            if not isinstance(state, dict):
                raise ValueError("not an object")
        except (OSError, ValueError) as e:
            parser.error("--summary: cannot read status.json: %s" % e)
        print(summary(state))
        return
    if not args.bot or not re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,31}", args.bot):
        parser.error("--bot must be one Telegram username")
    if not args.end_utc or not args.state_dir or not args.client_dir:
        parser.error("--end-utc, --state-dir, and --client-dir are required")
    try:
        end = datetime.fromisoformat(args.end_utc.replace("Z", "+00:00"))
    except ValueError:
        parser.error("--end-utc must be ISO 8601 with timezone")
    if end.tzinfo is None:
        parser.error("--end-utc must have a timezone, for example 2030-01-31T21:00:00+03:00 for Istanbul")
    end = end.astimezone(timezone.utc)
    if not args.state_dir.is_dir() or args.state_dir.is_symlink() or args.state_dir.stat().st_mode & 0o077:
        parser.error("--state-dir must be a private directory, mode 0700")
    if not (args.client_dir / "common.py").is_file():
        parser.error("--client-dir must be the approved server adapter directory")
    asyncio.run(monitor("@" + args.bot.lstrip("@").lower(), end, args.state_dir.resolve(), args.client_dir.resolve()))


if __name__ == "__main__":
    main()
