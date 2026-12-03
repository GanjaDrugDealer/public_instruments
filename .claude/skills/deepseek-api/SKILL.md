---
name: deepseek-api
description: Используй для получения списка моделей DeepSeek и одного текстового запроса или проверки ответа в формате JSON через официальный API.
---

# DeepSeek API

Скрипт `scripts/deepseek.py` работает на стандартной библиотеке Python. Ключ предоставь из доверенного локального хранилища только в окружение процесса как `DEEPSEEK_API_KEY`; в Git и журналы его не добавляй.

- `python scripts/deepseek.py models` сверяет доступные модели.
- `python scripts/deepseek.py chat --model deepseek-flash --max-tokens 512` читает утверждённый текст со stdin. Добавь `--json`, если нужен JSON-объект. После структурированного ответа проверь поля по схеме задачи.
- Скрипт не следует перенаправлениям и не показывает тело HTTP-ошибки. При 401 проверь доступ, при 429 лимит, при обрезанном ответе переоцени лимит токенов. Не отправляй личные или внутренние материалы без разрешения на передачу этому сервису.

[Список моделей](https://api-docs.deepseek.com/api/list-models/) · [Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/)
