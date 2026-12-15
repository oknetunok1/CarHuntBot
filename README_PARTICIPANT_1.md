# Car Hunt — комплект участника №1

Этот комплект реализует зону участника №1 по ТЗ Car Hunt v2.0: Telegram-бот, FastAPI, авторизацию Telegram Mini App, четыре экрана интерфейса и тесты.


> **Не требуется устанавливать Python или uv, чтобы просто загрузить эти файлы в GitHub.** Сначала распакуйте ZIP и загрузите его содержимое через GitHub → Add file → Upload files. Подробные шаги находятся в `UPLOAD_TO_GITHUB.md`. Установка Python/uv нужна только на машине или сервере, который будет запускать приложение.

## Что входит

- `main.py` — запуск Telegram polling, регистрация команд, кнопка Mini App в меню Telegram.
- `bot/` — команды, приём одиночного фото, ранняя проверка дубликата, пагинация личной коллекции, форматтер результата для worker.
- `api.py` — FastAPI: `/health`, `/api/meta`, `/api/profile`, `/api/collection`, `/api/leaderboard`, `/api/captures/{id}/photo`.
- `config.py` — настройки из `.env` и проверка токена.
- `integration.py` — адаптер к контрактам `database.repository` участника №2.
- `shared/schemas.py` — `RecognitionTaskV1` и `Recognition` по общему DTO из ТЗ.
- `web/` — Mini App: главная, коллекция, рейтинг, профиль; авторизованная загрузка фото.
- `dev_support.py` — временный in-memory режим для проверки меню, API и пустых экранов до появления модуля БД участника №2.
- `tests/` — автоматические тесты.

## Честное разделение режимов

### До появления кода участников №2 и №3

Установи `APP_MODE=demo` в `.env`. В этом режиме можно запустить Telegram-бота и FastAPI, проверить `/start`, `/help`, `/collection`, `/profile`, `/leaderboard`, авторизацию Mini App и четыре экрана. Данные демонстрационного репозитория хранятся только в памяти процесса и исчезают после перезапуска.

В demo mode фотографии намеренно не отправляются на распознавание и не обещают начисления очков: для этого нужны настоящий `database/repository.py` участника №2 и `messaging/producer.py` участника №3.

### После появления кода участников №2 и №3

Проверь, что:

- `database/repository.py` реализует методы из `integration_contract.md` / ТЗ;
- `messaging/producer.py` предоставляет `async publish_task(task)`, который возвращается после publisher confirm и mandatory routing.

Затем установи `APP_MODE=production`. Бот и API будут использовать настоящий общий SQLite-репозиторий, а приём фото — реальный RabbitMQ producer. Не копируй demo-реализацию в папку `database/`.

## Перенос

Распакуй архив **в корень** репозитория `CarHuntBot`, сохраняя пути. Архив не содержит файлов, принадлежащих участникам №2 и №3: не удаляй `database/`, `game/`, `recognition/`, `messaging/`, `scripts/`, `data/`.

В комплект включены обновлённые `pyproject.toml`, `.env.example`, `.gitignore`, `.python-version` и исходный lock-файл, который был передан для анализа. Поскольку в `pyproject.toml` добавлены FastAPI/Uvicorn/httpx, `uv.lock` нужно пересоздать локально после распаковки. Для этого в корне проекта запусти:

```powershell
.\prepare_participant1.ps1
```

Скрипт автоматически выполнит `uv lock`, `uv sync --locked`, тесты, Ruff и проверку JavaScript. Это не ручное редактирование lock-файла: `uv` обновит его автоматически. Закоммить обновлённый `uv.lock` в GitHub вместе с кодом.

## Настройка Windows

1. Установи Python 3.12 и `uv`.
2. В корне проекта создай локальный файл `.env`:

```powershell
Copy-Item .env.example .env
```

3. Открой `.env` и вставь **новый токен**, полученный через `@BotFather`, в `TELEGRAM_BOT_TOKEN`. Не вставляй токен в Python-файлы и не загружай `.env` в Git.
4. Оставь `APP_MODE=demo` до появления репозитория №2 и producer №3.
5. Пока HTTPS URL Mini App не настроен, `MINI_APP_URL` оставь пустым. Для открытия Mini App из Telegram нужен публичный HTTPS URL, направленный на порт 8000.

## Запуск в demo mode

Терминал №1 — Telegram-бот:

```powershell
uv run python main.py
```

Терминал №2 — API:

```powershell
uv run uvicorn api:app --host 127.0.0.1 --port 8000
```

Проверь в браузере `http://127.0.0.1:8000/health`: должен вернуться `{"status":"ok"}`. `http://127.0.0.1:8000/` откроет интерфейс, но авторизованные данные доступны только из Telegram Mini App с валидным `initData`.

Для открытия Mini App из Telegram потребуется HTTPS-туннель (например, Cloudflare Quick Tunnel) на локальный порт 8000. Полученный HTTPS-адрес укажи в `MINI_APP_URL` и перезапусти бота/API. Настройку туннеля и окружения общего стенда по ТЗ координирует участник №3.

## Проверки

```powershell
uv run pytest -q
uv run ruff check .
node --check web/app.js
```

Тесты проверяют HMAC Telegram initData, срок действия и подмену пользователя, приватность коллекций/фото, ответы API, форматтер worker и demo-репозиторий. Это не заменяет сквозной прогон с реальным Telegram, RabbitMQ и общей SQLite.
