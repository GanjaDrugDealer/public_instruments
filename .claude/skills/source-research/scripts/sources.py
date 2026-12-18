"""Resumable research queue. JSON Lines input, private SQLite evidence store.

plan DB INPUT  - print jobs for INPUT rows (url, role, claim), cached flag, host pause and hint.
save DB INPUT  - validate every row of INPUT, then store them in one transaction.
Relative "evidence" paths are resolved against the folder of INPUT.
Exit code 0 - done, 2 - invalid input (nothing saved).
"""
import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from urllib.parse import urlsplit

IST = timezone(timedelta(hours=3))
ROUTES = ("direct", "chrome", "proxy-chrome", "clean-ip", "telegram-messages", "local")
FIELDS = ("access", "coverage", "verdict", "origin", "route")
VALUES = (("read","blocked","error","challenge","rate_limit"),("full","partial","none"),
          ("supports","contradicts","uncertain","unchecked"),("primary","secondary","unknown"), ROUTES)
PAUSE = ("challenge", "rate_limit")
STAMP = ("checked_at", "timezone")


class RowError(ValueError):
    def __init__(self, field, problem):
        super().__init__(f"поле {field}: {problem}")
        self.field = field


def key(row):
    for f in ("url", "role", "claim"):
        if not isinstance(row.get(f), str) or not row[f].strip():
            raise RowError(f, "нужна непустая строка")
    u = urlsplit(row["url"])
    if u.scheme not in ("http","https") or not u.hostname or u.username is not None:
        raise RowError("url", "нужен http(s) с хостом и без логина")
    if row["role"] not in ("article","answer","candidate"):
        raise RowError("role", "article, answer или candidate")
    return hashlib.sha256(json.dumps([row[f] for f in ("url","role","claim")]).encode()).hexdigest()


def check(row, base):
    """Validate a result row; return (key, host). Resolves relative evidence against base."""
    k = key(row)
    for field, values in zip(FIELDS, VALUES):
        if row.get(field) not in values:
            raise RowError(field, "одно из " + ", ".join(values))
    if row["access"]=="read":
        if row["coverage"]=="none":
            raise RowError("coverage", "при access=read не может быть none")
        for f in ("doc","final_url","excerpt","evidence"):
            if not row.get(f):
                raise RowError(f, "обязательно при access=read")
        path = Path(row["evidence"])
        if not path.is_absolute():
            path = base/path
        if not path.is_file():
            raise RowError("evidence", f"файл не найден: {path}")
        row["evidence"] = str(path.resolve())
    elif row["verdict"]!="unchecked" or row["coverage"]!="none":
        raise RowError("verdict" if row["verdict"]!="unchecked" else "coverage",
                       "без access=read ставь coverage=none и verdict=unchecked")
    if row["verdict"] in ("supports","contradicts") and not row.get("reason"):
        raise RowError("reason", "объясни субъект, действие, величину и период")
    return k, urlsplit(row["url"]).hostname


def same(stored, row):
    return {f:v for f,v in stored.items() if f not in STAMP} == {f:v for f,v in row.items() if f not in STAMP}


def save(db, rows, base):
    checked = []
    for n, row in rows:
        try:
            checked.append((check(row, base), row))
        except RowError as e:
            raise SystemExit(f"строка {n}, {e}")
    saved = skipped = 0
    now = datetime.now(IST).isoformat()
    with db:
        for (k, host), row in checked:
            last = db.execute("SELECT data FROM results WHERE id=? ORDER BY rowid DESC LIMIT 1",(k,)).fetchone()
            if last and same(json.loads(last[0]), row):
                skipped += 1
                continue
            row["checked_at"] = now
            row["timezone"] = "Europe/Istanbul"
            db.execute("INSERT INTO results VALUES(?, ?, ?)",(k,host,json.dumps(row,ensure_ascii=False)))
            saved += 1
    print(json.dumps(dict(rows=len(checked), saved=saved, already_saved=skipped)))


def plan(db, rows, fresh, days):
    jobs = {}
    urls = set()
    docs = set()
    for i, (n, row) in enumerate(rows,1):
        try:
            k = key(row)
        except RowError as e:
            raise SystemExit(f"строка {n}, {e}")
        urls.add(row["url"])
        if k not in jobs:
            last = db.execute("SELECT data FROM results WHERE id=? ORDER BY rowid DESC LIMIT 1",(k,)).fetchone()
            prev = json.loads(last[0]) if last else {}
            host = urlsplit(row["url"]).hostname
            job = dict(row, indexes=[], cached=False)
            if prev:
                job["previous"] = prev
                job["cached"] = (not fresh and prev["access"]=="read" and prev.get("content_verified") is True and
                                 Path(prev["evidence"]).is_file() and recent(prev,days))
                if job["cached"]:
                    docs.add(prev["doc"])
                if prev["access"] in PAUSE:
                    job["pause"] = prev["access"]
            for pos, (data,) in enumerate(db.execute("SELECT data FROM results WHERE host=? ORDER BY rowid DESC",(host,))):
                sample = json.loads(data)
                if pos==0 and sample["access"] in PAUSE:
                    job["pause"] = sample["access"]
                    job["pause_since"] = sample["checked_at"]
                if sample["access"]=="read" and sample.get("content_verified") is True and recent(sample,days):
                    job["hint"] = {f:sample.get(f) for f in ("route","wait_for","checked_at")}
                    job["hint"]["scheme"] = urlsplit(sample["final_url"]).scheme
                    break
            jobs[k]=job
        jobs[k]["indexes"].append(i)
    for job in jobs.values():
        print(json.dumps(job,ensure_ascii=False))
    print(json.dumps(dict(rows=len(rows),urls=len(urls),jobs=len(jobs),cached_docs=len(docs),
                          pending=sum(not j["cached"] for j in jobs.values()),
                          paused=sum("pause" in j and not j["cached"] for j in jobs.values()))),file=sys.stderr)


def recent(r, days):
    return datetime.now(IST)-datetime.fromisoformat(r["checked_at"]) < timedelta(days=days)


def read_rows(path):
    rows = []
    for n, s in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not s.strip():
            continue
        try:
            row = json.loads(s)
        except json.JSONDecodeError as e:
            raise SystemExit(f"строка {n}: неверный JSON ({e.msg})")
        if not isinstance(row, dict):
            raise SystemExit(f"строка {n}: нужен объект JSON")
        rows.append((n, row))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action",choices=("plan","save"))
    parser.add_argument("db")
    parser.add_argument("input",type=Path)
    parser.add_argument("--fresh",action="store_true")
    parser.add_argument("--days",type=int,default=14)
    args = parser.parse_args()
    if not args.input.is_file():
        parser.exit(2, f"Нет входного файла: {args.input}\n")
    try:
        rows = read_rows(args.input)
    except SystemExit as e:
        parser.exit(2, f"{args.input}: {e}\n")
    db = sqlite3.connect(args.db)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS results(id TEXT, host TEXT, data TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS item ON results(id)")
        db.execute("CREATE INDEX IF NOT EXISTS domain ON results(host)")
        db.commit()
        if args.action=="plan":
            plan(db,rows,args.fresh,args.days)
        else:
            save(db,rows,args.input.resolve().parent)
    except SystemExit as e:
        parser.exit(2, f"{args.input}: {e}\nНичего не сохранено. Исправь строку и повтори команду.\n"
                    if args.action=="save" else f"{args.input}: {e}\n")
    finally:
        db.close()


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf8")
    sys.stderr.reconfigure(encoding="utf8")
    main()
