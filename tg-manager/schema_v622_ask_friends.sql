-- schema_v622: «Спросить у своих» (services/ask_friends.py, изобретение №6).
-- Покупатель редко решает один: он отправляет 2–3 варианта в чат друзей опросом
-- с фото, а итог голосования уходит продавцу — и тот отвечает уже по выбранному,
-- не угадывая. Опрос анонимный: друзьям не нужно светить свой выбор продавцу.
--
-- Почему таблица: опрос живёт в чужом чате днями, переживает перезапуск, а итог
-- продавцу можно отправить ровно один раз.
CREATE TABLE IF NOT EXISTS ask_friends_votes (
    id             BIGSERIAL PRIMARY KEY,
    buyer_chat_id  BIGINT      NOT NULL,
    bot_id         BIGINT      NOT NULL,
    product_ids    BIGINT[]    NOT NULL DEFAULT '{}',
    chat_id        BIGINT,                 -- чат друзей, куда ушёл опрос
    message_id     BIGINT,
    poll_id        TEXT,                   -- id опроса Telegram, по нему приходят итоги
    counts         JSONB       NOT NULL DEFAULT '[]'::jsonb,  -- голоса по вариантам
    winner_product BIGINT,
    status         TEXT        NOT NULL DEFAULT 'draft',  -- draft|open|closed
    notified_at    TIMESTAMPTZ,            -- когда итог ушёл продавцу: ровно один раз
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Итог опроса приходит по poll_id, его ищем на каждом голосе.
CREATE UNIQUE INDEX IF NOT EXISTS idx_ask_friends_poll
    ON ask_friends_votes(poll_id) WHERE poll_id IS NOT NULL;
-- Подборка покупателя у конкретного бота — одна незакрытая.
CREATE INDEX IF NOT EXISTS idx_ask_friends_draft
    ON ask_friends_votes(buyer_chat_id, bot_id, status, id DESC);
