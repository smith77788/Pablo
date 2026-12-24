-- schema_v445: команда продаж владельца — живые люди с ролями и сменами.
--
-- Заявки бота-продавца (services/sales_desk) шли только владельцу. Здесь
-- владелец приглашает людей по одноразовой ссылке в главного бота и выдаёт
-- роль: admin (вся точка, одобрения), manager (заказы и клиенты), operator
-- (только диалоги, которые взял сам). Заявки получают те, кто на смене.
CREATE TABLE IF NOT EXISTS sales_team (
    owner_id   BIGINT NOT NULL,
    user_id    BIGINT NOT NULL,
    role       TEXT NOT NULL CHECK (role IN ('admin', 'manager', 'operator')),
    name       TEXT NOT NULL DEFAULT '',
    on_shift   BOOLEAN NOT NULL DEFAULT TRUE,
    added_by   BIGINT,
    added_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, user_id),
    CHECK (owner_id <> user_id)
);
CREATE INDEX IF NOT EXISTS idx_sales_team_user ON sales_team (user_id);

CREATE TABLE IF NOT EXISTS sales_team_invites (
    code        TEXT PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    role        TEXT NOT NULL CHECK (role IN ('admin', 'manager', 'operator')),
    created_by  BIGINT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL DEFAULT now() + INTERVAL '7 days',
    used_by     BIGINT,
    used_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_sales_team_invites_owner ON sales_team_invites (owner_id);

-- Кто из команды ведёт диалог: следующие сообщения клиента идут ему, а не всем.
ALTER TABLE bot_sales_dialogs ADD COLUMN IF NOT EXISTS assigned_user_id BIGINT;

-- Кому именно ушло пересланное сообщение. Номер сообщения уникален только в
-- одном чате, а у каждого человека команды свой чат с главным ботом: ответ
-- ищется по паре (номер, получатель). NULL — старые строки, их получатель —
-- владелец бота.
ALTER TABLE relay_messages ADD COLUMN IF NOT EXISTS recipient_id BIGINT;
