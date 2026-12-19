-- schema_v460: реестр обещаний CRM.
--
-- В переписке с клиентом обещают обе стороны: «пришлём счёт до пятницы»,
-- «оплачу в понедельник». Раньше эти сроки жили только в чате, и их
-- забывали. crm_promises — обещание с тем, кто обещал (us — бизнес,
-- client — клиент), что, к какому сроку и статусом:
--   open      — ждём; «нарушено» = open и срок прошёл (считается, не хранится);
--   check     — ИИ не уверен в разборе: показываем «проверьте», нарушенным
--               не считаем, пока владелец не подтвердит;
--   done / cancelled — закрыто владельцем.
-- fingerprint не даёт одному и тому же обещанию из повторного разбора лечь
-- второй строкой. notified_at — когда владельцу ушло «наше обещание
-- просрочено» (один раз на срок).
--
-- crm_promise_scans — докуда переписка клиента уже разобрана, чтобы фоновый
-- разбор не тратил ИИ на одни и те же сообщения.
CREATE TABLE IF NOT EXISTS crm_promises (
    id           BIGSERIAL PRIMARY KEY,
    owner_id     BIGINT NOT NULL,
    contact_id   UUID NOT NULL REFERENCES unified_contacts(id) ON DELETE CASCADE,
    who          TEXT NOT NULL CHECK (who IN ('us', 'client')),
    text         TEXT NOT NULL,
    due_at       TIMESTAMPTZ,
    status       TEXT NOT NULL DEFAULT 'open'
                 CHECK (status IN ('open', 'check', 'done', 'cancelled')),
    source       TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'ai')),
    quote        TEXT,
    fingerprint  TEXT NOT NULL,
    notified_at  TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_id, contact_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_crm_promises_contact
    ON crm_promises (owner_id, contact_id);
CREATE INDEX IF NOT EXISTS idx_crm_promises_open_due
    ON crm_promises (due_at) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS crm_promise_scans (
    owner_id       BIGINT NOT NULL,
    contact_id     UUID NOT NULL REFERENCES unified_contacts(id) ON DELETE CASCADE,
    scanned_until  TIMESTAMPTZ NOT NULL,
    scanned_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, contact_id)
);
