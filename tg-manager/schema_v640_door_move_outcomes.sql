-- schema_v640: что люди сделали с указателем «функция переехала»
-- (mini_app/screens/door_moves.js, services/door_move_outcomes.py).
-- Одна строка на владельца, переезд и исход: показали, открыли новой дверью,
-- сняли «Понятно». Повтор того же исхода ничего не добавляет, поэтому таблица
-- не растёт сама и чистки не требует. По ней админ видит, помогает ли
-- указатель людям на деле, а не только в тестах.
CREATE TABLE IF NOT EXISTS door_move_outcomes (
    owner_id    BIGINT NOT NULL,
    move_id     TEXT NOT NULL,
    outcome     TEXT NOT NULL CHECK (outcome IN ('shown', 'opened', 'dismissed')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, move_id, outcome)
);
CREATE INDEX IF NOT EXISTS idx_door_move_outcomes_move
    ON door_move_outcomes(move_id, outcome);
