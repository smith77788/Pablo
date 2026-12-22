-- schema_v504: правила автоматизации бота принимают все типы, которые бот предлагает
-- и исполнитель (services/auto_responder.py) умеет выполнять.
--
-- automation_rules создана в schema_v9 с CHECK на четыре триггера и четыре
-- действия. Позже бот стал предлагать триггер «Неактивность» и действия
-- «Создать сделку» и «AI-ответ», а schema_v25 решил, что ALTER не нужен: CHECK
-- остался прежним, и сохранение такого правила падало с CheckViolation.
--
-- «Вебхук» сюда сознательно не входит: адрес задаёт владелец, а исполнитель
-- шлёт на него POST без проверки, что адрес не внутренний. Кнопку «Вебхук» бот
-- больше не показывает.
ALTER TABLE automation_rules
    DROP CONSTRAINT IF EXISTS automation_rules_trigger_type_check;
ALTER TABLE automation_rules
    ADD CONSTRAINT automation_rules_trigger_type_check
    CHECK (trigger_type IN ('message_received', 'user_joined', 'tag_added', 'keyword',
                            'inactivity'));

ALTER TABLE automation_rules
    DROP CONSTRAINT IF EXISTS automation_rules_action_type_check;
ALTER TABLE automation_rules
    ADD CONSTRAINT automation_rules_action_type_check
    CHECK (action_type IN ('send_message', 'add_tag', 'remove_tag', 'subscribe_funnel',
                           'create_deal', 'send_ai_reply'));
