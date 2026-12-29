-- schema_v696: у проигранной сделки спрашивают причину.
--
-- Сделку можно было перетащить в «Проиграно» одним движением — и этим всё
-- заканчивалось. Доска честно показывала «3 из 10», но ПОЧЕМУ семеро ушли, не
-- знал никто: ни продавец, ни владелец. А это самое дорогое знание в отделе
-- продаж: «дорого» лечится рассрочкой, «выбрали другого» — сравнением,
-- «не сейчас» — возвратом через месяц, и это три разных решения.
--
-- Колонка одна и та же у обеих систем сделок: простая сделка (crm_deals) и
-- карточка воронки (contact_crm) закрываются одним и тем же действием, и
-- разбор причин должен складываться по обеим, иначе он врёт.
ALTER TABLE crm_deals
    ADD COLUMN IF NOT EXISTS lost_reason TEXT;

ALTER TABLE contact_crm
    ADD COLUMN IF NOT EXISTS lost_reason TEXT;

-- Разбор причин читается по проигранным за период: индекс частичный, потому
-- что проигранных заметно меньше, чем строк всего.
CREATE INDEX IF NOT EXISTS idx_crm_deals_lost_reason
    ON crm_deals (owner_id, updated_at)
    WHERE stage = 'lost';

CREATE INDEX IF NOT EXISTS idx_contact_crm_lost_reason
    ON contact_crm (owner_id, updated_at)
    WHERE stage = 'lost';
