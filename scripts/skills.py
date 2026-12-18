#!/usr/bin/env python3
"""Catalog, privacy checks and opt-in installers for the public skill library."""
import argparse
import base64
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys

ROOT = Path(__file__).absolute().parent.parent
SKILLS = ".claude/skills"
TARGETS = {
    "claude": (".claude", "skills"),
    "codex": (".agents", "skills"),
    "antigravity": (".gemini", "config", "skills"),
    "agy": (".gemini", "antigravity-cli", "skills"),
}
CATEGORIES = ("agents", "automation", "data", "development", "media", "operations")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*", re.ASCII)
VALID_NAME = re.compile(r"[A-Za-z0-9_.-]+", re.ASCII)
TEXT_SUFFIXES = {".md", ".py", ".json", ".yml", ".yaml", ".toml", ".txt", ".ps1", ".sh"}
ROOT_FILES = {
    "README.md", "AGENTS.md", "CLAUDE.md", "GUARDRAILS.md", "STATE.md",
    "catalog.json", ".gitignore", ".gitattributes", ".env.example",
}
PUBLISH_AREAS = ("docs/", "scripts/", "src/", "tests/", ".github/workflows/", SKILLS + "/")
IP = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
RESERVED_DOC_IPS = tuple(ipaddress.ip_network(n) for n in
                        ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"))
DENY = {
    "personal email": r"(?i)\b[\w.+-]+@(?!(?:example\.|localhost\b))[\w.-]+\.[\w-]+\b",
    "machine-specific home": r"(?i)(?:[a-z]:[\\/]+users[\\/]+|/(?:users|home)/)[a-z0-9_.\u0400-\u04ff-]+[\\/]",
    "machine-specific project path": r"(?i)[a-z]:[\\/]+ai projects(?:[\\/]|['\x22])",
    "credential URL": r"(?i)\b(?:http[s]?|postgres(?:ql)?|mysql|redis|amqp|mongodb(?:\+srv)?)://[^/\s:@]+:[^/\s@]+@",
    "signed URL": r"(?i)[?&](?:access_token|auth_token|x-amz-signature|x-goog-signature|sig)=[a-z0-9%_-]{16,}",
    "private sharing link": r"(?i)(?:docs\.google\.com/[^/\s]+/d/|drive\.google\.com/(?:file/d/|drive/(?:u/\d+/)?folders/)|t\.me/(?:\+|joinchat/))[\w-]{8,}",
    "private key": r"-----BEGIN (?:[A-Z0-9 -]+ )?PRIVATE KEY-----",
    "Telegram token": r"\b\d{7,13}:[A-Za-z0-9_-]{33,45}\b",
    "provider credential": r"\b(?:AIza[0-9A-Za-z_-]{35}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|(?:sk-|xox[baprs]-|glpat-|hf_)[A-Za-z0-9_-]{24,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b",
    "literal credential": r"""(?ix)(?<![\w.])(?:[\w.-]*[_-])?(?:token|secret|password|api[_-]?key|api[_-]?hash|client[_-]?secret)["']?\s*[:=]\s*(['"])(?!(?:EXAMPLE|PLACEHOLDER|YOUR_|CHANGEME))(?=[A-Za-z0-9_+./@=-]{16,}\1)[A-Za-z0-9_+./@=-]+\1""",
    "live tunnel configuration": r"(?i)\b(?:vless|vmess|trojan|wireguard)://\S+",
}
DENY = {label: re.compile(pattern) for label, pattern in DENY.items()}
MAX_BYTES = 512 * 1024

class PolicyError(ValueError):
    """Invalid source, destination, or publication candidate."""

def reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )

def safe_chain(path):
    """Never traverse an existing link/junction in a directory chain."""
    if not path.is_absolute() or ".." in path.parts:
        raise PolicyError("directory must be absolute with no traversal")
    for item in reversed((path, *path.parents)):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if reparse(info) or not stat.S_ISDIR(info.st_mode):
            raise PolicyError("directory chain contains a link, junction or non-directory")
    return path

def filename_allowed(name):
    key = PurePosixPath(name)
    if key.is_absolute() or key.as_posix() != name or any(
        p in ("..", ".") or not VALID_NAME.fullmatch(p) for p in key.parts
    ):
        return False
    if ".env" in name.lower() or any(
        segment.lower() in {".git", "__pycache__", "data", "out", "private", "secrets", "credentials"}
        for segment in key.parts if not segment.endswith(".md")
    ):
        return name in {".env.example"}
    if name in ROOT_FILES:
        return True
    if not any(name.startswith(prefix) for prefix in PUBLISH_AREAS) or key.suffix.lower() not in TEXT_SUFFIXES:
        return False
    if name.startswith(SKILLS + "/") and (len(key.parts) < 4 or not SLUG.fullmatch(key.parts[2])):
        return False
    return True

def text_file(raw, label):
    if len(raw) > MAX_BYTES or b"\0" in raw:
        raise PolicyError(label + ": binary or over size limit")
    try:
        return raw.decode("utf-8")
    except UnicodeError:
        raise PolicyError(label + ": not UTF-8") from None

def leak_findings(name, content):
    result = []
    for line, text in enumerate(content.splitlines(), 1):
        for label, pattern in DENY.items():
            if pattern.search(text):
                result.append(f"{name}:{line}: {label}")
        for value in IP.findall(text):
            try:
                addr = ipaddress.IPv4Address(value)
            except ValueError:
                continue
            if not (addr.is_loopback or addr.is_unspecified or any(addr in n for n in RESERVED_DOC_IPS)):
                result.append(f"{name}:{line}: non-example IPv4 address")
                break
    return result

def git(*args):
    try:
        return subprocess.run(
            ["git", "-C", str(ROOT), *args], stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=60, check=True,
        ).stdout
    except FileNotFoundError:
        raise PolicyError("Git executable is required") from None
    except subprocess.TimeoutExpired:
        raise PolicyError("Git timed out") from None
    except subprocess.CalledProcessError:
        raise PolicyError("Git failed: " + args[0]) from None

def git_blobs(*, staged=False, ref=None):
    if staged:
        entries = git("ls-files", "--stage", "-z")
    else:
        oid = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
        entries = git("ls-tree", "-r", "-z", oid)
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        header, name = entry.split(b"\t", 1)
        fields = header.decode("ascii").split()
        raw_name = name.decode("utf-8")
        if fields[0] not in {"100644", "100755"} or (staged and fields[2] != "0"):
            raise PolicyError("Git tree contains a link, submodule or merge conflict")
        if not filename_allowed(raw_name):
            raise PolicyError("Git tree contains a path outside the public file policy")
        oid = fields[1] if staged else fields[2]
        size = int(git("cat-file", "-s", oid))
        if size > MAX_BYTES:
            raise PolicyError("Git tree contains an oversized file")
        yield raw_name, git("cat-file", "blob", oid)

def work_blobs():
    safe_chain(ROOT)
    # Check only designated publication areas; never enumerate local state.
    def walk(directory):
        safe_chain(directory)
        if not os.path.lexists(directory):
            return
        for file in sorted(directory.iterdir()):
            info = file.lstat()
            if reparse(info):
                raise PolicyError("publication area contains a link or junction")
            if stat.S_ISDIR(info.st_mode):
                if file.name == "__pycache__":
                    continue
                yield from walk(file)
            elif stat.S_ISREG(info.st_mode):
                yield checked_file(file)
            else:
                raise PolicyError("publication area contains a special file")

    def checked_file(file):
        name = file.relative_to(ROOT).as_posix()
        info = file.lstat()
        if reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise PolicyError("publication area contains a special or oversized file")
        if not filename_allowed(name):
            raise PolicyError("publication area contains a path outside the public file policy")
        return name, file.read_bytes()

    for name in sorted(ROOT_FILES):
        file = ROOT / name
        if os.path.lexists(file):
            yield checked_file(file)
    for prefix in PUBLISH_AREAS:
        yield from walk(ROOT / prefix)

def validate(items):
    texts = {}
    problems = []
    for name, blob in items:
        if not filename_allowed(name):
            raise PolicyError("publication candidate contains a path outside the public file policy")
        key = name.casefold()
        if key in texts:
            raise PolicyError("duplicate or case-colliding source paths")
        content = text_file(blob, name)
        texts[key] = (name, content)
        problems.extend(leak_findings(name, content))
    if problems:
        raise PolicyError("\n".join(problems))
    missing = ROOT_FILES - {name for name, _ in texts.values()}
    if missing:
        raise PolicyError("missing required project files: " + ", ".join(sorted(missing)))
    try:
        manifest = json.loads(texts["catalog.json"][1])
    except (KeyError, json.JSONDecodeError):
        raise PolicyError("catalog.json is missing or invalid") from None
    if not isinstance(manifest, dict) or set(manifest) != {"version", "skills"} \
            or manifest["version"] != 1 or not isinstance(manifest["skills"], list):
        raise PolicyError("catalog.json must be version 1 with a skills list")
    ids = set()
    for item in manifest["skills"]:
        if not isinstance(item, dict) or set(item) != {"id", "category", "agents", "summary"}:
            raise PolicyError("each entry requires id, category, agents and summary")
        name, category, agents, summary = (item[k] for k in ("id", "category", "agents", "summary"))
        if not isinstance(name, str) or not SLUG.fullmatch(name) or name in ids:
            raise PolicyError("invalid or duplicate skill ID")
        ids.add(name)
        if category not in CATEGORIES or not isinstance(agents, list) or not agents or \
                not all(isinstance(value, str) and value in TARGETS for value in agents) or \
                len(set(agents)) != len(agents) or not isinstance(summary, str) or not summary.strip():
            raise PolicyError(f"{name}: invalid category, agents or summary")
        skill = f"{SKILLS}/{name}/SKILL.md"
        if skill.casefold() not in texts or texts[skill.casefold()][0] != skill:
            raise PolicyError(f"{name}: SKILL.md does not exist in canonical folder")
        header, terminator, _body = texts[skill.casefold()][1].lstrip("\ufeff").partition("\n---\n")
        if not terminator or not header.startswith("---\n") or not re.search(rf"(?m)^name:\s*{re.escape(name)}\s*$", header) \
                or not re.search(r"(?m)^description:\s*\S", header):
            raise PolicyError(f"{name}: missing or mismatched SKILL.md front matter")
    actual_paths = {name.split("/")[2] for name, _ in texts.values() if name.startswith(SKILLS + "/")}
    if ids != actual_paths:
        raise PolicyError("all canonical skill folders must be explicitly cataloged")
    return sorted(manifest["skills"], key=lambda item: (item["category"], item["id"]))

def normalized(path):
    # Compare the lexical target only: do not follow a foreign junction.
    label = os.fspath(path)
    if os.name == "nt":
        for prefix in ("\\\\?\\", "\\??\\"):
            if label.startswith(prefix):
                label = label[len(prefix):]
                break
    return os.path.normcase(os.path.normpath(label))

def destination_state(target, source):
    try:
        info = target.lstat()
    except FileNotFoundError:
        return "missing"
    if reparse(info):
        try:
            points = Path(os.readlink(target))
            if not points.is_absolute():
                points = target.parent / points
            if normalized(points) == normalized(source):
                return "linked"
        except OSError:
            pass
    return "conflict"

def link(target, source):
    # POSIX uses symlinks. NTFS junction creation needs no developer mode/admin.
    if os.name == "nt":
        if any(c in str(target) for c in '*?[]') or any(c in str(source) for c in '*?[]'):
            raise PolicyError("Windows junction paths cannot use wildcard characters")
        exe = Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        def quote(p):
            return "'" + str(p).replace("'", "''") + "'"
        code = ("$ErrorActionPreference='Stop'; "
                f"New-Item -ItemType Junction -Path {quote(target)} -Target {quote(source)} | Out-Null")
        subprocess.run(
            [str(exe), "-NoProfile", "-NonInteractive", "-EncodedCommand",
             base64.b64encode(code.encode("utf-16le")).decode("ascii")],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=15,
        )
    else:
        target.symlink_to(source, target_is_directory=True)

def install(entries, agent, directory, apply=False):
    if directory is None:
        directory = Path.home().joinpath(*TARGETS[agent])
    directory = safe_chain(directory)
    plans = []
    if not entries:
        raise PolicyError("no catalog skills match this agent")
    for entry in entries:
        src = safe_chain(ROOT / SKILLS / entry["id"])
        target = directory / entry["id"]
        plans.append((target, src, destination_state(target, src)))
    for target, _, state in plans:
        print(f"{state}: {target.name}")
    if any(state == "conflict" for _, _, state in plans):
        raise PolicyError("destination already contains an unmanaged entry; nothing changed")
    if not apply:
        return
    directory.mkdir(parents=True, exist_ok=True)
    for target, source, state in plans:
        if state == "missing":
            safe_chain(directory)
            safe_chain(source)
            if destination_state(target, source) != "missing":
                raise PolicyError("destination changed during installation")
            link(target, source)
        if destination_state(target, source) != "linked":
            raise PolicyError("unable to verify installed link")

def commit_range(spec):
    parts = spec.split("..")
    if len(parts) != 2 or not all(parts) or parts[1].startswith("."):
        raise PolicyError("commit range must be BASE..HEAD")
    start, end = [git("rev-parse", "--verify", "--end-of-options", part + "^{commit}")
                  .decode("ascii").strip() for part in parts]
    return start, end

def check_range(start, end):
    incoming = git("rev-list", "--max-count=201", start + ".." + end).decode("ascii").splitlines()
    if len(incoming) > 200:
        raise PolicyError("more than 200 incoming commits; check in smaller ranges")
    for commit in reversed(incoming):
        try:
            validate(git_blobs(ref=commit))
        except PolicyError as err:
            raise PolicyError(f"commit {commit[:12]}: {err}") from None
    if not incoming:
        validate(git_blobs(ref=end))
    return len(incoming)

def update():
    # Project-only git configuration; deliberately avoid updating dirty or divergent checkouts.
    safe_chain(ROOT)
    if git("status", "--porcelain", "--untracked-files=normal").strip():
        raise PolicyError("checkout has local changes; update stopped")
    if git("symbolic-ref", "--short", "HEAD").strip() != b"main":
        raise PolicyError("update is only supported on the main branch")
    if git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}").strip() != b"origin/main":
        raise PolicyError("main must track origin/main before using update")
    git("fetch", "--no-tags", "origin", "refs/heads/main")
    candidate = git("rev-parse", "--verify", "FETCH_HEAD^{commit}").decode("ascii").strip()
    git("merge-base", "--is-ancestor", "HEAD", candidate)
    check_range(*commit_range("HEAD.." + candidate))
    if git("status", "--porcelain", "--untracked-files=normal").strip():
        raise PolicyError("checkout changed during validation; update stopped")
    git("merge-base", "--is-ancestor", "HEAD", candidate)
    git("merge", "--ff-only", candidate)
    print("Updated the local checkout. Existing library links now see the new version.")

def source_skill_ids(repository):
    """Read only tracked skill IDs, not source blobs or working files."""
    repository = safe_chain(repository.absolute())
    cmd = ["git", "-C", str(repository)]
    options = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=True)
    try:
        top = subprocess.run(cmd + ["rev-parse", "--show-toplevel"], **options).stdout
        if normalized(Path(top.decode("utf-8").strip())) != normalized(repository):
            raise PolicyError("--source must point to a Git checkout root")
        listing = subprocess.run(
            cmd + ["ls-tree", "-r", "-z", "--full-tree", "HEAD", "--", "skills/"],
            **options,
        ).stdout
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise PolicyError("cannot read the source skill inventory") from None
    ids = set()
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        attributes, raw_path = entry.split(b"\t", 1)
        fields = raw_path.decode("utf-8").split("/")
        if fields[-1] != "SKILL.md":
            continue
        if not ((len(fields) == 5 and fields[1] == "vendor") or
                (len(fields) == 4 and fields[1] != "vendor")):
            continue
        slug = fields[-2]
        if not SLUG.fullmatch(slug) or attributes.split()[0] not in {b"100644", b"100755"}:
            raise PolicyError("source skill inventory contains a nonportable name or link")
        ids.add(slug)
    if not ids:
        raise PolicyError("no skill IDs in the source checkout")
    return ids


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    check = subs.add_parser("check", help="validate public files without printing matched values")
    source = check.add_mutually_exclusive_group()
    source.add_argument("--staged", action="store_true", help="check the exact Git index")
    source.add_argument("--ref", help="check an exact committed tree, e.g. HEAD")
    source.add_argument("--range", help="check all incoming commit trees in BASE..HEAD")
    for command in ("list", "plan", "install"):
        sub = subs.add_parser(command)
        sub.add_argument("--category", choices=CATEGORIES)
        sub.add_argument("--id", action="append", help="one skill ID; repeat as needed")
        sub.add_argument("--agent", choices=TARGETS, required=command != "list")
        if command in {"plan", "install"}:
            sub.add_argument("--skills-dir", type=Path, help="override the default agent skills directory")
    coverage = subs.add_parser("coverage", help="compare source Git skill IDs without reading contents")
    coverage.add_argument("--source", type=Path, required=True, help="root of the source checkout")
    coverage_ref = coverage.add_mutually_exclusive_group()
    coverage_ref.add_argument("--ref", help="check the public catalog from a commit")
    coverage_ref.add_argument("--staged", action="store_true", help="check the exact Git index")
    subs.add_parser("update", help="opt-in validated fast-forward of a clean main branch")
    args = parser.parse_args()
    try:
        if args.command == "update":
            update()
            return 0
        if args.command == "coverage":
            public = validate(git_blobs(staged=args.staged, ref=args.ref) if
                              args.staged or args.ref else work_blobs())
            expected = source_skill_ids(args.source)
            actual = {skill["id"] for skill in public}
            missing = sorted(expected - actual)
            if missing:
                raise PolicyError(f"public coverage {len(expected & actual)}/{len(expected)}; "
                                  "missing IDs: " + ", ".join(missing))
            print(f"OK: {len(expected)}/{len(expected)} source skill IDs have public entries.")
            return 0
        if args.command == "check":
            if args.range:
                count = check_range(*commit_range(args.range))
                print(f"OK: checked {count} incoming commit trees.")
                return 0
            entries = validate(git_blobs(staged=args.staged, ref=args.ref) if
                               args.staged or args.ref else work_blobs())
            print(f"OK: {len(entries)} catalog entries passed the public-content checks.")
            return 0
        entries = validate(work_blobs())
        requested = set(args.id or ())
        available = {entry["id"] for entry in entries if
                     (not args.category or entry["category"] == args.category) and
                     (not args.agent or args.agent in entry["agents"])}
        if not requested.issubset(available):
            raise PolicyError("requested skill ID is missing or not compatible with these filters")
        entries = [item for item in entries if item["id"] in available and
                   (not requested or item["id"] in requested)]
        if args.command == "list":
            for item in entries:
                print(f"{item['category']}/{item['id']} [{', '.join(item['agents'])}] — {item['summary']}")
        else:
            install(entries, args.agent, args.skills_dir, apply=args.command == "install")
        return 0
    except (OSError, UnicodeError, PolicyError, subprocess.SubprocessError) as err:
        if isinstance(err, PolicyError):
            for line in str(err).splitlines():
                print("ERROR: " + line, file=sys.stderr)
        else:
            print("ERROR: filesystem, encoding or process operation failed", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
