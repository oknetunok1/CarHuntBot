# Car Hunt

Car Hunt — командная игра в Telegram. Игрок фотографирует автомобиль, бот распознаёт его, сверяет результат с каталогом и начисляет очки. Найденные машины появляются в личной коллекции, а очки учитываются в общем рейтинге.

## Как играть

1. Открой [@CarHuntGameBot](https://t.me/CarHuntGameBot) и отправь `/start`.
2. Пришли **одну фотографию автомобиля** обычным фото в личный чат бота. Бот подтвердит приём и пришлёт результат отдельным сообщением.
3. Открой **Car Hunt** через меню бота или кнопку под свежим `/start`. На главной видны очки, место и последние находки. В **Коллекции** хранится гараж, в **Рейтинге** видны результаты игроков, в **Профиле** отображается личная статистика.

| Команда | Что показывает |
| --- | --- |
| `/help` | Правила и подсказки |
| `/collection` | Твои находки |
| `/profile` | Очки и статистику |
| `/leaderboard` | Общий рейтинг |

Количество очков зависит от редкости автомобиля, которую игра рассчитывает по цене в каталоге. Учитывается каждое новое засчитанное фото. Повтор того же снимка у одного игрока очков не добавляет. Если марку и модель определить не удалось или в каталоге нет подходящей записи, бот сообщает об этом.

## Запуск своего стенда

Понадобятся **Docker Engine и Docker Compose v2**, токен бота от [@BotFather](https://t.me/BotFather) и доступ к модели для реального распознавания. Для разработки и тестов используются Python 3.12 и `uv`.

### 1. Настрой окружение

Если `.env` ещё нет, скопируй шаблон из корня проекта в PowerShell.

```powershell
Copy-Item .env.example .env
```

Заполни локальный `.env`.

| Параметр | Значение |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Токен бота от BotFather |
| `BOT_USERNAME` | Имя бота без `@` |
| `RABBITMQ_PASSWORD` | Собственный пароль из URL-безопасных символов |
| `MINI_APP_URL` | Публичный HTTPS-адрес API. Можно добавить после запуска туннеля |
| `CATALOG_CSV` | `/app/data/cars_fixture.csv` для тестов или `/app/data/cars.csv` для полного каталога |

Режим `LLM_MODE=stub` из шаблона нужен для проверки цепочки. В нём на фото возвращается тестовый Porsche 911 Turbo S. Для игры с реальным распознаванием на стенде используется Yandex AI Studio:

```dotenv
LLM_MODE=live
LLM_PROVIDER=yandex
YANDEX_FOLDER_ID=
YANDEX_API_KEY=
YANDEX_VISION_MODEL=qwen3.6-35b-a3b
```

Укажи ID каталога и секретный API-ключ сервисного аккаунта. Для ручной настройки нужны роль `ai.languageModels.user` и область действия `yc.ai.foundationModels.execute`. [Создание API-ключа Яндекса](https://aistudio.yandex.ru/ru/docs/ai-studio/quickstart/)

Для OpenRouter задай `LLM_PROVIDER=openai`, `LLM_BASE_URL=https://openrouter.ai/api/v1/chat/completions`, `LLM_MODEL` и `LLM_API_KEY`. Для прямых API OpenAI и Anthropic используй соответственно `openai` и `anthropic` и оставь `LLM_BASE_URL` пустым. Если из контейнеров нужен прокси, для Telegram используется `TELEGRAM_PROXY_URL`, а для OpenRouter, OpenAI и Anthropic — `LLM_PROXY_URL`.

Полный каталог положи в `data/cars.csv` и укажи его в `CATALOG_CSV` до запуска. В репозитории есть небольшая тестовая выборка. Формат и источники описаны в [документации каталога](docs/catalog.md).

### 2. Запусти сервисы

```sh
docker compose up --build -d --wait
docker compose ps
curl http://127.0.0.1:8000/health
```

`db-init` создаёт SQLite и импортирует каталог, затем запускаются RabbitMQ, API, бот и воркер. У API проверка `/health` должна вернуть `{"status":"ok"}`. Если поменял каталог на работающем стенде, выполни `docker compose run --rm --no-deps db-init`.

### 3. Подключи Mini App

На стенде используется **Tailscale Funnel**. Войди в Tailscale на хосте, где доступен локальный порт API, и выполни:

```sh
tailscale funnel --bg 8000
```

Подтверди включение Funnel по ссылке, если Tailscale попросит. Проверь публичный URL через `/health`, укажи его в `MINI_APP_URL` и примени настройки:

```sh
docker compose up -d --no-deps bot
```

Если задан другой `API_HOST_PORT`, используй его вместо `8000`. Для Mini App достаточно опубликовать API. RabbitMQ и SQLite остаются локальными. Адрес Funnel привязан к узлу, а доступность зависит от работы хоста, Docker и Tailscale. Для отдельного сервера подойдёт и HTTPS reverse proxy. [Документация Tailscale Funnel](https://tailscale.com/docs/reference/tailscale-cli/funnel)

## Архитектура

```text
Фото → Telegram-бот → RabbitMQ → воркер ↔ модель распознавания
                                  воркер → каталог и начисления → SQLite
                                         Telegram-бот ← SQLite
                                          Mini App ↔ FastAPI ↔ SQLite
```

- `bot/`, `main.py` — команды, приём фото и открытие Mini App.
- `messaging/`, `worker.py`, `shared/` — очередь, формат задания, обработка, ограниченные повторы и уведомления.
- `recognition/`, `game/`, `database/` — адаптеры моделей, поиск по каталогу, начисления и хранение прогресса.
- `api.py`, `web/` — FastAPI и Mini App. API проверяет подпись Telegram и выдаёт фото только владельцу находки.

## Проверки и обслуживание

```sh
uv sync --locked
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
node --check web/app.js
```

Для тестов с реальным RabbitMQ запусти брокер и задай `TEST_RABBITMQ_URL` с адресом `amqp://`, доступным из окружения тестов. Без него тесты очереди будут пропущены. Node.js нужен только для проверки JavaScript.

GitHub Actions запускает эти проверки на каждом пуше в `main` и для pull request в `main`. В CI поднимается отдельный тестовый RabbitMQ.

Для проверки стенда отправь в Telegram два разных автомобиля из каталога и кадр без машины. Убедись, что результаты приходят в чат, очки и находки появляются в Mini App. Для проверки восстановления останови воркер, отправь фото, затем запусти воркер и проверь, что задача отработала один раз.

```sh
docker compose logs -f bot worker api
sh scripts/monitor.sh
docker compose exec -T api python -m scripts.backup_database /app/state/game.db /app/state/backup.db
```

Для резервной копии выбери свободное имя в томе. При необходимости скопируй файл на хост через `docker compose cp`. Команда `docker compose down` останавливает сервисы, сохраняя тома SQLite и RabbitMQ.

Токены и ключи хранятся в локальном `.env` или секретах стенда. Фото отправляются внешней модели для распознавания. Бот уведомляет об этом в чате.
