-- schema_v435: обнуление описания бота при всплеске (RBU, services/restrict_bot_usage).
--
-- Когда включён rbu_blank_description, во время всплеска /start описание бота
-- гасится через Bot API setMyDescription, а после всплеска — восстанавливается.
-- setMyDescription работает ГЛОБАЛЬНО (не на одного пользователя), поэтому
-- оригинал надо сохранить, чтобы вернуть его дословно. Состояние живёт на той
-- же строке конфига защиты бота.
ALTER TABLE bot_flood_config
    ADD COLUMN IF NOT EXISTS rbu_description_blanked BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE bot_flood_config
    ADD COLUMN IF NOT EXISTS rbu_saved_description TEXT;
