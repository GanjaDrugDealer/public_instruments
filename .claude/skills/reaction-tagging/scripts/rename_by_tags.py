"""Переименовать ролики-реакции по утверждённой таблице тегов, с журналом отката.

План (по умолчанию ничего не меняет):
    python -B -X utf8 rename_by_tags.py --proposal out/<дата>_proposal.tsv --map out/sheets/map.tsv --dir "<папка роликов>"
Выполнить:   тот же вызов + --apply  (журнал отката: <proposal>_undo.tsv или --undo-log)
Откатить:    python -B -X utf8 rename_by_tags.py --undo out/<дата>_proposal_undo.tsv [--apply]

proposal.tsv — «номер<TAB>теги[<TAB>уверенность]»; номер как на листе (clip-0007 или 7),
теги через «_», «,» или пробел (SHOCK, LOL_NICE). Строки с уверенностью «?» или тегом
«?»/пустым не переименовываются.
map.tsv — «номер<TAB>файл» из video-frame-sheets (sheets/map.tsv); относительные пути — от --dir.
Строки, начинающиеся с «#», и строка заголовка без совпадающего номера пропускаются.
Новое имя: <имя>_<ТЕГ1>[_<ТЕГ2>]<расширение>. При любой ошибке плана ничего не меняется.
Коды выхода: 0 — успех, 1 — ошибка плана или переименования, 2 — неверные аргументы.
"""
import argparse
import os
import re
import sys
from pathlib import Path

TAG = re.compile(r"^[A-Za-z0-9-]+$")


def say(msg):
    print(msg, flush=True)


def read_tsv(path):
    rows = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        rows.append((n, [c.strip() for c in line.split("\t")]))
    return rows


def key(num):
    """clip-0007, 0007 и 7 — один номер."""
    m = re.fullmatch(r"(?:clip-?)?(\d+)", num.strip(), re.I)
    return str(int(m.group(1))) if m else num.strip()


def is_header(cells):
    return bool(cells) and not any(ch.isdigit() for ch in cells[0])


def build_plan(proposal, mapfile, folder):
    errors, skipped, plan = [], [], []
    files = {}
    for n, cells in read_tsv(mapfile):
        if len(cells) < 2 or not cells[1]:
            if not is_header(cells):
                errors.append(f"{mapfile}:{n}: нужно «номер<TAB>файл»")
            continue
        k = key(cells[0])
        if k in files:
            errors.append(f"{mapfile}:{n}: номер {cells[0]} повторяется")
        files[k] = cells[1]
    seen = set()
    for n, cells in read_tsv(proposal):
        k = key(cells[0])
        if k not in files and is_header(cells):
            continue
        if k in seen:
            errors.append(f"{proposal}:{n}: номер {cells[0]} повторяется")
            continue
        seen.add(k)
        raw = cells[1] if len(cells) > 1 else ""
        conf = cells[2] if len(cells) > 2 else "ok"
        if not raw or "?" in raw or conf == "?":
            skipped.append(f"номер {cells[0]}: проверьте (тег «{raw}», уверенность «{conf}»)")
            continue
        tags = [t for t in re.split(r"[_,\s]+", raw) if t]
        bad = [t for t in tags if not TAG.match(t)]
        if bad:
            errors.append(f"{proposal}:{n}: недопустимый тег {bad} (только латиница, цифры, «-»)")
            continue
        if k not in files:
            errors.append(f"{proposal}:{n}: номера {cells[0]} нет в {mapfile}")
            continue
        src = Path(files[k])
        if not src.is_absolute():
            if folder is None:
                errors.append(f"{mapfile}: путь «{src}» относительный — укажите --dir <папка роликов>")
                continue
            src = Path(folder) / src
        if not src.is_file():
            errors.append(f"номер {cells[0]}: файла нет: {src}")
            continue
        suffix = "_" + "_".join(tags)
        if src.stem.upper().endswith(suffix.upper()):
            skipped.append(f"номер {cells[0]}: уже подписан: {src.name}")
            continue
        plan.append((cells[0], src, src.with_name(src.stem + suffix + src.suffix)))
    check_targets(plan, errors)
    return plan, skipped, errors


def check_targets(plan, errors):
    sources = {os.path.normcase(str(s.resolve())) for _, s, _ in plan}
    targets = {}
    for num, src, dst in plan:
        t = os.path.normcase(str(dst.resolve())).lower()
        if t in targets:
            errors.append(f"коллизия: номера {targets[t]} и {num} дают одно имя {dst.name}")
        targets[t] = num
        if dst.exists() or t in {s.lower() for s in sources}:
            errors.append(f"номер {num}: имя уже занято: {dst}")


def run_moves(pairs, apply, log=None):
    """pairs — список (было, стало). С журналом пишет строку до каждого шага."""
    for old, new in pairs:
        say(f"{old}  ->  {new.name}")
    if not apply:
        say(f"пробный режим: {len(pairs)} переименований не выполнено; для выполнения добавьте --apply")
        return 0
    done = 0
    fh = open(log, "x", encoding="utf-8") if log else None
    try:
        if fh:
            fh.write("# стало\tбыло — откат: rename_by_tags.py --undo <этот файл> --apply\n")
        for old, new in pairs:
            if new.exists():
                say(f"ОСТАНОВ: {new} уже существует; выполнено {done} из {len(pairs)}")
                return 1
            os.rename(old, new)
            if fh:
                fh.write(f"{new}\t{old}\n")
                fh.flush()
            done += 1
    except OSError as e:
        say(f"ОСТАНОВ: {e.strerror or e} ({e.filename}); выполнено {done} из {len(pairs)}")
        return 1
    finally:
        if fh:
            fh.close()
    say(f"переименовано: {done}" + (f"; журнал отката: {log}" if log else ""))
    return 0


def undo(log, apply):
    pairs, errors = [], []
    for n, cells in read_tsv(log):
        if len(cells) < 2:
            errors.append(f"{log}:{n}: нужно «стало<TAB>было»")
            continue
        new, old = Path(cells[0]), Path(cells[1])
        if not new.is_file():
            errors.append(f"{log}:{n}: файла нет: {new}")
        elif old.exists():
            errors.append(f"{log}:{n}: исходное имя занято: {old}")
        pairs.append((new, old))
    if errors:
        say("откат не выполнен:\n" + "\n".join(errors))
        return 1
    return run_moves(list(reversed(pairs)), apply)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--proposal", help="утверждённая таблица номер<TAB>теги[<TAB>уверенность]")
    ap.add_argument("--map", help="map.tsv из video-frame-sheets: номер<TAB>файл")
    ap.add_argument("--dir", help="папка роликов для относительных путей в map.tsv")
    ap.add_argument("--undo-log", help="куда писать журнал отката (по умолчанию <proposal>_undo.tsv)")
    ap.add_argument("--undo", metavar="LOG", help="откатить по журналу")
    ap.add_argument("--apply", action="store_true", help="выполнить; без него — только план")
    a = ap.parse_args(argv)
    if a.undo:
        return undo(a.undo, a.apply)
    if not (a.proposal and a.map):
        ap.error("нужны --proposal и --map (или --undo LOG)")
    for p in (a.proposal, a.map):
        if not Path(p).is_file():
            say(f"нет файла: {p}")
            return 2
    plan, skipped, errors = build_plan(a.proposal, a.map, a.dir)
    for s in skipped:
        say("пропуск: " + s)
    if errors:
        say("план не принят, ничего не изменено:\n" + "\n".join(errors))
        return 1
    log = None
    if a.apply:
        prop = Path(a.proposal)
        log = Path(a.undo_log) if a.undo_log else prop.with_name(prop.stem + "_undo.tsv")
        if log.exists():
            say(f"журнал отката уже есть: {log} — укажите другой --undo-log")
            return 1
    return run_moves([(s, d) for _, s, d in plan], a.apply, log)


if __name__ == "__main__":
    sys.exit(main())
