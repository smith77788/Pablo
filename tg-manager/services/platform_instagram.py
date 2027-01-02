"""Instagram агента Infragram: посты по расписанию в профессиональный аккаунт администратора.

ЗАЧЕМ. Владелец попросил, чтобы агент сам приводил людей, и завёл для него
страницу Instagram с явной пометкой «ИИ-агент, не человек». Продажи агент уже
закрывает в главном боте (services/platform_agent); здесь — верх воронки:
посты, ведущие по ссылке в профиле (`?start=src-igcinsta`) в бота.

Как устроено:
  * ОЧЕРЕДЬ. platform_ig_posts: сначала 9 постов знакомства (SEED_POSTS, те же,
    что владелец видел в документе профиля), дальше — по одному новому посту,
    когда очередь пуста (`generate_post`: ИИ пишет по фактам из кода, проверка
    без ИИ отбраковывает ссылки, цифры и обещания).
  * РАСПИСАНИЕ. Окна 12:00 и 19:00 по Киеву, один пост на окно.
  * КАРТИНКА. Instagram принимает пост только с картинкой по публичной ссылке:
    карточка 1080×1080 рисуется по запросу (`render_card`, Pillow) на
    /ig/card/<key>.jpg. В углу каждой — «ИИ-агент Infragram».
  * ПУБЛИКАЦИЯ. Официальный Instagram API (вход через Instagram): контейнер
    /{ig-id}/media (publishing с id контейнера в media_id) → на этом или следующем такте, когда он
    FINISHED, /{ig-id}/media_publish. Статус «publishing» ставится ДО вызова:
    при неясном исходе повтора нет, пост помечается uncertain, а администратор
    получает тревогу.

Ничего не происходит без PLATFORM_AGENT=on и без подключённого в мини-аппе
профессионального аккаунта администратора с правом публикации.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

SLOTS_LOCAL = (12, 19)               # окна публикации по Киеву
SOURCE = "cinsta"                    # метка ссылки из профиля (platform_acquisition)
CARD_PATH = "/ig/card/{key}.jpg"
_KEY = re.compile(r"^[0-9a-f]{16}$")
CAPTION_MAX = 2000
AI_LABEL = "ИИ-агент Infragram"
PUBLISH_SCOPES = ("instagram_business_content_publish",)
WAIT_LIMIT = timedelta(hours=1)        # столько ждём, пока Instagram готовит картинку

# Девять постов знакомства: заголовок карточки и подпись. {prices} и {disc} —
# из тех же мест, что и счёт подписки (services/tiers, PERIOD_DISCOUNTS).
SEED_POSTS: tuple[tuple[str, str, str], ...] = (
    ("intro", "Я ИИ-агент Infragram",
     "Привет! Я ИИ-агент Infragram, не человек. Я веду эту страницу и отвечаю на вопросы о том, "
     "как продавать в Telegram без ручной рутины. Сложный вопрос передам команде. Попробовать "
     "Infragram 7 дней бесплатно можно по ссылке в профиле."),
    ("shop", "Магазин из канала",
     "У вас есть канал, а заказы теряются в личке? Infragram делает из него бота-магазин: бот "
     "отвечает покупателям, показывает товары и принимает заказы, а все диалоги у вас в одном "
     "месте. Ссылка в профиле."),
    ("manager", "ИИ-менеджер продаж",
     "Менеджер продаж в Infragram отвечает клиентам днём и ночью, называет настоящие цены из "
     "вашего прайса и передаёт сложные вопросы вам. Если клиент спросит, человек ли он, он "
     "честно скажет, что это ИИ-помощник."),
    ("publish", "Один пост — все каналы",
     "Один пост, десять каналов, одна кнопка. Infragram публикует во все ваши каналы сразу и "
     "показывает, где пост вышел, а где нет."),
    ("crm", "Все диалоги в одном месте",
     "CRM Infragram собирает разговоры из ваших ботов в одну ленту: видно, кто что спросил, кто "
     "купил и кому пора напомнить."),
    ("broadcast", "Рассылки своим подписчикам",
     "Расскажите подписчикам своего бота о новинке одной рассылкой. Infragram соблюдает лимиты "
     "Telegram и показывает, сколько сообщений дошло."),
    ("prices", "Тарифы Infragram",
     "{prices} {disc}"),
    ("start", "Начать за 3 шага",
     "1. Откройте бота по ссылке в профиле.\n2. Подключите своего бота или канал.\n"
     "3. Получите пробный период и настройте менеджера продаж."),
    ("pay", "Оплата прямо в Telegram",
     "Подписку Infragram можно оплатить прямо в боте: {pay}. Подписка включается сразу после "
     "оплаты."),
)
_FOOTER = "\n\nСсылка в профиле{trial}.\n{label}, не человек."


def _footer() -> str:
    from services import trial
    days = trial.trial_days()
    return _FOOTER.format(trial=f": {days} дней бесплатно" if days else "", label=AI_LABEL)


def _facts() -> dict:
    from config import PERIOD_DISCOUNTS
    from services import sub_pay_methods, tiers
    prices = ", ".join(f"«{tiers.name(t)}» — {tiers.price_usd(t)} $ в месяц" for t in tiers.TIERS)
    disc = ", ".join(f"за {m} мес. −{p}%" for m, p in sorted(PERIOD_DISCOUNTS.items()) if p)
    return {"prices": prices + ".", "disc": f"Оплата сразу за срок дешевле: {disc}." if disc else "",
            "pay": sub_pay_methods.label()}


def caption_of(body: str) -> str:
    """Подпись поста: текст + призыв + пометка, что пишет ИИ. ЧИСТАЯ."""
    text = body.format(**_facts()).strip()
    return (text + _footer())[:CAPTION_MAX]


def slot_due(now: datetime, published_local_hours: set[int]) -> int | None:
    """Какое окно сейчас открыто и ещё не занято сегодня. ЧИСТАЯ.

    Окно открыто с его часа до следующего окна (или до конца дня): рестарт в
    12:40 не теряет полуденный пост, а в 19:00 не выходит второй за окно."""
    from services.platform_agent import _local_tz
    hour = now.astimezone(_local_tz()).hour
    open_slot = None
    for s in SLOTS_LOCAL:
        if hour >= s:
            open_slot = s
    if open_slot is None or open_slot in published_local_hours:
        return None
    return open_slot


# ── Проверка сгенерированного текста без ИИ ──────────────────────────────────

_BANNED = re.compile(r"(https?://|www\.|t\.me/|@\w|гарантир|\d+\s*%|\$|₽|руб|доход|заработ|"
                     r"лучш\w* в мире|№\s*1|отзыв)", re.I)


def review_generated(text: str) -> list[str]:
    """Почему сгенерированный пост нельзя публиковать ([] — можно). ЧИСТАЯ.

    Цифры и цены ИИ не пишет: их правда живёт только в постах из кода.
    Ссылки, упоминания, обещания дохода и «отзывы» — тоже нет."""
    reasons = []
    t = (text or "").strip()
    if not 120 <= len(t) <= 1200:
        reasons.append("длина")
    if _BANNED.search(t):
        reasons.append("ссылка, цифра или обещание")
    if re.search(r"[A-Za-z]{4,}", re.sub(r"Infragram|Telegram|CRM|Mini App", "", t)):
        reasons.append("латиница вместо русского")
    return reasons


TOPICS = (
    "как не терять заказы из комментариев и личных сообщений в Telegram",
    "зачем продавцу в Telegram бот, который отвечает ночью",
    "как ИИ-менеджер передаёт сложный вопрос человеку",
    "как вести несколько каналов и не сойти с ума",
    "что спросить у клиента, прежде чем назвать цену",
    "почему рассылка только своим подписчикам работает лучше холодной",
    "как понять, какой пост привёл покупателя",
    "как напоминать клиенту о заказе и не раздражать",
)


async def generate_post(pool, n: int) -> tuple[str, str] | None:
    """Новый пост по кругу тем: (заголовок, текст) или None."""
    from services import ai_gateway, platform_agent
    topic = TOPICS[n % len(TOPICS)]
    system = ("Ты пишешь пост для Instagram от имени ИИ-агента Infragram. Пиши по-русски, "
              "просто и полезно, 3–6 коротких предложений, без ссылок, без цифр и цен, без "
              "обещаний дохода и без выдуманных отзывов. Только возможности из описания.\n\n"
              + platform_agent.product_facts())
    text = await ai_gateway.complete(f"Тема поста: {topic}. Дай только текст поста.",
                                     system=system, task=ai_gateway.TASK_BACKGROUND,
                                     owner_id=platform_agent.owner_id(), max_tokens=500)
    if not text or review_generated(text):
        return None
    title = topic[0].upper() + topic[1:]
    return title[:60], text.strip()


# ── Карточка ──────────────────────────────────────────────────────────────────

def _font(px: int, bold: bool = True):
    from PIL import ImageFont
    from services.avatar_factory import _FONT_CANDIDATES
    for path in _FONT_CANDIDATES:
        if bold == ("Bold" in path):
            try:
                return ImageFont.truetype(path, px)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap(draw, text: str, font, width: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        probe = f"{cur} {word}".strip()
        if draw.textlength(probe, font=font) <= width:
            cur = probe
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines[:5]


def render_card(title: str) -> bytes:
    """Карточка 1080×1080 JPEG: заголовок и пометка «ИИ-агент Infragram»."""
    from PIL import Image, ImageDraw
    size = 1080
    img = Image.new("RGB", (size, size))
    top, bottom = (36, 20, 92), (16, 122, 184)
    px = img.load()
    for y in range(size):
        k = y / (size - 1)
        row = tuple(int(top[i] + (bottom[i] - top[i]) * k) for i in range(3))
        for x in range(size):
            px[x, y] = row
    draw = ImageDraw.Draw(img)
    head = _font(84)
    lines = _wrap(draw, title, head, size - 180)
    y = size // 2 - len(lines) * 55
    for line in lines:
        draw.text((90, y), line, font=head, fill=(255, 255, 255))
        y += 110
    draw.text((90, 90), "Infragram", font=_font(52), fill=(255, 255, 255))
    draw.text((90, size - 140), AI_LABEL, font=_font(40, bold=False), fill=(220, 230, 255))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


def add_routes(app, pool) -> None:
    from aiohttp import web

    async def card(request: web.Request) -> web.Response:
        key = request.match_info.get("key", "")
        if not _KEY.fullmatch(key):
            raise web.HTTPNotFound()
        title = await pool.fetchval("SELECT title FROM platform_ig_posts WHERE key=$1", key)
        if title is None:
            raise web.HTTPNotFound()
        body = await asyncio.get_running_loop().run_in_executor(None, render_card, title)
        return web.Response(body=body, content_type="image/jpeg",
                            headers={"Cache-Control": "public, max-age=86400"})

    app.router.add_get("/ig/card/{key}.jpg", card)


# ── Очередь и публикация ──────────────────────────────────────────────────────

async def ensure_seed(pool) -> int:
    n = 0
    for pos, (slug, title, body) in enumerate(SEED_POSTS):
        got = await pool.fetchval(
            "INSERT INTO platform_ig_posts(slug, key, title, caption, position) "
            "VALUES($1,$2,$3,$4,$5) ON CONFLICT (slug) DO NOTHING RETURNING id",
            f"seed:{slug}", secrets.token_hex(8), title, caption_of(body), pos)
        n += 1 if got else 0
    return n


async def account(pool, owner: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT id, instagram_id, token_enc, username FROM instagram_accounts WHERE owner_id=$1 "
        "AND kind='professional' AND status='active' AND token_enc IS NOT NULL "
        "ORDER BY updated_at DESC LIMIT 1", int(owner))
    return dict(row) if row else None


def card_url(key: str) -> str:
    from config import env_text
    base = env_text("PUBLIC_BASE_URL").strip().rstrip("/")
    return f"{base}{CARD_PATH.format(key=key)}" if base.startswith("https://") else ""


async def start_container(acc: dict, post: dict) -> str:
    """Создать контейнер поста в Instagram. Возвращает его id; InstagramError — отказ."""
    from services import instagram as ig
    from services.token_vault import decrypt_token
    url = card_url(post["key"])
    if not url:
        raise ig.InstagramError("Не задан PUBLIC_BASE_URL: Instagram не сможет скачать картинку.", 503)
    made = await ig._graph("POST", f"{acc['instagram_id']}/media", decrypt_token(acc["token_enc"]),
                           params={"image_url": url, "caption": post["caption"]})
    container = str(made.get("id") or "")
    if not container:
        raise ig.InstagramError("Instagram не создал пост.", 502, uncertain=True)
    return container


async def finish_container(acc: dict, container: str) -> str | None:
    """Опубликовать готовый контейнер: id медиа, None — Instagram ещё готовит картинку.

    Ожидания в цикле нет: не готов — следующий такт агента (через 10 минут)
    спросит снова."""
    from services import instagram as ig
    from services.token_vault import decrypt_token
    token = decrypt_token(acc["token_enc"])
    st = await ig._graph("GET", container, token, params={"fields": "status_code"})
    code = st.get("status_code")
    if code in ("ERROR", "EXPIRED"):
        raise ig.InstagramError("Instagram не принял картинку поста.", 409)
    if code != "FINISHED":
        return None
    pub = await ig._graph("POST", f"{acc['instagram_id']}/media_publish", token,
                          params={"creation_id": container})
    return str(pub.get("id") or "")


async def _fail(pool, bot, owner: int, post_id: int, e) -> None:
    from database import db
    status = "uncertain" if e.uncertain else "failed"
    await pool.execute("UPDATE platform_ig_posts SET status=$2, error=$3 WHERE id=$1",
                       post_id, status, e.message[:300])
    if await db.notify_dedup_ok(pool, owner, f"platform_ig:{status}", 6 * 3600):
        try:
            await bot.send_message(owner, f"⚠️ Пост в Instagram не вышел: {e.message}")
        except Exception:
            log.warning("platform_instagram: тревога не отправлена", exc_info=True)


async def _advance_waiting(pool, bot, owner: int, acc: dict) -> str | None:
    """Довести пост, чей контейнер Instagram ещё готовил на прошлом такте."""
    from services import instagram as ig
    row = await pool.fetchrow("SELECT id, slug, media_id, published_at FROM platform_ig_posts "
                              "WHERE status='publishing' AND media_id IS NOT NULL "
                              "ORDER BY id LIMIT 1")
    if row is None:
        return None
    try:
        media = await finish_container(acc, row["media_id"])
    except ig.InstagramError as e:
        await _fail(pool, bot, owner, row["id"], e)
        return None
    if media is None:
        if row["published_at"] and datetime.now(timezone.utc) - row["published_at"] > WAIT_LIMIT:
            await _fail(pool, bot, owner, row["id"],
                        ig.InstagramError("Instagram час не мог подготовить картинку.", 409))
        return None
    await pool.execute("UPDATE platform_ig_posts SET status='published', media_id=$2 WHERE id=$1",
                       row["id"], media)
    log.info("platform_instagram: опубликован %s", row["slug"])
    return row["slug"]


def manual_mode() -> bool:
    """PLATFORM_IG_MANUAL=on: аккаунт не подключён — готовые посты уходят владельцу в бот."""
    from config import env_text
    return env_text("PLATFORM_IG_MANUAL").strip().lower() in ("1", "on", "true", "yes", "да")


async def _slot_now(pool, now: datetime) -> int | None:
    from services import platform_agent
    tz = platform_agent._local_tz()
    rows = await pool.fetch(
        # Неудачная попытка тоже занимает слот: иначе при стойкой ошибке
        # (токен, адрес картинки) каждый такт сжигал следующий пост, и вся
        # очередь уходила в failed за полтора часа.
        "SELECT published_at FROM platform_ig_posts WHERE status IN ('published','publishing',"
        "'uncertain','failed') AND published_at >= now() - interval '1 day'")
    today = now.astimezone(tz).date()
    hours = set()
    for r in rows:
        local = r["published_at"].astimezone(tz)
        if local.date() == today:
            hours.update(x for x in SLOTS_LOCAL if local.hour >= x)
    return slot_due(now, hours)


async def manual_tick(pool, bot, owner: int, now: datetime | None = None) -> dict:
    """Пока Meta не даёт подключить приложение: пост владельцу в бот, выкладывает он сам.

    Картинка — та же карточка, подпись — отдельным сообщением, чтобы её было
    удобно скопировать. Пост отмечается выложенным (media_id='manual') ДО
    отправки: второй раз тот же пост не придёт."""
    from aiogram.types import BufferedInputFile
    out: dict = {"published": None, "manual": True}
    await ensure_seed(pool)
    now = now or datetime.now(timezone.utc)
    if await _slot_now(pool, now) is None:
        return out
    post = await pool.fetchrow(
        "SELECT * FROM platform_ig_posts WHERE status='pending' ORDER BY position, id LIMIT 1")
    if post is None:
        made = await pool.fetchval("SELECT count(*) FROM platform_ig_posts WHERE slug LIKE 'gen:%'")
        gen = await generate_post(pool, int(made or 0))
        if gen is None:
            out["problem"] = "no_post"
            return out
        title, body = gen
        await pool.execute(
            "INSERT INTO platform_ig_posts(slug, key, title, caption, position) VALUES($1,$2,$3,$4,1000)",
            f"gen:{secrets.token_hex(6)}", secrets.token_hex(8), title, (body + _footer())[:CAPTION_MAX])
        post = await pool.fetchrow(
            "SELECT * FROM platform_ig_posts WHERE status='pending' ORDER BY position, id LIMIT 1")
    took = await pool.fetchval(
        "UPDATE platform_ig_posts SET status='published', media_id='manual', published_at=now() "
        "WHERE id=$1 AND status='pending' RETURNING id", post["id"])
    if not took:
        return out
    card = await asyncio.get_running_loop().run_in_executor(None, render_card, post["title"])
    try:
        await bot.send_photo(owner, BufferedInputFile(card, filename="infragram.jpg"),
                             caption="📸 Пост для Instagram готов. Сохраните картинку и выложите "
                                     "её с текстом из следующего сообщения.")
        await bot.send_message(owner, post["caption"])
    except Exception:
        log.warning("platform_instagram: пост владельцу не отправлен", exc_info=True)
        await pool.execute("UPDATE platform_ig_posts SET status='pending', media_id=NULL, "
                           "published_at=NULL WHERE id=$1", post["id"])
        return out
    out["published"] = post["slug"]
    return out


async def tick(pool, bot, now: datetime | None = None) -> dict:
    """Один такт: очередь, окно, публикация. Возвращает, что произошло."""
    from services import instagram as ig
    from services import platform_agent
    out: dict = {"published": None}
    owner = platform_agent.owner_id()
    if not owner:
        return out
    acc = await account(pool, owner)
    if acc is None:
        if manual_mode():
            return await manual_tick(pool, bot, owner, now)
        out["problem"] = "no_account"
        return out
    await ensure_seed(pool)
    done = await _advance_waiting(pool, bot, owner, acc)
    if done:
        out["published"] = done
        return out
    if await pool.fetchval("SELECT 1 FROM platform_ig_posts WHERE status='publishing' "
                           "AND media_id IS NOT NULL LIMIT 1"):
        return out
    now = now or datetime.now(timezone.utc)
    tz = platform_agent._local_tz()
    rows = await pool.fetch(
        # Неудачная попытка тоже занимает слот: иначе при стойкой ошибке
        # (токен, адрес картинки) каждый такт сжигал следующий пост, и вся
        # очередь уходила в failed за полтора часа.
        "SELECT published_at FROM platform_ig_posts WHERE status IN ('published','publishing',"
        "'uncertain','failed') AND published_at >= now() - interval '1 day'")
    today = now.astimezone(tz).date()
    hours = set()
    for r in rows:
        local = r["published_at"].astimezone(tz)
        if local.date() == today:
            hours.update(s for s in SLOTS_LOCAL if local.hour >= s)
    slot = slot_due(now, hours)
    if slot is None:
        return out
    post = await pool.fetchrow(
        "SELECT * FROM platform_ig_posts WHERE status='pending' ORDER BY position, id LIMIT 1")
    if post is None:
        made = await pool.fetchval("SELECT count(*) FROM platform_ig_posts WHERE slug LIKE 'gen:%'")
        gen = await generate_post(pool, int(made or 0))
        if gen is None:
            out["problem"] = "no_post"
            return out
        title, body = gen
        await pool.execute(
            "INSERT INTO platform_ig_posts(slug, key, title, caption, position) VALUES($1,$2,$3,$4,1000)",
            f"gen:{secrets.token_hex(6)}", secrets.token_hex(8), title,
            (body + _footer())[:CAPTION_MAX])
        post = await pool.fetchrow(
            "SELECT * FROM platform_ig_posts WHERE status='pending' ORDER BY position, id LIMIT 1")
    # Отметка ДО публикации: сбой посреди не превратится во второй пост.
    took = await pool.fetchval(
        "UPDATE platform_ig_posts SET status='publishing', published_at=now() "
        "WHERE id=$1 AND status='pending' RETURNING id", post["id"])
    if not took:
        return out
    try:
        container = await start_container(acc, dict(post))
    except ig.InstagramError as e:
        await _fail(pool, bot, owner, post["id"], e)
        out["error"] = e.message
        return out
    # Контейнер создан: publishing + media_id = «Instagram готовит картинку».
    await pool.execute("UPDATE platform_ig_posts SET media_id=$2 WHERE id=$1",
                       post["id"], container)
    out["published"] = await _advance_waiting(pool, bot, owner, acc)
    return out
