-- schema_v498: «Мои кнопки» на экранах модулей (services/screen_panels.py).
-- Владелец ставит на любой экран мини-аппа свои кнопки: переход в другой
-- модуль, быстрое действие или запуск цепочки «🧩 Конструктора». Одна строка
-- на экран; buttons — [{kind, key}], проверенные сервером.
CREATE TABLE IF NOT EXISTS ui_screen_panels (
    owner_id   BIGINT      NOT NULL,
    screen     TEXT        NOT NULL,
    buttons    JSONB       NOT NULL DEFAULT '[]',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, screen)
);
