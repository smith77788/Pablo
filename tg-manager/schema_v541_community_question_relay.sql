-- schema_v541: «Эстафета вопросов» (services/community_relay.py).
--
-- Вопрос, на который в базе знаний нет ответа, раньше пропадал в ленте. Теперь
-- бот зовёт участников, чей профиль подходит к вопросу, автор вопроса отмечает
-- помогший ответ, а ответ уходит кандидатом в базу знаний.
--
-- Вопрос — ещё и приглашение: по ссылке с share_token человек вне чата видит
-- вопрос, вступает и отвечает. cb_question_visits считает, кто пришёл.
--
-- Хранится только сам вопрос и ответы реплаем на него; нерешённые вопросы
-- удаляются через 30 дней (community_relay.purge).
CREATE TABLE IF NOT EXISTS cb_open_questions (
    id              BIGSERIAL PRIMARY KEY,
    community_id    BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_thread_id    BIGINT,
    tg_message_id   BIGINT NOT NULL,
    bot_message_id  BIGINT,
    asker_tg        BIGINT NOT NULL,
    asker_name      TEXT NOT NULL DEFAULT '',
    question        TEXT NOT NULL,
    share_token     TEXT NOT NULL UNIQUE,
    invite_link     TEXT NOT NULL DEFAULT '',
    called_tg       BIGINT[] NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'dismissed')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at       TIMESTAMPTZ,
    UNIQUE (community_id, tg_message_id)
);
CREATE INDEX IF NOT EXISTS idx_cb_open_questions_list
    ON cb_open_questions(community_id, status, created_at DESC);

CREATE TABLE IF NOT EXISTS cb_question_answers (
    id             BIGSERIAL PRIMARY KEY,
    question_id    BIGINT NOT NULL REFERENCES cb_open_questions(id) ON DELETE CASCADE,
    tg_message_id  BIGINT NOT NULL,
    author_tg      BIGINT NOT NULL,
    author_name    TEXT NOT NULL DEFAULT '',
    text           TEXT NOT NULL,
    accepted       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (question_id, tg_message_id)
);

CREATE TABLE IF NOT EXISTS cb_question_visits (
    question_id  BIGINT NOT NULL REFERENCES cb_open_questions(id) ON DELETE CASCADE,
    tg_user_id   BIGINT NOT NULL,
    was_member   BOOLEAN NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (question_id, tg_user_id)
);
