-- schema_v445: утренний план продавца.
--
-- Раз в день в 9 утра по поясу владельца бот присылает план по CRM: наши
-- просроченные обещания, просроченные напоминания, напоминания на сегодня,
-- остывающие сделки, нарушенные обещания клиентов. Пустой план не
-- присылается. enabled — владелец может отключить план кнопкой в самом
-- сообщении. sent_on — местная дата последнего плана: один план в день, и
-- два процесса не пришлют его дважды (UPDATE … WHERE sent_on < сегодня).
CREATE TABLE IF NOT EXISTS crm_morning_plans (
    owner_id    BIGINT PRIMARY KEY,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    sent_on     DATE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
