-- schema_v551: прямые приглашения — контракт и журнал событий.
--
-- Колонки «статус» нет намеренно. Итог выводится из журнала при каждом чтении
-- (services/direct_invite/belief.py), поэтому поменять его, не оставив записи,
-- нечем. body хранится текстом, а не jsonb: хеш считается по точной строке, а
-- jsonb переписал бы порядок ключей и вид чисел.
CREATE TABLE IF NOT EXISTS direct_invite_contracts (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    intent_key  TEXT NOT NULL,
    digest      TEXT NOT NULL,
    body        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_direct_invite_contracts_owner
    ON direct_invite_contracts(owner_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_direct_invite_contracts_intent
    ON direct_invite_contracts(owner_id, intent_key, id DESC);

-- Первичный ключ и есть право действовать: номер записи занимает один исполнитель.
CREATE TABLE IF NOT EXISTS direct_invite_events (
    contract_id BIGINT NOT NULL REFERENCES direct_invite_contracts(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    at          BIGINT NOT NULL,
    body        TEXT NOT NULL,
    prev_hash   TEXT NOT NULL,
    hash        TEXT NOT NULL,
    PRIMARY KEY (contract_id, seq)
);

CREATE OR REPLACE FUNCTION direct_invite_append_only() RETURNS trigger AS $$
BEGIN
    -- Удаление самого контракта забирает и его записи: родителя к этому моменту уже нет.
    IF TG_OP = 'DELETE' AND NOT EXISTS (
        SELECT 1 FROM direct_invite_contracts WHERE id = OLD.contract_id) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'direct_invite_events: записи журнала не меняются и не удаляются';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_direct_invite_append_only ON direct_invite_events;
CREATE TRIGGER trg_direct_invite_append_only
    BEFORE UPDATE OR DELETE ON direct_invite_events
    FOR EACH ROW EXECUTE FUNCTION direct_invite_append_only();
