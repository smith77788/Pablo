-- Community Builder: развёртывание и управление Telegram-сообществами
-- (services/community_builder, services/community_society, services/community_ai).
--
-- Сообщество — существующая супергруппа владельца, в которой основной бот
-- Infragram — администратор. Конфигурация (разделы-топики, правила, приветствие,
-- стартовые материалы) хранится целиком в cb_communities.config; что из неё уже
-- развёрнуто в Telegram — в журнале cb_deploy_items (ключ элемента + отпечаток
-- содержимого). Повторный запуск сверяется с журналом: существующий раздел не
-- создаётся второй раз, изменённый — правится на месте.
--
-- Только CREATE ... IF NOT EXISTS, идемпотентно.

CREATE TABLE IF NOT EXISTS cb_templates (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    key         TEXT NOT NULL,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'custom',
    description TEXT NOT NULL DEFAULT '',
    config      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, key)
);

CREATE TABLE IF NOT EXISTS cb_communities (
    id             BIGSERIAL PRIMARY KEY,
    owner_id       BIGINT NOT NULL,
    tg_chat_id     BIGINT NOT NULL,
    title          TEXT NOT NULL DEFAULT '',
    template_key   TEXT NOT NULL DEFAULT '',
    config         JSONB NOT NULL DEFAULT '{}'::jsonb,
    ai_settings    JSONB NOT NULL DEFAULT '{}'::jsonb,
    status         TEXT NOT NULL DEFAULT 'draft'
                   CHECK (status IN ('draft', 'deploying', 'deployed', 'partial', 'failed', 'archived')),
    chat_info      JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_op_id     BIGINT,
    last_deploy_at TIMESTAMPTZ,
    last_result    JSONB,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, tg_chat_id)
);
CREATE INDEX IF NOT EXISTS idx_cb_communities_chat ON cb_communities(tg_chat_id);

CREATE TABLE IF NOT EXISTS cb_deploy_items (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    item_key      TEXT NOT NULL,
    kind          TEXT NOT NULL,
    tg_thread_id  BIGINT,
    tg_message_id BIGINT,
    content_hash  TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'claimed'
                  CHECK (status IN ('claimed', 'done', 'failed')),
    error         TEXT,
    op_id         BIGINT,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, item_key)
);

CREATE TABLE IF NOT EXISTS cb_members (
    id              BIGSERIAL PRIMARY KEY,
    community_id    BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id      BIGINT NOT NULL,
    username        TEXT NOT NULL DEFAULT '',
    full_name       TEXT NOT NULL DEFAULT '',
    specialization  TEXT NOT NULL DEFAULT '',
    interests       TEXT[] NOT NULL DEFAULT '{}',
    company         TEXT NOT NULL DEFAULT '',
    about           TEXT NOT NULL DEFAULT '',
    looking_for     TEXT NOT NULL DEFAULT '',
    role            TEXT NOT NULL DEFAULT 'member'
                    CHECK (role IN ('member', 'expert', 'partner', 'moderator', 'admin')),
    verified        BOOLEAN NOT NULL DEFAULT FALSE,
    verified_at     TIMESTAMPTZ,
    verify_note     TEXT NOT NULL DEFAULT '',
    reputation      INTEGER NOT NULL DEFAULT 0,
    messages        INTEGER NOT NULL DEFAULT 0,
    in_chat         BOOLEAN NOT NULL DEFAULT TRUE,
    banned          BOOLEAN NOT NULL DEFAULT FALSE,
    joined_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, tg_user_id)
);
CREATE INDEX IF NOT EXISTS idx_cb_members_spec ON cb_members(community_id, lower(specialization));

CREATE TABLE IF NOT EXISTS cb_companies (
    id             BIGSERIAL PRIMARY KEY,
    community_id   BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    category       TEXT NOT NULL DEFAULT '',
    description    TEXT NOT NULL DEFAULT '',
    website        TEXT NOT NULL DEFAULT '',
    contact_user_id BIGINT,
    verified       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, name)
);

CREATE TABLE IF NOT EXISTS cb_listings (
    id             BIGSERIAL PRIMARY KEY,
    community_id   BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL CHECK (kind IN ('offer', 'request', 'service', 'job', 'project', 'partnership')),
    author_user_id BIGINT,
    author_name    TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL,
    body           TEXT NOT NULL DEFAULT '',
    tags           TEXT[] NOT NULL DEFAULT '{}',
    status         TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'approved', 'published', 'rejected', 'closed')),
    reject_reason  TEXT NOT NULL DEFAULT '',
    tg_message_id  BIGINT,
    source         TEXT NOT NULL DEFAULT 'chat',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_listings_status ON cb_listings(community_id, status, kind);

CREATE TABLE IF NOT EXISTS cb_reputation_events (
    id           BIGSERIAL PRIMARY KEY,
    community_id BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    from_user_id BIGINT NOT NULL,
    to_user_id   BIGINT NOT NULL,
    delta        INTEGER NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    day          DATE NOT NULL DEFAULT CURRENT_DATE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, from_user_id, to_user_id, day)
);

CREATE TABLE IF NOT EXISTS cb_kb_articles (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    section_key   TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    tags          TEXT[] NOT NULL DEFAULT '{}',
    source        TEXT NOT NULL DEFAULT 'owner',
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'outdated', 'archived')),
    tg_message_id BIGINT,
    reviewed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, title)
);

CREATE TABLE IF NOT EXISTS cb_events (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('poll', 'event')),
    section_key   TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL,
    details       TEXT NOT NULL DEFAULT '',
    options       JSONB NOT NULL DEFAULT '[]'::jsonb,
    starts_at     TIMESTAMPTZ,
    status        TEXT NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'scheduled', 'published', 'failed', 'cancelled')),
    tg_message_id BIGINT,
    op_id         BIGINT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS cb_clubs (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_chat_id    BIGINT NOT NULL,
    title         TEXT NOT NULL DEFAULT '',
    access_rule   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, tg_chat_id)
);

CREATE TABLE IF NOT EXISTS cb_club_invites (
    id            BIGSERIAL PRIMARY KEY,
    club_id       BIGINT NOT NULL REFERENCES cb_clubs(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    invite_link   TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (club_id, tg_user_id)
);

CREATE TABLE IF NOT EXISTS cb_activity_daily (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    day           DATE NOT NULL,
    thread_id     BIGINT NOT NULL DEFAULT 0,
    messages      INTEGER NOT NULL DEFAULT 0,
    joins         INTEGER NOT NULL DEFAULT 0,
    leaves        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (community_id, day, thread_id)
);

CREATE TABLE IF NOT EXISTS cb_ai_drafts (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL,
    section_key   TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL DEFAULT '',
    body          TEXT NOT NULL,
    sources       JSONB NOT NULL DEFAULT '[]'::jsonb,
    fact_check    JSONB NOT NULL DEFAULT '{}'::jsonb,
    status        TEXT NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'approved', 'scheduled', 'published', 'rejected', 'failed')),
    scheduled_for TIMESTAMPTZ,
    op_id         BIGINT,
    tg_message_id BIGINT,
    created_by    TEXT NOT NULL DEFAULT 'ai',
    -- Ключ периода дайджеста ('daily:2026-12-14'): один дайджест на период,
    -- даже если расписание пройдёт дважды (две реплики, рестарт).
    dedup_key     TEXT,
    error         TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at  TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_ai_drafts_dedup ON cb_ai_drafts(community_id, dedup_key) WHERE dedup_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_cb_ai_drafts_status ON cb_ai_drafts(community_id, status, created_at DESC);

CREATE TABLE IF NOT EXISTS cb_ai_sources (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    title         TEXT NOT NULL DEFAULT '',
    url           TEXT NOT NULL,
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    last_fetch_at TIMESTAMPTZ,
    last_error    TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, url)
);

CREATE TABLE IF NOT EXISTS cb_mod_log (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    actor         TEXT NOT NULL DEFAULT '',
    action        TEXT NOT NULL,
    target_user_id BIGINT,
    details       TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_mod_log_comm ON cb_mod_log(community_id, created_at DESC);

-- ═══════════════════════════════════════════════════════════════════════════
-- Community Intelligence Graph и Opportunity Engine (services/community_graph,
-- services/community_opportunities).
--
-- Граф — типизированные сущности сообщества (участник, компания, компетенция,
-- проект, цифровой актив, услуга, ресурс, потребность) и связи между ними.
-- Источник — только то, что участник сообщил сам (/me, /need, /offer, карточка
-- в Mini App), что подтвердил владелец, или что вычислено из этих данных.
-- Происхождение каждой сущности и связи хранится явно (declared / verified /
-- computed): заявление участника не выдаётся за проверенный факт.
--
-- Знакомства (cb_intros) — только по согласию: адресат получает запрос и сам
-- решает, открыть ли контакт. Результат сотрудничества записывается в ту же
-- строку, по нему движок учится и считает отдачу.
--

ALTER TABLE cb_members ADD COLUMN IF NOT EXISTS offers TEXT NOT NULL DEFAULT '';
ALTER TABLE cb_members ADD COLUMN IF NOT EXISTS visibility TEXT NOT NULL DEFAULT 'members';
ALTER TABLE cb_members ADD COLUMN IF NOT EXISTS open_to_intro BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE cb_members ADD COLUMN IF NOT EXISTS profile_confirmed_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS cb_entities (
    id               BIGSERIAL PRIMARY KEY,
    community_id     BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    kind             TEXT NOT NULL CHECK (kind IN ('member', 'company', 'skill', 'project',
                                                   'asset', 'service', 'resource', 'need')),
    title            TEXT NOT NULL,
    norm             TEXT NOT NULL,
    description      TEXT NOT NULL DEFAULT '',
    attrs            JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Кто заявил сущность. NULL — общая сущность сообщества (компетенция,
    -- которой владеют многие, или запись владельца).
    owner_tg_user_id BIGINT,
    member_id        BIGINT REFERENCES cb_members(id) ON DELETE CASCADE,
    company_id       BIGINT REFERENCES cb_companies(id) ON DELETE CASCADE,
    listing_id       BIGINT REFERENCES cb_listings(id) ON DELETE CASCADE,
    visibility       TEXT NOT NULL DEFAULT 'members' CHECK (visibility IN ('public', 'members', 'admins')),
    provenance       TEXT NOT NULL DEFAULT 'declared' CHECK (provenance IN ('declared', 'verified', 'computed')),
    verified_at      TIMESTAMPTZ,
    verify_note      TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_entities
    ON cb_entities(community_id, kind, norm, COALESCE(owner_tg_user_id, 0));
CREATE INDEX IF NOT EXISTS idx_cb_entities_kind ON cb_entities(community_id, kind, status);
CREATE INDEX IF NOT EXISTS idx_cb_entities_owner ON cb_entities(community_id, owner_tg_user_id);

CREATE TABLE IF NOT EXISTS cb_edges (
    id           BIGSERIAL PRIMARY KEY,
    community_id BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    src_id       BIGINT NOT NULL REFERENCES cb_entities(id) ON DELETE CASCADE,
    dst_id       BIGINT NOT NULL REFERENCES cb_entities(id) ON DELETE CASCADE,
    rel          TEXT NOT NULL CHECK (rel IN ('has_skill', 'works_at', 'owns', 'offers', 'needs',
                                              'participates', 'leads', 'collaborated',
                                              'interested_in', 'related')),
    provenance   TEXT NOT NULL DEFAULT 'declared' CHECK (provenance IN ('declared', 'verified', 'computed')),
    weight       REAL NOT NULL DEFAULT 1,
    note         TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (src_id, dst_id, rel)
);
CREATE INDEX IF NOT EXISTS idx_cb_edges_dst ON cb_edges(dst_id);
CREATE INDEX IF NOT EXISTS idx_cb_edges_comm ON cb_edges(community_id, rel);

CREATE TABLE IF NOT EXISTS cb_intros (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    from_tg       BIGINT NOT NULL,
    to_tg         BIGINT NOT NULL,
    entity_id     BIGINT REFERENCES cb_entities(id) ON DELETE SET NULL,
    reason        TEXT NOT NULL DEFAULT '',
    origin        TEXT NOT NULL DEFAULT 'member' CHECK (origin IN ('member', 'owner', 'engine')),
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'accepted', 'declined', 'expired', 'undeliverable')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at    TIMESTAMPTZ,
    outcome       TEXT NOT NULL DEFAULT '' CHECK (outcome IN ('', 'deal', 'project', 'hire', 'no_result')),
    outcome_note  TEXT NOT NULL DEFAULT '',
    outcome_at    TIMESTAMPTZ,
    -- Отметка доставки ставится ДО отправки запроса адресату: обрыв между
    -- отправкой и записью не должен слать запрос второй раз.
    delivered_at  TIMESTAMPTZ,
    CHECK (from_tg <> to_tg)
);
-- Один открытый запрос на пару: повторное «познакомить» не шлёт второй.
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_intros_pending
    ON cb_intros(community_id, from_tg, to_tg) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_cb_intros_to ON cb_intros(community_id, to_tg, status);

-- ═══════════════════════════════════════════════════════════════════════════
-- Collective Brain и AI Administration (services/community_brain,
-- services/community_agents).
--
-- Коллективный разум читает ТОЛЬКО разделы, которые владелец явно отметил
-- как «собирать знания» (ai_settings.brain_sections), и хранит текст этих
-- сообщений ограниченное время (BRAIN_RETENTION_DAYS) — ровно чтобы извлечь
-- из обсуждения знание со ссылкой на источник. Остальная переписка не
-- сохраняется никогда.
--
-- Агенты администрации (архитектор, менеджер, главный редактор, аналитик,
-- куратор знаний, бизнес-координатор, менеджер биржи, модератор, стратег
-- роста) работают одинаково: читают реальные данные сообщества, кладут
-- ПРЕДЛОЖЕНИЯ в журнал cb_agent_actions, а применяются они по решению
-- владельца или — только безопасные виды — сами при автономности «авто».

CREATE TABLE IF NOT EXISTS cb_brain_messages (
    id             BIGSERIAL PRIMARY KEY,
    community_id   BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_thread_id   BIGINT,
    tg_message_id  BIGINT NOT NULL,
    reply_to       BIGINT,
    author_tg      BIGINT,
    author_name    TEXT NOT NULL DEFAULT '',
    text           TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at   TIMESTAMPTZ,
    UNIQUE (community_id, tg_message_id)
);
CREATE INDEX IF NOT EXISTS idx_cb_brain_pending ON cb_brain_messages(community_id, processed_at, created_at);

ALTER TABLE cb_kb_articles ADD COLUMN IF NOT EXISTS sources JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE cb_kb_articles ADD COLUMN IF NOT EXISTS contributors BIGINT[] NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS cb_agents (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    agent_key     TEXT NOT NULL,
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    autonomy      TEXT NOT NULL DEFAULT 'review' CHECK (autonomy IN ('manual', 'review', 'auto')),
    every_hours   INTEGER NOT NULL DEFAULT 24 CHECK (every_hours BETWEEN 1 AND 720),
    settings      JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_run_at   TIMESTAMPTZ,
    last_result   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (community_id, agent_key)
);

CREATE TABLE IF NOT EXISTS cb_agent_actions (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    agent_key     TEXT NOT NULL,
    kind          TEXT NOT NULL,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL DEFAULT '',
    payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
    status        TEXT NOT NULL DEFAULT 'proposed'
                  CHECK (status IN ('proposed', 'applied', 'rejected', 'failed')),
    dedup_key     TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at    TIMESTAMPTZ,
    decided_by    TEXT NOT NULL DEFAULT '',
    result        TEXT NOT NULL DEFAULT ''
);
-- Одно и то же предложение агент не кладёт дважды (повтор прогона, две реплики).
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_agent_actions_dedup
    ON cb_agent_actions(community_id, agent_key, dedup_key) WHERE dedup_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_cb_agent_actions_open ON cb_agent_actions(community_id, status, created_at DESC);

-- ── Resource Exchange: заказы, отзывы, споры ────────────────────────────────
-- Цена и категория предложения — отдельными полями, чтобы биржу можно было
-- фильтровать, а оборот считать, а не выковыривать из текста.
ALTER TABLE cb_listings ADD COLUMN IF NOT EXISTS category TEXT NOT NULL DEFAULT '';
ALTER TABLE cb_listings ADD COLUMN IF NOT EXISTS price NUMERIC(14, 2);
ALTER TABLE cb_listings ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'RUB';

CREATE TABLE IF NOT EXISTS cb_orders (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    listing_id    BIGINT REFERENCES cb_listings(id) ON DELETE SET NULL,
    buyer_tg      BIGINT NOT NULL,
    seller_tg     BIGINT NOT NULL,
    title         TEXT NOT NULL,
    details       TEXT NOT NULL DEFAULT '',
    price         NUMERIC(14, 2),
    currency      TEXT NOT NULL DEFAULT 'RUB',
    status        TEXT NOT NULL DEFAULT 'requested'
                  CHECK (status IN ('requested', 'accepted', 'in_progress', 'delivered',
                                    'completed', 'declined', 'cancelled', 'disputed')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at  TIMESTAMPTZ,
    CHECK (buyer_tg <> seller_tg)
);
-- Один открытый заказ покупателя на одно предложение: двойной тап не плодит заказы.
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_orders_open
    ON cb_orders(listing_id, buyer_tg)
    WHERE listing_id IS NOT NULL AND status IN ('requested', 'accepted', 'in_progress', 'delivered', 'disputed');
CREATE INDEX IF NOT EXISTS idx_cb_orders_status ON cb_orders(community_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_cb_orders_seller ON cb_orders(community_id, seller_tg, status);

-- История заказа: кто, когда и из какого статуса в какой перевёл.
CREATE TABLE IF NOT EXISTS cb_order_events (
    id           BIGSERIAL PRIMARY KEY,
    order_id     BIGINT NOT NULL REFERENCES cb_orders(id) ON DELETE CASCADE,
    actor        TEXT NOT NULL,
    from_status  TEXT NOT NULL DEFAULT '',
    to_status    TEXT NOT NULL,
    note         TEXT NOT NULL DEFAULT '',
    notified_at  TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_order_events ON cb_order_events(order_id, id);

CREATE TABLE IF NOT EXISTS cb_reviews (
    id          BIGSERIAL PRIMARY KEY,
    order_id    BIGINT NOT NULL REFERENCES cb_orders(id) ON DELETE CASCADE,
    community_id BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    author_tg   BIGINT NOT NULL,
    target_tg   BIGINT NOT NULL,
    stars       SMALLINT NOT NULL CHECK (stars BETWEEN 1 AND 5),
    body        TEXT NOT NULL DEFAULT '',
    hidden      BOOLEAN NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (order_id, author_tg)
);
CREATE INDEX IF NOT EXISTS idx_cb_reviews_target ON cb_reviews(community_id, target_tg);

CREATE TABLE IF NOT EXISTS cb_disputes (
    id           BIGSERIAL PRIMARY KEY,
    order_id     BIGINT NOT NULL UNIQUE REFERENCES cb_orders(id) ON DELETE CASCADE,
    community_id BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    opened_by    BIGINT NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    resolution   TEXT NOT NULL DEFAULT '' CHECK (resolution IN ('', 'buyer', 'seller', 'mutual')),
    resolution_note TEXT NOT NULL DEFAULT '',
    resolved_by  TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at  TIMESTAMPTZ
);

-- ── Trust Protocol: подтверждения ───────────────────────────────────────────
-- Заявленное лежит в профиле (cb_members), вычисленное считается из сделок,
-- отзывов и истории; здесь — только то, что кто-то из администрации проверил,
-- с указанием как и кем. Отзыв подтверждения не стирает строку.
CREATE TABLE IF NOT EXISTS cb_verifications (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    field         TEXT NOT NULL CHECK (field IN ('identity', 'company', 'role', 'skill', 'other')),
    value         TEXT NOT NULL DEFAULT '',
    method        TEXT NOT NULL CHECK (method IN ('document', 'call', 'reference', 'deal_history', 'public_source')),
    note          TEXT NOT NULL DEFAULT '',
    verified_by   TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at    TIMESTAMPTZ,
    revoke_reason TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_verifications_live
    ON cb_verifications(community_id, tg_user_id, field, lower(value)) WHERE revoked_at IS NULL;

-- ── Venture Engine: проекты участников, команда, вехи ──────────────────────
CREATE TABLE IF NOT EXISTS cb_ventures (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    entity_id     BIGINT REFERENCES cb_entities(id) ON DELETE SET NULL,
    lead_tg       BIGINT NOT NULL,
    title         TEXT NOT NULL,
    problem       TEXT NOT NULL DEFAULT '',
    stage         TEXT NOT NULL DEFAULT 'idea'
                  CHECK (stage IN ('idea', 'validation', 'mvp', 'launch', 'growth', 'closed')),
    visibility    TEXT NOT NULL DEFAULT 'members' CHECK (visibility IN ('public', 'members', 'admins')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_ventures ON cb_ventures(community_id, stage, updated_at DESC);

CREATE TABLE IF NOT EXISTS cb_venture_roles (
    id           BIGSERIAL PRIMARY KEY,
    venture_id   BIGINT NOT NULL REFERENCES cb_ventures(id) ON DELETE CASCADE,
    title        TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'filled', 'cancelled')),
    filled_by_tg BIGINT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS cb_venture_applications (
    id          BIGSERIAL PRIMARY KEY,
    venture_id  BIGINT NOT NULL REFERENCES cb_ventures(id) ON DELETE CASCADE,
    role_id     BIGINT NOT NULL REFERENCES cb_venture_roles(id) ON DELETE CASCADE,
    tg_user_id  BIGINT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'accepted', 'declined', 'withdrawn')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at  TIMESTAMPTZ
);
-- Одна живая заявка человека на одну роль: повторный /join не плодит заявки.
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_venture_app_pending
    ON cb_venture_applications(role_id, tg_user_id) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS cb_venture_milestones (
    id          BIGSERIAL PRIMARY KEY,
    venture_id  BIGINT NOT NULL REFERENCES cb_ventures(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    due_date    DATE,
    done_at     TIMESTAMPTZ,
    evidence    TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Лента проекта: этапы, приход людей в команду, закрытые вехи. По ней же
-- видно, что проект жив, а не только объявлен.
CREATE TABLE IF NOT EXISTS cb_venture_events (
    id          BIGSERIAL PRIMARY KEY,
    venture_id  BIGINT NOT NULL REFERENCES cb_ventures(id) ON DELETE CASCADE,
    actor       TEXT NOT NULL,
    kind        TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_venture_events ON cb_venture_events(venture_id, id);
