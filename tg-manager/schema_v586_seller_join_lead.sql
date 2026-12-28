-- Заявка на вступление — это лид: бот менеджера продаж пишет человеку, который
-- подал заявку в канал или группу продавца. Только по включению продавца.
ALTER TABLE seller_public ADD COLUMN IF NOT EXISTS join_lead BOOLEAN NOT NULL DEFAULT FALSE;
