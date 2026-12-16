-- Схема SQLite Car Hunt (раздел 5 ТЗ v2.0). Применяется через database.connection.init_db.
-- Время: ISO 8601 UTC с суффиксом Z и миллисекундами.

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    telegram_id INTEGER NOT NULL UNIQUE,
    username TEXT,
    display_name TEXT NOT NULL CHECK (length(display_name) > 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cars (
    id INTEGER PRIMARY KEY,
    brand TEXT NOT NULL CHECK (length(brand) > 0),
    model TEXT NOT NULL CHECK (length(model) > 0),
    generation TEXT,
    brand_key TEXT NOT NULL CHECK (length(brand_key) > 0),
    model_key TEXT NOT NULL CHECK (length(model_key) > 0),
    generation_key TEXT NOT NULL,
    price_usd INTEGER NOT NULL CHECK (price_usd > 0),
    UNIQUE (brand_key, model_key, generation_key)
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users (id),
    chat_id INTEGER NOT NULL CHECK (chat_id <> 0),
    telegram_message_id INTEGER NOT NULL,
    photo_file_id TEXT NOT NULL CHECK (length(photo_file_id) > 0),
    photo_unique_id TEXT NOT NULL CHECK (length(photo_unique_id) > 0),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    published_at TEXT,
    outcome_code TEXT,
    notification_state TEXT NOT NULL DEFAULT 'pending'
        CHECK (notification_state IN ('pending', 'sent', 'abandoned')),
    notification_attempts INTEGER NOT NULL DEFAULT 0 CHECK (notification_attempts >= 0),
    error_detail TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (chat_id, telegram_message_id),
    -- статус и итоговый код согласованы: итог есть только у completed / failed
    CHECK (
        (status IN ('pending', 'processing') AND outcome_code IS NULL)
        OR (status = 'completed' AND outcome_code IN (
            'found', 'duplicate_photo', 'not_car', 'unrecognized',
            'not_in_catalog', 'ambiguous'))
        OR (status = 'failed' AND outcome_code IN (
            'photo_invalid', 'photo_unavailable', 'recognition_unavailable',
            'invalid_llm_response', 'internal_error'))
    )
);

CREATE INDEX IF NOT EXISTS idx_tasks_unpublished
    ON tasks (status, published_at, created_at);

CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL UNIQUE REFERENCES tasks (task_id),
    user_id INTEGER NOT NULL REFERENCES users (id),
    car_id INTEGER NOT NULL REFERENCES cars (id),
    photo_file_id TEXT NOT NULL,
    photo_unique_id TEXT NOT NULL,
    photo_hash TEXT NOT NULL
        CHECK (length(photo_hash) = 64 AND photo_hash NOT GLOB '*[^0-9a-f]*'),
    -- цена, редкость и очки фиксируются в момент находки
    price_usd INTEGER NOT NULL CHECK (price_usd > 0),
    rarity TEXT NOT NULL CHECK (rarity IN ('common', 'uncommon', 'rare', 'epic', 'legendary')),
    points INTEGER NOT NULL CHECK (points > 0),
    total_points_after INTEGER NOT NULL CHECK (total_points_after >= points),
    created_at TEXT NOT NULL,
    UNIQUE (user_id, photo_unique_id),
    UNIQUE (user_id, photo_hash)
);

CREATE INDEX IF NOT EXISTS idx_captures_collection
    ON captures (user_id, created_at DESC, id DESC);
