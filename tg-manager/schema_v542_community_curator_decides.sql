-- schema_v542: куратор знаний решает сам (services/community_curator.py).
--
-- Строку куратора с autonomy='review' создавала сама система: планировщик и
-- запуск разбора архива. Владелец продукта (24.12.2026) попросил не ждать
-- подтверждения каждого материала. «Только по кнопке» и выключенный куратор —
-- явный выбор, их не трогаем. Вернуть «применяю я» можно на экране агентов.
UPDATE cb_agents SET autonomy='auto'
 WHERE agent_key='knowledge_curator' AND autonomy='review' AND enabled;
