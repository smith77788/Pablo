-- schema_v490: «🧩 Конструктор» — цепочки из узлов-модулей, как в n8n
-- (services/flow_engine.py, services/flow_runtime.py).
--
-- flow_definitions.graph — узлы и связи схемы. revision растёт на каждое
-- сохранение: две вкладки с одной цепочкой не затрут правки друг друга молча.
-- inbound_token — секрет адреса входящего вебхука /webhook/flow/{token}.
CREATE TABLE IF NOT EXISTS flow_definitions (
    id            BIGSERIAL PRIMARY KEY,
    owner_id      BIGINT      NOT NULL,
    name          TEXT        NOT NULL DEFAULT '',
    graph         JSONB       NOT NULL DEFAULT '{"nodes": [], "edges": []}',
    is_active     BOOLEAN     NOT NULL DEFAULT FALSE,
    revision      INT         NOT NULL DEFAULT 1,
    inbound_token TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_flow_definitions_owner
    ON flow_definitions (owner_id, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_flow_definitions_inbound
    ON flow_definitions (inbound_token) WHERE inbound_token IS NOT NULL;

-- Прогон цепочки. queue — что ещё исполнить: [{node, at}] (at — не раньше,
-- для паузы). ctx — данные прогона (событие, переменные, выходы узлов).
-- node_log — по строке на исполненный узел: им мини-апп подсвечивает схему.
-- graph_snapshot — схема на момент запуска: правка цепочки не ломает идущие
-- прогоны с паузами.
CREATE TABLE IF NOT EXISTS flow_runs (
    id               BIGSERIAL PRIMARY KEY,
    flow_id          BIGINT      NOT NULL REFERENCES flow_definitions(id) ON DELETE CASCADE,
    owner_id         BIGINT      NOT NULL,
    status           TEXT        NOT NULL DEFAULT 'running'
                         CHECK (status IN ('running', 'waiting', 'done', 'failed', 'cancelled')),
    trigger_node     TEXT        NOT NULL DEFAULT '',
    trigger_kind     TEXT        NOT NULL DEFAULT '',
    trigger_event_id BIGINT,
    is_test          BOOLEAN     NOT NULL DEFAULT FALSE,
    graph_snapshot   JSONB       NOT NULL DEFAULT '{}',
    queue            JSONB       NOT NULL DEFAULT '[]',
    ctx              JSONB       NOT NULL DEFAULT '{}',
    node_log         JSONB       NOT NULL DEFAULT '[]',
    steps            INT         NOT NULL DEFAULT 0,
    error            TEXT,
    next_run_at      TIMESTAMPTZ,
    claimed_until    TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_flow_runs_flow
    ON flow_runs (flow_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_flow_runs_due
    ON flow_runs (next_run_at) WHERE status IN ('running', 'waiting');
-- Одно событие шины запускает цепочку один раз, даже если исполнителей два.
CREATE UNIQUE INDEX IF NOT EXISTS idx_flow_runs_event_once
    ON flow_runs (flow_id, trigger_node, trigger_event_id) WHERE trigger_event_id IS NOT NULL;
