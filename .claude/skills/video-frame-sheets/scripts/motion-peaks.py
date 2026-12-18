#!/usr/bin/env python3
"""Моменты всплесков движения в ролике — для выбора кадров под оценку эмоции.

Жест (рука к лицу, «ОК», палец вверх) или смена сцены даёт резкий скачок разницы
между соседними кадрами. Берём N самых сильных пиков, разнесённых во времени,
и сдвигаем каждый чуть вперёд — к моменту, когда жест уже зафиксирован.

Запуск: python -B -X utf8 <скилл>/scripts/motion-peaks.py <ролик> [N=5] [хвост_сек=5]
Печатает времена (сек) через пробел, по возрастанию, без повторов.
Хвост — служебная концовка, которую пропускаем; у коротких роликов он
уменьшается до четверти длины. Предупреждения — в stderr.
ffmpeg: $FFMPEG -> ./bin/ffmpeg(.exe) -> PATH.
"""
import os, re, shutil, subprocess, sys

FF = (os.environ.get("FFMPEG")
      or next((os.path.abspath(p) for p in ("bin/ffmpeg.exe", "bin/ffmpeg") if os.path.isfile(p)), None)
      or shutil.which("ffmpeg") or "ffmpeg")

FPS = 4          # частота анализа движения
GAP = 3.0        # желаемый разрыв между выбранными пиками, сек
SHIFT = 0.5      # сдвиг вперёд от начала движения к удержанию жеста, сек
MIN_GAP = 1.0 / FPS   # ближе этого кадры считаются дублем
TAIL_SHARE = 0.25     # хвост не больше этой доли длины ролика


def warn(msg):
    print(f"предупреждение: {msg}", file=sys.stderr, flush=True)


def scores(path):
    out = subprocess.run(
        [FF, "-v", "error", "-i", path, "-an", "-vf",
         f"fps={FPS},scale=160:-2,select='gte(scene,0)',metadata=print:file=-",
         "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    t, res = None, []
    for line in out.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
        m = re.search(r"scene_score=([\d.]+)", line)
        if m and t is not None:
            res.append((t, float(m.group(1))))
    return res


def far(t, picked, gap):
    return all(abs(t - p) >= gap for p in picked)


def pick_times(sc, n, tail):
    """Выбрать до n моментов: пики движения, затем равномерная добивка; без дублей."""
    length = sc[-1][0] + 1.0 / FPS
    eff_tail = min(tail, length * TAIL_SHARE)
    if eff_tail < tail:
        warn(f"ролик {length:.1f} с — хвост уменьшен с {tail:g} до {eff_tail:.2f} с")
    end = max(0.0, sc[-1][0] - eff_tail)
    lo = min(0.5, end * 0.1)
    gap = max(MIN_GAP, min(GAP, (end - lo) / max(1, n)))
    picked = []
    for t, _ in sorted((s for s in sc if lo < s[0] <= end), key=lambda x: -x[1]):
        t = min(t + SHIFT, end)
        if far(t, picked, gap):
            picked.append(t)
        if len(picked) == n:
            break
    # мало движения — добиваем равномерно, всё более мелкой сеткой
    parts = n + 1
    while len(picked) < n and parts <= 64 * (n + 1):
        for k in range(1, parts):
            t = lo + (end - lo) * k / parts
            if len(picked) < n and far(t, picked, max(MIN_GAP, gap / 2)):
                picked.append(t)
        parts *= 2
    times = []
    for t in sorted(picked):
        t = round(t, 2)
        if far(t, times, MIN_GAP):
            times.append(t)
    if len(times) < n:
        warn(f"ролик короткий — различных кадров {len(times)} из {n}")
    return times


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip(), file=sys.stdout if args else sys.stderr)
        return 0 if args else 2
    try:
        n = int(args[1]) if len(args) > 1 else 5
        tail = float(args[2]) if len(args) > 2 else 5.0
    except ValueError:
        print("N — целое, хвост — число секунд", file=sys.stderr)
        return 2
    if n < 1 or tail < 0:
        print("N должно быть ≥ 1, хвост ≥ 0", file=sys.stderr)
        return 2
    sc = scores(args[0])
    if not sc:
        print("нет данных о движении (ffmpeg не прочитал ролик)", file=sys.stderr)
        return 1
    print(" ".join(f"{t:.2f}" for t in pick_times(sc, n, tail)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
