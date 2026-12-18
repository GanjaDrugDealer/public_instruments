# Возобновляемая проверка

Работай в своей папке данных вне Git, скрипт вызывай по полному пути. Python 3.10+. На входе UTF-8 JSONL, одна строка на сочетание URL, роли и проверяемого утверждения.

```json
{"url":"https://example.org/?doc=1","role":"answer","claim":"Дата принятия акта"}
```

Роли article, answer, candidate. Команда планирует работу, чтение выполняет агент. Параметры URL сохраняются буквально.

```sh
cd <рабочая-папка>
python -B -X utf8 <папка-скилла>/scripts/sources.py plan checks.db input.jsonl
python -B -X utf8 <папка-скилла>/scripts/sources.py save checks.db checked.jsonl
python -B -X utf8 <папка-скилла>/scripts/sources.py plan checks.db input.jsonl --fresh
```

Пройди задания с cached=false. Поле pause с pause_since стоит у всех заданий хоста, если последняя запись по нему — challenge или rate_limit: не обращайся к этому домену до паузы или прохождения проверки пользователем. Итог в stderr считает paused. hint показывает успешный способ, проверь его применимость к новому документу. После каждого результата сохрани исходную строку с дополнительными полями. Исключи данные авторизации.

```json
{"url":"https://example.org/?doc=1","role":"answer","claim":"Дата принятия акта","final_url":"https://example.org/?doc=1","doc":"act-1-v2","route":"chrome","access":"read","coverage":"partial","verdict":"uncertain","origin":"primary","published":null,"edited":null,"excerpt":"Приложение 1","evidence":"page.txt","reason":"Дата в отрывке отсутствует","content_verified":true,"wait_for":"article"}
```

- Обязательны всегда: url, role, claim, access, coverage, verdict, origin, route. При access, отличном от read, ставь coverage=none, verdict=unchecked, origin=unknown, если первичность не установлена. При access=read нужны ещё doc, final_url, excerpt и evidence.
- access — read, blocked, error, challenge, rate_limit.
- coverage — full, partial, none. verdict — supports, contradicts, uncertain, unchecked. Для вывода укажи reason.
- origin — primary, secondary, unknown. route — direct, chrome, proxy-chrome, clean-ip, telegram-messages, local.
- doc — установленный идентификатор документа и версии. evidence — путь к существующему локальному доказательству. Относительный путь считается от папки входного JSONL, в базу пишется абсолютный. Только после сверки содержания ставь content_verified=true. Укажи wait_for для динамической загрузки.

save сначала проверяет весь файл. При ошибке пишет «строка N, поле X», выходит с кодом 2 и ничего не сохраняет. Повторный save того же файла не дублирует уже сохранённые строки: в stdout итог rows, saved, already_saved. Повтори plan после остановки. Строки, URL, задания и документы с действующим кэшем считаются отдельно. История сохраняется. Время записи — Стамбул. Кэш действует 14 дней по умолчанию, срок задаётся через --days. Для свежего запроса используй --fresh, сохранённый результат виден в previous.
