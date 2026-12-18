"""Local IAM auth and one text request for a Yandex AI Studio subscription."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


RESPONSES_URL = "https://apps.ai.api.cloud.yandex.net/v1/responses"
TIMEOUT = 55
TOKEN_LIKE = re.compile(r"[A-Za-z0-9._~+/=-]{32,}")


class YandexAIError(RuntimeError):
    """An error safe to display without disclosing credentials."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def find_yc(executable=None):
    if executable is not None:
        resolved = shutil.which(os.path.expanduser(os.fspath(executable)))
    else:
        resolved = shutil.which("yc.exe" if os.name == "nt" else "yc")
    if not resolved:
        raise YandexAIError("Не найден официальный YC CLI. Проверь PATH или укажи --yc.")
    return str(Path(resolved).resolve())


def yc_command(args, *, executable=None, profile=None):
    command = [find_yc(executable), *args]
    if profile:
        command.extend(["--profile", profile])
    return command


def yc_read(args, *, executable=None, profile=None):
    command = yc_command((*args, "--no-browser"), executable=executable, profile=profile)
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
        )
    except subprocess.TimeoutExpired:
        raise YandexAIError("YC CLI не ответил за 25 секунд. Проверь сеть и вход.") from None
    except OSError:
        raise YandexAIError("Не удалось запустить YC CLI.") from None
    if result.returncode:
        if "yc_logs" in result.stderr and "mkdir" in result.stderr:
            raise YandexAIError("YC CLI не может записать журналы в текущий временный каталог.")
        reason = stderr_reason(result.stderr)
        raise YandexAIError(
            f"YC CLI вернул ошибку (код {result.returncode}){': ' + reason if reason else ''}. "
            "Проверь профиль через yc config profile list "
            "и при необходимости запусти подкоманду init этого скрипта в своём терминале."
        )
    return result.stdout.strip()


def stderr_reason(stderr):
    """Last non-empty stderr line with token-like strings masked."""
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    if not lines:
        return ""
    return TOKEN_LIKE.sub("***", lines[-1])[:300]


def get_iam_token(*, executable=None, profile=None):
    """Obtain a usable token from YC CLI without printing or writing it."""
    token = yc_read(("iam", "create-token"), executable=executable, profile=profile)
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        raise YandexAIError("YC CLI не вернул IAM-токен. Проверь вход через yc init.")
    return token


def ask_model(prompt, *, model, folder_id=None, executable=None, profile=None, timeout=TIMEOUT):
    """Send one text prompt using the subscription endpoint."""
    if not prompt.strip():
        raise YandexAIError("Передай текст запроса через stdin.")
    if folder_id is None:
        folder_id = yc_read(("config", "get", "folder-id"), executable=executable, profile=profile)
    if not re.fullmatch(r"[a-zA-Z0-9-]+", folder_id):
        raise YandexAIError("Выбери каталог подписки в yc init или передай --folder-id.")

    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,120}", model):
        raise YandexAIError("Укажи идентификатор модели, не URL.")
    body = json.dumps(
        {"model": f"gpt://{folder_id}/{model}/latest", "input": prompt, "store": False}
    ).encode("utf-8")
    opener = build_opener(NoRedirect())
    for attempt in range(2):
        token = get_iam_token(executable=executable, profile=profile)
        request = Request(
            RESPONSES_URL,
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                result = json.load(response)
            break
        except HTTPError as error:
            status = error.code
            error.close()
            if status == 401 and attempt == 0:
                continue
            hint = {
                401: " Проверь вход под владельцем подписки.",
                403: " Проверь подписку, каталог и права пользователя.",
                429: " Проверь лимиты подписки и количество одновременных запросов.",
            }.get(status, "")
            raise YandexAIError(f"Yandex AI Studio вернул HTTP {status}.{hint}") from None
        except (URLError, OSError) as error:
            reason = getattr(error, "reason", None) or error
            if isinstance(reason, TimeoutError):
                raise YandexAIError(
                    f"Yandex AI Studio не ответил за {timeout} с. Увеличь --timeout."
                ) from None
            raise YandexAIError(
                f"Не удалось получить ответ Yandex AI Studio по сети: {reason}"
            ) from None
        except (UnicodeError, ValueError):
            raise YandexAIError("Yandex AI Studio вернул некорректный JSON.") from None

    status = result.get("status") if isinstance(result, dict) else None
    if status != "completed":
        if status in ("failed", "incomplete", "cancelled", "queued", "in_progress"):
            raise YandexAIError(f"Yandex AI Studio завершил запрос со статусом {status}.")
        raise YandexAIError("В ответе Yandex AI Studio нет ожидаемого статуса.")
    for item in reversed(result.get("output", [])):
        if item.get("type") == "message":
            output = "\n".join(
                part["text"] for part in item.get("content", []) if part.get("type") == "output_text"
            )
            if output:
                return output
            break
    raise YandexAIError("В итоговом сообщении Yandex AI Studio нет текста.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yc", help="Path to the YC CLI executable")
    parser.add_argument("--profile", help="YC CLI profile name")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init", help="Sign in to Yandex Cloud from your terminal")
    commands.add_parser("check", help="Check IAM token issuance without displaying the token")
    ask = commands.add_parser("ask", help="Send one prompt via the subscription API")
    ask.add_argument("--folder-id", help="Subscription folder ID, defaults to the YC CLI profile")
    ask.add_argument("--model", required=True, help="Model identifier available in the selected folder")
    ask.add_argument(
        "--timeout", type=float, default=TIMEOUT, help=f"HTTP timeout, seconds (default: {TIMEOUT})"
    )
    args = parser.parse_args(argv)
    yc = {"executable": args.yc, "profile": args.profile}
    try:
        if args.action == "init":
            command = yc_command(("init",), **yc)
            try:
                return subprocess.run(command).returncode
            except OSError:
                raise YandexAIError("Не удалось запустить YC CLI.") from None
        elif args.action == "check":
            get_iam_token(**yc)
            print("IAM token OK")
        elif args.action == "ask":
            if sys.stdin.isatty():
                ask.error("pipe the prompt through stdin")
            if args.timeout <= 0:
                ask.error("--timeout must be positive")
            print(
                ask_model(
                    sys.stdin.read(),
                    model=args.model,
                    folder_id=args.folder_id,
                    timeout=args.timeout,
                    **yc,
                )
            )
    except YandexAIError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
