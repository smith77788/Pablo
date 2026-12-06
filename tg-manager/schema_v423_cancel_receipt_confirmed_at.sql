-- Отдельное время записи итога отмены, а не запроса остановки.
-- Существующим строкам дату не вычисляем: finished_at мог появиться до итога.
ALTER TABLE operation_queue
    ADD COLUMN IF NOT EXISTS cancel_receipt_confirmed_at TIMESTAMPTZ;

CREATE OR REPLACE FUNCTION _is_cancelled_queue_receipt(receipt JSONB)
RETURNS BOOLEAN LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT COALESCE(
        jsonb_typeof(receipt) = 'object'
        AND receipt->>'status' = 'cancelled'
        AND jsonb_typeof(receipt->'ok') = 'number' AND receipt->>'ok' ~ '^[0-9]+$'
        AND jsonb_typeof(receipt->'failed') = 'number' AND receipt->>'failed' ~ '^[0-9]+$'
        AND jsonb_typeof(receipt->'total') = 'number' AND receipt->>'total' ~ '^[0-9]+$'
        AND jsonb_typeof(receipt->'summary') = 'string' AND receipt->>'summary' ~ '[^[:space:]]',
        FALSE
    )
$$;

CREATE OR REPLACE FUNCTION _stamp_cancelled_queue_receipt()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM 'cancelled'
       OR NEW.finished_at IS NULL
       OR _is_cancelled_queue_receipt(NEW.result) IS NOT TRUE THEN
        NEW.cancel_receipt_confirmed_at := NULL;
    ELSIF TG_OP = 'INSERT' THEN
        NEW.cancel_receipt_confirmed_at := clock_timestamp();
    ELSIF OLD.status = 'cancelled' AND OLD.finished_at IS NOT NULL
          AND _is_cancelled_queue_receipt(OLD.result) IS TRUE THEN
        -- Не приклеиваем отметку к историческим итогам и не двигаем
        -- уже известное время при идемпотентном повторе/уточнении результата.
        -- При исправлении самой отметки остановки пара времён более не подтверждена.
        NEW.cancel_receipt_confirmed_at := CASE
            WHEN NEW.finished_at = OLD.finished_at THEN OLD.cancel_receipt_confirmed_at
            ELSE NULL
        END;
    ELSIF OLD.result IS DISTINCT FROM NEW.result THEN
        NEW.cancel_receipt_confirmed_at := clock_timestamp();
    ELSE
        -- Простая смена статуса при оставшемся от старой попытки итоге.
        NEW.cancel_receipt_confirmed_at := NULL;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_stamp_cancelled_queue_receipt ON operation_queue;
CREATE TRIGGER trg_stamp_cancelled_queue_receipt
BEFORE INSERT OR UPDATE OF status, result, finished_at, cancel_receipt_confirmed_at
ON operation_queue FOR EACH ROW
EXECUTE FUNCTION _stamp_cancelled_queue_receipt();
