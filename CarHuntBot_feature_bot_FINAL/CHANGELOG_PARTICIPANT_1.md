# Изменения в интеграционной сборке участника №1

- Исправлено получение точного места игрока за пределами первой сотни: API использует `get_user_rank`, а не ограниченную выдачу leaderboard.
- Добавлен индексированный `get_capture(user_id, capture_id)`; чужая находка не возвращается.
- Telegram photo proxy ограничивает скачивание 20 МиБ, не следует редиректам, проверяет безопасный file path и JPEG-сигнатуру.
- Mini App обновляет выбранный экран при возвращении из чата/свертывания Telegram, чтобы показывать результат worker без ручной перезагрузки.
- Обычный `docker compose up` запускает bot и worker: отдельный профиль для Telegram-сервисов больше не требуется.
- Добавлен GitHub Actions CI: Python 3.12, lockfile, Ruff, pytest и RabbitMQ service для integration tests.
- Обновлены README и integration contract для фактической структуры объединённого проекта.
- Секреты не добавлялись: `.env.example` содержит пустой Telegram token и безопасные placeholders.
