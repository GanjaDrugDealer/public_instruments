# public_instruments

Общая библиотека скиллов без личных настроек. Скилл хранится один раз в `.claude/skills/<id>/`. Каталог `catalog.json` определяет, для чего он нужен и в какие агенты его можно установить.

У каждого скилла общей библиотеки есть чистая копия в публичном каталоге. При изменении скилла сверьте обе версии: приватные настройки, ключи и закрытые материалы не публикуются.

## Использование

Требуются Git и Python 3.10+. Запускайте команды из корня клона. На macOS и Linux при необходимости используйте `python3` вместо `python`.

```sh
python -X utf8 scripts/skills.py list
python -X utf8 scripts/skills.py list --category media
python -X utf8 scripts/skills.py plan --agent codex --id video-source-format
python -X utf8 scripts/skills.py install --agent codex --id video-source-format
python -X utf8 scripts/skills.py update
```

- `plan` ничего не меняет. `install` создаёт только недостающие ссылки на выбранные скиллы, без перезаписи файлов, папок или чужих ссылок. Без `--id` выбираются все совместимые скиллы; можно ограничить выбор через `--category`.
- Поддерживаемые цели: `codex` → `~/.agents/skills`, `claude` → `~/.claude/skills`, `antigravity` → `~/.gemini/config/skills`, `agy` → `~/.gemini/antigravity-cli/skills`. На Windows используются junction (локальный NTFS), на macOS/Linux — симлинки. `--skills-dir` позволяет проверить установку в отдельной папке.
- `update` обновляет только локальную чистую ветку `main`, которая отслеживает `origin/main`, и только fast-forward после проверки входящих коммитов. Старые ссылки подхватывают обновлённые файлы. Новый скилл подключается отдельной командой `install`; для обновлённого набора откройте новую сессию агента. Фоновая задача не создаётся.
- Если уже установлен одноимённый скилл из другой библиотеки, установщик остановится. Сначала вручную проверьте, где его исходник и кто им пользуется. Не удаляйте чужую папку ради установки.

## Добавление и публикация

Добавьте `.claude/skills/<id>/SKILL.md` с полями `name` и `description`. Зарегистрируйте скилл в `catalog.json`, затем запустите проверки:

```sh
python -X utf8 scripts/skills.py check
python -m unittest discover -s tests -v
git add <reviewed-files>
python -X utf8 scripts/skills.py check --staged
```

Перед отправкой ветки проверяется весь набор исходящих коммитов: `python -X utf8 scripts/skills.py check --range origin/main..HEAD` после `git fetch`. На первом коммите проверяйте `--ref HEAD`. Автоматические проверки не заменяют ревью содержимого. Подробнее: [как распределять и доставлять скиллы](docs/context/distribution.md).
