-- schema_v626: карта спроса сети (services/demand_map.py, изобретение №12).
-- Новому продавцу нечем зацепиться: товары есть, покупателей нет, а
-- маркетплейсы отдают трафик старым. При этом сеть каждый день слышит спрос,
-- который НЕ закрыт: запросы из чатов и поручения, под которые ни у кого нет
-- товара. Этот спрос и есть лучшее, что можно дать новичку — и он никому не
-- принадлежит, пока товара нет ни у кого.
--
-- Пишем только сам запрос: слова, город и время. Кто спрашивал — не пишем:
-- продавцу незачем знать человека, которому он пока ничем не может помочь.
CREATE TABLE IF NOT EXISTS net_demand (
    id          BIGSERIAL PRIMARY KEY,
    words       TEXT[]      NOT NULL,
    query_text  TEXT        NOT NULL DEFAULT '',
    source      TEXT        NOT NULL DEFAULT 'search',  -- search|errand
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Сводка считает спрос за последние дни.
CREATE INDEX IF NOT EXISTS idx_net_demand_recent ON net_demand(created_at DESC);

-- Кому и когда уходила сводка: не чаще раза в сутки на продавца.
CREATE TABLE IF NOT EXISTS net_demand_digests (
    owner_id    BIGINT      PRIMARY KEY,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_count  INT         NOT NULL DEFAULT 0
);
