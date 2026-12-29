# Build-only parser, pinned to the same TypeScript used in CI. The runtime
# does not ship Node or npm and keeps the original Python serving path.
FROM mirror.gcr.io/library/node:22-bookworm-slim AS miniapp_node
RUN npm install --prefix /opt/miniapp-tools --no-save --no-package-lock --ignore-scripts --no-audit --no-fund typescript@5.9.3

FROM python:3.12-slim AS runtime_base

WORKDIR /app

# fonts-dejavu-core / fonts-liberation нужны генератору аватаров: базовый
# python:3.12-slim идёт вообще без TTF, и Pillow откатывается на встроенный
# растровый шрифт — на аватаре 512×512 он нечитаем. DejaVu выбран за покрытие
# кириллицы (инициалы городов).
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libc6-dev libpq-dev libdeflate0 curl procps libglib2.0-0 \
    fonts-dejavu-core fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN python -c "from opentele.td import TDesktop; assert TDesktop"

COPY . .
RUN python -c "from services.miniapp_gzip import using_native; assert using_native()"

CMD ["python", "main.py"]

FROM runtime_base AS miniapp_compiler
COPY --from=miniapp_node /usr/local/bin/node /usr/local/bin/node
COPY --from=miniapp_node /opt/miniapp-tools/node_modules/typescript /opt/miniapp-tools/typescript
RUN pip install --no-cache-dir --only-binary=:all: zopfli==0.2.3.post1
RUN INFRAGRAM_TEST_TYPESCRIPT=/opt/miniapp-tools/typescript python deploy/scripts/miniapp_compact.py --out /compiled-miniapp \
    && python deploy/scripts/miniapp_layer_budget.py --served-root /compiled-miniapp

FROM runtime_base AS runtime
COPY --from=miniapp_compiler /compiled-miniapp/ /app/mini_app/
COPY --from=miniapp_compiler /compiled-miniapp-packed/ /app/mini_app-packed/
