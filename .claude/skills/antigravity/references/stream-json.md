# agy без диалога: формат вызова, ответа и ошибок

Формат вызова и ответа записан на agy 1.4.2 (Linux, 10.2026). Ключи и подкоманды сверены по `agy --help`
версии 1.5.32 (Windows, 18.12.2026, Стамбул); сам формат stream-json на 1.5.32 заново не снимался — при первом
вызове сверь строку `event=result`. Реализация — `scripts/agy.py`.

## Ключи (`agy --help`, главное)

| Ключ | Зачем |
|---|---|
| `-p` / `--print` | один запрос без диалога; `-p=` — пустой, сам запрос придёт через stdin (stream-json) |
| `--input-format stream-json` | stdin — по строке NDJSON на сообщение; требует `--output-format stream-json` |
| `--output-format text\|json\|stream-json` | `json` — один объект (картинки), `stream-json` — события построчно (тексты) |
| `--model` | имя из `agy models`; в 10.2026 были `gemini-3.8-flash-high\|medium\|low`, `claude-sonnet-4-6`, `claude-opus-4-6-thinking`, `gpt-oss-120b-medium` |
| `--effort none\|low\|medium\|high\|xhigh\|max` | глубина рассуждений; больше — дольше и дороже |
| `--json-schema` | схема строкой или путём к файлу; в stream-json действует на итоговый ответ |
| `--print-timeout 280s` | предел времени agy (по умолчанию 0 — ждать сколько угодно) |
| `--disable-slash-commands` | не раскрывать `/команды` и скиллы в тексте промпта |
| `--conversation <id>` (`-r`, `--resume`), `--continue` (`-c`) | продолжить разговор по ID или последний |
| `--add-dir <папка>` | добавить папку в рабочую область (можно несколько раз) |
| `--settings <JSON или файл>` | настройки `settings.json` только на этот запуск, не сохраняются |
| `--sandbox` | песочница с ограничениями терминала |
| `--mode accept-edits\|auto\|plan` | режим работы агента |
| `--log-file` | свой путь журнала CLI |
| `--dangerously-skip-permissions` | **не использовать** в автоматике |

`--add-dir`, `--settings`, `--sandbox` и `--mode` взяты из справки 1.5.32, в работе не проверены.

Подкоманды 1.5.32: `models`, `usage`, `login`, `logout`, `update`, `changelog`, `conversations` (list, clean,
compact), `mcp`, `plugin`, `agents`, `install`, `remote-control`, `acp`, `help`.

- `agy usage [--json | --output-format text|json|stream-json]` — квота аккаунта. Формат вывода не сверен:
  проверь при первом вызове. `scripts/agy.py` читает прежний путь `agy -p /usage`.
- `agy login [--no-browser] [--status]` — вход; `--status` только проверяет (код 0 — вошёл, 1 — нет).
  `agy logout` — выход с очисткой сохранённого входа. Вход и выход выполняет человек.

## Текст по схеме

```
agy -p= --input-format stream-json --output-format stream-json \
    --model gemini-3.8-flash-medium --effort medium --json-schema "$SCHEMA" --print-timeout 280s
```

stdin — одна строка: `{"event":"user","message":{"content":"<промпт целиком>"}}`.

stdout — события по строке. Нужные:

```
{"event":"step_update","step_update":{"step_index":6,"state":"DONE","step_type":"tool","tool_name":"view_file"}}
{"event":"result","result":{"conversation_id":"…","status":"SUCCESS","response":"{\"claims\": []}",
 "num_turns":1,"usage":{"input_tokens":14290,"output_tokens":429,"thinking_tokens":0}}}
```

- `result` **вложен** (`{"event":"result","result":{…}}`). Плоский разбор с тестами на поддельном формате
  выглядит зелёным и не работает: формат сверяй с настоящим выводом.
- Ответ — `result.structured_output` или `result.response`; часто JSON строкой, иногда в ```` ```json ````.
- Пустой ответ при событии `finish` с `tool_info.parameters` — ответ там.
- `step_type: tool` (кроме `finish`) или `num_turns > 1` — модель звала инструменты: в журнал `tools_used`.
- `status`: `SUCCESS` / `ERROR`; ошибка — `result.error` и stderr.
- Нет строки `result` — agy не дошёл до ответа: вход, сеть, таймаут. Хвост событий (без `user_input`, ≤ 4 КБ) —
  в журнал для разбора.

## Промпт

- Весь контекст — в промпте: документы, тексты источников (скачивает код), вывод проверок. Ссылки модель не
  открывает.
- Запрет инструментов — в начале и в конце:
  «Ты работаешь без инструментов: всё нужное — ниже. Не открывай, не ищи, не запускай и не записывай. Где роль
  велит прочитать или запустить — результат уже приведён ниже. Сразу верни JSON по схеме». Хвост:
  «=== ОТВЕТ === Инструментов нет: … Сразу верни JSON по схеме: поле X — …».
- Роли, написанные для агента с инструментами, — через адаптер: «прочитай файл» → «раздел ниже», «запиши файл» →
  «верни в поле `post`».
- Итог («чисто / есть ошибки») считает код по полям ответа; модельный `status` в ответе игнорировать
  (Sonnet при двух расхождениях ответил `CLEAN`).

## Картинка

```
agy -p "<промпт>" --model gemini-3.8-flash-low --effort low --output-format json --print-timeout 280s
→ {"conversation_id":"<uuid>","status":"SUCCESS","response":"…","usage":{"total_tokens":…}}
```

Файл — новейший `~/.gemini/antigravity-cli/brain/<uuid>/*.{jpg,jpeg,png,webp}`. Генератор работает субагентом;
его 429 — `RESOURCE_EXHAUSTED` в `brain/*/.system_generated/logs/transcript.jsonl` с текстом «reset after ~N hours»
или «reset after 4h29m54s» (разбирай оба вида).

- Образец (логотип) — файлом в рабочей папке agy, в промпте: «Pass the file <путь> to the image generation tool
  as an input image; do not modify the logo». `agy.py image --ref` делает это сам.
- `low`/`low` — меньше рассуждений вокруг генератора и меньше расход Gemini. Один вызов иногда даёт 2–4 файла
  (варианты `v2`, `v3`): считай файлы, а не вызовы. Замер на подписке Pro — около 12 файлов за окно 5 ч, сброс
  через 5 ч от первой картинки окна.
- `brain/` чисти (старше 14 дней). Нужна страховка — запасной генератор вне Google.

## Ошибки и квота

- 429-признаки: `\b429\b`, `RESOURCE_EXHAUSTED`, `exhausted your capacity`, `rate limit` — **только в stderr и
  `result.error`**. В ответе и счётчиках «429» встречается само (14290 токенов) — ложный блок.
- Блок — файл `{"until": <unix>, "reason": …}`; пока не истёк, agy не звать. Срок: сброс группы из `/usage`, если
  остаток там < 5 % (в том числе ровно 0); иначе «reset after …» из ошибки; иначе 6 ч (текст) / 24 ч (картинки).
- `/usage` кэшировать 10 мин; нет строк «Limit Remaining» — считать «нет данных» и не звать (обычно слетел вход).

## Замеры расхода (Pro, если не сказано иное)

| Что | Токены | Время | Квота |
|---|---|---|---|
| Фактчек поста, Gemini 3.8 Flash high | ~35 тыс. | 138 с | не сдвинулась |
| То же, Flash medium | ~18 тыс. | 38 с | не сдвинулась |
| То же на Starter | ~47 тыс. | 59 с | 3 % недели |
| Claude Sonnet 4.6 | ~18 тыс. | 22 с | 3 % окна 5 ч, 2 % недели |
| Код по ТЗ (агент с инструментами, Flash high, 8,7 мин) | — | — | 3 % окна 5 ч Gemini |
| Наценка любого вызова | ~11,8 тыс. входных | — | — |
| Картинка | — | — | своя скрытая квота (Pro — окно 5 ч, Starter — ~7 в неделю) |

Вывод: текст на Gemini Flash квоту почти не двигает — тесты гоняй на тексте и на подставных процессах.
Claude в agy — только по необходимости. Неудачные попытки картинок едят текстовую квоту Gemini.
