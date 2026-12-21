-- Personal presentation preferences only. Reset retains its revision so an
-- older editor cannot save over a newer reset (ABA).
CREATE TABLE IF NOT EXISTS miniapp_module_layouts (
    owner_id BIGINT NOT NULL,
    module_key TEXT NOT NULL,
    revision BIGINT NOT NULL CHECK (revision BETWEEN 1 AND 9007199254740991),
    blocks TEXT[] CHECK (cardinality(blocks) <= 16),
    PRIMARY KEY (owner_id, module_key)
);
