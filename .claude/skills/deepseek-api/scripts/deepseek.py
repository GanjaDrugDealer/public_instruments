"""List DeepSeek models or send one chat request.

Exit codes: 0 success, 1 error, 2 bad arguments,
3 partial answer (finish_reason other than "stop"; the text is still printed).
"""

import argparse
import base64
import binascii
import ctypes
import json
import os
from pathlib import Path
import re
import socket
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
DEFAULT_TIMEOUT = {"models": 20, "chat": 180}
EXIT_PARTIAL = 3
ERROR_BODY_LIMIT = 500
IS_WINDOWS = os.name == "nt"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def dpapi_unprotect(blob):
    """Decrypt a DPAPI blob for the current Windows user, without spawning processes."""
    import ctypes.wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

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
    for encoding in ("utf-16", "utf-8-sig", "utf-8"):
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
    blob_text = text[start : text.find("</SS>", start)].strip()
    if not blob_text:
        return ""
    try:
        blob = bytes.fromhex(blob_text)
    except ValueError:
        try:
            blob = base64.b64decode(blob_text, validate=True)
        except (binascii.Error, ValueError):
            return ""
    return dpapi_unprotect(blob).decode("utf-16-le", "replace")


def key_file_candidates():
    """Plaintext key files that survive any session, shell or launcher."""
    explicit = os.environ.get("DEEPSEEK_API_KEY_FILE", "").strip()
    if explicit:
        yield Path(explicit)
    yield Path.home() / ".config" / "deepseek" / "api-key.txt"


def read_windows_saved_key():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return ""
    saved = Path(local_app_data) / "DeepSeek" / "api-key.xml"
    if not saved.is_file():
        return ""
    try:
        return read_saved_key(saved)
    except (OSError, UnicodeError, ValueError):
        return ""


def read_key_file():
    for candidate in key_file_candidates():
        if candidate.is_file():
            try:
                return candidate.read_text(encoding="utf-8-sig").strip()
            except OSError:
                continue
    return ""


def read_api_key():
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key and IS_WINDOWS:
        key = read_windows_saved_key()
    if not key:
        key = read_key_file()
    if not key:
        raise RuntimeError(
            "Set DEEPSEEK_API_KEY, save the key with scripts/save-key.ps1 (Windows), "
            "or put it in ~/.config/deepseek/api-key.txt (or the path in DEEPSEEK_API_KEY_FILE)."
        )
    if not key.isascii() or not key.isprintable() or any(char.isspace() for char in key):
        raise RuntimeError("DeepSeek API key has invalid characters.")
    return key


def describe_http_error(exc, key):
    """Server message from an HTTP error body, shortened and without the key."""
    try:
        raw = exc.read() or b""
    except Exception:
        raw = b""
    text = raw.decode("utf-8", "replace").strip()
    try:
        payload = json.loads(text)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict) and error.get("message"):
            text = str(error["message"])
        elif isinstance(error, str):
            text = error
    except ValueError:
        pass
    if key:
        text = text.replace(key, "***")
    text = re.sub(r"sk-[A-Za-z0-9_-]{6,}", "sk-***", text)
    text = " ".join(text.split())
    if len(text) > ERROR_BODY_LIMIT:
        text = text[:ERROR_BODY_LIMIT] + "..."
    return text


def is_timeout(exc):
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    return isinstance(exc, URLError) and isinstance(exc.reason, (TimeoutError, socket.timeout))


def call_api(route, key, body=None, timeout=20):
    headers = {"Authorization": f"Bearer {key}"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")

    request = Request(f"{BASE_URL}/{route}", data=data, headers=headers)
    with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
        result = json.load(response)
    return result


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    models = commands.add_parser("models", help="list model IDs")
    chat = commands.add_parser("chat", help="send a request read from stdin")
    for name, sub in (("models", models), ("chat", chat)):
        sub.add_argument(
            "--timeout",
            type=float,
            default=DEFAULT_TIMEOUT[name],
            help=f"seconds to wait for the answer (default {DEFAULT_TIMEOUT[name]})",
        )
    chat.add_argument("--model", default=DEFAULT_MODEL)
    chat.add_argument("--max-tokens", type=int, default=512)
    chat.add_argument("--json", action="store_true", help="return a validated JSON object")
    args = parser.parse_args()

    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.command == "chat":
        if args.max_tokens < 1:
            chat.error("--max-tokens must be positive")
        prompt = sys.stdin.read().strip()
        if not prompt:
            chat.error("provide a prompt on stdin")

    key = ""
    try:
        key = read_api_key()
        if args.command == "models":
            result = call_api("models", key, timeout=args.timeout)
            print("\n".join(sorted({model["id"] for model in result["data"]})))
            return
        messages = [{"role": "user", "content": prompt}]
        body = {
            "model": args.model,
            "max_tokens": args.max_tokens,
            "messages": messages,
            "thinking": {"type": "disabled"},
        }
        if args.json:
            messages.insert(0, {"role": "system", "content": "Return a JSON object."})
            body["response_format"] = {"type": "json_object"}
        result = call_api("chat/completions", key, body, timeout=args.timeout)
        choice = result["choices"][0]
        text = choice["message"]["content"]
        finish = choice.get("finish_reason")
        if finish != "stop":
            if isinstance(text, str) and text.strip():
                print(text)
                sys.stdout.flush()
            parser.exit(
                EXIT_PARTIAL,
                f"DeepSeek stopped early (finish_reason={finish}); the answer above is partial "
                "but billed. Raise --max-tokens or shorten the request.\n",
            )
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("DeepSeek returned no text. Check the model and output limit.")
        if args.json:
            payload = json.loads(text)
            if not isinstance(payload, dict):
                raise RuntimeError("DeepSeek response is not a JSON object.")
        print(text)
    except HTTPError as exc:
        detail = describe_http_error(exc, key)
        parser.exit(1, f"DeepSeek HTTP {exc.code}" + (f": {detail}" if detail else "") + "\n")
    except (URLError, TimeoutError, socket.timeout) as exc:
        if is_timeout(exc):
            message = f"DeepSeek did not answer within {args.timeout:g} s (--timeout)."
            if args.command == "chat":
                message += " The answer may have been billed anyway: check the DeepSeek balance before retrying."
            parser.exit(1, message + "\n")
        reason = getattr(exc, "reason", exc)
        parser.exit(1, f"Could not reach DeepSeek: {reason}\n")
    except (ValueError, KeyError, IndexError, TypeError):
        parser.exit(1, "DeepSeek response could not be read.\n")
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
