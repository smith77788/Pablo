-- schema_v624: общий список покупок семьи (services/family_list.py, изобретение №8).
-- Регулярные бытовые покупки живут в переписке: «купи молоко» теряется между
-- сообщениями, купленное никто не вычёркивает, а продавцов под каждый пункт
-- ищут заново. Список живёт в самой группе: пункт добавляет любой, вычёркивает
-- любой, а сеть сама подсказывает, у кого из продавцов этот пункт есть.
--
-- Почему таблица: список живёт месяцами, переживает перезапуск и принадлежит
-- чату, а не одному человеку.
CREATE TABLE IF NOT EXISTS family_lists (
    id          BIGSERIAL PRIMARY KEY,
    chat_id     BIGINT      NOT NULL,
    title       TEXT        NOT NULL DEFAULT 'Список покупок',
    message_id  BIGINT,                 -- сообщение-список, которое обновляется на месте
    created_by  BIGINT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- В одном чате один живой список: его и обновляем.
CREATE UNIQUE INDEX IF NOT EXISTS idx_family_lists_chat ON family_lists(chat_id);

CREATE TABLE IF NOT EXISTS family_list_items (
    id              BIGSERIAL PRIMARY KEY,
    list_id         BIGINT      NOT NULL REFERENCES family_lists(id) ON DELETE CASCADE,
    text            TEXT        NOT NULL,
    done            BOOLEAN     NOT NULL DEFAULT FALSE,
    added_by        BIGINT,
    matched_product BIGINT,             -- нашёлся товар продавца сети
    matched_shop    TEXT,
    matched_url     TEXT,
    matched_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Список рисуется целиком, в порядке добавления.
CREATE INDEX IF NOT EXISTS idx_family_list_items ON family_list_items(list_id, id);
-- Обход подбора товаров берёт пункты, которым продавца ещё не искали.
CREATE INDEX IF NOT EXISTS idx_family_list_unmatched
    ON family_list_items(matched_at NULLS FIRST, id) WHERE NOT done;
