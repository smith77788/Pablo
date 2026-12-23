-- schema_v533: прайс и открытые заказы менеджера продаж — в валюте менеджера.
--
-- Валюту владелец выбирает одну, в «Настройке менеджера» (bot_sales_personas.
-- currency). У товара и заказа своя колонка currency с DEFAULT 'USD', и её
-- никто не выбирал: форма товара валюту не шлёт, заказ из диалога создавался с
-- «USD». Клиенту цены звучали в долларах при рублях в настройке (23.12).
-- Код теперь держит товары равными валюте менеджера; здесь — уже записанные.
--
-- Заказы правим только неоплаченные и без выставленного счёта: у счёта своя
-- валюта (invoice_currency), сверяемая с платежом.
UPDATE bot_sales_products pr
   SET currency = upper(left(p.currency, 8))
  FROM bot_sales_personas p
 WHERE pr.persona_id = p.id
   AND COALESCE(p.currency, '') <> ''
   AND pr.currency IS DISTINCT FROM upper(left(p.currency, 8));

UPDATE bot_sales_orders o
   SET currency = upper(left(p.currency, 8))
  FROM bot_sales_personas p
 WHERE o.persona_id = p.id
   AND o.status IN ('new', 'confirmed')
   AND o.paid_at IS NULL
   AND o.invoice_sent_at IS NULL
   AND COALESCE(p.currency, '') <> ''
   AND o.currency IS DISTINCT FROM upper(left(p.currency, 8));
