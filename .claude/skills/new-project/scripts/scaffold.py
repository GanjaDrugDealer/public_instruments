#!/usr/bin/env python3
"""Scaffold a local project without touching an existing destination."""
import argparse
import os
from pathlib import Path
import re
import stat

FILES = {
    "AGENTS.md": "# Agents\n\nStart with [CLAUDE.md](CLAUDE.md). Project skills: .claude/skills.\n",
    "CLAUDE.md": "# {name}\n\n- [README.md](README.md) — purpose and use.\n- [STATE.md](STATE.md) — current work.\n- [GUARDRAILS.md](GUARDRAILS.md) — operating limits.\n",
    "STATE.md": "# State\n\nNext: record the first task and its acceptance check.\n",
    "GUARDRAILS.md": "# Guardrails\n\nWork only in the project scope. Do not commit credentials or local data.\n",
    "README.md": "# {name}\n\nWrite the purpose, prerequisites and verification steps here.\n",
    ".gitignore": ".env\n.env.*\n!.env.example\n*.log\nout/\ndata/\n__pycache__/\n",
    ".env.example": "# List variable names only; leave secret values blank.\n",
}
DIRECTORIES = (".claude/skills", "docs/context", "scripts", "src")

def validate_parent(parent):
    if not parent.is_absolute() or ".." in parent.parts:
        raise ValueError("parent must be an absolute path without traversal")
    for item in reversed((parent, *parent.parents)):
        info = item.lstat()
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400):
            raise ValueError("parent contains a link, junction or non-directory")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.name) or len(args.name) > 64 \
            or re.fullmatch(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])", args.name):
        parser.error("use a portable name with lowercase letters, digits and hyphens")
    try:
        validate_parent(args.parent)
        dest = args.parent / args.name
        if os.path.lexists(dest):
            raise ValueError("destination already exists; nothing overwritten")
        if args.plan:
            print("Would create:", dest)
            return
        dest.mkdir()
        for folder in DIRECTORIES:
            (dest / folder).mkdir(parents=True, exist_ok=True)
        for name, template in FILES.items():
            with (dest / name).open("x", encoding="utf-8", newline="\n") as out:
                out.write(template.replace("{name}", args.name))
        print("Created:", dest)
    except ValueError as exc:
        parser.exit(2, f"{exc}\n")
    except OSError:
        parser.exit(1, "Could not safely finish scaffolding; inspect the requested folder.\n")

if __name__ == "__main__":
    main()
