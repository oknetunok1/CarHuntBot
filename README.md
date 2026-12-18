# Car Hunt — общий проект

Telegram-игра Car Hunt: Telegram-бот + worker + RabbitMQ + SQLite + FastAPI + Telegram Mini App.
Целевая версия Python — 3.12. Состав сервисов и сценарий запуска соответствует ТЗ Car Hunt v2.0.

## Что есть в проекте

- `main.py`, `bot/` — Telegram long polling, команды, приём одиночных фото, коллекция и уведомления.
- `worker.py`, `messaging/` — RabbitMQ producer/consumer, подтверждения доставки и worker.
- `database/`, `game/`, `recognition/`, `scripts/` — SQLite, каталог, игровые правила, распознавание и импорт данных.
- `api.py`, `web/` — FastAPI и четыре экрана Telegram Mini App.
- `shared/schemas.py` — единые DTO очереди.
- `tests/` — модульные и интеграционные проверки.

## Как запустить на сервере

На сервере должен быть Docker Engine и Docker Compose v2. В корне клона репозитория создайте `.env` на основе `.env.example` и задайте:

- `TELEGRAM_BOT_TOKEN` — новый токен от @BotFather (только в секретах сервера, никогда не в Git).
- `BOT_USERNAME=CarHuntGameBot`.
- `MINI_APP_URL` — публичный HTTPS URL, который ведёт на FastAPI этого сервера. До настройки HTTPS бот работает, но кнопка Mini App не появится.
- `RABBITMQ_PASSWORD` — свой URL-safe пароль.
- `LLM_MODE=stub` для тестового прогона. В этом режиме worker всегда выдаёт фиксированный ответ Porsche 911 Turbo S 992; это не реальное распознавание.
- `TELEGRAM_PROXY_URL` — необязательный URL прокси для запросов к Telegram. Прокси должен быть доступен из контейнеров.

Для настоящего распознавания переключите `LLM_MODE=live` и заполните `LLM_PROVIDER` (`openai` или `anthropic`), `LLM_MODEL` и `LLM_API_KEY`. API-ключ LLM хранится только в `.env` / secrets сервера.

Каталог `data/cars_fixture.csv` уже включён и используется как небольшой тестовый каталог. Для защиты лабораторной и тестового прогона его достаточно. Полный подготовленный каталог можно импортировать отдельно, если у команды есть право его распространять.

После настройки `.env` выполните из корня проекта:

```bash
docker compose up --build -d --wait
docker compose ps
docker compose logs -f bot worker api
```

В `db-init` импортируется CSV и создаётся SQLite-схема. Затем запускаются все четыре сервиса: RabbitMQ, API, бот и worker. Обычный `docker compose up -d` запускает bot и worker автоматически — они не скрыты за отдельным profile.

API публикуется только на `127.0.0.1:${API_HOST_PORT}`. Публичный HTTPS доступ настраивается внешним туннелем / reverse proxy только к этому порту. Не публикуйте напрямую порт RabbitMQ.

Проверка API на сервере:

```bash
curl http://127.0.0.1:8000/health
```

Ожидается `{"status":"ok"}`. Откройте Telegram, найдите `@CarHuntGameBot`, отправьте `/start`, затем отдельную фотографию машины как обычное фото. С `LLM_MODE=stub` тестовая фотография даст фиксированный ответ Porsche из fixture. После успешной находки проверьте `/collection`, `/profile`, `/leaderboard` и четыре раздела Mini App.

## Важно про Mini App

Telegram Web App должен открываться по HTTPS. Значение `MINI_APP_URL` должно совпадать с публичным адресом API/Web App. При смене туннеля адрес нужно обновить в `.env` и перезапустить бота/API. Ссылки Telegram с токеном не возвращаются frontend.

## Локальные проверки

```bash
uv sync --locked
uv run --locked pytest -q
```

Для интеграционных тестов запусти RabbitMQ и передай его AMQP-адрес
через `TEST_RABBITMQ_URL`. Для проверки API без Telegram-бота используй
`docker compose up --build -d --wait api rabbitmq`.

## Остановка

```bash
docker compose down
```

Именованные тома `game-data` и `rabbitmq-data` сохраняются. Не добавляйте `-v`, если хотите сохранить SQLite и очередь.

## Безопасность

- Не загружайте `.env`, реальные токены, LLM API-ключи, пароли RabbitMQ, `state/`, `logs/` и `*.db` в Git.
- Если токен бота попал в переписку или коммит, отзовите его через @BotFather и используйте новый.
- Фотографируйте автомобили только из безопасных общедоступных мест. Игра не собирает номера и геолокацию.
