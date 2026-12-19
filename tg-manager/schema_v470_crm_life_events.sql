-- schema_v470: жизненные поводы клиентов (services/crm_life_events).
-- Только дата, которую клиент назвал о себе сам. noted_year — год, в котором
-- повод уже был в утреннем плане: один раз в год.
CREATE TABLE IF NOT EXISTS crm_life_events (
    owner_id    BIGINT NOT NULL,
    contact_id  UUID   NOT NULL,
    kind        TEXT   NOT NULL CHECK (kind IN ('birthday', 'anniversary')),
    month       INT    NOT NULL CHECK (month BETWEEN 1 AND 12),
    day         INT    NOT NULL CHECK (day BETWEEN 1 AND 31),
    quote       TEXT,
    noted_year  INT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, contact_id, kind)
);
