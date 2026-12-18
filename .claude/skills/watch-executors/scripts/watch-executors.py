#!/usr/bin/env python3
"""Слежение архитектора за исполнителями: одна строка на событие.

  python -B -X utf8 watch-executors.py <папка проекта> [папка отчётов=docs/tasks/reports]
  (macOS: python3; -h, --help — эта справка)

События (stdout):
  СЛЕЖУ ЗА ИСПОЛНИТЕЛЯМИ: ...  — первая строка, слежение встало
  СДАЧА (до старта) <файл>     — отчёт уже лежит, а задача на доске не «принято»
  СДАЧА <файл>                 — новый или изменённый отчёт; выдаётся, когда размер и время
                                 записи не менялись один интервал (отчёт дописан)
  В РАБОТЕ "<файл>", "<файл>"  — изменился набор незакоммиченных файлов (только WATCH_WIP=1)
  КОММИТ <hash> <сообщение>    — новый коммит (только WATCH_WIP=1)
  ОШИБКА ...                   — неверный аргумент или переменная, код 2

Переменные окружения:
  WATCH_WIP=1         ещё «В РАБОТЕ» и «КОММИТ» (нужен git); по умолчанию только СДАЧА
  WATCH_INTERVAL=<с>  интервал опроса, число больше 0 (по умолчанию 10)
  WATCH_BOARD=<файл>  доска задач (по умолчанию docs/tasks/README.md)

Папки проекта и отчётов должны существовать: скрипт ничего не создаёт и не правит.
Сам не выходит: остановка — снаружи (таймаут монитора, Ctrl+C).
Только стандартная библиотека; Windows и macOS.
"""
import json
import math
import os
import subprocess
import sys
import time

REPORT_SUFFIX = "_report.md"
DEFAULT_REPORTS = "docs/tasks/reports"
DEFAULT_BOARD = "docs/tasks/README.md"


def out(*parts):
    print(*parts, flush=True)


def git(*args):
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=off", *args], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None
    return r.stdout if r.returncode == 0 else None


def snap(rep):
    """{путь: (mtime_ns, размер)} для файлов отчётов, кроме .gitkeep."""
    res = {}
    for root, _dirs, names in os.walk(rep):
        for n in names:
            if n == ".gitkeep":
                continue
            f = os.path.join(root, n).replace("\\", "/")
            try:
                st = os.stat(f)
            except OSError:
                continue
            res[f] = (st.st_mtime_ns, st.st_size)
    return res


def settled(cur, reported, pending):
    """Файлы, чьё состояние изменилось и затем продержалось один опрос без изменений.

    reported — состояние, о котором уже сообщено; pending — замеченное, но ещё не устоявшееся.
    Оба словаря обновляются на месте. Пустой файл не сдача: ждём, пока в него что-то запишут.
    """
    ready = []
    for f in sorted(cur):
        sig = cur[f]
        if reported.get(f) == sig:
            pending.pop(f, None)
        elif sig[1] > 0 and pending.get(f) == sig:
            ready.append(f)
            reported[f] = sig
            del pending[f]
        else:
            pending[f] = sig
    for f in list(reported):
        if f not in cur:
            del reported[f]
    for f in list(pending):
        if f not in cur:
            del pending[f]
    return ready


def wip_files(rep):
    """Незакоммиченные файлы проекта (кроме папки отчётов), отсортированные."""
    text = git("status", "--porcelain", "-z", "-uall") or ""
    pref = rep.replace("\\", "/").rstrip("/") + "/"
    files = set()
    parts = text.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        if entry[0] in "RC":                  # переименование: следующим полем идёт старый путь
            i += 1
        p = entry[3:]
        if not p.startswith(pref):
            files.add(p)
    return sorted(files)


def fmt_files(files):
    """Каждое имя в кавычках, через запятую: имя с пробелом не спутать с двумя файлами."""
    return ", ".join(json.dumps(f, ensure_ascii=False) for f in files)


def task_id(name):
    """ID задачи из имени отчёта <дата>_<ID>_report.md (регистр суффикса не важен) или None."""
    if not name.casefold().endswith(REPORT_SUFFIX) or "_" not in name[:-len(REPORT_SUFFIX)]:
        return None
    return name[:-len(REPORT_SUFFIX)].split("_", 1)[1] or None


def board_row(rows, tid):
    """Ячейки строки доски, у которой первая ячейка равна ID задачи, или None."""
    for r in rows:
        r = r.strip()
        if not r.startswith("|"):
            continue
        cells = [c.strip() for c in r.strip("|").split("|")]
        if cells and cells[0].strip("*`_ ") == tid:
            return cells
    return None


def is_accepted(cells):
    """Принята, если ячейка статуса начинается со слова «принято»; «не принято» — не принята."""
    for c in cells[1:]:
        words = c.strip("*`_ ").casefold().split()
        if words and words[0].strip(".,:;!") == "принято":
            return True
    return False


def submitted_before_start(rep, board):
    """Отчёты, сданные до запуска: задача есть на доске и ещё не принята."""
    if not os.path.isfile(board):
        return []
    with open(board, encoding="utf-8", errors="replace") as fh:
        rows = fh.read().splitlines()
    base = rep.replace("\\", "/").rstrip("/")
    res = []
    try:
        names = sorted(os.listdir(rep))
    except OSError:
        return res
    for name in names:
        tid = task_id(name)
        if tid is None or not os.path.isfile(os.path.join(rep, name)):
            continue
        cells = board_row(rows, tid)
        if cells is not None and not is_accepted(cells):
            res.append(f"{base}/{name}")
    return res


def fail(msg):
    out(f"ОШИБКА: {msg}")
    return 2


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help", "/?") for a in args):
        out(__doc__.strip())
        return 0
    bad = [a for a in args if a.startswith("-")]
    if bad:
        return fail(f"неизвестный параметр {bad[0]}; справка — --help")
    if not 1 <= len(args) <= 2:
        return fail("нужно: <папка проекта> [папка отчётов]; справка — --help")

    raw_iv = os.environ.get("WATCH_INTERVAL") or "10"
    try:
        iv = float(raw_iv.replace(",", "."))
    except ValueError:
        iv = math.nan
    if not math.isfinite(iv) or iv <= 0:
        return fail(f"WATCH_INTERVAL={raw_iv} — нужно число секунд больше 0")
    raw_wip = os.environ.get("WATCH_WIP") or "0"
    if raw_wip not in ("0", "1"):
        return fail(f"WATCH_WIP={raw_wip} — допустимо 1 или 0")

    try:
        os.chdir(args[0])
    except OSError:
        return fail(f"нет папки проекта {args[0]}")
    rep = args[1] if len(args) > 1 else DEFAULT_REPORTS
    if not os.path.isdir(rep):
        return fail(f"нет папки отчётов {rep} в проекте {os.getcwd()} — проверь аргумент "
                    f"или создай папку по договорённости о сдаче")
    raw_board = os.environ.get("WATCH_BOARD")
    board = raw_board or DEFAULT_BOARD
    if raw_board and not os.path.isfile(board):
        return fail(f"WATCH_BOARD={raw_board} — нет такого файла")

    want_wip = raw_wip == "1"
    isgit = want_wip and git("rev-parse", "--is-inside-work-tree") is not None
    head = (git("rev-parse", "HEAD") or "").strip() if isgit else ""
    reported = snap(rep)
    pending = {}
    pw = wip_files(rep) if isgit else []
    extra = " + рабочие файлы + коммиты" if isgit else (
        " (WATCH_WIP=1 пропущен: проект не под git)" if want_wip else "")
    out(f"СЛЕЖУ ЗА ИСПОЛНИТЕЛЯМИ: {os.path.basename(os.getcwd())} → отчёты в {rep}{extra}, "
        f"каждые {raw_iv} с")
    if pw:
        out(f"В РАБОТЕ (на старте) {fmt_files(pw)}")
    for f in submitted_before_start(rep, board):
        out(f"СДАЧА (до старта) {f}")

    while True:
        time.sleep(iv)
        if isgit:
            h = (git("rev-parse", "HEAD") or "").strip()
            if h and h != head:
                rng = f"{head}..{h}" if head else h
                log = git("log", "--format=КОММИТ %h %s", rng) or ""
                for line in log.splitlines()[:20]:
                    out(line)
                head = h
            w = wip_files(rep)
            if w != pw:
                out(f"В РАБОТЕ {fmt_files(w) if w else '— всё закоммичено'}")
                pw = w
        for f in settled(snap(rep), reported, pending):
            out(f"СДАЧА {f}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
