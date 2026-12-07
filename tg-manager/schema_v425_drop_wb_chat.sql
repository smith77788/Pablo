-- Удаление подсистемы WB Chat (аккаунтная автоматизация мессенджера
-- Wildberries) — целиком, по решению владельца от 06.12.2026.
--
-- Подсистема была мёртвой с рождения: пакет `services/wb_chat/` не звали ни
-- бот, ни мини-апп, ни `main.py`, а транспорт у неё существовал только в
-- заглушечном (mock) виде — публичного протокола WB Chat нет, то есть ни одно
-- реальное сообщение через неё не ушло и уйти не могло. Код удалён тем же
-- коммитом; здесь убираются её таблицы, чтобы схема не несла четыре таблицы,
-- которых не читает никто.
--
-- Сама миграция `schema_v185_wb_chat.sql` остаётся на месте: история схемы
-- заморожена (`deploy/scripts/lock_migrations.py`), и удалять прошлый файл
-- нельзя — отменять его надо вперёд, а не назад.
--
-- Данных в этих таблицах быть не может по причине выше, поэтому DROP
-- безопасен. CASCADE — из-за внешних ключей между wb_operations и
-- wb_operation_targets.

DROP TABLE IF EXISTS wb_operation_targets CASCADE;
DROP TABLE IF EXISTS wb_account_budget CASCADE;
DROP TABLE IF EXISTS wb_operations CASCADE;
DROP TABLE IF EXISTS wb_accounts CASCADE;
