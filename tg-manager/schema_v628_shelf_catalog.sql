-- schema_v628: каталог по фото полки (services/shelf_catalog.py, изобретение №11).
-- Запуск магазина упирался в прайс: вбивать десятки позиций руками долго, и
-- продавец бросает на половине. Теперь он снимает полку или витрину, зрячая
-- модель перечисляет, что видит, а цены продавец называет голосом.
--
-- Таблица нужна для одного: товар, у которого цены ЕЩЁ НЕТ, не должен
-- продаваться. Такие позиции заводятся выключенными и ждут цену, а здесь
-- хранится их очередь — чтобы продавец видел, что осталось назвать.
CREATE TABLE IF NOT EXISTS shelf_drafts (
    id          BIGSERIAL PRIMARY KEY,
    persona_id  BIGINT      NOT NULL REFERENCES bot_sales_personas(id) ON DELETE CASCADE,
    owner_id    BIGINT      NOT NULL,
    product_id  BIGINT      NOT NULL REFERENCES bot_sales_products(id) ON DELETE CASCADE,
    name        TEXT        NOT NULL,
    priced_at   TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_shelf_drafts_product ON shelf_drafts(product_id);
-- Что продавцу ещё осталось оценить.
CREATE INDEX IF NOT EXISTS idx_shelf_drafts_waiting
    ON shelf_drafts(persona_id, id) WHERE priced_at IS NULL;
