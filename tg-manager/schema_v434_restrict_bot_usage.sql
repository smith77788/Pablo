-- schema_v434: Restrict Bot Usage (services/restrict_bot_usage.py).
--
-- Атака: ферма на голом MTProto (Telethon/Pyrogram/TDLib) шлёт одному боту
-- пачку `/start` и уходит, не открывая UI. Публичный бот по Bot API не может
-- ни отказать в `/start`, ни убрать кнопку «Запустить», ни отфильтровать
-- новый user_id. Поэтому защита бьёт не по доставке, а по ВЫГОДЕ: во время
-- всплеска пользователь, не доказанный как живой человек, замораживается —
-- бот ему не отвечает (включая реакцию на /start) и не отдаёт ни одной
-- ссылки. Разморозка мгновенная при первом человеческом действии.
--
-- Два флага на конфиг защиты бота (переиспользуем bot_flood_config, где уже
-- живёт детектор всплеска): включение RBU и опциональное обнуление описания
-- бота на время всплеска. Обнуление описания — ГЛОБАЛЬНОЕ (setMyDescription не
-- умеет на одного пользователя), поэтому по умолчанию выключено.
ALTER TABLE bot_flood_config
    ADD COLUMN IF NOT EXISTS rbu_enabled BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE bot_flood_config
    ADD COLUMN IF NOT EXISTS rbu_blank_description BOOLEAN NOT NULL DEFAULT FALSE;

-- Доказанный человек: отметка живёт на подписчике бота. Ставится при первом
-- человеческом действии (осмысленное сообщение, не /start). Раз выставлена —
-- пользователя RBU больше не трогает ни в этот всплеск, ни в следующий.
ALTER TABLE bot_users
    ADD COLUMN IF NOT EXISTS proven_human BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE bot_users
    ADD COLUMN IF NOT EXISTS proven_at TIMESTAMPTZ;
