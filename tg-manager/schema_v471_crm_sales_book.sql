-- schema_v471: книга продаж за месяц.
-- Книга продаж за месяц (services/crm_sales_book): черновик для бухгалтера.
-- Одна отметка на владельца и месяц — второй процесс не пришлёт её повторно.
CREATE TABLE IF NOT EXISTS crm_sales_books (
    owner_id    BIGINT NOT NULL,
    month       DATE   NOT NULL,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, month)
);
ALTER TABLE crm_settings ADD COLUMN IF NOT EXISTS sales_book BOOLEAN NOT NULL DEFAULT TRUE;
