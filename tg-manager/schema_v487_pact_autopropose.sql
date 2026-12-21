-- schema_v487: представитель сам предлагает договорённость клиенту
-- (services/deal_pacts.offer_from_persona). Выключено по умолчанию.
ALTER TABLE bot_sales_personas
    ADD COLUMN IF NOT EXISTS pact_autopropose_enabled BOOLEAN NOT NULL DEFAULT FALSE;
