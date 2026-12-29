-- v790: порядок в облаке — папки, избранное и корзина.
--
-- Раньше у файла в облаке было одно действие — «удалить безвозвратно», а список
-- шёл одной лентой. Теперь удаление идёт через корзину: trashed_at — когда файл
-- туда попал, через 30 дней его стирает фоновый проход
-- (services/tg_cloud_organizer.purge_expired).
--
-- Папки одного уровня. Удаление папки файлы не трогает: они остаются без папки
-- (ON DELETE SET NULL).
CREATE TABLE IF NOT EXISTS tg_cloud_folders (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    name        TEXT   NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, name)
);

ALTER TABLE tg_cloud_files ADD COLUMN IF NOT EXISTS folder_id BIGINT
    REFERENCES tg_cloud_folders(id) ON DELETE SET NULL;
ALTER TABLE tg_cloud_files ADD COLUMN IF NOT EXISTS is_favorite BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE tg_cloud_files ADD COLUMN IF NOT EXISTS trashed_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_tg_cloud_files_folder
    ON tg_cloud_files(folder_id) WHERE folder_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_tg_cloud_files_trash
    ON tg_cloud_files(trashed_at) WHERE trashed_at IS NOT NULL;
-- Поиск уже загруженного файла с тем же содержимым.
CREATE INDEX IF NOT EXISTS idx_tg_cloud_files_sha ON tg_cloud_files(owner_id, sha256);
