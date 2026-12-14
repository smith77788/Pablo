-- Аккаунт, выбывший из флота, объявляется владельцу — из ОДНОГО места.
--
-- Разрыв. `is_active=FALSE` на tg_accounts пишут четырнадцать мест в семи
-- модулях (проверка здоровья, strike-прогон, прогрев, активность, воркер
-- операций, пул сессий, сам монитор). Владельцу об этом говорило ровно одно
-- из них. Флот уменьшался молча: следующая массовая операция честно брала
-- меньше целей, а причину владелец искал по экрану аккаунтов сам.
--
-- Перечисление мест руками этот класс не закрывает — ровно тот урок из
-- CLAUDE.md про реестры: следующий путь деактивации в список не попадёт, и
-- узнает об этом никто. Поэтому факт выбытия ловит ТРИГГЕР на переходе
-- TRUE -> FALSE, а объявляет один наблюдатель (account_monitor).
--
-- Строка — не уведомление, а ЗАЯВКА на него: `notified_at` ставится ДО
-- отправки (необратимое действие отмечается до него), и возвращается только
-- на временном сбое доставки.

CREATE TABLE IF NOT EXISTS account_dropouts (
    id           BIGSERIAL PRIMARY KEY,
    account_id   BIGINT NOT NULL,
    owner_id     BIGINT,
    acc_status   TEXT,
    status_reason TEXT,
    detected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    notified_at  TIMESTAMPTZ            -- NULL = владельцу ещё не сказали
);

-- Наблюдатель читает ровно необъявленные, свежими вперёд.
CREATE INDEX IF NOT EXISTS idx_account_dropouts_pending
    ON account_dropouts (owner_id, detected_at DESC)
    WHERE notified_at IS NULL;

-- Один аккаунт — одна открытая заявка: аккаунт деактивируют подряд несколько
-- путей (воркер операций и проверка здоровья видят ту же мёртвую сессию), и
-- без этого владелец получил бы об одном выбытии несколько сообщений.
CREATE UNIQUE INDEX IF NOT EXISTS idx_account_dropouts_one_open
    ON account_dropouts (account_id)
    WHERE notified_at IS NULL;

CREATE OR REPLACE FUNCTION _account_dropout_capture() RETURNS trigger AS $$
BEGIN
    IF OLD.is_active IS TRUE AND NEW.is_active IS NOT TRUE THEN
        BEGIN
            INSERT INTO account_dropouts (account_id, owner_id, acc_status, status_reason)
            VALUES (NEW.id, NEW.owner_id, NEW.acc_status, NEW.status_reason)
            ON CONFLICT DO NOTHING;
        EXCEPTION WHEN OTHERS THEN
            -- Заявка на уведомление не может стоить деактивации: аккаунт
            -- выключают, потому что Telegram его уже не пускает.
            RAISE WARNING 'account dropout (account %) skipped: %', NEW.id, SQLERRM;
        END;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_account_dropout_capture ON tg_accounts;
CREATE TRIGGER trg_account_dropout_capture
    AFTER UPDATE OF is_active ON tg_accounts
    FOR EACH ROW
    EXECUTE FUNCTION _account_dropout_capture();
