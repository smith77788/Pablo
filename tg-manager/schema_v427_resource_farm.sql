-- schema_v426: «Ферма отлёжки» — каналы, группы и боты, которые система сама
-- создаёт, ведёт ежедневными публикациями и по заказу передаёт получателям.
--
-- Жизненный цикл ресурса (farm_resources.status):
--   creating     — место занято ДО обращения к Telegram (отметка до действия:
--                  повтор не создаст второй канал);
--   warming      — отлёживается, идут публикации по пресету;
--   ready        — отлёжка ≥ 21 дня и публикации ежедневные; постинг
--                  продолжается, меняется только статус;
--   reserved     — подобран в заказ, ждёт своей очереди на передачу;
--   transferring — передача владельца начата (исход проверяется перед повтором);
--   transferred  — владелец передан, ждёт ручного подтверждения получения;
--   confirmed    — получение подтверждено владельцем фермы;
--   failed       — создание не удалось или ресурс потерян.

CREATE TABLE IF NOT EXISTS farm_profiles (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    name        TEXT NOT NULL,
    preset      TEXT NOT NULL DEFAULT 'medium'
                CHECK (preset IN ('slow', 'medium', 'fast')),
    topic       TEXT NOT NULL DEFAULT '',
    ai_prompt   TEXT NOT NULL DEFAULT '',
    -- Доля постов, которые пишет ИИ (остальные — из заготовок), в процентах.
    ai_share    SMALLINT NOT NULL DEFAULT 50 CHECK (ai_share BETWEEN 0 AND 100),
    -- Живость отлёжки: вступления, просмотры и реакции аккаунтов флота, а в
    -- группах — короткие реплики между ними.
    activity    TEXT NOT NULL DEFAULT 'normal'
                CHECK (activity IN ('off', 'low', 'normal', 'high')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_farm_profiles_owner ON farm_profiles(owner_id);

CREATE TABLE IF NOT EXISTS farm_templates (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    profile_id  BIGINT NOT NULL REFERENCES farm_profiles(id) ON DELETE CASCADE,
    body        TEXT NOT NULL,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    used_count  INTEGER NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_farm_templates_profile ON farm_templates(profile_id);

-- Задание на создание: «N каналов с этих аккаунтов». Telegram не даёт создать
-- много за сутки с одного аккаунта, поэтому задание живёт днями и добирается
-- по мере того, как у аккаунтов освобождается суточный лимит.
CREATE TABLE IF NOT EXISTS farm_create_jobs (
    id           BIGSERIAL PRIMARY KEY,
    owner_id     BIGINT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('channel', 'group', 'bot')),
    requested    INTEGER NOT NULL CHECK (requested > 0),
    profile_id   BIGINT REFERENCES farm_profiles(id) ON DELETE SET NULL,
    account_ids  BIGINT[] NOT NULL DEFAULT '{}',
    title_base   TEXT NOT NULL DEFAULT '',
    -- Суточный предел созданий на ОДИН аккаунт; темп ниже него подстраивает
    -- farm_account_pace по ответам Telegram.
    daily_cap    INTEGER NOT NULL DEFAULT 25 CHECK (daily_cap BETWEEN 1 AND 200),
    -- Сколько аккаунтов создают одновременно.
    concurrency  INTEGER NOT NULL DEFAULT 5 CHECK (concurrency BETWEEN 1 AND 50),
    make_public  BOOLEAN NOT NULL DEFAULT FALSE,
    with_discussion BOOLEAN NOT NULL DEFAULT FALSE,
    with_avatar  BOOLEAN NOT NULL DEFAULT TRUE,
    created_count INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active', 'paused', 'done', 'cancelled')),
    note         TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_farm_create_jobs_owner ON farm_create_jobs(owner_id, status);

CREATE TABLE IF NOT EXISTS farm_resources (
    id              BIGSERIAL PRIMARY KEY,
    owner_id        BIGINT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('channel', 'group', 'bot')),
    status          TEXT NOT NULL DEFAULT 'creating'
                    CHECK (status IN ('creating', 'warming', 'ready', 'reserved',
                                      'transferring', 'transferred', 'confirmed',
                                      'failed')),
    job_id          BIGINT REFERENCES farm_create_jobs(id) ON DELETE SET NULL,
    job_slot        INTEGER,
    profile_id      BIGINT REFERENCES farm_profiles(id) ON DELETE SET NULL,
    creator_acc_id  BIGINT,
    tg_id           BIGINT,
    access_hash     BIGINT,
    title           TEXT NOT NULL DEFAULT '',
    username        TEXT,
    bot_token_enc   TEXT,
    bot_username    TEXT,
    about           TEXT NOT NULL DEFAULT '',
    invite_link     TEXT,
    decorated       BOOLEAN NOT NULL DEFAULT FALSE,
    discussion_tg_id BIGINT,
    -- Резервный админ из флота: держит постинг, если создателя забанят.
    backup_acc_id   BIGINT,
    -- Аккаунты флота, вступившие в ресурс ради живости, и цель по их числу.
    member_acc_ids  BIGINT[] NOT NULL DEFAULT '{}',
    target_members  INTEGER NOT NULL DEFAULT 0,
    -- Бот публикует в канал фермы, где он админ (ресурс-хозяин).
    host_resource_id BIGINT,
    alive_checked_at TIMESTAMPTZ,
    readiness       SMALLINT NOT NULL DEFAULT 0,
    -- Возраст ресурса считается от этой отметки (момент создания в Telegram).
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    ready_at        TIMESTAMPTZ,
    next_post_at    TIMESTAMPTZ,
    last_post_at    TIMESTAMPTZ,
    posts_total     INTEGER NOT NULL DEFAULT 0,
    post_fail_streak INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    order_id        BIGINT,
    recipient       TEXT,
    transferred_at  TIMESTAMPTZ,
    confirmed_at    TIMESTAMPTZ,
    creator_left    BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Слот задания занимается ровно одной строкой: это и есть отметка до действия.
CREATE UNIQUE INDEX IF NOT EXISTS uq_farm_resources_job_slot
    ON farm_resources(job_id, job_slot) WHERE job_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_farm_resources_tg
    ON farm_resources(owner_id, kind, tg_id) WHERE tg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_farm_resources_owner_status
    ON farm_resources(owner_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_farm_resources_due
    ON farm_resources(next_post_at) WHERE status IN ('warming', 'ready', 'reserved');

-- Журнал публикаций. (resource_id, slot_at) уникален: слот занимается ДО
-- отправки, и повтор после рестарта не отправит тот же пост второй раз.
CREATE TABLE IF NOT EXISTS farm_post_log (
    id           BIGSERIAL PRIMARY KEY,
    resource_id  BIGINT NOT NULL REFERENCES farm_resources(id) ON DELETE CASCADE,
    owner_id     BIGINT NOT NULL,
    slot_at      TIMESTAMPTZ NOT NULL,
    posted_at    TIMESTAMPTZ,
    source       TEXT NOT NULL DEFAULT '',
    msg_id       BIGINT,
    -- Начало текста: ИИ получает последние посты ресурса, чтобы не повторяться.
    text_head    TEXT,
    ok           BOOLEAN,
    error        TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (resource_id, slot_at)
);
CREATE INDEX IF NOT EXISTS idx_farm_post_log_resource_day
    ON farm_post_log(resource_id, posted_at) WHERE ok;

-- Заказ на выдачу: «N ресурсов возрастом от X дней — на эти аккаунты».
CREATE TABLE IF NOT EXISTS farm_orders (
    id                BIGSERIAL PRIMARY KEY,
    owner_id          BIGINT NOT NULL,
    kind              TEXT NOT NULL CHECK (kind IN ('channel', 'group', 'bot')),
    quantity          INTEGER NOT NULL CHECK (quantity > 0),
    min_age_days      INTEGER NOT NULL DEFAULT 21 CHECK (min_age_days >= 21),
    pace              TEXT NOT NULL DEFAULT 'careful'
                      CHECK (pace IN ('careful', 'normal', 'fast')),
    per_recipient_cap INTEGER NOT NULL DEFAULT 450,
    auto_fill         BOOLEAN NOT NULL DEFAULT TRUE,
    status            TEXT NOT NULL DEFAULT 'running'
                      CHECK (status IN ('running', 'paused', 'stopped', 'done', 'cancelled')),
    stop_reason       TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_farm_orders_owner ON farm_orders(owner_id, status);

CREATE TABLE IF NOT EXISTS farm_order_recipients (
    id            BIGSERIAL PRIMARY KEY,
    order_id      BIGINT NOT NULL REFERENCES farm_orders(id) ON DELETE CASCADE,
    owner_id      BIGINT NOT NULL,
    username      TEXT NOT NULL,
    tg_user_id    BIGINT,
    quota         INTEGER NOT NULL DEFAULT 0,
    -- Telegram ответил USER_CHANNELS_TOO_MUCH: больше этому получателю не даём,
    -- его остаток раздаётся остальным.
    is_full       BOOLEAN NOT NULL DEFAULT FALSE,
    last_received_at TIMESTAMPTZ,
    UNIQUE (order_id, username)
);

CREATE TABLE IF NOT EXISTS farm_order_items (
    id              BIGSERIAL PRIMARY KEY,
    order_id        BIGINT NOT NULL REFERENCES farm_orders(id) ON DELETE CASCADE,
    owner_id        BIGINT NOT NULL,
    resource_id     BIGINT NOT NULL REFERENCES farm_resources(id) ON DELETE CASCADE,
    recipient_id    BIGINT REFERENCES farm_order_recipients(id) ON DELETE SET NULL,
    status          TEXT NOT NULL DEFAULT 'planned'
                    CHECK (status IN ('planned', 'awaiting_join', 'transferring',
                                      'transferred', 'confirmed', 'failed', 'released')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    invite_link     TEXT,
    error           TEXT,
    started_at      TIMESTAMPTZ,
    transferred_at  TIMESTAMPTZ,
    confirmed_at    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Ресурс не может стоять в двух живых позициях сразу.
CREATE UNIQUE INDEX IF NOT EXISTS uq_farm_order_items_live_resource
    ON farm_order_items(resource_id)
    WHERE status IN ('planned', 'awaiting_join', 'transferring', 'transferred', 'confirmed');
CREATE INDEX IF NOT EXISTS idx_farm_order_items_due
    ON farm_order_items(order_id, status, next_attempt_at);

-- Темп создания по аккаунту: сколько создано сегодня, выученный потолок и
-- пауза после FloodWait. Потолок падает на флуде и медленно растёт на успехах.
CREATE TABLE IF NOT EXISTS farm_account_pace (
    acc_id       BIGINT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('channel', 'group', 'bot', 'transfer')),
    owner_id     BIGINT NOT NULL,
    day          DATE NOT NULL DEFAULT CURRENT_DATE,
    done_today   INTEGER NOT NULL DEFAULT 0,
    learned_cap  INTEGER,
    flood_until  TIMESTAMPTZ,
    last_action_at TIMESTAMPTZ,
    -- Telegram сказал «больше нельзя» насовсем (20 ботов, 500 каналов).
    exhausted    BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (acc_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_farm_account_pace_owner ON farm_account_pace(owner_id);

-- Ежедневная сводка фермы: отметка «за этот день отправлена» ставится ДО
-- отправки — потерянная сводка дешевле второй.
CREATE TABLE IF NOT EXISTS farm_digest_log (
    owner_id  BIGINT NOT NULL,
    day       DATE NOT NULL,
    sent_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, day)
);
