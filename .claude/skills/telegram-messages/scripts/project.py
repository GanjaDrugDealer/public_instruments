"""Run messages.py commands through the work project's server Telethon client over SSH.

Same arguments as messages.py. Environment (required): TG_BOT_PROJECT, TG_BOT_REMOTE_USER,
TG_BOT_REMOTE_APP; optional TG_BOT_REMOTE_PYTHON (default: <parent of TG_BOT_REMOTE_APP>/venv/bin/python).
Exit codes: 0 ok; 2 bad arguments or settings, nothing sent; 3 timeout; 4 transport unavailable,
nothing sent; 5 send outcome unknown; other - remote failure, reason in stderr.
"""
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from messages import arguments, outcome, perform

TIMEOUT = 45
TAIL = 20
STOP = "Остановись и сообщи пользователю; не обходи через GUI без его согласия."


async def remote(opts, app):
    sys.path.insert(0, app)
    from common import API_FILE, SESSION_FILE, client
    c = client(SESSION_FILE.read_text().strip(), json.loads(API_FILE.read_text()), flood_sleep=0)
    try:
        await c.connect()
        print(json.dumps(await perform(c, opts), ensure_ascii=False))
        return 0
    except Exception as error:
        code, text = outcome(error, opts)
        print(text, file=sys.stderr)
        return code
    finally:
        await c.disconnect()


# settings() and transport() are copied from telegram-bot-control/scripts/bot.py (same variables
# and errors); keep both copies in step.
def settings(env):
    """Return (project, user, app, python) from the environment or raise ValueError."""
    missing = [name for name in ("TG_BOT_PROJECT", "TG_BOT_REMOTE_USER", "TG_BOT_REMOTE_APP")
               if not env.get(name, "").strip()]
    if missing:
        raise ValueError("Не заданы переменные окружения: " + ", ".join(missing)
                         + ". Значения — в справочнике привязок установки; если его нет, "
                           "спроси пользователя.")
    project = Path(env["TG_BOT_PROJECT"].strip()).expanduser()
    if not (project / "main.py").is_file():
        raise ValueError(f"TG_BOT_PROJECT: в каталоге нет main.py рабочего проекта. {STOP}")
    user = env["TG_BOT_REMOTE_USER"].strip()
    app = env["TG_BOT_REMOTE_APP"].strip().rstrip("/")
    python = env.get("TG_BOT_REMOTE_PYTHON", "").strip() or app.rsplit("/", 1)[0] + "/venv/bin/python"
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
        raise ValueError("TG_BOT_REMOTE_USER: нужно имя пользователя службы на сервере")
    for name, value in (("TG_BOT_REMOTE_APP", app), ("TG_BOT_REMOTE_PYTHON", python)):
        if not re.fullmatch(r"(/[A-Za-z0-9_.-]+)+", value):
            raise ValueError(f"{name}: нужен абсолютный путь на сервере без пробелов")
    return project, user, app, python


def transport(project):
    """Return the bash and SSH wrapper paths declared by the project's main.py."""
    os.chdir(project)
    sys.path.insert(0, str(project))
    try:
        from main import BASH, SSH_SCRIPT
    except Exception as error:
        raise ValueError(f"main.py рабочего проекта не отдал BASH и SSH_SCRIPT "
                         f"({type(error).__name__}: {error}). {STOP}")
    if not Path(SSH_SCRIPT).is_file():
        raise ValueError(f"Скрипт SSH рабочего проекта не найден. {STOP}")
    return BASH, SSH_SCRIPT


def tail(data):
    lines = data.decode("utf-8", "replace").strip().splitlines()
    return "\n".join(lines[-TAIL:])


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    opts = arguments(argv)
    sending = opts["action"] == "send"
    try:
        project, user, app, python = settings(os.environ)
        bash, ssh_script = transport(project)
    except ValueError as error:
        print(f"{error} Ничего не отправлено.", file=sys.stderr)
        return 2
    program = "\n".join(("import asyncio, json, sys", inspect.getsource(perform), inspect.getsource(outcome),
                         inspect.getsource(remote), f"sys.exit(asyncio.run(remote({opts!r}, {app!r})))"))
    try:
        result = subprocess.run([bash, ssh_script, f"sudo -n -u {user} {python} -X utf8 -"],
                                input=program.encode(), capture_output=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        print(f"Таймаут {TIMEOUT} с. " + ("Исход отправки неизвестен: прочитай историю (read) перед повтором."
              if sending else "Чтение не завершилось: сервер или SSH не отвечает. " + STOP), file=sys.stderr)
        return 3
    except OSError as error:
        print(f"Транспорт рабочего проекта не запустился ({type(error).__name__}: {error}). "
              f"Ничего не отправлено. {STOP}", file=sys.stderr)
        return 4
    if result.returncode == 255:
        print(f"SSH не подключился к серверу: ничего не отправлено. {STOP}\n{tail(result.stderr)}",
              file=sys.stderr)
        return 4
    if result.returncode:
        hint = ("" if result.returncode == 2 or not sending
                else "\nПрочитай историю (read) перед повтором: отправка могла пройти.")
        print(f"Серверный клиент завершился с кодом {result.returncode}:\n{tail(result.stderr)}{hint}",
              file=sys.stderr)
        return result.returncode
    try:
        data = json.loads(result.stdout)
    except ValueError:
        print("Сервер вернул не JSON:\n" + tail(result.stdout) + "\n" + tail(result.stderr)
              + ("\nПрочитай историю (read) перед повтором." if sending else ""), file=sys.stderr)
        return 5 if sending else 1
    print(json.dumps(data, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
