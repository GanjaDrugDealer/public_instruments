#!/usr/bin/env python3
"""Watch directly contained Markdown filenames until a bounded deadline."""
import argparse
import json
import math
import os
from pathlib import Path
import stat
import time

SUFFIX = "_report.md"
NEEDS_MATCH = False

def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)

def safe_folder(folder):
    for item in reversed((folder, *folder.parents)):
        info = item.lstat()
        if linked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("the directory chain contains a link or non-directory")

def snapshot(folder, text):
    safe_folder(folder)
    seen = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            if not entry.name.casefold().endswith(SUFFIX) or entry.name.startswith("."):
                continue
            if text and text.casefold() not in entry.name.casefold():
                continue
            if NEEDS_MATCH and entry.name.casefold() == "readme.md":
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not linked(info) and stat.S_ISREG(info.st_mode):
                seen[entry.name] = (info.st_ino, info.st_mtime_ns, info.st_size)
    return seen

def emit(event, filename=None):
    value = {"event": event}
    if filename is not None:
        value["file"] = filename
    print(json.dumps(value), flush=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--match", required=NEEDS_MATCH)
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--include-existing", action="store_true")
    args = parser.parse_args()
    if not args.root.is_absolute() or ".." in args.root.parts:
        parser.error("--root must be an absolute path without traversal")
    if args.folder.anchor or ".." in args.folder.parts or not args.folder.parts:
        parser.error("--folder must be a non-empty relative path without traversal")
    if (args.match is not None and not args.match.strip()) or args.match == "":
        parser.error("--match must not be blank")
    if not math.isfinite(args.seconds) or not 1 <= args.seconds <= 86400:
        parser.error("--seconds must be between 1 and 86400")
    if not math.isfinite(args.interval) or not 0.1 <= args.interval <= args.seconds:
        parser.error("--interval must be at least 0.1 and no longer than the duration")
    folder = args.root / args.folder
    try:
        old = snapshot(folder, args.match)
        emit("watching")
        if args.include_existing:
            for name in sorted(old):
                emit("existing", name)
        end = time.monotonic() + args.seconds
        while (remaining := end - time.monotonic()) > 0:
            time.sleep(min(remaining, args.interval))
            new = snapshot(folder, args.match)
            for name in sorted(new.keys() - old.keys()):
                emit("added", name)
            for name in sorted(new.keys() & old.keys()):
                if new[name] != old[name]:
                    emit("changed", name)
            for name in sorted(old.keys() - new.keys()):
                emit("removed", name)
            old = new
        emit("finished")
    except KeyboardInterrupt:
        emit("stopped")
    except (OSError, ValueError):
        parser.exit(1, "Cannot safely inspect the requested directory.\n")

if __name__ == "__main__":
    main()
