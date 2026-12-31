-- schema_v731: шаблоны операций (ТЗ 27.05, раздел 05: «save as template»).
-- Шаблон — тип операции и её настройки под именем владельца. Из него запуск
-- идёт той же дверью шины (operation_bus.submit), что любой запуск: тариф,
-- предохранители, предпросмотр. Цели можно взять те же или другие общим
-- выбором целей (services/target_sets.py). Идемпотентно.

CREATE TABLE IF NOT EXISTS op_templates (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    name        TEXT NOT NULL,
    op_type     TEXT NOT NULL,
    params      JSONB NOT NULL DEFAULT '{}'::jsonb,
    total_items INTEGER NOT NULL DEFAULT 0,
    source_op   BIGINT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, name)
);
CREATE INDEX IF NOT EXISTS idx_op_templates_owner ON op_templates(owner_id, created_at DESC);
