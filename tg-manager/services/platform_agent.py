"""Агент роста самого Infragram: контент, продажи, дожим, отчёт и сторож без участия владельца.

ЗАЧЕМ. У клиентов Infragram уже есть виртуальный администратор каналов и
Менеджер продаж, но сам Infragram ими не пользовался: посты в канал платформы
готовили руками, новичок, написавший в главный бот вопрос словами, не получал
ответа вовсе (services/../bot/handlers/stale_button.py молчал), а кто из них
заплатил и почему, никто не считал. Здесь эти модули собраны в одного агента
под аккаунтом администратора платформы (первый из ADMIN_IDS).

Что делает агент, когда включён (PLATFORM_AGENT=on):
  * САМ НАСТРАИВАЕТСЯ (`bootstrap`, идемпотентно, на каждом такте до готовности):
    менеджер продаж «Менеджер Infragram» с тарифами из services/tiers и честными
    фактами о продукте; режим «отвечать в главном боте» (магазин внутри
    Infragram, services/sales_shop, ключ точки SHOP_BASE + persona_id);
    виртуальный администратор на канале PLATFORM_AGENT_CHANNEL в режиме «авто»,
    ссылка из постов ведёт в главный бот с меткой источника.
  * ОТВЕЧАЕТ НОВИЧКАМ в главном боте (`eligible`, `answer_text`): только тем,
    кто написал сам и ещё ни разу не платил. На искренний вопрос «ты бот?»
    менеджер отвечает, что он ИИ-помощник (services/bot_sales_persona, промпт).
  * ДОЖИМАЕТ (`followup_sweep`): до двух сообщений тем, кто писал менеджеру и
    замолчал, в рабочие часы менеджера, с «стоп» в каждом; после оплаты,
    передачи человеку или «стоп» — ни одного. Два варианта текста (A/B) по
    чётности диалога, итог варианта — в отчёте.
  * ОТЧИТЫВАЕТСЯ (`maybe_report`): каждое утро в 9 по Киеву — воронка вчерашнего
    дня по источникам (services/platform_acquisition), диалоги менеджера,
    передачи человеку, дожим по вариантам, посты и просмотры.
  * СТОРОЖИТ (`watchdog`): посты не выходят сутки или падают подряд, ИИ не
    отвечает клиентам, менеджер выключен — тревога администратору сразу, одна
    на случай в 6 часов.

Границы: только свои каналы и боты администратора, никаких холодных рассылок и
сбора контактов. Деньги — только обычным путём подписки. Выключить всё —
убрать PLATFORM_AGENT (или поставить off): такты перестают что-либо делать,
настроенные менеджер и администратор канала остаются и выключаются в мини-аппе.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

TICK_SECONDS = 600
PERSONA_SETTING = "platform_agent_persona"
SHOP_SETTING = "platform_agent_shop"
PERSONA_NAME = "Менеджер Infragram"
CHANNEL_SOURCE = "cchannel"
POSTS_LANG = "ru"                    # владелец 01.01.2027: «Посты на русском всегда»          # метка ссылок из постов канала платформы
REPORT_HOUR_LOCAL = 9
LOCAL_TZ = "Europe/Kyiv"
ALERT_COOLDOWN_S = 6 * 3600
FOLLOWUP_FIRST_AFTER = timedelta(hours=24)
FOLLOWUP_SECOND_AFTER = timedelta(hours=72)
FOLLOWUP_MAX_AGE = timedelta(days=10)
FOLLOWUP_BATCH = 50
FOLLOWUP_HOURS = (10, 20)            # дожим только днём по Киеву


# ── Включение и кто владелец ──────────────────────────────────────────────────

def enabled() -> bool:
    from config import env_text
    return env_text("PLATFORM_AGENT").strip().lower() in ("1", "on", "true", "yes", "да")


def channel_username() -> str:
    from config import env_text
    return env_text("PLATFORM_AGENT_CHANNEL").strip().lstrip("@")


def owner_id() -> int | None:
    """Администратор платформы, от чьего имени работает агент: первый ADMIN_IDS."""
    from config import env_text
    for part in env_text("ADMIN_IDS").split(","):
        part = part.strip()
        if part.isdigit():
            return int(part)
    return None


def _local_tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo(LOCAL_TZ)


# ── Что менеджер знает о продукте (только то, что правда в коде) ─────────────

def product_facts() -> str:
    """Факты об Infragram для менеджера и администратора канала. ЧИСТАЯ.

    Цены, лимиты, скидки, способы оплаты и срок пробного периода берутся из
    тех же мест, что и счёт подписки: поменялись они — поменялся и текст."""
    from config import PERIOD_DISCOUNTS
    from services import sub_pay_methods, tiers, trial
    lines = ["Infragram — боты, каналы, группы и аккаунты Telegram в одном месте: "
             "рассылки, автоответы, менеджер продаж с ИИ, CRM, публикация во все каналы "
             "сразу, мини-апп в Telegram."]
    lines.append("Тарифы подписки в месяц: " + "; ".join(
        f"«{tiers.name(t)}» — {tiers.price_usd(t)} $ ({tiers.cap_label(t)})" for t in tiers.TIERS) + ".")
    disc = [f"{m} мес. −{p}%" for m, p in sorted(PERIOD_DISCOUNTS.items()) if p]
    if disc:
        lines.append("Скидка за оплату сразу за несколько месяцев: " + ", ".join(disc) + ".")
    lines.append(f"Оплата: {sub_pay_methods.label()}, прямо в боте, подписка включается "
                 f"сразу после оплаты.")
    days = trial.trial_days()
    if days:
        lines.append(f"Пробный период: {days} дней платного тарифа бесплатно один раз, "
                     f"после подключения первого аккаунта, канала или бота.")
    return "\n".join(lines)


def persona_fields() -> dict:
    """Настройки «Менеджера Infragram». ЧИСТАЯ."""
    return {
        "role_title": "менеджер Infragram",
        "company_name": "Infragram",
        "company_about": product_facts(),
        "tone": "friendly",
        "formality": "vy",
        "emoji_level": "low",
        "msg_length": "short",
        "language": "ru",
        "mirror_language": True,
        "disclose_prices": True,
        "can_consult": True,
        "can_take_orders": False,
        "proactive_offers": True,
        "scope_guard": True,
        "greeting_by_time": True,
        "followup_enabled": False,       # дожим ведёт агент (followup_sweep)
        "guardrails": (
            "Называй только цены и возможности из описания компании и прайса, не выдумывай "
            "функции, цифры, отзывы и гарантии. Не обещай результат рассылок и рост продаж. "
            "Когда человек готов, назови тариф по имени товара (например «Infragram Про») — "
            "под ответом появится кнопка оплаты. Не проси карту и реквизиты: оплата только "
            "кнопкой в боте. Сложный вопрос, жалоба, возврат денег или просьба позвать "
            "человека — передай человеку."),
        "handoff_message": "Передаю ваш вопрос команде Infragram, вам ответят здесь же.",
        # Рабочих часов нет: новичку отвечаем сразу и ночью. Часы дожима — FOLLOWUP_HOURS.
    }


EXAMPLES_SETTING = "platform_agent_examples"
EXAMPLES_VERSION = "1"


def sales_examples() -> list[tuple[str, str]]:
    """Образцовые ответы «Менеджера Infragram». ЧИСТАЯ.

    Экзамен 02.01.2027 (services/platform_sales_exam): 9 из 13. На «сколько
    стоит» менеджер не называл цен, а на приветствие и вопрос о нише отвечал
    без следующего шага. Образцы показывают модели, как надо: цены сразу, в
    конце один короткий вопрос. Слова клиента здесь нарочно другие, чем в
    экзамене: проверяем, что менеджер понял правило, а не выучил ответ."""
    from services import tiers, trial
    prices = ", ".join(f"«{tiers.name(t)}» — {tiers.price_usd(t)} $" for t in tiers.TIERS)
    days = trial.trial_days()
    trial_line = f" Первые {days} дней можно бесплатно." if days else ""
    return [
        ("Какие у вас цены?",
         f"Тарифы в месяц: {prices}. За 3, 6 или 12 месяцев сразу выходит дешевле."
         f"{trial_line} Подскажу тариф: что у вас, канал, магазин или услуги?"),
        ("Здравствуйте, расскажите, что это за бот",
         "Здравствуйте! Я ИИ-менеджер Infragram. Infragram собирает ваши боты, каналы и "
         "аккаунты Telegram в одном месте: рассылки, автоответы, ИИ-менеджер продаж и "
         "публикация сразу во все каналы. Что вы хотите наладить в первую очередь?"),
        ("У меня магазин одежды, мне это нужно?",
         "Для магазина в Telegram это полезно: ИИ-менеджер отвечает покупателям сразу, "
         "даже ночью, а рассылки и посты выходят по расписанию. Результат продаж обещать "
         f"не буду, но проверить можно без риска.{trial_line} Попробуете?"),
    ]


async def ensure_examples(pool, persona: dict) -> int:
    """Добавить образцы один раз на версию. Удалённые владельцем не возвращаем."""
    from database import db
    from services import bot_sales_persona as bsp
    done = await db.get_platform_setting(pool, EXAMPLES_SETTING, "")
    if done == EXAMPLES_VERSION:
        return 0
    have = {(e.get("user_msg") or "").strip() for e in await bsp.list_examples(pool, int(persona["id"]))}
    added = 0
    for i, (user_msg, reply) in enumerate(sales_examples()):
        if user_msg in have:
            continue
        await bsp.add_example(pool, int(persona["id"]), int(persona["owner_id"]), user_msg,
                              reply, ord=-10 + i)
        added += 1
    await db.set_platform_setting(pool, EXAMPLES_SETTING, EXAMPLES_VERSION)
    if added:
        log.info("platform_agent: менеджеру добавлено образцов ответа: %s", added)
    return added


def va_payload(bot_username: str) -> dict:
    """Настройки администратора канала платформы. ЧИСТАЯ."""
    from services import platform_acquisition as pacq
    link = pacq.start_link(bot_username, CHANNEL_SOURCE) if bot_username else ""
    return {
        "topic": "Infragram: как продавать и вести клиентов в Telegram с помощью ботов, "
                 "каналов и ИИ-менеджера продаж",
        "audience": "владельцы каналов и небольших онлайн-магазинов, эксперты и продавцы "
                    "в Telegram",
        "tone": "деловой и дружелюбный, коротко и по делу",
        "notes": ("Только правда из описания проекта: не выдумывать цифры, кейсы, отзывы "
                  "и функции. Без обещаний заработка. Каждый пост — одна польза или один "
                  "сценарий и призыв попробовать по ссылке. Без хештегов-простыней."),
        "project_info": product_facts(),
        "lead_contact": link,
        "posts_per_day": 2,
        "window_start": 10,
        "window_end": 20,
        "tz_offset": 2,
        "publish_mode": "auto",
        "lang": POSTS_LANG,
    }


# ── Самонастройка ─────────────────────────────────────────────────────────────

async def platform_persona(pool) -> dict | None:
    from database import db
    from services import bot_sales_persona as bsp
    raw = await db.get_platform_setting(pool, PERSONA_SETTING, "")
    if not raw.isdigit():
        return None
    p = await bsp.get_persona(pool, int(raw))
    if not p or int(p.get("owner_id") or 0) != int(owner_id() or -1):
        return None
    return p


async def main_shop(pool) -> dict | None:
    """Магазин в главном боте, через который менеджер отвечает новичкам."""
    from database import db
    from services import sales_shop
    token = await db.get_platform_setting(pool, SHOP_SETTING, "")
    shop = await sales_shop.by_token(pool, token) if token else None
    if not shop or not (shop.get("persona") or {}).get("is_active"):
        return None
    if int(shop.get("owner_id") or 0) != int(owner_id() or -1):
        return None
    return shop


async def enable_main_bot(pool, persona_id: int, owner: int) -> dict:
    """Включить ответы менеджера в главном боте (магазин без своего канала)."""
    import secrets

    from database import db
    from services import bot_sales_persona as bsp
    from services import platform_acquisition as pacq
    from services import sales_shop
    if not pacq.is_platform_owner(owner):
        raise PermissionError("только администратор платформы")
    persona = await bsp.get_persona(pool, persona_id)
    if not persona or int(persona["owner_id"]) != int(owner):
        raise LookupError("менеджер не найден")
    shop = await sales_shop.of_persona(pool, persona_id)
    if not shop:
        # channel='' — синхронизация товаров с канала для этого магазина не идёт.
        await pool.execute(
            "INSERT INTO sales_shops(persona_id, token, title, channel) VALUES($1,$2,$3,'') "
            "ON CONFLICT (persona_id) DO NOTHING",
            int(persona_id), secrets.token_hex(5), "Infragram")
        shop = await sales_shop.of_persona(pool, persona_id)
    await db.set_platform_setting(pool, SHOP_SETTING, shop["token"])
    return shop


async def disable_main_bot(pool) -> None:
    from database import db
    await db.set_platform_setting(pool, SHOP_SETTING, "")


def admin_ids() -> list[int]:
    from config import env_text
    return [int(x) for x in (p.strip() for p in env_text("ADMIN_IDS").split(",")) if x.isdigit()]


async def _admin_channel(pool, owner: int, username: str) -> dict | None:
    """Канал платформы среди каналов администраторов: сначала у владельца агента,
    потом у любого из ADMIN_IDS (канал мог подключить другой администратор).
    Имя сравнивается без @ и без учёта регистра."""
    ids = [owner] + [a for a in admin_ids() if a != owner]
    row = await pool.fetchrow(
        "SELECT owner_id, channel_id, MAX(title) AS title, MAX(username) AS username "
        "FROM managed_channels WHERE owner_id = ANY($1::bigint[]) "
        "AND lower(ltrim(username, '@')) = lower($2) "
        "GROUP BY owner_id, channel_id ORDER BY array_position($1::bigint[], owner_id) LIMIT 1",
        ids, username.lstrip("@"))
    return dict(row) if row else None


async def _connect_channel_via_bot(pool, bot, owner: int, username: str) -> dict | None:
    """Канал платформы, где главный бот уже админ с правом публикации, а записи
    о канале у администраторов нет: событие о назначении бота пропущено или бота
    добавил другой аккаунт. Спрашиваем Telegram сами и подключаем канал владельцу
    агента. None — бот в канале не админ или Telegram не ответил."""
    if bot is None:
        return None
    try:
        chat = await bot.get_chat("@" + username)
        me = await bot.get_me()
        member = await bot.get_chat_member(chat.id, me.id)
    except Exception:
        log.info("platform_agent: Telegram не показал канал @%s", username, exc_info=True)
        return None
    kind = getattr(chat.type, "value", chat.type)
    status = getattr(member.status, "value", member.status)
    if kind != "channel" or status != "administrator" or not getattr(member, "can_post_messages", False):
        return None
    from services import va_bot_door
    await va_bot_door.connect(pool, owner, int(chat.id), chat.title or "", chat.username or username)
    log.info("platform_agent: канал @%s подключён по данным Telegram", username)
    return await _admin_channel(pool, owner, username)


async def bootstrap(pool, bot=None) -> dict:
    """Довести настройку агента до готовности. Идемпотентно: сделанное не трогает.

    Возвращает {"persona": id|None, "shop": bool, "channel": str, "problems": [...]}."""
    from database import db
    from services import bot_sales_persona as bsp
    from services import channel_admin
    from services import platform_acquisition as pacq
    out: dict = {"persona": None, "shop": False, "channel": "", "problems": []}
    owner = owner_id()
    if not owner:
        out["problems"].append("не задан ADMIN_IDS")
        return out
    persona = await platform_persona(pool)
    if persona is None:
        persona = await bsp.create_persona(pool, owner, PERSONA_NAME, currency="USD",
                                           **persona_fields())
        await db.set_platform_setting(pool, PERSONA_SETTING, str(persona["id"]))
        log.info("platform_agent: создан менеджер %s", persona["id"])
    else:
        # Факты (цены, способы оплаты, триал) держим в актуальном виде.
        facts = product_facts()
        if (persona.get("company_about") or "") != facts:
            await bsp.update_persona(pool, persona["id"], owner, company_about=facts)
    out["persona"] = persona["id"]
    try:
        await ensure_examples(pool, persona)
    except Exception:
        log.warning("platform_agent: образцы ответа не добавлены", exc_info=True)
    try:
        await pacq.ensure_tier_products(pool, int(persona["id"]), owner)
    except ValueError as e:
        out["problems"].append(f"тарифы у менеджера: {e}")
    if await main_shop(pool) is None and persona.get("is_active", True):
        await enable_main_bot(pool, int(persona["id"]), owner)
    out["shop"] = await main_shop(pool) is not None
    username = channel_username()
    if username:
        ch = await _admin_channel(pool, owner, username)
        if not ch:
            ch = await _connect_channel_via_bot(pool, bot, owner, username)
        if not ch:
            bot_u = await pacq.main_bot_username()
            out["problems"].append(
                f"@{bot_u or 'главный бот'} не админ канала @{username} с правом публиковать "
                f"сообщения: дайте ему это право в настройках канала")
        else:
            ch_owner = int(ch["owner_id"])
            admin = await channel_admin.get_admin(pool, ch_owner, int(ch["channel_id"]))
            if not admin:
                bot_u = await pacq.main_bot_username()
                await channel_admin.install(pool, ch_owner, int(ch["channel_id"]), va_payload(bot_u))
                log.info("platform_agent: администратор канала @%s установлен", username)
            elif (admin.get("lang") or "") != POSTS_LANG:
                # Язык постов — решение владельца, а не догадка по профилю канала.
                await pool.execute("UPDATE va_channel_admin SET lang=$3, updated_at=now() "
                                   "WHERE owner_id=$1 AND channel_id=$2",
                                   ch_owner, int(ch["channel_id"]), POSTS_LANG)
            out["channel"] = username
    return out


# ── Новичок пишет в главный бот ───────────────────────────────────────────────

async def eligible(pool, uid: int) -> bool:
    """Отвечает ли менеджер этому человеку в главном боте.

    Да — человек написал сам, он не администратор и ещё ни разу не платил за
    подписку (клиента с оплатой ведёт поддержка, а не продавец)."""
    from services import platform_acquisition as pacq
    if not enabled() or pacq.is_platform_owner(uid):
        return False
    paid = await pool.fetchval(
        "SELECT 1 FROM payments WHERE user_id=$1 AND status='confirmed' LIMIT 1", int(uid))
    return not paid


async def customer_of_another_shop(pool, uid: int, own_bot_id: int) -> bool:
    """Человек — покупатель магазина другого владельца в главном боте.

    Такого привёл чужой магазин (services/sales_shop), а не реклама Infragram:
    если он вышел из разговора с магазином и написал словами, отвечать ему
    продажей подписки нельзя — он пришёл к продавцу, а не к нам."""
    from services.sales_points import SHOP_BASE
    hit = await pool.fetchval(
        "SELECT 1 FROM bot_sales_dialogs WHERE customer_chat_id=$1 "
        "AND bot_id >= $2 AND bot_id <> $3 LIMIT 1",
        int(uid), SHOP_BASE, int(own_bot_id))
    return bool(hit)


def reply_markup(res: dict) -> dict | None:
    """Кнопки под ответом менеджера в главном боте. ЧИСТАЯ."""
    rows = [[{"text": b["text"][:64], "url": b["url"]}] for b in (res.get("pay_buttons") or [])]
    return {"inline_keyboard": rows} if rows else None


# ── Дожим ─────────────────────────────────────────────────────────────────────

def variant_of(dialog_id: int) -> str:
    """A/B по чётности диалога: делится ровно пополам и не меняется. ЧИСТАЯ."""
    return "a" if int(dialog_id) % 2 == 0 else "b"


def next_step(done_step: int | None, last_customer_at: datetime,
              last_followup_at: datetime | None, now: datetime) -> int | None:
    """Какое сообщение дожима пора слать: 1, 2 или None. ЧИСТАЯ.

    Первое — через сутки молчания. Второе — через трое суток после первого и
    только если человек на первое не ответил (ответил — разговор снова живой,
    и дожим второй раз не нужен). Больше двух — никогда."""
    if now - last_customer_at > FOLLOWUP_MAX_AGE:
        return None
    if not done_step:
        return 1 if now - last_customer_at >= FOLLOWUP_FIRST_AFTER else None
    if done_step == 1 and last_followup_at is not None:
        if last_customer_at > last_followup_at:
            return None
        return 2 if now - last_followup_at >= FOLLOWUP_SECOND_AFTER else None
    return None


def followup_text(step: int, variant: str) -> tuple[str, str, int]:
    """(текст, тариф кнопки, месяцев) для шага и варианта. ЧИСТАЯ.

    Тексты правдивы по коду: цены и скидки — из тарифов и PERIOD_DISCOUNTS."""
    from config import PERIOD_DISCOUNTS
    from services import sales_repeat, tiers
    pro = f"«{tiers.name('pro')}» — {tiers.price_usd('pro')} $ в месяц, {tiers.cap_label('pro')}"
    if step == 1 and variant == "a":
        body = ("Здравствуйте! Вы недавно спрашивали про Infragram. Если остались вопросы, "
                f"напишите их сюда, я отвечу. Большинству подходит тариф {pro}.")
        tier, months = "pro", 1
    elif step == 1:
        body = ("Здравствуйте! Подскажу, с чего начать в Infragram под вашу задачу: напишите "
                "одной фразой, что хотите автоматизировать, и я предложу подходящий тариф.")
        tier, months = "pro", 1
    elif variant == "a":
        body = ("Напомню про Infragram: тариф можно оплатить прямо здесь, подписка "
                "включается сразу после оплаты.")
        tier, months = "pro", 1
    else:
        disc = ", ".join(f"за {m} мес. −{p}%" for m, p in sorted(PERIOD_DISCOUNTS.items()) if p)
        body = (f"При оплате сразу за несколько месяцев скидка: {disc}. "
                "Оплатить можно прямо здесь, подписка включается сразу.")
        tier, months = "pro", 3 if 3 in PERIOD_DISCOUNTS else 1
    return f"{body}\n\n{sales_repeat.STOP_HINT}", tier, months


async def followup_sweep(pool, bot, now: datetime | None = None) -> int:
    """Разослать дожим, которому пора. Только в главном боте, только своим диалогам."""
    from services import bot_sales_persona as bsp
    from services import platform_acquisition as pacq
    shop = await main_shop(pool)
    if shop is None:
        return 0
    now = now or datetime.now(timezone.utc)
    if not FOLLOWUP_HOURS[0] <= now.astimezone(_local_tz()).hour < FOLLOWUP_HOURS[1]:
        return 0
    rows = await pool.fetch(
        """SELECT d.id, d.customer_chat_id, d.last_at,
                  (SELECT max(step) FROM platform_followups f WHERE f.dialog_id=d.id) AS done_step,
                  (SELECT max(sent_at) FROM platform_followups f WHERE f.dialog_id=d.id) AS last_fu
             FROM bot_sales_dialogs d
            WHERE d.bot_id=$1 AND d.msg_count > 0 AND NOT d.handed_off AND NOT d.reminders_off
              AND d.last_at > now() - interval '10 days'
              AND d.last_at < now() - interval '24 hours'
              AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.user_id=d.customer_chat_id
                                AND p.status='confirmed')
              -- Кому слать уже нечего или ещё рано, отсекаем ДО LIMIT: второй
              -- шаг отправлен; первый отправлен меньше 72 ч назад. Раньше такие
              -- диалоги (старейшие первыми) занимали всю выборку, и новые
              -- собеседники не получали первого сообщения вовсе.
              AND NOT EXISTS (SELECT 1 FROM platform_followups f
                               WHERE f.dialog_id=d.id AND f.step >= 2)
              AND NOT EXISTS (SELECT 1 FROM platform_followups f
                               WHERE f.dialog_id=d.id
                                 AND f.sent_at > now() - make_interval(secs => $3))
            ORDER BY d.last_at LIMIT $2""", int(shop["bot_id"]), FOLLOWUP_BATCH,
        FOLLOWUP_SECOND_AFTER.total_seconds())
    bot_u = await pacq.main_bot_username()
    sent = 0
    for r in rows:
        step = next_step(r["done_step"], r["last_at"], r["last_fu"], now)
        if not step:
            continue
        variant = variant_of(r["id"])
        # Место занимаем ДО отправки: потерянное сообщение дешевле второго.
        took = await pool.fetchval(
            "INSERT INTO platform_followups(dialog_id, step, variant, customer_chat_id) "
            "VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING dialog_id",
            int(r["id"]), step, variant, int(r["customer_chat_id"]))
        if not took:
            continue
        text, tier, months = followup_text(step, variant)
        kb = None
        if bot_u:
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
            url = pacq.checkout_link(bot_u, tier, months, pacq.dialog_source(int(r["id"])))
            from services import tiers
            label = f"💳 Оплатить «{tiers.name(tier)}»" + (f" на {months} мес." if months > 1 else "")
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, url=url)]])
        try:
            await bot.send_message(int(r["customer_chat_id"]), text, reply_markup=kb)
        except Exception as e:
            log.info("platform_agent: дожим не доставлен dialog=%s: %s", r["id"], e)
            continue
        await pool.execute("UPDATE platform_followups SET delivered=TRUE "
                           "WHERE dialog_id=$1 AND step=$2", int(r["id"]), step)
        await bsp.append_assistant(pool, int(r["id"]), text)
        sent += 1
    return sent


# ── Утренний отчёт ────────────────────────────────────────────────────────────

def _day_bounds(now: datetime) -> tuple[datetime, datetime]:
    local = now.astimezone(_local_tz())
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    return start_local.astimezone(timezone.utc), (start_local + timedelta(days=1)).astimezone(timezone.utc)


def render_report(data: dict) -> str:
    """Отчёт администратору. ЧИСТАЯ. data — из collect_report."""
    f = data.get("funnel") or {}
    lines = [f"📈 <b>Агент Infragram за {html.escape(data.get('day') or '')}</b>", ""]
    lines.append(f"💰 Оплат: <b>{f.get('paid_people', 0)}</b> на <b>{f.get('paid_usd', 0)} $</b>")
    d = data.get("dialogs") or {}
    lines.append(f"💬 Новых разговоров с менеджером: {d.get('new', 0)}, "
                 f"передано вам: {d.get('handoff', 0)}")
    rows = [r for r in (f.get("rows") or []) if r["source"] != "-"][:5]
    if rows:
        lines.append("")
        lines.append("<b>Откуда пришли</b> (пришли → нажали оплату → оплатили):")
        for r in rows:
            lines.append(f"• {html.escape(r['kind'])} {html.escape(r['source'])}: "
                         f"{r['started']} → {r['checkout']} → {r['paid']}"
                         + (f", {r['revenue_usd']} $" if r["revenue_usd"] else ""))
    fu = data.get("followups") or {}
    if fu:
        lines.append("")
        lines.append("<b>Дожим</b> (отправлено → оплатили за 7 дней):")
        for v in ("a", "b"):
            s = fu.get(v) or {"sent": 0, "paid": 0}
            lines.append(f"• вариант {v.upper()}: {s['sent']} → {s['paid']}")
    posts = data.get("posts") or {}
    lines.append("")
    lines.append(f"📰 Постов в канал: {posts.get('count', 0)}"
                 + (f", просмотров у вчерашних: {posts['views']}" if posts.get("views") else ""))
    lines += render_lifecycle(data.get("lifecycle") or {})
    if data.get("ads"):
        lines.append("")
        lines.append(html.escape(data["ads"]))
    if data.get("exam"):
        lines.append("")
        lines.append(html.escape(data["exam"]))
    if data.get("advice"):
        lines.append("")
        lines.append("💡 " + html.escape(data["advice"]))
    return "\n".join(lines)


# Шаги пути человека по продукту за неделю: (ключ, подпись, откуда, куда, совет).
LIFECYCLE_STEPS = (
    ("trial", "пришли → взяли пробный период", "new_users", "trials",
     "Мало кто доходит до пробного периода: стоит сократить путь до подключения первого "
     "бота или канала и сказать о 7 бесплатных днях в первом сообщении бота."),
    ("activated", "пробный период → первый результат", "trials", "activated",
     "Люди берут пробный период, но не получают первого результата: стоит помочь с первым "
     "шагом (напоминания на 2-й и 5-й день уже идут) и проверить, где они застревают."),
    ("paid", "пробный период закончился → оплатили", "trials_ended", "trials_paid",
     "Пробный период заканчивается без оплаты: стоит предложить оплату за несколько месяцев "
     "со скидкой и кнопку оплаты в последний день пробного периода."),
    ("renewed", "подписка закончилась → продлили", "subs_ended", "subs_renewed",
     "Подписку не продлевают: стоит напомнить заранее и предложить автопродление звёздами."),
)
LIFECYCLE_MIN_BASE = 5               # меньше людей на входе — вывод не делаем


def weakest_step(life: dict) -> tuple[str, str, float] | None:
    """Самый слабый шаг пути за неделю: (подпись, совет, доля). ЧИСТАЯ.

    Берём только шаги, где на входе не меньше LIFECYCLE_MIN_BASE человек:
    доля из двух человек ничего не говорит."""
    best = None
    for _key, label, src, dst, tip in LIFECYCLE_STEPS:
        base = int(life.get(src) or 0)
        if base < LIFECYCLE_MIN_BASE:
            continue
        rate = min(1.0, int(life.get(dst) or 0) / base)
        if best is None or rate < best[2]:
            best = (label, tip, rate)
    return best


def render_lifecycle(life: dict) -> list[str]:
    """Строки отчёта о пути по продукту за неделю. ЧИСТАЯ."""
    if not life:
        return []
    out = ["", "<b>Путь по продукту за 7 дней</b>"]
    for _key, label, src, dst, _tip in LIFECYCLE_STEPS:
        base, got = int(life.get(src) or 0), int(life.get(dst) or 0)
        share = f" ({round(100 * got / base)}%)" if base else ""
        out.append(f"• {html.escape(label)}: {base} → {got}{share}")
    if life.get("renewals") or life.get("first_payments"):
        out.append(f"• оплат: первых {int(life.get('first_payments') or 0)}, "
                   f"продлений {int(life.get('renewals') or 0)}")
    return out


def advice(data: dict) -> str:
    """Один совет на сегодня: самый слабый шаг недели, иначе — по вчерашним цифрам. ЧИСТАЯ."""
    weak = weakest_step(data.get("lifecycle") or {})
    if weak and weak[2] < 0.5:
        return f"Самый слабый шаг недели — «{weak[0]}» ({round(weak[2] * 100)}%). {weak[1]}"
    f = data.get("funnel") or {}
    rows = f.get("rows") or []
    started = sum(r["started"] for r in rows)
    checkout = sum(r["checkout"] for r in rows)
    fu = data.get("followups") or {}
    a, b = fu.get("a") or {}, fu.get("b") or {}
    if (a.get("sent", 0) >= 20 and b.get("sent", 0) >= 20
            and a.get("paid", 0) != b.get("paid", 0)):
        best = "A" if a.get("paid", 0) > b.get("paid", 0) else "B"
        return f"Дожим: вариант {best} приносит больше оплат, можно оставить только его."
    if started >= 10 and checkout == 0:
        return ("Люди приходят по ссылкам, но не доходят до оплаты: стоит проверить первое "
                "сообщение бота и цену в постах.")
    if not started and (data.get("posts") or {}).get("count", 0):
        return "Посты выходят, но по ссылкам из них никто не пришёл: стоит сменить призыв в постах."
    return ""


async def collect_report(pool, now: datetime) -> dict:
    from services import platform_acquisition as pacq
    start, end = _day_bounds(now)
    owner = owner_id()
    data: dict = {"day": start.astimezone(_local_tz()).strftime("%d.%m.%Y")}
    data["funnel"] = await pacq.funnel(pool, start, end)
    shop = await main_shop(pool)
    persona = await platform_persona(pool)
    if persona:
        row = await pool.fetchrow(
            "SELECT count(*) FILTER (WHERE created_at >= $2 AND created_at < $3) AS new, "
            "count(*) FILTER (WHERE handed_off_at >= $2 AND handed_off_at < $3) AS handoff "
            "FROM bot_sales_dialogs WHERE persona_id=$1", int(persona["id"]), start, end)
        data["dialogs"] = dict(row) if row else {}
    if shop:
        fu = await pool.fetch(
            "SELECT f.variant, count(*) AS sent, count(DISTINCT p.user_id) AS paid "
            "FROM platform_followups f LEFT JOIN payments p ON p.user_id=f.customer_chat_id "
            " AND p.status='confirmed' AND p.confirmed_at >= f.sent_at "
            " AND p.confirmed_at < f.sent_at + interval '7 days' "
            "WHERE f.delivered AND f.sent_at >= $1::timestamptz - interval '30 days' GROUP BY f.variant", start)
        data["followups"] = {r["variant"]: {"sent": r["sent"], "paid": r["paid"]} for r in fu}
    if owner:
        row = await pool.fetchrow(
            "SELECT count(*) AS count, COALESCE(sum(views), 0) AS views FROM va_channel_posts "
            "WHERE owner_id = ANY($1::bigint[]) AND published_at >= $2 AND published_at < $3",
            admin_ids() or [owner], start, end)
        data["posts"] = dict(row) if row else {}
    data["lifecycle"] = await lifecycle(pool, end - timedelta(days=7), end)
    from services import ad_budget
    data["ads"] = ad_budget.report_line(ad_budget.monthly_cap(), await ad_budget.used(pool))
    from services import platform_sales_exam
    data["exam"] = platform_sales_exam.render_line(await platform_sales_exam.last_run(pool))
    data["advice"] = advice(data)
    return data


_LIFECYCLE_SQL = """
SELECT
  (SELECT count(*) FROM platform_users WHERE first_seen >= $1 AND first_seen < $2) AS new_users,
  (SELECT count(*) FROM subscription_trials WHERE granted_at >= $1 AND granted_at < $2) AS trials,
  (SELECT count(*) FROM subscription_trials t JOIN onboarding_progress o ON o.owner_id = t.owner_id
    WHERE t.granted_at >= $1 AND t.granted_at < $2 AND o.activated_at >= t.granted_at) AS activated,
  (SELECT count(*) FROM subscription_trials WHERE expires_at >= $1 AND expires_at < $2) AS trials_ended,
  (SELECT count(*) FROM subscription_trials t WHERE t.expires_at >= $1 AND t.expires_at < $2
     AND EXISTS (SELECT 1 FROM payments p WHERE p.user_id = t.owner_id AND p.status = 'confirmed'
                  AND p.confirmed_at >= t.granted_at)) AS trials_paid,
  (SELECT count(*) FROM payments p WHERE p.status = 'confirmed' AND p.confirmed_at >= $1
     AND p.confirmed_at < $2 AND NOT EXISTS (SELECT 1 FROM payments q WHERE q.user_id = p.user_id
       AND q.status = 'confirmed' AND q.confirmed_at < p.confirmed_at)) AS first_payments,
  (SELECT count(*) FROM payments p WHERE p.status = 'confirmed' AND p.confirmed_at >= $1
     AND p.confirmed_at < $2 AND EXISTS (SELECT 1 FROM payments q WHERE q.user_id = p.user_id
       AND q.status = 'confirmed' AND q.confirmed_at < p.confirmed_at)) AS renewals,
  (SELECT count(*) FROM subscriptions s WHERE s.expires_at >= $1 AND s.expires_at < $2
     AND EXISTS (SELECT 1 FROM payments p WHERE p.user_id = s.user_id AND p.status = 'confirmed'))
    AS subs_ended_unrenewed,
  (SELECT count(DISTINCT p.user_id) FROM payments p WHERE p.status = 'confirmed'
     AND p.confirmed_at >= $1 AND p.confirmed_at < $2 AND EXISTS (SELECT 1 FROM payments q
       WHERE q.user_id = p.user_id AND q.status = 'confirmed' AND q.confirmed_at < p.confirmed_at))
    AS subs_renewed
"""


async def lifecycle(pool, start: datetime, end: datetime) -> dict:
    """Путь по продукту за [start, end): пришли, пробный период, результат, оплата, продление.

    «Закончились» подписки — те, что истекли в окне и не продлены (у продлённых
    срок уже сдвинулся вперёд), поэтому вход шага продления — они плюс продлившие."""
    row = await pool.fetchrow(_LIFECYCLE_SQL, start, end)
    life = dict(row) if row else {}
    life["subs_ended"] = int(life.get("subs_ended_unrenewed") or 0) + int(life.get("subs_renewed") or 0)
    return life


async def maybe_report(pool, bot, now: datetime | None = None) -> bool:
    """Отчёт раз в день в REPORT_HOUR_LOCAL по Киеву (окно три часа на рестарты)."""
    from database import db
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(_local_tz())
    if not REPORT_HOUR_LOCAL <= local.hour < REPORT_HOUR_LOCAL + 3:
        return False
    owner = owner_id()
    if not owner:
        return False
    key = f"platform_agent_report:{local.date().isoformat()}"
    if not await db.notify_dedup_ok(pool, owner, key, 20 * 3600):
        return False
    text = render_report(await collect_report(pool, now))
    try:
        await bot.send_message(owner, text, parse_mode="HTML")
        return True
    except Exception:
        log.warning("platform_agent: отчёт не отправлен", exc_info=True)
        return False


# ── Сторож ────────────────────────────────────────────────────────────────────

def channel_alerts(rows: list[dict], now: datetime) -> list[tuple[str, str]]:
    """Каналы администратора → [(ключ, текст тревоги)]. ЧИСТАЯ."""
    out = []
    for r in rows:
        name = "@" + r["username"] if r.get("username") else (r.get("title") or str(r["channel_id"]))
        name = html.escape(name)
        if int(r.get("fail_streak") or 0) >= 3:
            err = html.escape(str(r.get("last_error") or "причина не записана")[:200])
            out.append((f"va_fail:{r['channel_id']}",
                        f"⚠️ Посты в {name} не выходят: {r['fail_streak']} сбоя подряд. "
                        f"Последняя причина: {err}"))
            continue
        last = r.get("last_post_at") or r.get("created_at")
        if last is not None and now - last > timedelta(hours=26):
            out.append((f"va_silent:{r['channel_id']}",
                        f"⚠️ В {name} больше суток не вышло ни одного поста. "
                        f"Проверьте, что бот остаётся администратором канала."))
    return out


def ai_alert(calls: int, ok: int) -> str | None:
    """ИИ не отвечает клиентам менеджера. ЧИСТАЯ."""
    if calls >= 5 and ok * 2 < calls:
        return (f"⚠️ ИИ менеджера продаж отвечает плохо: из {calls} запросов сегодня удачных "
                f"{ok}. Клиенты получают передачу человеку вместо ответа. Проверьте ключи ИИ "
                f"в «Админке» → «AI-ключи».")
    return None


async def watchdog(pool, bot, now: datetime | None = None) -> int:
    from database import db
    now = now or datetime.now(timezone.utc)
    owner = owner_id()
    if not owner:
        return 0
    alerts: list[tuple[str, str]] = []
    rows = await pool.fetch(
        "SELECT a.channel_id, a.fail_streak, a.last_error, a.last_post_at, a.created_at, "
        "a.setup_done, (SELECT MAX(username) FROM managed_channels m WHERE m.owner_id=a.owner_id "
        " AND m.channel_id=a.channel_id) AS username FROM va_channel_admin a "
        "WHERE a.owner_id = ANY($1::bigint[]) AND a.enabled", admin_ids() or [owner])
    alerts += channel_alerts([dict(r) for r in rows], now)
    usage = await pool.fetchrow(
        "SELECT COALESCE(sum(calls),0) AS calls, COALESCE(sum(ok),0) AS ok FROM llm_owner_usage "
        "WHERE owner_id=$1 AND day=CURRENT_DATE AND task='customer'", owner)
    msg = ai_alert(int(usage["calls"]), int(usage["ok"])) if usage else None
    if msg:
        alerts.append(("ai_customer", msg))
    persona = await platform_persona(pool)
    if persona is not None and not persona.get("is_active"):
        alerts.append(("persona_off", "⚠️ «Менеджер Infragram» выключен: новичкам в боте никто "
                                      "не отвечает. Включите его в мини-аппе → «Менеджер продаж»."))
    sent = 0
    for key, text in alerts:
        if not await db.notify_dedup_ok(pool, owner, f"platform_agent:{key}", ALERT_COOLDOWN_S):
            continue
        try:
            await bot.send_message(owner, text, parse_mode="HTML")
            sent += 1
        except Exception:
            log.warning("platform_agent: тревога не отправлена key=%s", key, exc_info=True)
    return sent


# ── Такт ──────────────────────────────────────────────────────────────────────

async def tick(pool, bot) -> dict:
    """Один такт агента. Каждый шаг независим: сбой одного не отменяет другие."""
    out: dict = {}
    if not enabled():
        return out
    from services import platform_instagram, platform_sales_exam, referral_offer
    for name, step in (("bootstrap", lambda: bootstrap(pool, bot)),
                       ("instagram", lambda: platform_instagram.tick(pool, bot)),
                       ("referral", lambda: referral_offer.run_once(pool, bot)),
                       ("followups", lambda: followup_sweep(pool, bot)),
                       ("report", lambda: maybe_report(pool, bot)),
                       ("watchdog", lambda: watchdog(pool, bot)),
                       # Последним: десяток ответов модели не задерживает остальное.
                       ("exam", lambda: platform_sales_exam.maybe_run(pool))):
        try:
            out[name] = await step()
        except Exception:
            log.warning("platform_agent: шаг %s упал", name, exc_info=True)
            out[name] = None
    boot = out.get("bootstrap") or {}
    problems = "; ".join(boot.get("problems") or [])
    if problems:
        # В журнал — только когда причина сменилась: раньше одна и та же строка
        # шла каждые 10 минут (около 144 в сутки) и прятала остальное.
        if problems != _LAST_PROBLEMS.get("text"):
            log.info("platform_agent: настройка не закончена: %s", problems)
        await _tell_problems(pool, bot, boot["problems"])
    elif _LAST_PROBLEMS.get("text"):
        log.info("platform_agent: настройка закончена, проблем нет")
    _LAST_PROBLEMS["text"] = problems
    return out


_LAST_PROBLEMS: dict[str, str] = {}


async def _tell_problems(pool, bot, problems: list[str]) -> None:
    from database import db
    owner = owner_id()
    if not owner or not await db.notify_dedup_ok(pool, owner, "platform_agent:setup", 24 * 3600):
        return
    text = ("🧭 <b>Агент Infragram не смог настроиться до конца</b>\n\n"
            + "\n".join(f"• {html.escape(p)}" for p in problems))
    try:
        await bot.send_message(owner, text, parse_mode="HTML")
    except Exception:
        log.warning("platform_agent: сообщение о настройке не отправлено", exc_info=True)


async def run(pool, bot) -> None:
    import asyncio
    await asyncio.sleep(90)
    while True:
        await tick(pool, bot)
        await asyncio.sleep(TICK_SECONDS)
