# -*- coding: utf-8 -*-
"""Приёмка работы агента по диффу без git.

  python -X utf8 snapdiff.py snap <папка-проекта>          снимок до выдачи ТЗ
  python -X utf8 snapdiff.py diff <папка-проекта> [снимок]  дифф против снимка
                                                            (по умолчанию последний)

Снимки: Windows — %LOCALAPPDATA%\\agent-snapshots\\<проект>-<хеш пути>\\ГГГГ-ММ-ДД_ЧЧММСС,
        Mac — ~/Library/Caches/agent-snapshots/<проект>-<хеш пути>/ГГГГ-ММ-ДД_ЧЧММСС
Хеш берётся от полного пути, поэтому одноимённые проекты из разных папок не путаются.
Пропускает junction и симлинки, .git, .venv, node_modules, __pycache__,
secrets.json, .env, файлы больше 5 МБ: их изменения в диффе НЕ видны.
Коды выхода diff: 0 — изменений нет, 1 — есть, 2 — ошибка (нет снимка, неверные аргументы).
"""
import os
import sys
import shutil
import difflib
import hashlib
from datetime import datetime

SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__"}
SKIP_FILES = {"secrets.json", ".env"}
MAX_BYTES = 5 * 1024 * 1024


def root():
    return os.environ.get("SNAPDIFF_ROOT") or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/Library/Caches"),
        "agent-snapshots")


def project_dir(proj):
    """Папка снимков проекта: имя папки + хеш полного нормализованного пути."""
    full = os.path.normcase(os.path.realpath(os.path.abspath(proj)))
    key = hashlib.sha256(full.encode("utf-8")).hexdigest()[:12]
    return os.path.join(root(), "%s-%s" % (os.path.basename(full.rstrip("\\/")), key))


def fail(msg):
    sys.stderr.write("snapdiff: %s\n" % msg)
    sys.exit(2)


def is_link(p):
    return os.path.islink(p) or (hasattr(os.path, "isjunction") and os.path.isjunction(p))


def files(base):
    out = {}
    for cur, dirs, names in os.walk(base):
        dirs[:] = [d for d in dirs
                   if d not in SKIP_DIRS and not is_link(os.path.join(cur, d))]
        for n in names:
            p = os.path.join(cur, n)
            if n in SKIP_FILES or is_link(p) or os.path.getsize(p) > MAX_BYTES:
                continue
            out[os.path.relpath(p, base)] = p
    return out


def snap(proj):
    if not os.path.isdir(proj):
        fail("нет папки проекта: %s" % proj)
    dst = os.path.join(project_dir(proj), datetime.now().strftime("%Y-%m-%d_%H%M%S"))
    os.makedirs(dst, exist_ok=True)
    for rel, src in files(proj).items():
        t = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(t), exist_ok=True)
        shutil.copy2(src, t)
    print(dst)


def lines(p):
    with open(p, "rb") as f:
        b = f.read()
    if b"\0" in b:
        return None
    return b.decode("utf-8", errors="replace").replace("\r\n", "\n").splitlines(True)


def same_bytes(a, b):
    with open(a, "rb") as fa, open(b, "rb") as fb:
        return fa.read() == fb.read()


def diff(proj, snapdir=None):
    if not os.path.isdir(proj):
        fail("нет папки проекта: %s" % proj)
    if not snapdir:
        d = project_dir(proj)
        runs = sorted(os.listdir(d)) if os.path.isdir(d) else []
        if not runs:
            legacy = os.path.join(root(), os.path.basename(os.path.abspath(proj).rstrip("\\/")))
            hint = (" Старый снимок по имени папки (%s) не используется: он может быть"
                    " от одноимённого проекта из другого каталога." % legacy
                    if os.path.isdir(legacy) else "")
            fail("снимка для этого пути нет, сделай snap до выдачи ТЗ.%s" % hint)
        snapdir = os.path.join(d, runs[-1])
    elif not os.path.isdir(snapdir):
        fail("нет папки снимка: %s" % snapdir)
    old, new = files(snapdir), files(proj)
    changed = 0
    for rel in sorted(set(old) | set(new)):
        a, b = old.get(rel), new.get(rel)
        la = lines(a) if a else []
        lb = lines(b) if b else []
        if la is None or lb is None:
            tag = "+" if not a else "-" if not b else "~"
            if not a or not b or not same_bytes(a, b):
                print("%s %s (двоичный)" % (tag, rel)); changed += 1
            continue
        if la == lb and a and b:
            continue
        changed += 1
        tag = "+" if not a else "-" if not b else "~"
        print("%s %s" % (tag, rel))
        sys.stdout.writelines(difflib.unified_diff(
            la, lb, "до/" + rel, "после/" + rel))
        print()
    print("снимок: %s\nизменено файлов: %d" % (snapdir, changed))
    sys.exit(1 if changed else 0)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] in ("-h", "--help", "help"):
        print(__doc__)
        sys.exit(0)
    if len(args) < 2 or args[0] not in ("snap", "diff") or len(args) > 3 \
            or (args[0] == "snap" and len(args) != 2):
        sys.stderr.write(__doc__)
        sys.exit(2)
    (snap if args[0] == "snap" else diff)(*args[1:])
