-- schema_v502: след постоянного подключения аккаунта (services/audience_listener.py).
-- listener_enabled — только желание «слушать», а подключение живёт в памяти одного
-- процесса, и мини-апп его не видит. Менеджер продаж на аккаунте молчал, и понять
-- почему было нельзя. Теперь слушатель пишет сюда, чем кончилась попытка:
--   listener_state        — 'connected' (принимает сообщения), 'waiting' (аккаунт
--                           занят другой работой), 'failed' (не подключился),
--                           NULL — слушатель аккаунт не брал;
--   listener_reason       — почему ждёт или не подключился, по-русски;
--   listener_state_at     — когда состояние поменялось;
--   listener_connected_at — последнее успешное подключение.
ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS listener_state TEXT;
ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS listener_reason TEXT;
ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS listener_state_at TIMESTAMPTZ;
ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS listener_connected_at TIMESTAMPTZ;
