import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time

INTERVAL = 30
MAX_BATCH = 100

ERROR = re.compile(r"(ошиб(?:ка|ки|ку|кой|ок)|сбой|не удалось|не добав|не опублик|не смог|traceback|failed|fatal|exception|timed? out|timeout|rate.limit|quota|(?:HTTP\s*)?(?:429|50[0234])\b)", re.I)
NORMAL = re.compile(r"(без ошибок|ошибок нет|нет ошибок|no errors|error-free)",re.I)
COMPLETE = re.compile(r"(опубликован|заверш[её]н|готово|успешно|completed|published)",re.I)
def classify(text):
    if ERROR.search(NORMAL.sub('',text)): return "error"
    if COMPLETE.search(text): return "completed"
    return "other"

class ReconnectRequired(Exception):
    pass

def utc(): return datetime.now(timezone.utc).isoformat(timespec="seconds")
def save(base, state):
    state["heartbeat_utc"] = utc()
    temp = base / "status.tmp"
    temp.write_text(json.dumps(state,ensure_ascii=True),encoding="utf-8")
    os.replace(temp, base / "status.json")

async def monitor(bot, end, base, client_dir):
    deadline = end.timestamp()
    sys.path.insert(0,str(client_dir))
    from common import API_FILE, SESSION_FILE, client
    from telethon.errors import FloodWaitError
    from telethon.tl.types import User
    state_path = base / "status.json"
    if state_path.exists():
        state=json.loads(state_path.read_text(encoding="utf-8"))
        if state["target"] != bot or state["end_utc"] != end.isoformat():
            raise RuntimeError("Use a new private state directory for each watch")
    else:
        state=dict(target=bot, end_utc=end.isoformat(), interval_seconds=INTERVAL, started_utc=utc(),
                   phase="starting", cursor=None, polls=0, read_failures=0, counts={}, recent=[], baseline=None)
    c=client(SESSION_FILE.read_text(encoding="utf-8").strip(),json.loads(API_FILE.read_text(encoding="utf-8")),receive_updates=False,flood_sleep=0)
    transient_failures = 0
    try:
        if time.time() >= deadline:
            state["phase"]="finished"; save(base,state); return
        if state.get("phase") == "rate_limited" and state.get("resume_after_utc"):
            resume = datetime.fromisoformat(state["resume_after_utc"]).timestamp()
            await asyncio.sleep(max(0, min(resume, deadline)-time.time()))
            if time.time() >= deadline:
                state["phase"]="finished"; save(base,state); return
        await asyncio.wait_for(c.connect(),timeout=15)
        peer=await asyncio.wait_for(c.get_entity(bot),timeout=15)
        if not isinstance(peer,User) or not peer.bot or (peer.username or "").lower()!=bot[1:]:
            raise RuntimeError("target verification failed")
        if state["cursor"] is None:
            rows=await asyncio.wait_for(c.get_messages(peer,limit=1),timeout=12)
            state["cursor"]=rows[0].id if rows else 0
            state["baseline"]={"read":len(rows),"date_utc":rows[0].date.isoformat() if rows else None}
        state["phase"]="watching"
        save(base,state)
        while time.time()<deadline:
            delay=INTERVAL
            try:
                async def collect():
                    return [m async for m in c.iter_messages(peer,min_id=state["cursor"],reverse=True,limit=MAX_BATCH)]
                rows=await asyncio.wait_for(collect(),timeout=18)
                counts=Counter(state["counts"])
                for m in rows:
                    if m.id<=state["cursor"]: continue
                    state["cursor"]=m.id
                    if m.out or m.sender_id!=peer.id or m.date.timestamp()>=deadline: continue
                    label=classify(m.raw_text or "")
                    counts[label]+=1
                    state["recent"].append(dict(id=m.id,utc=m.date.isoformat(),kind=label,seen_utc=utc()))
                state["counts"]=dict(counts)
                state["recent"]=state["recent"][-50:]
                transient_failures=0
                state.pop("resume_after_utc",None)
                state["polls"]+=1
                state["phase"]="watching"
                state["last_success_utc"]=utc()
                state.pop("current_error",None)
            except FloodWaitError as e:
                delay=max(INTERVAL,e.seconds+1)
                state["phase"]="rate_limited"
                state["read_failures"]+=1
                state["current_error"]="telegram_rate_limit"
                state["resume_after_utc"]=datetime.fromtimestamp(time.time()+delay,timezone.utc).isoformat(timespec="seconds")
                transient_failures=0
            except (TimeoutError,ConnectionError,OSError) as e:
                state["phase"]="degraded"
                state["read_failures"]+=1
                state["current_error"]=type(e).__name__
                transient_failures+=1
                delay=60
                if transient_failures >= 2:
                    state["reconnects"]=state.get("reconnects",0)+1
                    raise ReconnectRequired() from e
            save(base,state)
            await asyncio.sleep(min(delay,max(0, deadline-time.time())))
        state["phase"]="finished"
        save(base,state)
    except ReconnectRequired:
        state["phase"]="restarting"; state["current_error"]="connection_retry"; save(base,state)
        raise SystemExit(1)
    except Exception as e:
        state["phase"]="failed";state["current_error"]=type(e).__name__;save(base,state)
        raise SystemExit(1)
    finally:
        await c.disconnect()

def main():
    parser=argparse.ArgumentParser(description="Read-only watch for one explicitly approved Telegram bot")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--bot")
    parser.add_argument("--end-utc")
    parser.add_argument("--state-dir",type=Path)
    parser.add_argument("--client-dir",type=Path)
    args=parser.parse_args()
    if args.self_test:
        assert classify("Ошибка публикации")=="error"
        assert classify("Опубликовано без ошибок")=="completed"
        assert classify("HTTP 429: quota")=="error"
        assert classify("Новая заметка")=="other"
        print("classifier_self_test=pass")
        return
    if not args.bot or not re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,31}",args.bot):
        parser.error("--bot must be one Telegram username")
    if not args.end_utc or not args.state_dir or not args.client_dir:
        parser.error("--end-utc, --state-dir, and --client-dir are required")
    try:
        end = datetime.fromisoformat(args.end_utc.replace("Z","+00:00"))
    except ValueError:
        parser.error("--end-utc must be ISO 8601 with timezone")
    if end.tzinfo is None:
        parser.error("--end-utc must have a timezone")
    end = end.astimezone(timezone.utc)
    if not args.state_dir.is_dir() or args.state_dir.is_symlink() or args.state_dir.stat().st_mode & 0o077:
        parser.error("--state-dir must be a private directory, mode 0700")
    if not (args.client_dir / "common.py").is_file():
        parser.error("--client-dir must be the approved server adapter directory")
    asyncio.run(monitor("@"+args.bot.lstrip("@").lower(),end,args.state_dir.resolve(),args.client_dir.resolve()))

if __name__=="__main__":
    main()
