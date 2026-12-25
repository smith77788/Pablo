-- schema_v545: «Ядро сообщества» (services/community_core, community_contribution,
-- community_connect).
--
-- Первый состав с бессрочными местами, платный вход и продление, статусы за
-- вклад, метки у имени, возврат бывших участников и знакомства через
-- участника-связного. Всё висит на cb_communities и удаляется вместе с ним.
--
-- Только CREATE ... IF NOT EXISTS, идемпотентно.

CREATE TABLE IF NOT EXISTS cb_core_settings (
    community_id      BIGINT PRIMARY KEY REFERENCES cb_communities(id) ON DELETE CASCADE,
    enabled           BOOLEAN NOT NULL DEFAULT FALSE,
    enabled_at        TIMESTAMPTZ,
    founder_limit     INTEGER NOT NULL DEFAULT 500 CHECK (founder_limit BETWEEN 0 AND 200000),
    label_founder     TEXT NOT NULL DEFAULT 'Основатель',
    label_core        TEXT NOT NULL DEFAULT 'Ядро',
    label_node        TEXT NOT NULL DEFAULT 'Связной',
    label_mod         TEXT NOT NULL DEFAULT 'Модератор',
    -- Цены в звёздах Telegram; 0 — платного входа (продления) нет.
    join_stars        INTEGER NOT NULL DEFAULT 0 CHECK (join_stars BETWEEN 0 AND 10000),
    renew_stars       INTEGER NOT NULL DEFAULT 0 CHECK (renew_stars BETWEEN 0 AND 10000),
    period_days       INTEGER NOT NULL DEFAULT 30 CHECK (period_days BETWEEN 1 AND 366),
    grace_days        INTEGER NOT NULL DEFAULT 5 CHECK (grace_days BETWEEN 1 AND 60),
    -- Бот владельца, который выставляет счёт: звёзды приходят на ЕГО баланс.
    bot_id            BIGINT,
    autonomy          TEXT NOT NULL DEFAULT 'auto' CHECK (autonomy IN ('review', 'auto')),
    status_covers_fee BOOLEAN NOT NULL DEFAULT TRUE,
    -- Без платы за вход заявки принимает движок (иначе решает владелец).
    open_entry        BOOLEAN NOT NULL DEFAULT TRUE,
    return_former     BOOLEAN NOT NULL DEFAULT TRUE,
    auto_remove       BOOLEAN NOT NULL DEFAULT TRUE,
    core_min          INTEGER NOT NULL DEFAULT 30 CHECK (core_min BETWEEN 5 AND 1000),
    node_min          INTEGER NOT NULL DEFAULT 30 CHECK (node_min BETWEEN 5 AND 1000),
    gate_link         TEXT NOT NULL DEFAULT '',
    -- Рост: сколько приведённых друзей дают бессрочное место бесплатно (0 —
    -- нельзя) и на сколько дней каждый продлевает оплаченный доступ.
    invite_seat       INTEGER NOT NULL DEFAULT 3 CHECK (invite_seat BETWEEN 0 AND 100),
    invite_days       INTEGER NOT NULL DEFAULT 7 CHECK (invite_days BETWEEN 0 AND 365),
    milestones        BOOLEAN NOT NULL DEFAULT TRUE,
    milestone_done    INTEGER NOT NULL DEFAULT 0,
    -- Кнопка «Сделать такое сообщество» с партнёрской ссылкой владельца.
    promote_engine    BOOLEAN NOT NULL DEFAULT TRUE,
    scored_at         TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Кто вошёл уже после запуска ядра. Остальных бот видит впервые, когда они
-- напишут: это старожилы, им место первого состава положено без условий.
CREATE TABLE IF NOT EXISTS cb_core_newcomers (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    PRIMARY KEY (community_id, tg_user_id)
);

-- Место первого состава. Номер выдаётся один раз и не переиспользуется:
-- отозванное место освобождает квоту, но не чужой номер.
CREATE TABLE IF NOT EXISTS cb_core_seats (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    seat_no       INTEGER NOT NULL,
    tg_user_id    BIGINT NOT NULL,
    source        TEXT NOT NULL CHECK (source IN ('payment', 'return', 'launch', 'owner', 'invite')),
    granted_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at    TIMESTAMPTZ,
    UNIQUE (community_id, seat_no)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_core_seats_live
    ON cb_core_seats(community_id, tg_user_id) WHERE revoked_at IS NULL;

-- Оплаченный срок. Движок исключает ТОЛЬКО тех, у кого здесь есть строка:
-- кто никогда не платил за вход, того неоплата не касается.
CREATE TABLE IF NOT EXISTS cb_core_access (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    until         TIMESTAMPTZ NOT NULL,
    auto_renew    BOOLEAN NOT NULL DEFAULT FALSE,
    remind_stage  SMALLINT NOT NULL DEFAULT 0,
    removed_at    TIMESTAMPTZ,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (community_id, tg_user_id)
);
CREATE INDEX IF NOT EXISTS idx_cb_core_access_until ON cb_core_access(until) WHERE removed_at IS NULL;

CREATE TABLE IF NOT EXISTS cb_core_invoices (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    bot_id        BIGINT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('founder', 'join', 'renew')),
    stars         INTEGER NOT NULL CHECK (stars > 0),
    -- На сколько дней продлевает: условия фиксируются в счёте, правка цен и
    -- срока владельцем не меняет уже купленное.
    period_days   INTEGER NOT NULL DEFAULT 30,
    subscription  BOOLEAN NOT NULL DEFAULT FALSE,
    link          TEXT NOT NULL DEFAULT '',
    hold_until    TIMESTAMPTZ NOT NULL,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'paid', 'expired')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    paid_at       TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_core_invoices_open
    ON cb_core_invoices(community_id, tg_user_id) WHERE status = 'open';

-- Одно списание Telegram — одна строка: повторная доставка не продлит дважды.
CREATE TABLE IF NOT EXISTS cb_core_charges (
    charge_id     TEXT PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    invoice_id    BIGINT NOT NULL REFERENCES cb_core_invoices(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    stars         INTEGER NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_core_charges_comm ON cb_core_charges(community_id, created_at DESC);

CREATE TABLE IF NOT EXISTS cb_core_statuses (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('core', 'node')),
    state         TEXT NOT NULL CHECK (state IN ('proposed', 'active', 'rejected', 'lapsed')),
    score         INTEGER NOT NULL DEFAULT 0,
    evidence      JSONB NOT NULL DEFAULT '[]'::jsonb,
    -- С какого дня вклад ниже порога сохранения: статус снимается не сразу.
    below_since   TIMESTAMPTZ,
    notified_at   TIMESTAMPTZ,
    decided_by    TEXT NOT NULL DEFAULT '',
    decided_at    TIMESTAMPTZ,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (community_id, tg_user_id, status)
);

-- Какая метка уже стоит в Telegram: повторный проход трогает только разницу.
CREATE TABLE IF NOT EXISTS cb_core_tags (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    tag           TEXT NOT NULL DEFAULT '',
    error         TEXT NOT NULL DEFAULT '',
    synced_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (community_id, tg_user_id)
);

-- Бывшие участники, которым владелец вернул место (список из старого бота).
CREATE TABLE IF NOT EXISTS cb_core_returnees (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    -- id числом либо имя пользователя строчными буквами без @.
    who           TEXT NOT NULL,
    used_by       BIGINT,
    used_at       TIMESTAMPTZ,
    invited_at    TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, who)
);

-- Дни, когда участник писал. Текста здесь нет: нужен только ритм участия.
CREATE TABLE IF NOT EXISTS cb_core_activity (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    day           DATE NOT NULL DEFAULT CURRENT_DATE,
    PRIMARY KEY (community_id, tg_user_id, day)
);

-- Знакомство через третьего: связной сводит двоих, соглашаются оба, через
-- неделю оба отдельно говорят, был ли толк.
CREATE TABLE IF NOT EXISTS cb_connects (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    broker_tg     BIGINT NOT NULL,
    a_tg          BIGINT NOT NULL,
    b_tg          BIGINT NOT NULL,
    reason        TEXT NOT NULL,
    a_ok          BOOLEAN,
    b_ok          BOOLEAN,
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'accepted', 'declined', 'expired', 'undeliverable')),
    a_result      TEXT NOT NULL DEFAULT '' CHECK (a_result IN ('', 'deal', 'useful', 'none')),
    b_result      TEXT NOT NULL DEFAULT '' CHECK (b_result IN ('', 'deal', 'useful', 'none')),
    asked_at      TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at    TIMESTAMPTZ,
    CHECK (a_tg < b_tg AND broker_tg <> a_tg AND broker_tg <> b_tg)
);
-- Одну пару в сообществе знакомят один раз (живой или состоявшийся запрос).
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_connects_pair
    ON cb_connects(community_id, a_tg, b_tg) WHERE status IN ('pending', 'accepted');
CREATE INDEX IF NOT EXISTS idx_cb_connects_broker ON cb_connects(community_id, broker_tg, created_at DESC);

-- Личная ссылка приглашения: по ней видно, кто привёл человека.
CREATE TABLE IF NOT EXISTS cb_core_invites (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    link          TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (community_id, tg_user_id)
);
CREATE INDEX IF NOT EXISTS idx_cb_core_invites_link ON cb_core_invites(link);

-- Кто кого привёл. Засчитывается один раз: сразу при оплате либо когда
-- человек две недели действительно участвует.
CREATE TABLE IF NOT EXISTS cb_core_referrals (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    invited_tg    BIGINT NOT NULL,
    inviter_tg    BIGINT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    counted_at    TIMESTAMPTZ,
    PRIMARY KEY (community_id, invited_tg),
    CHECK (invited_tg <> inviter_tg)
);
CREATE INDEX IF NOT EXISTS idx_cb_core_referrals_inviter ON cb_core_referrals(community_id, inviter_tg);
