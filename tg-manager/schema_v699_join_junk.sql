-- Приметы мусора в заявках на вступление: по ним рекламщик видит долю мусора
-- по кампании (ссылке приглашения).
--
-- Заявки приходят сотнями, и по одной заявке не видно ничего: «свежий аккаунт
-- без аватара» бывает и у настоящего покупателя, купившего телефон на
-- выходных. Видно только в массе и только в разрезе ссылки: кампания, где
-- восемь заявок из десяти — мусор, тратит деньги впустую, и об этом нельзя
-- узнать из счётчика подписчиков.
--
-- Текста переписки здесь нет: только приметы самой заявки.
CREATE TABLE IF NOT EXISTS join_request_marks (
    owner_id    BIGINT      NOT NULL,
    chat_id     BIGINT      NOT NULL,
    user_id     BIGINT      NOT NULL,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    link_name   TEXT        NOT NULL DEFAULT '',
    reasons     TEXT[]      NOT NULL DEFAULT '{}',
    junk        BOOLEAN     NOT NULL DEFAULT false,
    PRIMARY KEY (owner_id, chat_id, user_id)
);

CREATE INDEX IF NOT EXISTS join_request_marks_owner_at
    ON join_request_marks (owner_id, at DESC);
