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

# Build-only encoder, with no added dependency in the final application image.
FROM runtime_base AS miniapp_pack
RUN pip install --no-cache-dir --only-binary=:all: zopfli==0.2.3.post1
RUN python deploy/scripts/miniapp_prepack.py --source /app/mini_app

FROM runtime_base AS runtime
COPY --from=miniapp_pack /app/mini_app-packed/ /app/mini_app-packed/
