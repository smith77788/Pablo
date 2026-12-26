-- schema_v625: комментарии продают (services/comment_sales.py, изобретение №10).
-- Под постом в группе обсуждения люди спрашивают «сколько?», «есть M?» — и эти
-- вопросы теряются: владелец видит их позже или не видит вовсе. Менеджер продаж
-- отвечает прямо в ветке комментариев и зовёт продолжить в личке.
--
-- Таблица нужна ровно для сдержанности: на один пост одному человеку бот
-- отвечает один раз, и на пост в целом — не больше горстки ответов. Без этого
-- бот превращается в того, кто спорит под каждым постом.
CREATE TABLE IF NOT EXISTS comment_sales_answers (
    id          BIGSERIAL PRIMARY KEY,
    bot_id      BIGINT      NOT NULL,
    chat_id     BIGINT      NOT NULL,   -- группа обсуждения
    post_id     BIGINT      NOT NULL,   -- сообщение-копия поста канала
    user_id     BIGINT      NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Один ответ одному человеку под одним постом.
CREATE UNIQUE INDEX IF NOT EXISTS idx_comment_sales_once
    ON comment_sales_answers(bot_id, chat_id, post_id, user_id);
-- Сколько всего ответов под постом: предел на пост.
CREATE INDEX IF NOT EXISTS idx_comment_sales_post
    ON comment_sales_answers(bot_id, chat_id, post_id);
