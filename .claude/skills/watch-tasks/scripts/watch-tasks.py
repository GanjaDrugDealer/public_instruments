#!/usr/bin/env python3
"""Слежение за задачами проекта: одна строка на событие.

  python -X utf8 watch-tasks.py <папка проекта> [путь ...]     пути относительно проекта

По умолчанию следит только за docs/tasks без папки отчётов: каждое событие — ход сессии.
  WATCH_MATCH=<рег. выражение> — сообщать только о файлах, чьё имя подходит (свой ID задачи: _CM, _T2 ...).
  WATCH_COMMITS=1              — ещё и коммиты.
  WATCH_INTERVAL=<сек>         — интервал опроса, число больше 0 (по умолчанию 10).
  WATCH_BOARD=<файл>           — доска задач (по умолчанию docs/tasks/README.md).

Строки вывода:
  СЛЕЖУ: ...                   — слежение запущено.
  ЗАДАЧА ЖДЁТ <файл>           — на старте: своя задача без отчёта и без статуса «принято» на доске.
  ПРЕДУПРЕЖДЕНИЕ: ...          — на старте: нет доски, хвост задач не проверен.
  НОВЫЙ ФАЙЛ / ИЗМЕНЁН / УДАЛЁН <файл>, КОММИТ <hash> <сообщение>.
  ОШИБКА: ...                  — неверный запуск, код возврата 2.

Доска — таблица Markdown: первая ячейка строки — ID задачи, статус — в столбце «Статус».
Принята только задача, чей статус начинается со слова «принято» («не принято» и «на доработке» — нет).
Задача — docs/tasks/<дата>_<ID>_<название>.md, отчёт — docs/tasks/reports/<дата>_<ID>_report.md.

Сам не выходит: остановка снаружи (TaskStop, Ctrl+C, таймаут монитора).
Только стандартная библиотека; Windows, macOS, Linux.
"""
import glob
import os
import re
import subprocess
import sys
import time

USAGE_ERROR = 2


def out(*parts):
    print(*parts, flush=True)


def git(*args):
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=off", *args], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None
    return r.stdout if r.returncode == 0 else None


def snap(paths, match):
    """{путь: (mtime_ns, размер)} — файлы под paths, кроме папок reports/, с фильтром WATCH_MATCH."""
    res = {}
    for p in paths:
        p = p.replace("\\", "/")
        if os.path.isfile(p):
            files = [p]
        elif os.path.isdir(p):
            files = []
            for root, _dirs, names in os.walk(p):
                for n in names:
                    files.append(os.path.join(root, n).replace("\\", "/"))
        else:
            continue
        for f in files:
            if "/reports/" in f:
                continue
            if match and not match.search(f):
                continue
            try:
                st = os.stat(f)
            except OSError:
                continue
            res[f] = (st.st_mtime_ns, st.st_size)
    return res


def norm_cell(text):
    """Ячейка доски без разметки Markdown, в нижнем регистре, с одиночными пробелами."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)    # [текст](ссылка) → текст
    text = re.sub(r"[*_`~]", "", text)
    return " ".join(text.split()).lower()


def parse_board(text):
    """{id задачи в нижнем регистре: статус}. Статус None — столбец «Статус» не найден."""
    statuses = {}
    col = None
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [norm_cell(c) for c in line.strip("|").split("|")]
        if not cells or not cells[0]:
            continue
        if all(re.fullmatch(r":?-+:?", c) for c in cells if c):   # разделитель |---|---|
            continue
        if "статус" in cells:                                      # заголовок таблицы
            col = cells.index("статус")
            continue
        if col is not None and col < len(cells):
            status = cells[col]
        else:   # заголовка нет: статусом считается ячейка, начинающаяся с известного слова
            status = next((c for c in cells[1:]
                           if re.match(r"(не принято|принято|на доработке|выдано|в работе|сдано)\b", c)),
                          None)
        statuses.setdefault(cells[0], status)
    return statuses


def is_accepted(status):
    """«принято», «принято 2026-01-15» — да; «не принято», «на доработке», пусто — нет."""
    return bool(status) and re.match(r"принято\b", status) is not None


def task_id(name):
    """ID из имени <дата>_<ID>_<название>.md; дата в начале необязательна."""
    parts = (name[:-3] if name.endswith(".md") else name).split("_")
    if len(parts) > 1 and re.fullmatch(r"[\d.\-]+", parts[0]):
        parts = parts[1:]
    return parts[0]


def pending_tasks(match, tasks_dir="docs/tasks"):
    """Выдано, пока слежение было выключено: своя задача без отчёта и без «принято» на доске."""
    board = os.environ.get("WATCH_BOARD") or f"{tasks_dir}/README.md"
    tasks = []
    for f in sorted(glob.glob(f"{glob.escape(tasks_dir)}/*.md")):
        f = f.replace("\\", "/")
        if f.rsplit("/", 1)[-1] == "README.md" or f == board.replace("\\", "/"):
            continue
        if match and not match.search(f):
            continue
        tasks.append(f)
    if not tasks:
        return
    if not os.path.isfile(board):
        out(f"ПРЕДУПРЕЖДЕНИЕ: нет доски {board} — задачи, выданные до запуска, не проверены")
        return
    with open(board, encoding="utf-8-sig", errors="replace") as fh:
        statuses = parse_board(fh.read())
    for f in tasks:
        tid = task_id(f.rsplit("/", 1)[-1])
        if glob.glob(f"{glob.escape(tasks_dir)}/reports/*_{glob.escape(tid)}_report.md"):
            continue
        if tid.lower() not in statuses:
            out(f"ЗАДАЧА ЖДЁТ {f} (на доске нет строки {tid} — уточни статус)")
        elif not is_accepted(statuses[tid.lower()]):
            out(f"ЗАДАЧА ЖДЁТ {f}")


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if any(a in ("-h", "--help", "/?") for a in argv):
        out(__doc__.strip())
        return 0
    bad = [a for a in argv if a.startswith("--")]
    if bad:
        out(f"ОШИБКА: неизвестный параметр {bad[0]}; справка — --help")
        return USAGE_ERROR
    if not argv:
        out("ОШИБКА: укажи папку проекта; справка — --help")
        return USAGE_ERROR
    try:
        os.chdir(argv[0])
    except OSError:
        out(f"ОШИБКА: нет папки {argv[0]}")
        return USAGE_ERROR
    paths = argv[1:] or ["docs/tasks"]

    raw_iv = os.environ.get("WATCH_INTERVAL") or "10"
    try:
        iv = float(raw_iv.replace(",", "."))
        if not 0 < iv < float("inf"):
            raise ValueError
    except ValueError:
        out(f"ОШИБКА: WATCH_INTERVAL={raw_iv} — нужно число секунд больше 0")
        return USAGE_ERROR
    raw_match = os.environ.get("WATCH_MATCH") or ""
    try:
        match = re.compile(raw_match) if raw_match else None
    except re.error as e:
        out(f"ОШИБКА: WATCH_MATCH={raw_match} — неверное регулярное выражение ({e})")
        return USAGE_ERROR

    isgit = os.environ.get("WATCH_COMMITS") == "1" and git("rev-parse", "--is-inside-work-tree") is not None
    head = (git("rev-parse", "HEAD") or "").strip() if isgit else ""
    prev = snap(paths, match)
    out(f"СЛЕЖУ: {os.path.basename(os.getcwd())} → {' '.join(paths)}"
        f"{f' (только {raw_match})' if raw_match else ''}{' + коммиты' if isgit else ''}, каждые {iv:g} с")
    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        out(f"ПРЕДУПРЕЖДЕНИЕ: пока нет {' '.join(missing)} — событие придёт, когда появится")
    pending_tasks(match)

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
        cur = snap(paths, match)
        if cur != prev:
            for f in sorted(cur):
                if f not in prev:
                    out(f"НОВЫЙ ФАЙЛ {f}")
                elif prev[f] != cur[f]:
                    out(f"ИЗМЕНЁН {f}")
            for f in sorted(prev):
                if f not in cur:
                    out(f"УДАЛЁН {f}")
            prev = cur


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as e:   # монитор читает stdout: причина должна попасть туда, а не в трассировку
        out(f"ОШИБКА: слежение остановлено — {type(e).__name__}: {e}")
        sys.exit(1)
