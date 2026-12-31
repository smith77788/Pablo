# ---------------------------------------------------------------------------
# Этап stt: локальное распознавание речи (tinyasr, Apache-2.0) для голосовых
# клиентов и владельца. Звук не уходит наружу: распознаёт процесс внутри этого
# же контейнера (services/local_stt.py). Отдельный этап, потому что в итоговый
# образ попадают только бинарь ~1.4 МБ и три файла модели ~45 МБ, без Rust.
#
# Исходники и модели берутся из репозитория tinyasr на закреплённом коммите
# частичным клоном: только src/, include/ и нужные три модели, а не 1.3 ГБ
# models/ целиком. Модели дополнительно сверяются по sha256.
# Модель en-ru-uk — русский, украинский и английский в одной; язык записи
# выбирает tinylid среди этих трёх (INFRAGRAM_STT_LANGS).
# Полный образ rust, а не slim: в нём уже есть git, и этап не зависит от apt.
# ---------------------------------------------------------------------------
FROM rust:1-bookworm AS stt
ARG TINYASR_REV=c2e03f26442ab2e4b9e14c3919a85eede2f86d84
WORKDIR /build
RUN git init -q tinyasr && cd tinyasr \
    && git remote add origin https://github.com/dkaraush/tinyasr.git \
    && git fetch -q --depth 1 --filter=blob:none origin "$TINYASR_REV" \
    && git sparse-checkout set --no-cone /src /include /Cargo.toml /LICENSE \
       /models/en-ru-uk.tzf.gz /models/silero_vad.onnx.gz /models/tinylid.bin.gz \
    && git checkout -q FETCH_HEAD \
    && printf '%s  %s\n' \
       5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53 models/en-ru-uk.tzf.gz \
       4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13 models/silero_vad.onnx.gz \
       3c5a84e8ef21c8245f07a9fe1f3ea2c0bf1366b2a2db7ecc26668d491ecf8e79 models/tinylid.bin.gz \
       | sha256sum -c - \
    && mkdir -p /out/bin /out/models \
    && gunzip -c models/en-ru-uk.tzf.gz > /out/models/asr.tzf \
    && gunzip -c models/silero_vad.onnx.gz > /out/models/silero_vad.onnx \
    && gunzip -c models/tinylid.bin.gz > /out/models/tinylid.bin \
    && cp LICENSE /out/LICENSE.tinyasr
COPY tg-manager/deploy/stt/Cargo.toml tg-manager/deploy/stt/Cargo.lock /build/stt/
COPY tg-manager/deploy/stt/src /build/stt/src
RUN ln -s /build/tinyasr /build/stt/tinyasr \
    && cd /build/stt && cargo build --release --locked \
    && cp target/release/infragram-stt /out/bin/ \
    && /out/bin/infragram-stt --models /out/models --check

FROM python:3.12-slim

WORKDIR /app

# libc6-dev нужен здесь, а не только «на всякий случай»: без заголовков и
# библиотек libc компоновщик gcc не соберёт ни одно расширение, которое pip
# решит собрать из исходников, и сборка падает. Railway строит ИМЕННО этот файл
# (railway.json → dockerfilePath: "Dockerfile"), и фикс от Railway-бота
# (PR #7) в своё время попал только в tg-manager/Dockerfile — то есть в файл,
# которым деплой не собирается.
# Шрифты нужны продукту, а не «для красоты»: services/avatar_factory.py рисует
# аватары и ищет ровно эти каталоги (_FONT_PATHS). В python:3.12-slim их нет, и
# Pillow молча уходит на ImageFont.load_default() — а тот рисует 7 пикселей
# вместо запрошенных 87 и не имеет отдельных кириллических глифов (А, Ж, Щ
# выходят одной и той же заглушкой 5x7). То есть аватар получался пустым
# квадратом с крошечной кляксой, без единой ошибки в логах.
# В tg-manager/Dockerfile шрифты стояли, но Railway собирает ЭТОТ файл.
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libc6-dev libpq-dev libdeflate0 curl procps \
    fonts-dejavu-core fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

# ---------------------------------------------------------------------------
# Primary service: tg-manager customer bot (unchanged).
# ---------------------------------------------------------------------------
COPY tg-manager/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tg-manager/ .
RUN python -c "from services.miniapp_gzip import using_native; assert using_native()"

# Распознавание речи из этапа stt. Проверка при сборке — весь путь прода на
# настоящей записи (ogg/opus, как голосовое Telegram): PyAV разбирает звук,
# tinyasr распознаёт. Не услышал — образ не собирается, а не уезжает в прод
# с немым распознаванием.
COPY --from=stt /out /opt/infragram-stt
RUN python -c "import asyncio; from services import local_stt as s; \
t = asyncio.run(s.recognize(open('tests/fixtures/stt/librivox_en.ogg', 'rb').read())); \
print('local_stt:', t); assert t and 'dashwood' in t.lower(), t"

# ---------------------------------------------------------------------------
# Additive: personal assistant bot — fully isolated under /app/pablo with its
# own virtualenv so it can't touch tg-manager's dependencies. It only needs
# httpx + python-dotenv (talks to OpenRouter over plain HTTP).
# ---------------------------------------------------------------------------
COPY assistant/requirements.txt /app/pablo/requirements.txt
RUN python -m venv /app/pablo/.venv \
    && /app/pablo/.venv/bin/pip install --no-cache-dir -r /app/pablo/requirements.txt
COPY assistant/ /app/pablo/assistant/

# ---------------------------------------------------------------------------
# Additive: модуль blackbird (OSINT-поиск аккаунтов по username/email).
# Свой каталог /app/blackbird и свой venv — его пины (aiohttp, pillow,
# reportlab, rich) не пересекаются с tg-manager. Это не сервис: ничего не
# запускается при старте, только по вызову:
#   /app/blackbird/.venv/bin/python -m pablo_blackbird -u <username>
# Пишет только в BLACKBIRD_WORKDIR (по умолчанию /tmp/blackbird).
# ---------------------------------------------------------------------------
COPY blackbird/requirements.txt /app/blackbird/requirements.txt
RUN python -m venv /app/blackbird/.venv \
    && /app/blackbird/.venv/bin/pip install --no-cache-dir -r /app/blackbird/requirements.txt
COPY blackbird/upstream/ /app/blackbird/upstream/
COPY blackbird/pablo_blackbird/ /app/blackbird/pablo_blackbird/

# Run tg-manager (foreground) + assistant (background, self-restarting).
COPY start-all.sh /app/start-all.sh
RUN chmod +x /app/start-all.sh

# Не-root: процессы работают от app. Код остаётся root-овым и app на запись
# недоступен; app пишет только в /tmp и в каталоги, которые точка входа отдаёт
# ему перед сбросом прав (тома Railway монтируются от root — см.
# deploy-entrypoint.sh). PYTHONDONTWRITEBYTECODE: app не может класть
# __pycache__ рядом с кодом, и пытаться незачем.
RUN useradd --system --create-home --uid 10001 --user-group app
ENV PYTHONDONTWRITEBYTECODE=1
COPY deploy-entrypoint.sh /app/deploy-entrypoint.sh
RUN chmod 0755 /app/deploy-entrypoint.sh

CMD ["bash", "/app/deploy-entrypoint.sh"]
