#!/usr/bin/env python3
"""Листы-сетки кадров для оценки эмоции: N кадров (по умолчанию 5) в моменты всплесков
движения (motion-peaks.py рядом); один ролик — одна строка, по 4 ролика на лист.
Слепая оценка: ролики получают номера clip-0001…; на листах и в консоли — только номера,
соответствие номер -> файл — в sheets/map.tsv (не открывать до конца оценки).

Запуск:
  python -B -X utf8 <скилл>/scripts/make-sheets.py "<папка или ролик>" [роликов_на_лист=4] [кадров=5]
                    [--tail 5] [--ffmpeg путь] [--out папка_вывода]

Без --out пишет в ТЕКУЩУЮ папку: кадры — ./data/frames, листы — ./out/sheets.
С --out — <папка>/frames и <папка>/sheets. Старые sheet_*.jpg в папке листов удаляются.
ffmpeg: --ffmpeg -> $FFMPEG -> bin/ffmpeg(.exe) в текущей папке -> PATH.
Только стандартная библиотека.
"""
import argparse
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

EXTS = {".mov", ".mp4", ".mkv", ".webm", ".m4v"}


def say(msg):
    print(msg, flush=True)


def find_ffmpeg(root, arg):
    if arg:
        return arg
    if os.environ.get("FFMPEG"):
        return os.environ["FFMPEG"]
    for name in ("ffmpeg.exe", "ffmpeg"):
        p = root / "bin" / name
        if p.is_file():
            return str(p)
    return shutil.which("ffmpeg")


def has_filter(ff, name):
    r = subprocess.run([ff, "-hide_banner", "-filters"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return any(len(l.split()) > 1 and l.split()[1] == name for l in r.stdout.splitlines())


def run_ff(ff, *args):
    r = subprocess.run([ff, "-v", "error", "-y", *map(str, args)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg завершился с ошибкой: {r.stderr.strip()[:500]}")


def png_width(path):
    """Ширина PNG из заголовка IHDR (без сторонних библиотек)."""
    with open(path, "rb") as fh:
        head = fh.read(24)
    return struct.unpack(">I", head[16:20])[0]


def scrub(text, f):
    """Убрать имя и путь ролика из сообщения — оценка остаётся слепой."""
    for s in sorted({str(f), str(f.resolve()), f.as_posix(), f.name, f.stem}, key=len, reverse=True):
        text = text.replace(s, "<ролик>")
    return text


FONTS = ("C:/Windows/Fonts/arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
         "/Library/Fonts/Arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")


def font_opt():
    """Явный шрифт: без него drawtext в части сборок ищет fontconfig и падает."""
    for f in FONTS:
        if os.path.isfile(f):
            return "fontfile='" + f.replace(":", "\\:") + "':"
    return ""


def label(ff, row, vid):
    """Подписать строку номером ролика; сборка без шрифтов — оставить без подписи."""
    num = vid.split("-")[-1]
    tmp = row.with_name(row.stem + "_l.png")
    try:
        run_ff(ff, "-i", row, "-vf", f"drawtext={font_opt()}text='{num}':x=8:y=8:fontsize=32:"
               "fontcolor=white:box=1:boxcolor=0x00000099:boxborderw=6", tmp)
    except RuntimeError:
        return False
    os.replace(tmp, row)
    return True


def make_sheet(ff, rows, dest):
    """Склеить строки вертикально; разной ширины — добить чёрным до самой широкой."""
    if len(rows) == 1:
        run_ff(ff, "-i", rows[0], "-q:v", 4, dest)
        return
    widths = [png_width(r) for r in rows]
    inputs = []
    for r in rows:
        inputs += ["-i", r]
    if len(set(widths)) == 1:
        graph = f"vstack={len(rows)}"
    else:
        w = max(widths)
        pads = ";".join(f"[{i}:v]pad={w}:ih:0:0[p{i}]" for i in range(len(rows)))
        graph = pads + ";" + "".join(f"[p{i}]" for i in range(len(rows))) + f"vstack={len(rows)}"
    run_ff(ff, *inputs, "-filter_complex", graph, "-q:v", 4, dest)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Листы кадров из роликов (по пикам движения)")
    ap.add_argument("src", help="папка с роликами (.mov .mp4 .mkv .webm .m4v) или один ролик")
    ap.add_argument("per", nargs="?", type=int, default=4, help="роликов на лист (4)")
    ap.add_argument("frames", nargs="?", type=int, default=5, help="кадров на ролик (5)")
    ap.add_argument("--ffmpeg", help="путь к ffmpeg (иначе $FFMPEG, bin/, PATH)")
    ap.add_argument("--tail", type=float, default=5.0,
                    help="служебная концовка, сек, пропускается (5; 0 — весь ролик)")
    ap.add_argument("--out", help="куда писать frames/ и sheets/ (без него — ./data/frames и ./out/sheets)")
    a = ap.parse_args()
    if a.per < 1 or a.frames < 1 or a.tail < 0:
        ap.error("роликов_на_лист и кадров ≥ 1, --tail ≥ 0")

    root = Path.cwd()
    ff = find_ffmpeg(root, a.ffmpeg)
    if not ff:
        say("ffmpeg не найден: положи в bin/, добавь в PATH, задай FFMPEG или --ffmpeg")
        return 1
    os.environ["FFMPEG"] = ff          # motion-peaks.py берёт ffmpeg отсюда
    here = Path(__file__).resolve().parent

    src = Path(a.src)
    if a.out:
        base = Path(a.out)
        fr, outd = base / "frames", base / "sheets"
    else:
        fr, outd = root / "data" / "frames", root / "out" / "sheets"
    if src.is_file():
        files = [src] if src.suffix.lower() in EXTS else []
    elif src.is_dir():
        files = sorted((p for p in src.iterdir() if p.is_file() and p.suffix.lower() in EXTS),
                       key=lambda p: p.name)
    else:
        files = []
    if not files:
        say(f"нет роликов ({', '.join(sorted(EXTS))}) в {src}")
        return 1
    fr.mkdir(parents=True, exist_ok=True)
    outd.mkdir(parents=True, exist_ok=True)
    if not a.out:
        say(f"вывод: кадры {fr}, листы {outd}")
    for old in [*outd.glob("sheet_*.jpg"), *fr.glob("clip-*.png"), *fr.glob("row_clip-*.png")]:
        old.unlink()                   # только свои файлы прошлых прогонов
    can_label = has_filter(ff, "drawtext")
    if not can_label:
        say("drawtext в этой сборке ffmpeg нет — номера на листах не подписываются, сверяйся по index.txt")

    index, mapping = [], []
    sheet, rows = 0, []
    for num, f in enumerate(files, 1):
        vid = f"clip-{num:04d}"
        mapping.append(f"{vid}\t{f.name}")
        pk = subprocess.run([sys.executable, "-B", "-X", "utf8", str(here / "motion-peaks.py"),
                             str(f), str(a.frames), str(a.tail)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            env={**os.environ, "PYTHONUTF8": "1"})
        times = pk.stdout.split()
        note = scrub(pk.stderr.strip(), f)
        if pk.returncode != 0 or not times:
            say(f"пропуск {vid}: {note[-300:] or 'нет пиков движения'}")
            continue
        if note:
            say(f"{vid}: {note[-300:]}")
        try:
            ins = []
            for i, t in enumerate(times, 1):
                png = fr / f"{vid}_{i}.png"
                run_ff(ff, "-ss", t, "-i", f, "-frames:v", 1, "-vf", "scale=-2:260", png)
                ins += ["-i", png]
            row = fr / f"row_{vid}.png"
            if len(times) == 1:
                shutil.copyfile(fr / f"{vid}_1.png", row)
            else:
                run_ff(ff, *ins, "-filter_complex", f"hstack={len(times)}", row)
        except RuntimeError as e:
            say(f"пропуск {vid}: {scrub(str(e), f)}")
            continue
        if can_label and not label(ff, row, vid):
            can_label = False
            say("drawtext не сработал (нет шрифта?) — дальше без подписей, сверяйся по index.txt")
        rows.append(row)
        index.append(f"лист {sheet + 1}, строка {len(rows)}: {vid}  [{' '.join(times)}]")
        if len(rows) == a.per:
            sheet += 1
            make_sheet(ff, rows, outd / f"sheet_{sheet}.jpg")
            rows = []
    if rows:                           # последний ролик пропущен — не потерять набранные строки
        sheet += 1
        make_sheet(ff, rows, outd / f"sheet_{sheet}.jpg")
    (outd / "index.txt").write_text("\n".join(index) + ("\n" if index else ""), encoding="utf-8")
    (outd / "map.tsv").write_text("clip\tfile\n" + "".join(m + "\n" for m in mapping), encoding="utf-8")
    say(f"готово: {sheet} лист(ов) в {outd}; номер -> файл в map.tsv (не открывать до конца оценки)")
    return 0 if sheet else 1


if __name__ == "__main__":
    sys.exit(main())
