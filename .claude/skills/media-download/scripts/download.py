"""Download HTTP files or use yt-dlp for media. Python 3.9+."""
import argparse
import json
from http.client import HTTPException
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

USER_AGENT = "Mozilla/5.0 (compatible; media-download/1.0)"
URL_RE = re.compile(r"\b([a-z][a-z0-9+.-]*://)([^/\s?#'\"<>]+)[^\s'\"<>)]*", re.I)


def redact(text):
    """Keep only scheme and host of URLs: paths and queries may carry tokens."""
    return URL_RE.sub(lambda m: m.group(1) + m.group(2).rsplit("@", 1)[-1] + "/...", str(text))


def direct(url, dest):
    if dest.exists():
        raise FileExistsError(f"target exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        part = Path(tmp) / "download"
        request = Request(url, headers={"User-Agent": USER_AGENT})
        with urlopen(request, timeout=30) as response, part.open("xb") as out:
            kind = response.headers.get_content_type()
            if response.status != 200:
                raise ValueError(f"HTTP status {response.status}, expected 200")
            if kind in ("text/html", "application/xhtml+xml"):
                raise ValueError(f"got web page ({kind}) instead of file")
            size = response.headers.get("Content-Length")
            shutil.copyfileobj(response, out)
        n = part.stat().st_size
        if not n or (size and n != int(size)):
            raise ValueError(f"incomplete: {n} of {size or '?'} bytes")
        try:
            os.link(part, dest)  # never overwrites a file that appeared meanwhile
        except OSError:  # exFAT, FAT32 and some network drives lack hard links
            if dest.exists():
                raise FileExistsError(f"target exists: {dest}")
            os.replace(part, dest)
        print(f"saved {dest} ({n} bytes)")


def binary(folder, name):
    """Look in --bin first, then fall back to PATH."""
    if folder:
        for base in ([name, "yt-dlp_macos"] if name == "yt-dlp" else [name]):
            candidate = folder.resolve() / (base + (".exe" if os.name == "nt" else ""))
            if candidate.is_file():
                return str(candidate)
    return shutil.which(name)


def resolve_tools(a):
    """Return {name: command prefix}; missing tools map to None."""
    found = {n: binary(a.bin, n) for n in ("yt-dlp", "ffmpeg", "ffprobe", "deno")}
    return {n: [p] if p else None for n, p in found.items()}


def stop_tree(proc):
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
    proc.wait()


def run_tool(cmd, timeout, tmp):
    """Run with output in files, so a killed process tree cannot block reading."""
    out, err = Path(tmp) / "stdout.txt", Path(tmp) / "stderr.txt"
    extra = {} if os.name == "nt" else {"start_new_session": True}
    with out.open("wb") as o, err.open("wb") as e:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=o, stderr=e, **extra)
        try:
            code = proc.wait(timeout=timeout or None)
        except subprocess.TimeoutExpired:
            stop_tree(proc)
            code = None
    read = lambda p: p.read_text(encoding="utf-8", errors="replace")
    return code, read(out), read(err)


def tool_error(code, stderr, timeout):
    lines = [x.strip() for x in stderr.splitlines() if x.strip()]
    errors = [x for x in lines if x.startswith("ERROR:")][-3:] or lines[-1:]
    head = f"yt-dlp timed out after {timeout} s" if code is None else f"yt-dlp exit code {code}"
    return redact("; ".join([head] + errors))


def verify(path, probe, audio, info):
    if not path.stat().st_size:
        raise ValueError("empty file")
    r = subprocess.run(probe + ["-v", "error", "-show_entries", "stream=codec_type,width,height,avg_frame_rate",
                                "-of", "json", str(path.resolve())], capture_output=True,
                       encoding="utf-8", errors="replace", timeout=45)
    if r.returncode:
        last = (r.stderr.strip().splitlines() or ["no output"])[-1]
        raise ValueError(f"ffprobe exit code {r.returncode}: {last}")
    streams = json.loads(r.stdout)["streams"]
    kinds = {s.get("codec_type") for s in streams}
    if ("audio" if audio else "video") not in kinds:
        raise ValueError(f"missing {'audio' if audio else 'video'} stream")
    if not audio:
        video = next(s for s in streams if s["codec_type"] == "video")
        for key in ("width", "height"):
            if info.get(key) and video[key] < info[key]:
                raise ValueError(f"lower {key}: expected {info[key]}, got {video[key]}")
        if info.get("acodec") not in (None, "none") and "audio" not in kinds:
            raise ValueError("missing audio")
        num, den = map(int, video["avg_frame_rate"].split("/"))
        print("actual", video["width"], "x", video["height"], "fps", round(num / den, 3) if den else "?")
    print("verified", path, sorted(kinds))


def media(a, url, tools):
    exe, ff, probe, deno = (tools[n] for n in ("yt-dlp", "ffmpeg", "ffprobe", "deno"))
    check = a.action == "check"
    folder = a.out.resolve()
    archive = folder / (".audio-archive.txt" if a.audio else ".media-archive.txt")
    refresh = a.refresh or (not check and not a.audio and not a.new_only)
    cmd = exe + ["--ignore-config", "--encoding", "utf-8", "--socket-timeout", "25",
                 "--retries", "2", "--fragment-retries", "2", "--abort-on-unavailable-fragments",
                 "--no-progress", "--yes-playlist" if a.playlist else "--no-playlist"]
    if not a.playlist:
        cmd.extend(["--playlist-end", "1"])
    if deno:
        cmd.extend(["--js-runtimes", "deno:" + deno[0]])
    if a.audio:
        cmd.extend(["-f", "ba/b", "-x", "-o", "audio_%(extractor_key)s_%(id)s.%(ext)s"])
    else:
        cmd.extend(["-f", "bv*+ba/b/bv", "--format-sort-force",
                    "-S", "res,fps,hdr:12,lang,quality,vbr,abr,source",
                    "--merge-output-format", "mp4/mkv", "--windows-filenames",
                    "-o", "%(extractor_key)s_%(upload_date)s_%(uploader).48s_%(id)s_%(resolution)s_%(format_id)s.%(ext)s"])
    if check:
        cmd.extend(["--simulate", "--print", "%(resolution)s %(fps)s %(format_id)s"])
        if archive.exists() and not refresh:
            cmd.extend(["--download-archive", str(archive)])
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = run_tool(cmd + ["--", url], a.timeout, tmp)
        print(out, end="")
        print("candidates", len(out.splitlines()))
        if code != 0:
            raise RuntimeError(tool_error(code, err, a.timeout))
        return
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        journal = Path(tmp) / "archive"
        existing = set(folder.iterdir())
        if archive.exists() and not refresh:
            shutil.copyfile(archive, journal)
        cmd.extend(["--download-archive", str(journal), "--no-overwrites",
                    "--ffmpeg-location", ff[0], "--windows-filenames",
                    "-P", str(folder), "--no-simulate",
                    "--print", "after_move:%(.{filepath,width,height,acodec,format_id,resolution,fps,extractor_key,id})j"])
        code, out, err = run_tool(cmd + ["--", url], a.timeout, tmp)
        paths = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
        bad = []
        for item in paths:
            print("selected", item.get("resolution"), item.get("fps"), item.get("format_id"))
            try:
                verify(Path(item["filepath"]), probe, a.audio, item)
            except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as e:
                bad.append(item)
                print(f"not verified {item.get('filepath')}: {redact(e)}", file=sys.stderr)
        if journal.exists() and paths:
            drop = {f"{str(x.get('extractor_key', '')).lower()} {x.get('id')}" for x in bad}
            lines = [x for x in journal.read_text(encoding="utf-8").splitlines() if x.strip() not in drop]
            if refresh and archive.exists():
                lines = archive.read_text(encoding="utf-8").splitlines() + lines
            journal.write_text("".join(x + "\n" for x in dict.fromkeys(lines)), encoding="utf-8")
            journal.replace(archive)
        print("processed", sum(Path(item["filepath"]) not in existing for item in paths if item not in bad))
    if code != 0:
        raise RuntimeError(tool_error(code, err, a.timeout))
    if bad:
        raise ValueError(f"{len(bad)} of {len(paths)} files failed verification, kept out of the journal")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["check", "fetch", "file"])
    p.add_argument("urls", nargs="*")
    p.add_argument("-f", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--bin", type=Path, help="folder with yt-dlp, ffmpeg, ffprobe, deno; PATH is the fallback")
    p.add_argument("--timeout", type=int, default=3600,
                   help="seconds per yt-dlp call, 0 = no limit (default 3600)")
    p.add_argument("--playlist", action="store_true")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--refresh", action="store_true", help="re-evaluate archived formats")
    mode.add_argument("--new-only", action="store_true", help="skip archived IDs even if quality changed")
    p.add_argument("--audio", action="store_true")
    a = p.parse_intermixed_args()
    raw = a.urls + (a.f.read_text(encoding="utf-8-sig").splitlines() if a.f else [])
    urls = list(dict.fromkeys(x.strip() for x in raw if x.strip() and not x.lstrip().startswith("#")))
    if not urls or (a.action == "file" and (len(urls) != 1 or a.audio or a.playlist)):
        p.error("provide URLs, one URL for file mode")
    tools = None
    if a.action != "file":
        tools = resolve_tools(a)
        need = ["yt-dlp"] + ([] if a.action == "check" else ["ffmpeg", "ffprobe"])
        missing = [n for n in need if not tools[n]]
        if missing:
            where = f"--bin {a.bin} and PATH" if a.bin else "PATH"
            print(f"missing tools: {', '.join(missing)} (searched {where}); nothing downloaded", file=sys.stderr)
            return 2
    failed = 0
    for i, url in enumerate(urls, 1):
        try:
            u = urlsplit(url)
            if u.scheme not in ("http", "https") or not u.hostname or u.username is not None:
                raise ValueError("invalid URL: need http(s) without login in it")
            if a.action == "file":
                direct(url, a.out)
            else:
                media(a, url, tools)
        except (HTTPException, OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError) as e:
            failed += 1
            print(f"failed #{i} ({type(e).__name__}): {redact(e)}", file=sys.stderr)
    print(f"links {len(urls)}, failed {failed}")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
