#!/usr/bin/env python3
"""Шаблонный монтаж вертикального ролика 1080x1920: реакция + исходник + рекламный баннер.

  python -B -X utf8 montage.py <ролик> --reaction <файл|папка> --banner <файл> [параметры]
  python -B -X utf8 montage.py <папка> --reaction <файл|папка> --banner <файл> [параметры]

Один ролик: код 0 ok, 1 error, 2 failed_check, 3 rejected_too_long.
Папка: код 0, если собраны все ролики; 4, если хотя бы один не собран; 1, если роликов нет.
Результат: <out-dir>/<имя>_montage.mp4, для папки ещё <out-dir>/status.csv.
Нужны ffmpeg и ffprobe в PATH или в --ffmpeg-dir.
"""
import argparse
import csv
import json
import math
import random
import re
import shutil
import subprocess
import sys
import zlib
from pathlib import Path

W, H = 1080, 1920
TOP_H = 480                 # vertical: полоса реакции сверху
UI_BOTTOM = 300             # нижние px закрывает интерфейс площадки
MIN_REACT_H = 160           # horizontal: минимальная высота зоны реакции
HOR_MIN = 0.9               # auto: ширина/высота исходника от этого значения -> horizontal
FADE = 0.03                 # затухание звука на стыках, с
LUFS_TARGET, LUFS_TOL, TP_MAX = -14.0, 2.0, -1.0
AF = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
LIMITER = "aresample=192000,alimiter=limit=0.631:attack=5:release=50:level=0:latency=1,aresample=48000"
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
FIELDS = ["source", "status", "reason", "reaction", "output", "layout", "ad_mode", "ad_at", "length",
          "lufs", "true_peak"]
EXIT = {"ok": 0, "error": 1, "failed_check": 2, "rejected_too_long": 3}


class Stop(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status, self.reason = status, reason


def even(x):
    return int(x) // 2 * 2


def plan_layout(sw, sh, layout="auto"):
    """Геометрия кадра. vertical: реакция 1080x480 сверху, исходник 1080x1440 снизу (cover).
    horizontal: исходник по ширине без обрезки по центру, реакция в свободной зоне над ним."""
    if layout == "auto":
        layout = "horizontal" if sw / sh >= HOR_MIN else "vertical"
    if layout == "vertical":
        return {"layout": layout, "src_y": TOP_H, "src_h": H - TOP_H, "react_h": TOP_H}
    if layout != "horizontal":
        raise Stop("error", f"раскладка {layout}: нужно vertical, horizontal или auto")
    src_h = even(sh * W / sw)
    src_y = even((H - src_h) / 2)
    if src_y < MIN_REACT_H:
        raise Stop("error", f"исходник {sw}x{sh} не оставляет места под реакцию — возьми --layout vertical")
    return {"layout": layout, "src_y": src_y, "src_h": src_h, "react_h": src_y}


def plan_ad(win, peak, lead, ad_len):
    """Когда показывать баннер. peak — секунды от начала окна или None.
    Возврат: (режим, начало, конец, пауза) во времени результата."""
    if peak is None:
        at = round(max(0.0, win / 2 - ad_len / 2), 2)
        return "middle", at, min(at + ad_len, win), 0.0
    if not 0 <= peak <= win:
        raise Stop("error", f"пик {peak:.2f} с вне окна 0–{win:.2f} с")
    at = round(max(0.3, peak - lead), 2)
    if at > win - 0.1:
        raise Stop("error", "реклама попадает на самый конец окна — сдвинь пик или окно")
    return "pre_peak_pause", at, at + ad_len, ad_len


def plan_banner(geo, lw, lh, at_seed, jitter=True):
    """Размер, наклон и центр баннера. Зерно даёт одинаковый результат при пересборке."""
    rng = random.Random(at_seed)
    ang, sc, dx, dy = 0.0, 0.86, 0.0, 0.0
    if jitter:
        ang = rng.uniform(1.5, 4.0) * rng.choice((-1, 1))
        sc = rng.uniform(0.80, 0.92)
        dx, dy = rng.uniform(-1, 1), rng.uniform(-1, 1)
    rad = math.radians(ang)
    ca, sa = math.cos(abs(rad)), math.sin(abs(rad))

    def box(bw):
        bw = even(bw)
        bh = max(2, even(bw * lh / lw))
        return bw, bh, bw * ca + bh * sa, bw * sa + bh * ca

    bw, bh, rw, rh = box(W * sc)
    if geo["layout"] == "horizontal":
        zone_y = geo["src_y"] + geo["src_h"]
        room = H - UI_BOTTOM - zone_y
        if rh > room >= 140:
            bw, bh, rw, rh = box(bw * room / rh * 0.98)
        if rh <= room:
            cy = zone_y + (dy + 1) / 2 * min(60, room - rh) + rh / 2
        else:                                   # под игрой места нет — по центру игры
            cy = geo["src_y"] + geo["src_h"] / 2
    else:
        cy = geo["src_y"] + geo["src_h"] / 2 + dy * 60
        cy = min(cy, H - UI_BOTTOM - rh / 2)
    cx = W / 2 + dx * max(0.0, (W - rw) / 2) * 0.8
    return {"w": bw, "h": bh, "rad": rad, "angle": ang, "scale": bw / W, "cx": cx, "cy": cy}


def cover(w, h, fy=0.5):
    return (f"scale={w}:{h}:force_original_aspect_ratio=increase,"
            f"crop={w}:{h}:(iw-{w})/2:(ih-{h})*{fy},setsar=1")


def freeze(label, out, at, pause):
    """Стоп-кадр в момент at на pause секунд."""
    if pause <= 0:
        return f"[{label}]null[{out}];"
    return (f"[{label}]split[{label}a][{label}b];"
            f"[{label}a]trim=0:{at:.3f},setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={pause:.3f}[{label}c];"
            f"[{label}b]trim=start={at:.3f},setpts=PTS-STARTPTS[{label}d];"
            f"[{label}c][{label}d]concat=n=2:v=1:a=0[{out}];")


def video_graph(geo, ban, at, end, pause, face_y):
    if geo["layout"] == "horizontal":
        g = (f"[0:v]fps=30,split[bgs][fgs];[bgs]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,"
             f"crop={W // 4}:{H // 4},boxblur=10:2,colorchannelmixer=rr=0.75:gg=0.75:bb=0.75,scale={W}:{H},setsar=1[bg];"
             f"[fgs]scale={W}:{geo['src_h']},setsar=1[fg];[bg][fg]overlay=0:{geo['src_y']}[s0];")
        g += freeze("s0", "src", at, pause)
        g += f"[1:v]fps=30,{cover(W, geo['react_h'], face_y)}[r0];" + freeze("r0", "r", at, pause)
        g += "[src][r]overlay=0:0[base];"
    else:
        g = f"[0:v]fps=30,{cover(W, geo['src_h'])}[s0];" + freeze("s0", "src", at, pause)
        g += f"[1:v]fps=30,{cover(W, geo['react_h'], face_y)}[r0];" + freeze("r0", "r", at, pause)
        g += "[r][src]vstack[base];"
    rot = ""
    if ban["rad"]:
        a = f"{ban['rad']:.6f}"
        rot = f",rotate=a={a}:ow=rotw({a}):oh=roth({a}):c=none"
    g += (f"[2:v]fps=30,trim=0:{end - at:.3f},setpts=PTS-STARTPTS,scale={ban['w']}:{ban['h']},setsar=1,format=rgba{rot},"
          f"setpts=PTS-STARTPTS+{at:.3f}/TB[logo];"
          f"[base][logo]overlay=x={ban['cx']:.1f}-w/2:y={ban['cy']:.1f}-h/2:"
          f"enable='between(t,{at:.3f},{end:.3f})':eof_action=pass[v];")
    return g


def audio_graph(src_audio, banner_audio, at, end, pause):
    """Звук исходника сохраняется; на паузе молчит. Звук баннера — один раз, пока баннер на экране."""
    if pause > 0:
        g = (f"[{src_audio}]{AF},asplit[aa][ab];"
             f"[aa]atrim=0:{at:.3f},asetpts=PTS-STARTPTS,afade=t=out:st={max(0.0, at - FADE):.3f}:d={FADE},"
             f"apad=pad_dur={pause:.3f}[aa2];"
             f"[ab]atrim=start={at:.3f},asetpts=PTS-STARTPTS,afade=t=in:d={FADE}[ab2];"
             f"[aa2][ab2]concat=n=2:v=0:a=1[srca];")
    else:
        g = f"[{src_audio}]{AF}[srca];"
    if not banner_audio:
        return g + "[srca]anull[mix];"
    bl = end - at
    ms = round(at * 1000)
    return g + (f"[2:a]{AF},atrim=0:{bl:.3f},asetpts=PTS-STARTPTS,afade=t=in:d={FADE},"
                f"afade=t=out:st={max(0.0, bl - FADE):.3f}:d={FADE},adelay={ms}|{ms}[la];"
                f"[srca][la]amix=inputs=2:duration=first:normalize=0[mix];")


class Tools:
    def __init__(self, ffmpeg_dir, timeout):
        ext = ".exe" if sys.platform == "win32" else ""
        if ffmpeg_dir:
            self.ff, self.fp = str(Path(ffmpeg_dir) / f"ffmpeg{ext}"), str(Path(ffmpeg_dir) / f"ffprobe{ext}")
            missing = [p for p in (self.ff, self.fp) if not Path(p).is_file()]
        else:
            self.ff, self.fp = shutil.which("ffmpeg"), shutil.which("ffprobe")
            missing = [n for n, p in (("ffmpeg", self.ff), ("ffprobe", self.fp)) if not p]
        if missing:
            raise Stop("error", "не найдены: " + ", ".join(missing))
        self.timeout = timeout

    def run(self, cmd, timeout=None):
        timeout = timeout or self.timeout
        try:
            return subprocess.run([str(c) for c in cmd], capture_output=True, encoding="utf-8", errors="replace",
                                  stdin=subprocess.DEVNULL, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Stop("error", f"{Path(str(cmd[0])).stem} не уложился в {timeout} с") from None

    def probe(self, path):
        r = self.run([self.fp, "-v", "error", "-show_entries",
                      "format=duration:stream=codec_type,width,height:stream_side_data=rotation",
                      "-of", "json", path], 120)
        try:
            data = json.loads(r.stdout or "{}")
        except json.JSONDecodeError:
            data = {}
        info = {"duration": None, "width": 0, "height": 0, "audio": 0}
        try:
            info["duration"] = float(data.get("format", {}).get("duration"))
        except (TypeError, ValueError):
            pass
        for s in data.get("streams", []):
            if s.get("codec_type") == "audio":
                info["audio"] += 1
            elif s.get("codec_type") == "video" and not info["width"]:
                w, h = int(s.get("width") or 0), int(s.get("height") or 0)
                rot = next((sd.get("rotation") for sd in s.get("side_data_list", []) if "rotation" in sd), 0)
                if abs(int(float(rot or 0))) % 180 == 90:
                    w, h = h, w
                info["width"], info["height"] = w, h
        return info

    def loudness(self, path):
        txt = self.run([self.ff, "-hide_banner", "-nostats", "-i", path, "-af", "ebur128=peak=true",
                        "-f", "null", "-"]).stderr
        i = t = None
        if "Integrated loudness:" in txt:
            tail = txt[txt.rindex("Integrated loudness:"):]
            m = re.search(r"^\s*I:\s*(-?[\d.]+)", tail, re.M)
            i = float(m.group(1)) if m else None
            if "True peak:" in tail:
                m = re.search(r"^\s*Peak:\s*(-?[\d.]+)", tail[tail.index("True peak:"):], re.M)
                t = float(m.group(1)) if m else None
        return i, t

    def stream_end(self, path, sel):
        out = self.run([self.fp, "-v", "error", "-select_streams", sel, "-show_entries",
                        "packet=pts_time,duration_time", "-of", "csv=p=0", path], 300).stdout
        end = 0.0
        for line in out.splitlines():
            a = line.split(",")
            try:
                end = max(end, float(a[0]) + float(a[1]))
            except (ValueError, IndexError):
                pass
        return end


def pick_reaction(tools, reaction, need, start, tail, seed):
    reaction = Path(reaction)
    if reaction.is_file():
        files = [reaction]
    elif reaction.is_dir():
        files = sorted(p for p in reaction.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT)
    else:
        raise Stop("error", f"нет реакции: {reaction}")
    fit, best = [], 0.0
    for f in files:
        have = (tools.probe(f)["duration"] or 0.0) - tail - start
        best = max(best, have)
        if have >= need:
            fit.append(f)
    if not fit:
        raise Stop("rejected_too_long", f"реакции хватает на {best:.1f} с, нужно {need:.1f} с")
    return random.Random(seed).choice(fit)


def build(tools, src, a, row):
    src, banner, out_dir = Path(src), Path(a.banner), Path(a.out_dir)
    if not src.is_file():
        raise Stop("error", f"нет ролика: {src}")
    if not banner.is_file():
        raise Stop("error", f"нет баннера: {banner}")
    si, bi = tools.probe(src), tools.probe(banner)
    if not si["width"] or not si["duration"]:
        raise Stop("error", "ffprobe не нашёл видео в ролике")
    if not bi["width"]:
        raise Stop("error", "ffprobe не нашёл изображение в баннере")
    still = banner.suffix.lower() in IMAGE_EXT
    ad_len = a.ad_len or (3.5 if still or not bi["duration"] else bi["duration"])
    if not still and bi["duration"]:
        ad_len = min(ad_len, bi["duration"])
    src_in = a.src_in
    src_out = min(a.src_out if a.src_out is not None else si["duration"], si["duration"])
    win = round(src_out - src_in, 3)
    if win <= 0.5:
        raise Stop("error", f"пустое окно исходника {src_in}–{src_out}")
    geo = plan_layout(si["width"], si["height"], a.layout)
    row["layout"] = geo["layout"]
    mode, at, end, pause = plan_ad(win, None if a.peak is None else a.peak - src_in, a.ad_lead, ad_len)
    out_len = round(win + pause, 3)
    row.update(ad_mode=mode, ad_at=f"{at:.2f}", length=f"{out_len:.3f}")
    seed = a.seed if a.seed is not None else zlib.crc32(src.name.encode("utf-8"))
    react = pick_reaction(tools, a.reaction, win, a.react_start, a.react_tail, seed)
    row["reaction"] = react.name
    ban = plan_banner(geo, bi["width"], bi["height"], seed, not a.no_jitter)
    print(f"Окно {src_in}–{src_out:.2f} ({win} с) | {geo['layout']} | реклама {mode} на {at:.2f} с | "
          f"реакция {react.name} | баннер наклон {ban['angle']:.1f}°, масштаб {ban['scale']:.2f} | итог {out_len} с",
          flush=True)

    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{src.stem}_montage.mp4"
    part = out_dir / f"{src.stem}_montage.part.mp4"
    if out.resolve() == src.resolve():
        raise Stop("error", "результат совпал бы с исходником")
    inputs = ["-ss", f"{src_in}", "-t", f"{win}", "-i", src,
              "-ss", f"{a.react_start}", "-t", f"{win + 0.5:.3f}", "-i", react,
              *(["-loop", "1", "-framerate", "30", "-t", f"{ad_len:.3f}"] if still else []), "-i", banner,
              "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    agraph = audio_graph("0:a" if si["audio"] else "3:a", bi["audio"] and not still, at, end, pause)
    pad = f"apad=whole_dur={out_len:.3f}"
    target = f"I={LUFS_TARGET}:TP={TP_MAX - 0.5}:LRA=11"

    # Проход 1: только звук, измерение громкости всей смеси
    r = tools.run([tools.ff, "-hide_banner", "-nostats", "-y", *inputs, "-filter_complex",
                   f"{agraph}[mix]{pad},loudnorm={target}:print_format=json[a]", "-map", "[a]",
                   "-t", f"{out_len}", "-f", "null", "-"])
    if r.returncode != 0:
        raise Stop("error", "ffmpeg не собрал звук: " + r.stderr.strip()[-300:])
    blocks = re.findall(r"\{[^{}]*\}", r.stderr)
    try:
        m = json.loads(blocks[-1])
        float(m["input_i"])
        norm = (f"loudnorm={target}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
                f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:"
                f"offset={m['target_offset']}:linear=true,{LIMITER}")
        if float(m["input_i"]) < -60:
            norm = "anull"
    except (IndexError, KeyError, ValueError):
        norm = "anull"                           # тишина или измерение не удалось — проверка ниже это покажет

    # Проход 2: сборка
    graph = video_graph(geo, ban, at, end, pause, a.face_y) + f"{agraph}[mix]{pad},{norm}[a]"
    r = tools.run([tools.ff, "-v", "error", "-y", *inputs, "-filter_complex", graph,
                   "-map", "[v]", "-map", "[a]", "-t", f"{out_len}",
                   "-c:v", "libx264", "-preset", a.preset, "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30",
                   "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                   "-movflags", "+faststart", "-map_metadata", "-1", part])
    if r.returncode != 0:
        part.unlink(missing_ok=True)
        raise Stop("error", "ffmpeg не собрал ролик: " + r.stderr.strip()[-300:])
    part.replace(out)                            # прежний результат заменяется только готовым файлом
    row["output"] = str(out)

    # Проверки
    bad = []
    oi = tools.probe(out)
    vd, ad = tools.stream_end(out, "v:0"), tools.stream_end(out, "a:0")
    if abs(vd - out_len) > 0.2 or abs(ad - out_len) > 0.2:
        bad.append(f"длина видео {vd:.2f} / звука {ad:.2f} при ожидаемой {out_len:.2f}")
    if (oi["width"], oi["height"]) != (W, H):
        bad.append(f"кадр {oi['width']}x{oi['height']}")
    if oi["audio"] != 1:
        bad.append(f"звуковых дорожек {oi['audio']}")
    fz = re.findall(r"freeze_(start|end): ([0-9.]+)", tools.run(
        [tools.ff, "-hide_banner", "-nostats", "-i", out, "-vf",
         f"crop={W}:{geo['react_h']}:0:0,freezedetect=n=0.001:d=1", "-an", "-f", "null", "-"]).stderr)
    starts = [float(v) for k, v in fz if k == "start"]
    ends = [float(v) for k, v in fz if k == "end"]
    for i, fs in enumerate(starts):
        fe = ends[i] if i < len(ends) else out_len
        if pause > 0 and fs >= at - 0.15 and fe <= end + 0.15:
            continue                             # стоп-кадр на рекламе — норма
        bad.append(f"реакция замирает на {fs:.2f}–{fe:.2f} с")
    lufs, peak = tools.loudness(out)
    row["lufs"] = "" if lufs is None else f"{lufs:.1f}"
    row["true_peak"] = "" if peak is None else f"{peak:.1f}"
    if lufs is None or abs(lufs - LUFS_TARGET) > LUFS_TOL:
        bad.append(f"громкость {row['lufs'] or 'не измерена'} LUFS вне {LUFS_TARGET:.0f}±{LUFS_TOL:.0f}")
    if peak is not None and peak > TP_MAX:
        bad.append(f"true peak {peak:.1f} dBTP выше {TP_MAX:.0f}")
    if bad:
        raise Stop("failed_check", ", ".join(bad))


def build_one(tools, src, a):
    row = dict.fromkeys(FIELDS, "")
    row.update(source=Path(src).name, status="ok")
    try:
        build(tools, src, a, row)
    except Stop as e:
        row.update(status=e.status, reason=e.reason)
    except Exception as e:                       # итоговая строка нужна вызывающему при любом сбое
        row.update(status="error", reason=f"сбой скрипта: {type(e).__name__}: {e}")
    print(f"РЕЗУЛЬТАТ: {row['status']}" + (f" — {row['reason']}" if row["reason"] else "")
          + " | " + " ".join(f"{k}={row[k]}" for k in FIELDS[5:]), flush=True)
    return row


def write_status(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, FIELDS, delimiter=";")
        w.writeheader()
        w.writerows(rows)


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("source", help="ролик или папка с роликами")
    p.add_argument("--reaction", required=True, help="файл реакции или папка: берётся подходящая по длине")
    p.add_argument("--banner", required=True, help="свой баннер: видео (со звуком или без) или картинка")
    p.add_argument("--out-dir", default="output", help="куда писать результат (по умолчанию ./output)")
    p.add_argument("--layout", default="auto", choices=("auto", "vertical", "horizontal"))
    p.add_argument("--src-in", type=float, default=0.0, help="начало окна исходника, с")
    p.add_argument("--src-out", type=float, help="конец окна исходника, с (по умолчанию конец ролика)")
    p.add_argument("--peak", type=float, help="пик исходника, с от начала файла: реклама перед ним с паузой")
    p.add_argument("--ad-lead", type=float, default=2.0, help="за сколько секунд до пика реклама")
    p.add_argument("--ad-len", type=float, help="длина показа баннера, с (видео — длина файла, картинка — 3,5)")
    p.add_argument("--react-start", type=float, default=0.0, help="с какой секунды брать реакцию")
    p.add_argument("--react-tail", type=float, default=0.0, help="сколько секунд конца реакции не брать")
    p.add_argument("--face-y", type=float, default=0.3, help="где лицо в кадре реакции: 0 верх, 1 низ")
    p.add_argument("--seed", type=int, help="зерно наклона и сдвига баннера (по умолчанию от имени ролика)")
    p.add_argument("--no-jitter", action="store_true", help="баннер ровно по центру зоны")
    p.add_argument("--preset", default="medium", help="пресет libx264")
    p.add_argument("--timeout", type=int, default=900, help="срок одного вызова ffmpeg, с")
    p.add_argument("--ffmpeg-dir", help="папка с ffmpeg и ffprobe (по умолчанию PATH)")
    a = p.parse_args(argv)
    try:
        tools = Tools(a.ffmpeg_dir, a.timeout)
    except Stop as e:
        print(f"ОШИБКА: {e.reason}", file=sys.stderr)
        return 1
    source = Path(a.source)
    if not source.is_dir():
        return EXIT[build_one(tools, source, a)["status"]]

    files = sorted(f for f in source.iterdir() if f.is_file() and f.suffix.lower() in VIDEO_EXT
                   and not f.stem.endswith(("_montage", "_montage.part")))
    if not files:
        print(f"ОШИБКА: в {source} нет роликов", file=sys.stderr)
        return 1
    status_csv = Path(a.out_dir) / "status.csv"
    rows, seen = [], set()
    for f in files:
        print(f"--- {f.name}", flush=True)
        if f.stem.lower() in seen:
            row = dict.fromkeys(FIELDS, "")
            row.update(source=f.name, status="error", reason="то же имя, что у другого ролика: результат совпал бы")
            print(f"РЕЗУЛЬТАТ: error — {row['reason']}", flush=True)
        else:
            seen.add(f.stem.lower())
            row = build_one(tools, f, a)
        rows.append(row)
        status_csv.parent.mkdir(parents=True, exist_ok=True)
        write_status(status_csv, rows)
    ok = sum(r["status"] == "ok" for r in rows)
    print("\n=== ИТОГ ===")
    for r in rows:
        print(("OK    " if r["status"] == "ok" else "НЕТ   ") + r["source"]
              + ("" if r["status"] == "ok" else f" — {r['status']}: {r['reason']}"))
    print(f"Собрано: {ok}, не собрано: {len(rows) - ok}. Подробно: {status_csv}")
    return 0 if ok == len(rows) else 4


if __name__ == "__main__":
    sys.exit(main())
