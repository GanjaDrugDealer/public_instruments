"""Google desktop OAuth for the project Docs client (standard library only)."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import tempfile
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


opener = build_opener(NoRedirect)
BASE = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".config")
STORE_NAME = "google-docs-editing"


def find_store(base=BASE, env=os.environ):
    """Папка входа: GOOGLE_DOCS_STORE, новая папка или прежняя папка клиента `*-docs` с сессией."""
    if env.get("GOOGLE_DOCS_STORE"):
        return Path(env["GOOGLE_DOCS_STORE"])
    store = base / STORE_NAME
    if (store / "oauth-session").is_file():
        return store
    # Совместимость: раньше клиент хранил вход в папке со своим именем и суффиксом -docs.
    legacy = [p.parent for p in base.glob("*-docs/oauth-session") if p.is_file()]
    return legacy[0] if len(legacy) == 1 else store


STORE = find_store()
SESSION = STORE / "oauth-session"
# Docs — текст, предложения и ветки; Drive — закрытая копия документа (команда copy).
SCOPE = "https://www.googleapis.com/auth/documents https://www.googleapis.com/auth/drive"


def dpapi(data, decrypt=False):
    if os.name != "nt":
        return data
    method = "Unprotect" if decrypt else "Protect"
    script = (
        "Add-Type -AssemblyName System.Security; "
        "$b=[Convert]::FromBase64String([Console]::In.ReadToEnd()); "
        f"$r=[Security.Cryptography.ProtectedData]::{method}($b,$null,'CurrentUser'); "
        "[Console]::Write([Convert]::ToBase64String($r))"
    )
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                input=base64.b64encode(data), capture_output=True, timeout=15, check=True)
        return base64.b64decode(result.stdout, validate=True)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Шифрование DPAPI не ответило за 15 с. Повторите команду.") from exc
    except (subprocess.CalledProcessError, ValueError) as exc:
        action = "расшифровать сессию" if decrypt else "зашифровать сессию"
        raise ValueError(f"Не удалось {action} через DPAPI. Сессия читается только под той учётной "
                         "записью Windows, где выполнен login; при необходимости повторите login.") from exc


def exchange(fields):
    req = Request("https://oauth2.googleapis.com/token", data=urlencode(fields).encode())
    with opener.open(req, timeout=30) as response:
        return json.load(response)


def access_token():
    if not SESSION.is_file():
        raise ValueError("Сначала выполните login под своим аккаунтом Google.")
    if os.name != "nt" and SESSION.stat().st_mode & 0o077:
        os.chmod(SESSION, 0o600)  # прежние установки могли оставить файл читаемым для других
    try:
        saved = json.loads(dpapi(SESSION.read_bytes(), decrypt=True))
    except json.JSONDecodeError as exc:
        raise ValueError("Файл сессии повреждён. Повторите login.") from exc
    if not all(saved.get(k) for k in ("client_id", "client_secret", "refresh_token")):
        raise ValueError("В сохранённой сессии нет ключа обновления. Повторите login.")
    token = exchange(dict(saved, grant_type="refresh_token")).get("access_token")
    if not token:
        raise ValueError("Google не выдал ключ доступа. Повторите login.")
    return token


def login(path):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if "installed" not in cfg:
        raise ValueError("Нужен JSON OAuth-клиента типа Desktop app (раздел installed).")
    cfg = cfg["installed"]
    if not all(cfg.get(k) for k in ("client_id", "client_secret")):
        raise ValueError("В JSON клиента нет client_id или client_secret.")
    client = {k: cfg[k] for k in ("client_id", "client_secret")}
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            if parts.path != "/callback" or not hmac.compare_digest(query.get("state", [""])[0], state):
                self.send_error(404)
                return
            result.update(query)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Google response received. Return to the project.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        params = dict(client_id=client["client_id"], response_type="code", redirect_uri=redirect,
                      state=state, scope=SCOPE, access_type="offline", prompt="consent select_account",
                      code_challenge=challenge, code_challenge_method="S256")
        if not webbrowser.open("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)):
            raise ValueError("Не удалось открыть браузер для входа.")
        server.timeout = 1
        deadline = time.monotonic() + 600
        print("Ожидается личный вход в Google (до 10 минут).", flush=True)
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if "code" not in result:
        raise ValueError("Вход не завершён. Можно повторить login.")
    reply = exchange(dict(client, code=result["code"][0], grant_type="authorization_code",
                          redirect_uri=redirect, code_verifier=verifier))
    if not reply.get("refresh_token"):
        raise ValueError("Google не выдал refresh_token. Отзовите доступ приложения в настройках "
                         "аккаунта Google (Безопасность → Сторонние приложения) и повторите login.")
    saved = dpapi(json.dumps(dict(client, refresh_token=reply["refresh_token"])).encode())
    STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=STORE, delete=False) as tmp:
        tmp.write(saved)
    os.replace(tmp.name, SESSION)
    if os.name != "nt":
        # Вне Windows сессия хранится открытым текстом: доступ только владельцу.
        os.chmod(STORE, 0o700)
        os.chmod(SESSION, 0o600)
    print("Вход завершён.")
