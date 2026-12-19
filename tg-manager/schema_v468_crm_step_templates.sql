-- schema_v468: «ИИ, который заменяет сам себя» для «Что сделать дальше».
--
-- Владелец взял текст шага (скопировал или открыл чат) — текст становится его
-- шаблоном для той же ситуации (этап + шаг по правилам). В следующий раз в
-- такой ситуации шаблон отдаётся без обращения к ИИ. Имя клиента хранится
-- как {name}. «Другой вариант» в карточке идёт к ИИ мимо шаблона.
CREATE TABLE IF NOT EXISTS crm_step_templates (
    owner_id    BIGINT NOT NULL,
    situation   TEXT   NOT NULL,
    action      TEXT   NOT NULL,
    message     TEXT   NOT NULL,
    uses        INT    NOT NULL DEFAULT 1,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, situation)
);
