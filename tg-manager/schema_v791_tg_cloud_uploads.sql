-- v791: загрузка файла в облако частями с продолжением после обрыва.
--
-- Недогруженный файл — та же строка tg_cloud_files со status='uploading', его
-- принятые части — строки tg_cloud_chunks. upload_key узнаёт тот же файл, когда
-- владелец выбирает его снова (имя, размер и дата изменения на устройстве);
-- part_size — размер части, с которым загрузка началась.
ALTER TABLE tg_cloud_files ADD COLUMN IF NOT EXISTS upload_key TEXT;
ALTER TABLE tg_cloud_files ADD COLUMN IF NOT EXISTS part_size INT;

CREATE INDEX IF NOT EXISTS idx_tg_cloud_files_uploading
    ON tg_cloud_files(owner_id, updated_at) WHERE status='uploading';
