-- schema_v691: дошло ли до владельца сообщение «бот добавлен в канал».
--
-- ЗАЧЕМ. Бота добавляют администратором канала по ссылке «выбрать канал», и
-- новый человек часто ещё не запускал бота. Тогда Telegram не даёт боту написать
-- первым («bot can't initiate conversation»), и кнопки «Веди канал сам» и
-- «Разбор и 3 поста» не доходили никогда: канал подключён, а человек об этом не
-- знает (прод 27.12.2026). Пустое announced_at — сообщение ещё не дошло, его
-- покажет /start.
-- Только ADD COLUMN IF NOT EXISTS, идемпотентно.

ALTER TABLE va_bot_channels ADD COLUMN IF NOT EXISTS announced_at TIMESTAMPTZ;

-- Уже подключённые каналы считаем объявленными: повторять старые сообщения
-- каждому владельцу при следующем /start незачем.
UPDATE va_bot_channels SET announced_at = updated_at WHERE announced_at IS NULL;
