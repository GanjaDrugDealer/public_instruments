"""Discover MWAPI models, check quota, or send a resumable text request."""

import argparse
import base64
import binascii
from decimal import Decimal
from http.client import HTTPException
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


BASE_URL = "https://api.mwapi.dev/v1"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def dpapi_unprotect(blob):
    """Decrypt a DPAPI blob for the current Windows user, without spawning processes."""
    import ctypes
    import ctypes.wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buffer = ctypes.create_string_buffer(bytes(blob), len(blob))
    source = DataBlob(len(blob), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    target = DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target)
    ):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)


def read_saved_key(path):
    """Read a key saved by save-key.ps1 (Export-Clixml of a SecureString)."""
    raw = path.read_bytes()
    text = ""
    for encoding in ("utf-16", "utf-8-sig"):
        try:
            candidate = raw.decode(encoding)
        except UnicodeError:
            continue
        if "<SS>" in candidate:
            text = candidate
            break
    if not text:
        return ""
    start = text.find("<SS>") + len("<SS>")
    blob_text = text[start:text.find("</SS>", start)].strip()
    try:
        blob = bytes.fromhex(blob_text)
    except ValueError:
        try:
            blob = base64.b64decode(blob_text, validate=True)
        except (binascii.Error, ValueError):
            return ""
    if not blob:
        return ""
    return dpapi_unprotect(blob).decode("utf-16-le").strip()


def read_saved_key_with_powershell():
    """Legacy fallback: fails where a child process with captured output is forbidden."""
    command = (
        "$ErrorActionPreference = 'Stop'\n"
        "$path = Join-Path $env:LOCALAPPDATA 'MWAPI\\api-key.xml'\n"
        "$secret = Import-Clixml -LiteralPath $path\n"
        "if ($secret -isnot [securestring]) { exit 1 }\n"
        "[Console]::Write([System.Net.NetworkCredential]::new('', $secret).Password)\n"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return result.stdout.strip()


def read_windows_key():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return ""
    saved = Path(local_app_data) / "MWAPI" / "api-key.xml"
    if not saved.is_file():
        return ""
    for reader in (lambda: read_saved_key(saved), read_saved_key_with_powershell):
        try:
            key = reader()
        except (OSError, subprocess.SubprocessError, UnicodeError, ValueError, AttributeError):
            continue
        if key:
            return key
    return ""


def read_key_file():
    """Plaintext key file for sessions where the Windows store is unavailable."""
    explicit = os.environ.get("MWAPI_API_KEY_FILE", "").strip()
    candidates = [Path(explicit)] if explicit else []
    candidates.append(Path.home() / ".config" / "mwapi" / "api-key.txt")
    for candidate in candidates:
        try:
            if candidate.is_file():
                key = candidate.read_text(encoding="utf-8-sig").strip()
                if key:
                    return key
        except (OSError, UnicodeError):
            continue
    return ""


def read_api_key():
    key = os.environ.get("MWAPI_API_KEY", "").strip()
    if not key and os.name == "nt":
        key = read_windows_key()
    if not key:
        key = read_key_file()
    if not key:
        raise RuntimeError(
            "No MWAPI key: set MWAPI_API_KEY, save it with scripts/save-key.ps1 (Windows), "
            "or put it in ~/.config/mwapi/api-key.txt (MWAPI_API_KEY_FILE)."
        )
    if not key.isascii() or not key.isprintable() or any(char.isspace() for char in key):
        raise RuntimeError("MWAPI API key has invalid characters.")
    return key


def stream_module():
    folder = str(Path(__file__).resolve().parent)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import mwapi_stream
    return mwapi_stream


def http_detail(exc, key=""):
    """Server explanation from an HTTPError body: short, without the key."""
    try:
        body = exc.read(4096)
    except (OSError, HTTPException, ValueError, AttributeError):
        return ""
    text = stream_module().error_text(body, key)
    return f": {text}" if text else ""


def call_api(route, key, body=None, *, parse_float=float):
    headers = {"Authorization": f"Bearer {key}"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")

    request = Request(f"{BASE_URL}/{route}", data=data, headers=headers)
    with build_opener(NoRedirect()).open(request, timeout=20) as response:
        result = json.load(response, parse_float=parse_float)
    return result


def read_quota(key):
    result = call_api("usage", key, parse_float=Decimal)
    if not isinstance(result, dict) or result.get("unit") != "USD":
        raise ValueError("MWAPI did not return a USD quota.")

    if "balance" in result:
        scope, amount = "баланс аккаунта", result["balance"]
    elif result.get("mode") == "quota_limited":
        scope, amount = "лимит API-ключа", result.get("remaining")
    elif isinstance(result.get("subscription"), dict):
        scope, amount = "лимит подписки", result.get("remaining")
    else:
        raise ValueError("MWAPI did not identify the quota scope.")

    if type(amount) not in (int, Decimal) or not Decimal(amount).is_finite():
        raise ValueError("MWAPI did not return a numeric USD quota.")
    if scope == "лимит подписки" and amount == -1:
        return scope, None
    return scope, Decimal(amount)


def format_quota(quota):
    scope, amount = quota
    value = "без лимита" if amount is None else f"${amount:f}"
    return f"{scope} — {value}"


def report_quota(key, stage):
    try:
        quota = read_quota(key)
    except HTTPError as exc:
        print(f"MWAPI {stage} — остаток недоступен (HTTP {exc.code}{http_detail(exc, key)})", file=sys.stderr)
    except (OSError, HTTPException, ValueError):
        print(f"MWAPI {stage} — остаток недоступен", file=sys.stderr)
    else:
        print(f"MWAPI {stage} — {format_quota(quota)}", file=sys.stderr)
        return quota
    return None


def add_stream_options(parser):
    parser.add_argument("--max-tokens", type=int, default=32768)
    parser.add_argument("--continuations", type=int, default=3)
    parser.add_argument("--budget", default="15", help="USD threshold checked between calls")
    parser.add_argument("--timeout", type=int, default=600)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--output-dir", type=Path)
    group.add_argument("--resume", type=Path, help="run directory, same prompt on stdin")


def stream_chat(prompt, model, args):
    run = stream_module().run
    return run(sys.modules[__name__], read_api_key(), prompt, model,
               max_tokens=args.max_tokens, continuations=args.continuations,
               budget=args.budget, timeout=args.timeout,
               output_dir=args.output_dir, resume=args.resume)


def show_runs(root, older_than=None, delete=False):
    """List run folders; delete only finished-looking ones older than the given age in days."""
    root = Path(root or Path.home() / ".mwapi" / "runs")
    if delete and older_than is None:
        raise ValueError("--delete needs --older-than DAYS")
    if older_than is not None and older_than < 0:
        raise ValueError("--older-than must not be negative")
    lines = []
    for folder in sorted(root.glob("run-*")) if root.is_dir() else []:
        state = folder / "state.json"
        if folder.is_symlink() or not folder.is_dir() or not state.is_file():
            continue
        files = [item for item in folder.iterdir() if item.is_file()]
        age = (time.time() - max(item.stat().st_mtime for item in files)) / 86400
        if older_than is not None and age < older_than:
            continue
        try:
            status = str(json.loads(state.read_bytes()).get("status"))
        except (ValueError, AttributeError):
            status = "?"
        size = sum(item.stat().st_size for item in files)
        mark = ""
        if delete:
            shutil.rmtree(folder)
            mark = "\tудалено"
        lines.append(f"{folder}\t{status}\t{age:.1f} дн.\t{size} байт{mark}")
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("models", help="list model IDs")
    commands.add_parser("quota", help="show remaining MWAPI quota in USD")
    chat = commands.add_parser("chat", help="stream a text request read from stdin")
    chat.add_argument("--model", required=True)
    add_stream_options(chat)
    runs = commands.add_parser("runs", help="list saved answers in ~/.mwapi/runs, optionally delete old ones")
    runs.add_argument("--output-dir", type=Path, help="parent folder given to chat --output-dir")
    runs.add_argument("--older-than", type=float, metavar="DAYS", help="only runs untouched for DAYS days")
    runs.add_argument("--delete", action="store_true", help="delete the listed runs; needs --older-than")
    args = parser.parse_args()
    try:
        if args.command == "models":
            result = call_api("models", read_api_key())
            print("\n".join(sorted({model["id"] for model in result["data"]})))
        elif args.command == "quota":
            print(f"MWAPI — {format_quota(read_quota(read_api_key()))}")
        elif args.command == "runs":
            print("\n".join(show_runs(args.output_dir, args.older_than, args.delete)) or "Запусков нет.")
        else:
            print(stream_chat(sys.stdin.read().strip(), args.model, args))
    except HTTPError as exc:
        try:
            key = read_api_key()
        except RuntimeError:
            key = ""
        parser.exit(1, f"MWAPI HTTP {exc.code}{http_detail(exc, key)}\n")
    except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, RuntimeError) as exc:
        parser.exit(1, f"MWAPI {type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    main()
