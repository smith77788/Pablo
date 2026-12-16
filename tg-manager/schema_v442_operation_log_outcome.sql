-- schema_v442: код итога по цели в журнале операции.
--
-- Журнал хранит status (ok / skip / error …) и свободный текст message. По
-- тексту нельзя отфильтровать «не найден» от «закрыл приглашения» и пустить
-- в повтор только тех, кому стоит пробовать снова. Код итога — короткое
-- значение из справочника services/outcome_codes.py.
--
-- Колонка необязательная: старые строки остаются с NULL, и код для них
-- выводится из status при чтении (outcome_codes.infer_from_status).
-- Индекс нужен для сводки и фильтра по коду в пределах одной операции.
ALTER TABLE operation_log ADD COLUMN IF NOT EXISTS outcome TEXT;
CREATE INDEX IF NOT EXISTS idx_op_log_op_outcome ON operation_log (op_id, outcome);
