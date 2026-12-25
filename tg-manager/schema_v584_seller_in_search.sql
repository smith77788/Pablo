-- Покупки из любого чата (гостевой режим главного бота): товары продавца
-- показываются в поиске сети только по его включению.
ALTER TABLE seller_public ADD COLUMN IF NOT EXISTS in_search BOOLEAN NOT NULL DEFAULT FALSE;
