#!/usr/bin/env python3
"""Make deterministic H.264/AAC editing copies without changing input files."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def fail(message):
    print(message, file=sys.stderr)
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--ffmpeg", default=os.environ.get("FFMPEG") or "ffmpeg")
    parser.add_argument("inputs", nargs="+", type=Path)
    args = parser.parse_args()
    ff = shutil.which(args.ffmpeg)
    if not ff:
        return fail("ffmpeg not found")
    folder = args.output.resolve()
    sources = [p.resolve() for p in args.inputs]
    results = [folder / f"{p.stem}.mp4" for p in sources]
    if not all(p.is_file() for p in sources):
        return fail("one or more input files do not exist")
    if len({p.name.casefold() for p in results}) != len(results):
        return fail("multiple inputs have the same output name")
    if set(sources).intersection(results) or any(os.path.lexists(p) for p in results):
        return fail("output already exists; choose a fresh folder")
    folder.mkdir(parents=True, exist_ok=True)
    successes = 0
    with tempfile.TemporaryDirectory(prefix="normalize-", dir=folder) as temp:
        for i, (src, dest) in enumerate(zip(sources, results)):
            staged = Path(temp) / f"clip-{i}.mp4"
            cmd = [
                ff, "-nostdin", "-v", "error", "-n", "-i", str(src), "-map", "0:v:0",
                "-map", "0:a:0?", "-map_metadata", "0",
                "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(staged),
            ]
            if subprocess.run(cmd, check=False).returncode:
                fail(f"conversion failed: {src.name}")
                continue
            try:
                # The destination is allocated atomically without replacing an existing entry.
                os.link(staged, dest)
            except OSError:
                fail(f"could not publish safely: {dest.name}")
                continue
            successes += 1
    print(f"{successes}/{len(sources)} converted")
    return 0 if successes == len(sources) else 1


if __name__ == "__main__":
    raise SystemExit(main())
