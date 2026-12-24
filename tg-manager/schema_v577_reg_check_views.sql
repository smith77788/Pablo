-- «Мои проверки» перестают терять объекты, которые проверил кто-то ещё.
--
-- Разрыв. `reg_check_cache` — ОБЩИЙ кэш, ключ (entity_id, entity_type), и
-- колонка `checked_by` при каждой проверке ПЕРЕЗАПИСЫВАЕТСЯ последним, кто
-- объект проверял. А «мои проверки» в мини-аппе и кнопка «Наблюдать» читали
-- именно её (`WHERE checked_by=$1`). Значит, стоило другому пользователю
-- проверить тот же канал — и у владельца объект молча пропадал из истории, а
-- кнопка отвечала «Сначала проверьте этот объект» тому, кто его проверял.
-- Чем популярнее объект, тем вернее он исчезал: терялись ровно самые частые.
--
-- Правка не трогает кэш (он общий по смыслу — результат проверки один на всех
-- и переиспользуется), а заводит СВОЙ журнал «кто что смотрел»: одна строка на
-- владельца и объект, время обновляется при повторной проверке.

CREATE TABLE IF NOT EXISTS reg_check_views (
    owner_id    BIGINT      NOT NULL,
    entity_id   BIGINT      NOT NULL,
    entity_type TEXT        NOT NULL,
    checked_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, entity_id, entity_type)
);

-- Экран читает свои проверки свежими вперёд и страницами.
CREATE INDEX IF NOT EXISTS idx_reg_check_views_owner_time
    ON reg_check_views (owner_id, checked_at DESC);

-- Что уцелело в общем кэше — отдаём владельцам, которые там записаны
-- последними: это не вся их история, но терять и её незачем.
INSERT INTO reg_check_views (owner_id, entity_id, entity_type, checked_at)
SELECT checked_by, entity_id, entity_type, checked_at
  FROM reg_check_cache
 WHERE checked_by IS NOT NULL
ON CONFLICT (owner_id, entity_id, entity_type) DO NOTHING;
