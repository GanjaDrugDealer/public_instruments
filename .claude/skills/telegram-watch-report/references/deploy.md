# Развёртывание сборщика

Плейсхолдеры в угловых скобках замени значениями своей установки. Шаблон службы рассчитан на Linux с systemd; сверь его на сервере командой `systemd-analyze verify <файл>` до запуска.

1. Установи подтверждённый хост, пользователя для фонового процесса и каталог уже работающего адаптера `common.py`. Адаптер предоставляет `API_FILE`, `SESSION_FILE` и `client(session, api, receive_updates=False, flood_sleep=0)`. Сессия остаётся на сервере. `<PYTHON>` — интерпретатор окружения, где установлен Telethon.
2. Проверь доступную память, нагрузку, диск и отсутствие дублирующей службы. Создай отдельный приватный каталог состояния: `install -d -m 700 -o <SERVICE_USER> <STATE_DIR>`. На каждое наблюдение нужен новый каталог.
3. Пересчитай срок. Пользователь называет время Стамбула (UTC+3): запиши его со смещением, например `2030-01-31T21:00:00+03:00`. Сборщик сам переведёт срок в UTC; время без смещения он отклонит.
4. Скопируй `scripts/watch.py` в `<SKILL_DIR>/scripts/` на сервере и проверь `<PYTHON> -B <SKILL_DIR>/scripts/watch.py --self-test`.
5. Создай службу по шаблону ниже и запусти её: `systemctl daemon-reload`, затем `systemctl start <UNIT_NAME>`. Не включай автозапуск (`enable`): наблюдение разовое.
6. Проверь запуск. Первая запись — исходная отметка истории, не новое событие. Убедись, что она появилась, число опросов растёт, целевой бот совпадает, а после контрольного перезапуска `systemctl restart <UNIT_NAME>` продолжается тот же счётчик. Для теста восстановления не меняй службы VPN и Telegram-бота.
7. Сводку считывай по существующему защищённому каналу (команды ниже). Не открывай новый порт и не переноси ключ с рабочего ПК ради доставки. Если чтение отчёта зависит от ПК, явно скажи об этом: остановка ПК не равна остановке сервера.

## Шаблон службы

Файл `/etc/systemd/system/<UNIT_NAME>.service`:

```ini
[Unit]
Description=Read-only Telegram watch for @<BOT>
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=<SERVICE_USER>
ExecStart=<PYTHON> -B <SKILL_DIR>/scripts/watch.py --bot @<BOT> --end-utc <END_ISO> --state-dir <STATE_DIR> --client-dir <ADAPTER_DIR>
Restart=on-failure
RestartSec=60
RestartPreventExitStatus=2
RuntimeMaxSec=<SECONDS_TO_END_PLUS_300>
MemoryMax=200M
CPUQuota=20%
NoNewPrivileges=yes
PrivateTmp=yes
```

## Коды возврата и перезапуск

| Код | Значение | Действие службы |
|---|---|---|
| 0 | Срок истёк, фаза `finished` | Не перезапускать |
| 1 | Временный сбой: сеть или лимит Telegram | Перезапуск через `RestartSec` |
| 2 | Постоянный сбой: неверные аргументы, чужой каталог состояния, бот не найден или не совпал, сессия не авторизована, адаптер не импортируется | `RestartPreventExitStatus=2` оставляет службу остановленной |

При лимите Telegram, в том числе на старте, сборщик записывает `phase: rate_limited` и `resume_after_utc`. После перезапуска он ждёт до этого времени и только потом обращается к Telegram. Без `RestartPreventExitStatus=2` служба бесконечно перезапускалась бы при неверной цели. Причину кода 2 покажут `journalctl -u <UNIT_NAME> -n 20` и поле `current_error`.

## Чтение сводки

- На сервере: `sudo -u <SERVICE_USER> <PYTHON> -B <SKILL_DIR>/scripts/watch.py --summary <STATE_DIR>/status.json`.
- С рабочей машины через готовый SSH-доступ: `ssh <HOST_ALIAS> "sudo -u <SERVICE_USER> cat <STATE_DIR>/status.json" | python -B -X utf8 scripts/watch.py --summary -`.

Сводка печатает время с пометкой «Стамбул» и предупреждает, если отметка сборщика устарела. В самом `status.json` время хранится в UTC. Состояние службы — `systemctl status <UNIT_NAME>`.

Сбой проверки не означает сбой чтения на сервере. По завершении проверь фазу и последнюю успешную отметку. Не возобновляй работу без нового срока.
