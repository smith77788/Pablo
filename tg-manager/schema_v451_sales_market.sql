-- schema_v451: общая карта спроса — рынок, который сам себя достраивает.
--
-- Каждая точка видела только свой несостоявшийся спрос (v450). Здесь владелец
-- может включить участие в общей карте: его обезличенный спрос (товар, город,
-- названная цена, число людей) складывается со спросом других участников, а
-- его товары показываются тем, кому их не хватает. Переписки и покупатели
-- одного владельца другим не видны никогда; группа показывается, только когда
-- в ней не меньше трёх разных магазинов (services/sales_market.py).
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS share_demand BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS city TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_bsp_share_demand ON bot_sales_personas (city) WHERE share_demand;
