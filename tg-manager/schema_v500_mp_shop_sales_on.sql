-- schema_v500: владелец площадки 21.12.2026 сказал включить продажи в магазине
-- «Услуги и поставщики». Рубильник приёма оплаты (MP_SHOP_SALES_ENABLED)
-- включается с выкладкой. Выключается в мини-аппе («Услуги и поставщики» →
-- «Модерация»); уже выставленное там значение эта строка не трогает. Выплаты
-- поставщикам (MP_SHOP_PAYOUTS_ENABLED) остаются выключенными.
INSERT INTO platform_settings (key, value, updated_at)
VALUES ('switch:mp_shop_sales_enabled', 'on', now())
ON CONFLICT (key) DO NOTHING;
