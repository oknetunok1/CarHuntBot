# Контракт интеграции участника №1 с №2 и №3

## Участник №2 — `database/repository.py`

Бот и FastAPI ожидают синхронные методы, которые вызываются через `asyncio.to_thread` (так sqlite3 не блокирует event loop). Допускаются coroutine-реализации.

- `register_user(telegram_id, username, display_name) -> User`, где `User.id` — внутренний положительный `users.id`.
- `was_captured(user_id, photo_unique_id=..., photo_hash=...) -> bool`.
- `create_task(user_id, chat_id, telegram_message_id, photo_file_id, photo_unique_id) -> TaskState`.
- `get_task(task_id) -> TaskState | None`.
- `mark_published(task_id) -> None`.
- `list_unpublished_tasks(limit=20) -> list[TaskState]`.
- `get_collection(user_id, limit=1, offset=0) -> CollectionPage`.
- `get_profile(user_id) -> Profile`.
- `get_leaderboard(limit=10) -> list[LeaderboardRow]`.

Поля объектов — ровно как в разделе 4 ТЗ. У `CaptureView` обязательно нужны `id`, `brand`, `model`, `generation`, `price_usd`, `rarity`, `points`, `photo_file_id`, `created_at`; также `car_id` для статистики разных моделей. Владелец коллекции всегда передаётся первым аргументом.

Для быстрой защищённой выдачи фотографии можно дополнительно реализовать `get_capture(user_id, capture_id) -> CaptureView | None`. Это необязательное расширение: без него API безопасно ищет ID только в страницах коллекции данного пользователя.

## Участник №3 — `messaging/producer.py`

Предоставить:

```python
async def publish_task(task: RecognitionTaskV1) -> None:
    ...
```

Функция возвращается только после publisher confirm и подтверждения mandatory routing. При ошибке/тайм-ауте выбрасывает исключение. Отметку `published_at` выполняет вызывающий код участника №1 после успешного возврата.

Очередь: `car_recognition`, JSON UTF-8, `content_type=application/json`, persistent delivery, `message_id=task_id`.

## Форматтер результата

Worker импортирует `from bot.messages import format_outcome`. Для `found` форматтер показывает марку, модель, цену, редкость, награду и итоговый счёт; все остальные outcome codes преобразуются в безопасные пользовательские сообщения по разделу 8 ТЗ.

## Режимы запуска

`APP_MODE=demo` — временная in-memory подмена исключительно для проверки части №1 до готовности БД/очереди. Она не хранит прогресс и не обрабатывает фотографии.

`APP_MODE=production` — использует реальные `database.repository` и `messaging.producer`. Именно этот режим должен проходить командный сквозной приёмочный тест.
