-- schema_v503: шаблоны сообщений бота переезжают в asset_templates (asset_type='post').
-- Бот хранил их в message_templates, мини-апп — в asset_templates, и шаблон,
-- сохранённый с одной стороны, другая не видела. Теперь обе стороны работают с
-- asset_templates (database/repos/templates.py). Переносим строки, которых там
-- ещё нет (то же название и тот же текст у того же владельца). message_templates
-- не удаляем: она больше не пишется и остаётся как была на случай отката.
INSERT INTO asset_templates (owner_id, asset_type, name, template, created_at)
SELECT m.owner_id, 'post', m.name, jsonb_build_object('text', m.text), m.created_at
FROM message_templates m
WHERE NOT EXISTS (
    SELECT 1 FROM asset_templates a
    WHERE a.owner_id = m.owner_id AND a.asset_type = 'post'
      AND a.name = m.name AND a.template->>'text' = m.text
);
