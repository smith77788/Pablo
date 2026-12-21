-- schema_v488: связь договорённости с нашим обещанием из неё
-- (services/pact_reputation: «слово держит: N из M вовремя»).
ALTER TABLE deal_pacts ADD COLUMN IF NOT EXISTS us_promise_id BIGINT;
CREATE INDEX IF NOT EXISTS deal_pacts_owner_agreed ON deal_pacts (owner_id) WHERE status = 'agreed';
