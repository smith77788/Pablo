"""Subscription plan selection and crypto payment flow."""

from __future__ import annotations
import asyncio
import hashlib
import logging
import math
import os
import random
import re
import string
import aiohttp
import asyncpg
from aiogram import Router, F
from bot.utils.owner_error import owner_error
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bot.callbacks import SubCb, BmCb
from bot.states import PaymentSettingsFSM, PromoSettingsFSM
from bot.utils import subscription as sub_utils
from bot.utils import tariffs
from config import PLAN_PRICES_USD, PERIOD_DISCOUNTS
from services.logger import log_exc_swallow
from services import sub_pay_methods as spm
from bot.utils.op_helpers import safe_answer, terminal_kb

log = logging.getLogger(__name__)

PLAN_DETAILED_FEATURES: dict[str, list[str]] = {
    "free": [
        "🤖 До 5 ботов",
        "📺 До 5 каналов/чатов",
        "✏️ Изменение описания бота",
        "👋 Приветственное сообщение",
        "📢 Рассылка по боту",
        "🔒 Все остальные функции — только с подпиской",
    ],
    "paid": [
        "🤖 ∞ ботов — без ограничений",
        "📺 ∞ каналов и чатов",
        "✅ Всё из бесплатного плана +",
        "🏷 CRM и теги (сегментация аудитории)",
        "🤖 Автоматизация (правила и триггеры)",
        "🔗 Цепочки сообщений (воронки)",
        "🔗 Диплинки с аналитикой",
        "📈 SEO-анализ профиля бота",
        "👥 Экспорт аудитории (CSV)",
        "🏆 Трекер позиций в поиске Telegram",
        "📊 Отчёты по видимости и позициям",
        "📺 Фабрика каналов (создание, управление, публикация)",
        "👥 Фабрика групп",
        "🔍 Парсер аудитории из каналов и групп",
        "🌐 Массовые операции (вступление, выход, правка)",
        "🧪 A/B тесты сообщений",
        "🌍 Мультигео (имена/описания по языку)",
        "📱 Личные Telegram-аккаунты — по тарифу: 10, 50 или без лимита",
        "🤖 ИИ-ассистент для анализа и генерации контента",
        "📩 Кампании в ЛС (личные сообщения в масштабе)",
        "🌐 Гео-сеть (массовое присутствие)",
        "📡 Сетевые рассылки (несколько ботов одновременно)",
        "🧬 Рой — умный роутинг и балансировка нагрузки",
        "📊 Поведенческая аналитика и метрики вовлечённости",
        "👑 Приоритетная поддержка",
    ],
    # backward compat aliases — redirect to paid features view
    "starter": [],
    "pro": [],
    "enterprise": [],
}

_PAY_SETTING_LABELS: dict[str, str] = {
    "TON_WALLET": "💎 TON кошелёк",
    "TRON_WALLET": "💵 USDT (TRC-20) кошелёк",
    "TON_API_KEY": "🔑 TON API ключ",
    "TON_RATE": "🛟 Резервный курс TON/USD",
    "STARS_PER_USD": "⭐ Звёзд за $1 (0 — Stars выключены)",
    "CARD_PROVIDER_TOKEN": "💳 Токен платёжного провайдера (карты)",
    "CARD_CURRENCY": "💱 Валюта оплаты картой (RUB, USD…)",
    "CARD_PER_USD": "📈 Единиц этой валюты за $1",
}

from bot.utils.fmt import num_ru  # noqa: E402
import html as _html

router = Router()


# ── helpers ──────────────────────────────────────────────────────────────────


# Кошельки/токены оплаты: приоритет БД (platform_settings, задаётся из UI) над env.
# Иначе приём оплаты невозможен без правки переменных окружения.
_PAY_OVERRIDES: dict[str, str] = {}


def set_pay_config(mapping: dict[str, str]) -> None:
    """Задать/обновить платёжные настройки из БД (env-имена: TRON_WALLET, TON_WALLET)."""
    for k, v in (mapping or {}).items():
        if v:
            _PAY_OVERRIDES[k] = v
        else:
            _PAY_OVERRIDES.pop(k, None)


def _pay_cfg(name: str) -> str:
    return (_PAY_OVERRIDES.get(name) or os.getenv(name, "")).strip()


def _ton_wallet() -> str:
    return _pay_cfg("TON_WALLET")


def _tron_wallet() -> str:
    return _pay_cfg("TRON_WALLET")


def _get_ton_rate() -> float:
    """Последний известный курс TON/USD без похода в сеть (0.0 — курса нет).

    Рыночный курс из кэша `services.ton_rate`, а если его нет — ручной
    `TON_RATE`. Зашитого значения по умолчанию больше нет: счёт по курсу,
    который никто не обновлял, хуже, чем отсутствие оплаты в TON.
    """
    from services import ton_rate
    rate, _ = ton_rate.cached()
    return rate or 0.0


async def _live_ton_rate(http=None) -> float | None:
    """Свежий курс TON/USD для нового счёта или None, если курса нет нигде."""
    from services import ton_rate
    try:
        rate, _ = await ton_rate.get_rate(http)
    except Exception:
        log.warning("subscription: курс TON не получен", exc_info=True)
        rate = None
    return rate


def _gen_ref() -> str:
    return "PAY-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=6))


# Сроки и валюты, которые реально продаются. Кнопки бота — не граница доверия:
# callback-данные подделываются любым клиентом (GetBotCallbackAnswerRequest).
# Раньше `months` из кнопки шёл в цену как есть: при months=0 цена была нулевой,
# а billing.activate_subscription делал max(1, months) и выдавал месяц, то есть
# подписка покупалась за сдвиг в несколько центов. Период проверяется здесь, на
# сервере, по тому же словарю скидок, из которого строятся кнопки.
ALLOWED_PERIODS: tuple[int, ...] = tuple(sorted(PERIOD_DISCOUNTS))
ALLOWED_CURRENCIES: tuple[str, ...] = ("TON", "USDT_TRC20", "XTR")

# Код валюты Telegram Stars в Bot API.
STARS_CURRENCY = "XTR"
# Сколько минут держится цена в TON: курс плывёт, и сутки по одной цифре — это
# переплата покупателя или недобор платформы. Перевод, пришедший чуть позже,
# всё равно засчитывается (окно usdt_invoice.GRACE_HOURS у проверки оплат).
TON_QUOTE_MINUTES = 30
# Подписка звёздами с автопродлением: Telegram сам списывает звёзды раз в
# 30 дней (subscription_period — единственное значение, которое он принимает).
STARS_SUB = "XTR_SUB"
STARS_SUB_WALLET = "telegram_stars_sub"
_STARS_WALLET = "telegram_stars"
STARS_SUB_PERIOD_S = 30 * 86400
_STARS_MAX_PER_USD = 1000
# Счёт подписки в Stars: '<user_id>:<plan>:<months>:<reference>'. Первые три
# поля — тот же формат, который читает services.payment_recovery.parse_payload:
# потеряй база оплаты, подписку можно восстановить по истории звёзд бота.
_STARS_PAYLOAD_RE = re.compile(r"^(\d+):([a-z_]+):(\d+):(PAY-[A-Z0-9]{6})$")


def _stars_per_usd() -> int:
    """Сколько звёзд берём за доллар цены. 0 — оплата Stars выключена.

    Курс звезды — решение владельца продукта (Telegram оставляет себе часть,
    и цена в звёздах обычно ставится с наценкой), поэтому по умолчанию Stars
    выключены, а число задаётся в «⚙️ Настройка оплаты».
    """
    raw = _pay_cfg("STARS_PER_USD")
    try:
        val = int(raw) if raw else 0
    except ValueError:
        return 0
    return val if 0 < val <= _STARS_MAX_PER_USD else 0


def stars_amount(usd: float, per_usd: int | None = None) -> int:
    """Цена в звёздах, округлённая вверх. 0 — Stars выключены. ЧИСТАЯ при per_usd."""
    rate = _stars_per_usd() if per_usd is None else per_usd
    if rate <= 0 or usd <= 0:
        return 0
    return int(math.ceil(round(usd * rate, 6)))


# ── оплата картой через провайдера Telegram Payments ─────────────────────────
#
# Телеграм принимает карту через платёжного провайдера (ЮKassa, Stripe и др.):
# владелец платформы получает токен провайдера у @BotFather → Payments и
# вписывает его в «Настройке оплаты» вместе с валютой и курсом к доллару.
# Без всех трёх оплата картой не предлагается. Счёт идёт тем же путём, что и
# Stars: строка payments → answer_invoice → pre_checkout сверяет счёт →
# successful_payment подтверждает и включает подписку одной транзакцией.
CARD = "CARD"
CARD_WALLET = "telegram_card"
# Настройка → ключ platform_settings (токен там зашифрован, см. main.py).
_CARD_KEYS = {
    "CARD_PROVIDER_TOKEN": "pay_card_provider_token",
    "CARD_CURRENCY": "pay_card_currency",
    "CARD_PER_USD": "pay_card_per_usd",
}


def card_config() -> tuple[str, str, float] | None:
    """(токен провайдера, валюта, единиц валюты за $1) или None — карта выключена."""
    token = _pay_cfg("CARD_PROVIDER_TOKEN")
    cur = _pay_cfg("CARD_CURRENCY").upper()
    try:
        per_usd = float(_pay_cfg("CARD_PER_USD") or 0)
    except ValueError:
        per_usd = 0.0
    if not token or not re.fullmatch(r"[A-Z]{3}", cur) or per_usd <= 0:
        return None
    return token, cur, per_usd


def card_amount(usd: float, per_usd: float) -> int:
    """Сумма к оплате картой в копейках/центах, вверх до целой единицы. ЧИСТАЯ."""
    if usd <= 0 or per_usd <= 0:
        return 0
    return int(math.ceil(round(usd * per_usd, 6))) * 100


def parse_stars_payload(payload: str) -> tuple[int, str, int, str] | None:
    """(user_id, plan, months, reference) из payload счёта Stars, иначе None."""
    m = _STARS_PAYLOAD_RE.match(payload or "")
    if not m:
        return None
    return int(m.group(1)), m.group(2), int(m.group(3)), m.group(4)


def valid_period(months) -> int | None:
    """Срок подписки из недоверенного ввода → число месяцев или None."""
    try:
        m = int(months)
    except (TypeError, ValueError):
        return None
    return m if m in ALLOWED_PERIODS else None


def _calc(plan: str, months: int, currency: str, promo: int = 0,
          ton_rate: float | None = None, tier: str | None = None) -> tuple[float, float]:
    """Returns (usd_total, crypto_amount).

    Бросает ValueError на сроке вне ALLOWED_PERIODS и на нулевой цене: счёт на
    ноль подтверждается любой транзакцией с референсом. Для TON нужен курс:
    `ton_rate` (свежий, из `_live_ton_rate`) или последний известный; нет
    курса — ValueError, счёт в TON не выставляется.
    """
    if valid_period(months) is None:
        raise ValueError(f"недопустимый срок подписки: {months!r}")
    from services import tiers

    t = tiers.coerce_tier(tier)
    base = tiers.price_usd(t) if t else PLAN_PRICES_USD.get(plan, 0)
    disc = promo if (promo and months > 1) else PERIOD_DISCOUNTS.get(months, 0)
    usd = round(base * months * (1 - disc / 100), 2)
    if usd <= 0:
        raise ValueError(f"нулевая цена: plan={plan!r} months={months!r}")
    if currency == "TON":
        rate = ton_rate or _get_ton_rate()
        if not rate or rate <= 0:
            raise ValueError("нет курса TON/USD")
        return usd, round(usd / rate, 2)
    return usd, usd  # USDT 1:1


def _promo_active(disc: int, until: str) -> bool:
    if not disc or not until:
        return False
    try:
        from datetime import datetime, timezone, timedelta
        end = datetime.strptime(until, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
        return datetime.now(timezone.utc) < end
    except ValueError:
        return False


async def _get_promo(pool: asyncpg.Pool) -> tuple[int, str]:
    """Returns (discount_pct, until_YYYY-MM-DD). disc=0 means inactive."""
    from database.db import get_platform_setting
    try:
        disc_str = await get_platform_setting(pool, "promo_discount", "0")
        until = await get_platform_setting(pool, "promo_until", "")
        disc = int(disc_str or "0")
    except Exception as e:
        log.warning('handler error in _get_promo: %s', e)
        disc, until = 0, ""
    if not _promo_active(disc, until):
        disc = 0
    return disc, until


def _mask(val: str, secret: bool = False) -> str:
    if not val:
        return "❌ не задан"
    if secret:
        return "✅ задан"
    if len(val) > 10:
        return f"✅ {val[:5]}...{val[-4:]}"
    return f"✅ {val}"


# ── subscription menu ────────────────────────────────────────────────────────


async def _get_plan_expiry(pool: asyncpg.Pool, user_id: int):
    """Возвращает (plan, expires_at) или (plan, None) для бесплатного плана."""
    if sub_utils.is_platform_admin(user_id):
        return "paid", None
    try:
        row = await pool.fetchrow(
            "SELECT plan, expires_at FROM subscriptions "
            "WHERE user_id=$1 AND is_active=true AND expires_at > now()",
            user_id,
        )
    except Exception:
        log.warning("_get_plan_expiry: DB error for user_id=%s", user_id, exc_info=True)
        row = None
    if row:
        return row["plan"], row["expires_at"]
    return "free", None


async def _build_menu_text_and_kb(pool: asyncpg.Pool, user_id: int, promo_disc: int = 0, promo_until: str = ""):
    from datetime import datetime, timezone

    plan, expires_at = await _get_plan_expiry(pool, user_id)
    plan = sub_utils.coerce_plan(plan)
    lim = sub_utils.BOT_LIMITS[plan]
    lim_label = tariffs.format_limit(lim)
    emoji = sub_utils.PLAN_EMOJIS.get(plan, "🆓")
    pay_status = spm.status_line()

    # Активность платформы (только операции — не показываем кол-во подписок)
    try:
        stats_row = await pool.fetchrow(
            """SELECT
                (SELECT COUNT(*) FROM operation_queue WHERE created_at >= NOW() - INTERVAL '7 days') AS weekly_ops,
                (SELECT COUNT(*) FROM operation_queue WHERE created_at >= NOW() - INTERVAL '1 day') AS today_ops
            """
        )
        weekly_ops = int(stats_row["weekly_ops"] or 0) if stats_row else 0
        today_ops = int(stats_row["today_ops"] or 0) if stats_row else 0
    except Exception as e:
        log.warning('handler error in _build_menu_text_and_kb: %s', e)
        weekly_ops = today_ops = 0

    # Блок информации о текущем плане
    is_paid = plan == "paid"
    from services import free_quota
    quota = free_quota.monthly_limit()
    if plan == "free":
        plan_info = (
            f"Текущий план: <b>{emoji} БЕСПЛАТНЫЙ</b>\n"
            f"До {lim_label} ботов · До 5 каналов\n"
            f"Доступно: описание, приветствие, рассылка"
        )
        if quota:
            left = await free_quota.remaining(pool, user_id)
            plan_info += (f"\nПлатных операций в этом месяце: осталось "
                          f"<b>{left} из {quota}</b>")
    else:
        if sub_utils.is_platform_admin(user_id):
            plan_info = f"Текущий план: <b>{emoji} ПЛАТНЫЙ</b> · ∞ ботов и каналов\n🔑 <i>Администратор платформы</i>"
        elif expires_at:
            now_utc = datetime.now(timezone.utc)
            if expires_at.tzinfo is None:
                from datetime import timezone as tz
                expires_utc = expires_at.replace(tzinfo=tz.utc)
            else:
                expires_utc = expires_at
            days_left = (expires_utc - now_utc).days
            expire_str = expires_utc.strftime("%d.%m.%Y")
            if days_left <= 3:
                days_badge = f"⚠️ <b>Осталось {days_left} дн.</b> — продлите до {expire_str}"
            elif days_left <= 14:
                days_badge = f"⏳ Осталось <b>{days_left} дн.</b> (до {expire_str})"
            else:
                days_badge = f"✅ Активен до <b>{expire_str}</b> ({days_left} дн.)"
            plan_info = f"Текущий план: <b>{emoji} ПЛАТНЫЙ</b> · ∞ ботов и каналов\n{days_badge}"
        else:
            plan_info = f"Текущий план: <b>{emoji} ПЛАТНЫЙ</b> · ∞ ботов и каналов"
        if not sub_utils.is_platform_admin(user_id):
            plan_info += "\n" + await _fleet_line(pool, user_id)

    price_paid = PLAN_PRICES_USD["paid"]
    promo_disc = promo_disc or 0
    promo_banner = ""
    if promo_disc and promo_until:
        price_3m = round(price_paid * 3 * (1 - promo_disc / 100), 2)
        promo_banner = (
            f"\n🔥 <b>АКЦИЯ −{promo_disc}% на 3, 6, 12 мес.</b>\n"
            f"<i>3 мес. всего за ${price_3m} · Действует до {promo_until}</i>\n"
        )

    # Активность: показываем только операции (не число подписок)
    social_lines = []
    if today_ops > 5:
        social_lines.append(f"⚡ {today_ops} операций выполнено сегодня")
    elif weekly_ops > 20:
        wops = f"{num_ru(weekly_ops)}".replace(",", " ")
        social_lines.append(f"⚡ {wops} операций за 7 дней")
    social_block = ("\n<i>" + " · ".join(social_lines) + "</i>\n") if social_lines else "\n"

    if promo_disc:
        period_hint = f"🔥 Акция −{promo_disc}% · 1 мес — скидки нет"
    else:
        period_hint = f"💰 Оплата на 12 мес — скидка {PERIOD_DISCOUNTS.get(12, 0)}%"

    from services import tiers
    min_price = min(tiers.price_usd(t) for t in tiers.TIERS)
    tier_lines = "\n".join(
        f"{tiers.emoji(t)} {tiers.name(t)} — ${tiers.price_usd(t)}/мес · {tiers.cap_label(t)}"
        for t in tiers.TIERS)
    quota_line = (f"\n+ {quota} платных операций в месяц (рассылка, инвайт, парсер…)"
                  if quota else "")
    text = (
        f"💳 <b>Подписка Infragram</b>\n\n"
        f"{plan_info}\n"
        f"{social_block}"
        f"{promo_banner}"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🆓 <b>БЕСПЛАТНО</b> — навсегда\n"
        f"<i>До 5 ботов · До 5 каналов\n"
        f"Описание, приветствие, базовая рассылка"
        f"{quota_line}</i>\n\n"
        f"💎 <b>ПОДПИСКА</b> — от ${min_price}/мес, три тарифа по размеру флота\n"
        f"{tier_lines}\n"
        f"<i>Во всех: ∞ ботов и каналов · CRM · Воронки\n"
        f"Кампании в ЛС · ИИ-ассистент · Рассылки по сети\n"
        f"Парсер · Фабрики · Аналитика · Массовые жалобы · и всё остальное</i>\n\n"
        f"<i>{period_hint}</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"<i>Оплата: {pay_status}</i>"
    )
    kb = InlineKeyboardBuilder()
    prefix = "✅ " if is_paid else ""
    kb.button(
        text=f"{prefix}💎 Выбрать тариф — от ${min_price}/мес",
        callback_data=SubCb(action="choose_plan", plan="paid"),
    )
    kb.button(
        text="❓ Что входит в подписку",
        callback_data=SubCb(action="plan_features", plan="paid"),
    )
    if spm.on("XTR") or await active_stars_subscription(pool, user_id):
        kb.button(text="🔁 Автопродление Stars", callback_data=SubCb(action="stars_cancel"))
    if sub_utils.is_platform_admin(user_id):
        kb.button(
            text="⚙️ Настройка оплаты", callback_data=SubCb(action="payment_settings")
        )
        kb.button(text="◀️ Настройки", callback_data=BmCb(action="settings"))
    else:
        kb.button(text="◀️ Настройки", callback_data=BmCb(action="settings"))
    kb.adjust(1)
    return text, kb.as_markup()


@router.message(Command("subscription"))
async def cmd_subscription(message: Message, pool: asyncpg.Pool) -> None:
    disc, until = await _get_promo(pool)
    text, markup = await _build_menu_text_and_kb(pool, message.from_user.id, disc, until)
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(SubCb.filter(F.action == "menu"))
async def cb_sub_menu(
    callback: CallbackQuery, pool: asyncpg.Pool, state: FSMContext
) -> None:
    await safe_answer(callback)
    await state.clear()
    try:
        disc, until = await _get_promo(pool)
        text, markup = await _build_menu_text_and_kb(pool, callback.from_user.id, disc, until)
    except Exception as e:
        log.exception("cb_sub_menu: build failed user=%d", callback.from_user.id)
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=BmCb(action="settings"))
        try:
            await callback.message.edit_text(
                "⚠️ Не удалось загрузить страницу подписки. Попробуйте ещё раз.",
                parse_mode="HTML",
                reply_markup=kb.as_markup(),
            )
        except Exception as e:
            log.warning('handler error in cb_sub_menu: %s', e)
        return
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception as e:
        err = str(e).lower()
        if "message is not modified" in err:
            return
        if "message to edit not found" in err or "message can't be edited" in err:
            try:
                await callback.bot.send_message(
                    callback.from_user.id, text, parse_mode="HTML", reply_markup=markup
                )
            except Exception:
                log_exc_swallow(log, "cb_sub_menu: send fallback failed")
        else:
            log.warning("cb_sub_menu: edit_text error: %s", e)
            try:
                await callback.bot.send_message(
                    callback.from_user.id, text, parse_mode="HTML", reply_markup=markup
                )
            except Exception:
                log_exc_swallow(log, "cb_sub_menu: fallback send failed")


# ── plan features ────────────────────────────────────────────────────────────


_PLAN_HIGHLIGHTS: dict[str, str] = {
    "paid": (
        "Полный доступ ко всем функциям Infragram: "
        "неограниченное число ботов и каналов, CRM, воронки, фабрики каналов и групп, "
        "парсер аудитории, ИИ-ассистент, Кампании в ЛС, Гео-сеть, "
        "поведенческая аналитика, роутинг «Роя» и многое другое."
    ),
}

_PLAN_ANNUAL_SAVINGS: dict[str, str] = {
    "paid": f"При оплате на год: скидка {PERIOD_DISCOUNTS.get(12, 0)}%",
}


@router.callback_query(SubCb.filter(F.action == "plan_features"))
async def cb_plan_features(
    callback: CallbackQuery, callback_data: SubCb, pool: asyncpg.Pool
) -> None:
    plan = sub_utils.coerce_plan(callback_data.plan or "paid")
    # Redirect old plan names to paid features
    if plan not in ("free", "paid"):
        plan = "paid"
    features = PLAN_DETAILED_FEATURES.get(plan)
    if not features:
        plan = "paid"
        features = PLAN_DETAILED_FEATURES.get("paid", [])
    await safe_answer(callback)
    em = sub_utils.PLAN_EMOJIS.get(plan, "💎")
    from services import tiers
    price = min(tiers.price_usd(t) for t in tiers.TIERS)
    bot_limit = sub_utils.BOT_LIMITS.get(plan, tariffs.UNLIMITED)
    limit_label = tariffs.format_limit(bot_limit)
    features_text = "\n".join(f"  {f}" for f in features)
    highlight = _PLAN_HIGHLIGHTS.get(plan, "")
    savings = _PLAN_ANNUAL_SAVINGS.get(plan, "")

    current_plan = await sub_utils.get_plan(pool, callback.from_user.id)
    is_current = current_plan == plan
    status_line = "✅ <i>Это ваш текущий план</i>\n\n" if is_current else ""

    kb = InlineKeyboardBuilder()
    if plan == "paid" and not is_current:
        kb.button(
            text=f"💳 Выбрать тариф — от ${price}/мес",
            callback_data=SubCb(action="choose_plan", plan=plan),
        )
    kb.button(text="◀️ Назад к подписке", callback_data=SubCb(action="menu"))
    kb.adjust(1)

    if plan == "paid":
        header = (f"💎 <b>ПОДПИСКА</b> — от ${price}/мес · ∞ ботов и каналов\n"
                  + "\n".join(f"{tiers.emoji(t)} {tiers.name(t)} — ${tiers.price_usd(t)}/мес · "
                              f"{tiers.cap_label(t)}" for t in tiers.TIERS))
    else:
        header = f"🆓 <b>БЕСПЛАТНЫЙ план</b> · до {limit_label} ботов"

    await callback.message.edit_text(
        f"{header}\n\n"
        f"{status_line}"
        f"<i>{highlight}</i>\n\n"
        f"<b>Что входит:</b>\n\n{features_text}\n\n"
        f"<i>💰 {savings}</i>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


# ── choose plan / period ─────────────────────────────────────────────────────


@router.callback_query(SubCb.filter(F.action == "choose_plan"))
async def cb_choose_plan(callback: CallbackQuery, callback_data: SubCb, pool: asyncpg.Pool) -> None:
    from services import tiers

    plan = sub_utils.coerce_plan(callback_data.plan or "paid")
    if plan not in PLAN_PRICES_USD:
        plan = "paid"
    await safe_answer(callback)
    tier = tiers.coerce_tier(callback_data.tier)
    if tier is None:
        text, markup = await _tier_picker(pool, callback.from_user.id,
                                          valid_period(callback_data.months)
                                          if callback_data.months > 1 else None)
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
        return
    base = tiers.price_usd(tier)
    em = tiers.emoji(tier)
    promo, promo_until = await _get_promo(pool)
    kb = InlineKeyboardBuilder()
    for months in ALLOWED_PERIODS:
        std_disc = PERIOD_DISCOUNTS.get(months, 0)
        cb = SubCb(action="choose_period", plan=plan, months=months, tier=tier)
        if promo and months > 1:
            total = round(base * months * (1 - promo / 100), 2)
            kb.button(text=f"🔥 {months} мес. — ${total} (-{promo}%)", callback_data=cb)
        else:
            total = round(base * months * (1 - std_disc / 100), 2)
            disc_txt = f" (-{std_disc}%)" if std_disc else ""
            kb.button(text=f"{months} мес. — ${total}{disc_txt}", callback_data=cb)
    kb.button(text="◀️ Другой тариф", callback_data=SubCb(action="choose_plan", plan=plan))
    kb.adjust(1)
    head = (f"💳 {em} <b>Тариф «{tiers.name(tier)}»</b> — {tiers.cap_label(tier)}\n"
            f"Базовая цена: <b>${base}/мес</b>\n\n")
    if promo:
        header = head + (
            f"🔥 <b>АКЦИЯ −{promo}%</b> на 3, 6, 12 мес. — до {promo_until}\n"
            f"<i>Чем дольше — тем выгоднее (1 мес — без акции)</i>"
        )
    else:
        header = head + "📅 Выберите период (чем дольше — тем дешевле):"
    await callback.message.edit_text(header, parse_mode="HTML", reply_markup=kb.as_markup())


async def _fleet_line(pool: asyncpg.Pool, user_id: int) -> str:
    """«Тариф Старт · аккаунтов 7 из 10» — для экрана подписки."""
    from services import tiers

    try:
        _, tier = await tiers.active_tier(pool, user_id)
    except Exception:
        tier = None
    fleet = await _fleet_size(pool, user_id)
    if tier is None:
        return f"Аккаунтов: <b>{fleet}</b> · без лимита"
    cap = tiers.account_cap(tier)
    used = f"{fleet} из {cap}" if cap < tariffs.UNLIMITED else f"{fleet}, без лимита"
    warn = " — лимит исчерпан, новые не добавятся" if fleet >= cap else ""
    return f"Тариф <b>«{tiers.name(tier)}»</b> · аккаунтов <b>{used}</b>{warn}"


async def _fleet_size(pool: asyncpg.Pool, user_id: int) -> int:
    try:
        return int(await pool.fetchval(
            "SELECT count(*) FROM tg_accounts WHERE owner_id=$1", user_id) or 0)
    except Exception:
        log.warning("subscription: размер флота не прочитан user=%s", user_id, exc_info=True)
        return 0


async def _tier_picker(pool: asyncpg.Pool, user_id: int, months: int | None = None):
    """Экран выбора тарифа: три тарифа, подходящий под флот отмечен.

    `months` — срок, уже выбранный в мини-аппе: кнопка тарифа ведёт сразу к
    способу оплаты этого срока.
    """
    from services import tiers

    fleet = await _fleet_size(pool, user_id)
    fit = tiers.for_fleet(fleet)
    lines = ["💳 <b>Выберите тариф</b>\n",
             "Возможности у всех тарифов одинаковые — различается размер флота.\n"]
    kb = InlineKeyboardBuilder()
    for t in tiers.TIERS:
        mark = " ⭐" if t == fit else ""
        lines.append(f"{tiers.emoji(t)} <b>{tiers.name(t)}</b> — ${tiers.price_usd(t)}/мес · "
                     f"{tiers.cap_label(t)}{mark}")
        if months:
            cb = SubCb(action="choose_period", plan="paid", months=months, tier=t)
        else:
            cb = SubCb(action="choose_plan", plan="paid", tier=t)
        kb.button(text=f"{tiers.emoji(t)} {tiers.name(t)} — ${tiers.price_usd(t)}/мес{mark}",
                  callback_data=cb)
    if fleet:
        lines.append(f"\n⭐ — подходит под ваш флот: сейчас аккаунтов <b>{fleet}</b>.")
    lines.append("\n<i>Перейти на другой тариф можно при следующей оплате.</i>")
    kb.button(text="◀️ Назад", callback_data=SubCb(action="menu"))
    kb.adjust(1)
    return "\n".join(lines), kb.as_markup()


async def _reject_bad_period(callback: CallbackQuery) -> None:
    """Срок не из списка — кнопка подделана или устарела. Счёт не создаём."""
    log.warning(
        "subscription: отклонён недопустимый срок user=%s data=%r",
        callback.from_user.id, callback.data,
    )
    await callback.answer(
        "Такого срока подписки нет. Откройте /subscription и выберите срок заново.",
        show_alert=True,
    )


@router.callback_query(SubCb.filter(F.action == "choose_period"))
async def cb_choose_period(
    callback: CallbackQuery, callback_data: SubCb, pool: asyncpg.Pool,
    http: aiohttp.ClientSession | None = None,
) -> None:
    from services import tiers

    plan = sub_utils.coerce_plan(callback_data.plan or "paid")
    if plan not in PLAN_PRICES_USD:
        plan = "paid"
    months = valid_period(callback_data.months)
    if months is None:
        await _reject_bad_period(callback)
        return
    tier = tiers.coerce_tier(callback_data.tier)
    if tier is None:
        # Срок пришёл без тарифа (диплинк мини-аппа, старая кнопка) — сначала тариф.
        await safe_answer(callback)
        text, markup = await _tier_picker(pool, callback.from_user.id, months)
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
        return
    em = tiers.emoji(tier)
    what = f"«{tiers.name(tier)}»"
    ton = _ton_wallet() if spm.on("TON") else ""
    tron = _tron_wallet() if spm.on("USDT_TRC20") else ""
    promo, _ = await _get_promo(pool)
    await safe_answer(callback)
    # Без курса TON не предлагаем: цена в TON по устаревшей цифре — это
    # переплата покупателя или недобор платформы.
    rate = await _live_ton_rate(http) if ton else None
    if ton and not rate:
        log.warning("subscription: кошелёк TON задан, но курса нет — TON скрыт")
        ton = ""
    stars_on = spm.on(STARS_CURRENCY) and _stars_per_usd() > 0
    card = card_config() if spm.on(CARD) else None

    if not ton and not tron and not stars_on and not card:
        # No wallets configured
        usd, _ = _calc(plan, months, "USDT_TRC20", promo, tier=tier)
        kb = InlineKeyboardBuilder()
        if sub_utils.is_platform_admin(callback.from_user.id):
            kb.button(
                text="🎁 Активировать себе (админ)",
                callback_data=SubCb(action="admin_grant", plan=plan, months=months, tier=tier),
            )
            kb.button(
                text="⚙️ Настроить кошельки",
                callback_data=SubCb(action="payment_settings"),
            )
        else:
            kb.button(
                text="📩 Запросить подписку",
                callback_data=SubCb(action="request_sub", plan=plan, months=months, tier=tier),
            )
        kb.button(text="◀️ Назад", callback_data=SubCb(action="choose_plan", plan=plan, tier=tier))
        kb.adjust(1)
        await callback.message.edit_text(
            f"💳 <b>{em} {what} × {months} мес.</b> — <b>${usd}</b>\n\n"
            f"⚠️ Автоматическая оплата не настроена.\n\n"
            f"Нажмите <b>«📩 Запросить подписку»</b> — администратор активирует вручную после оплаты.",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )
        return

    # Wallets configured — show currency selection
    kb = InlineKeyboardBuilder()
    if ton:
        usd_ton, crypto_ton = _calc(plan, months, "TON", promo, rate, tier)
        kb.button(
            text=f"💎 TON — {crypto_ton:.2f} TON (≈${usd_ton})",
            callback_data=SubCb(action="pay", plan=plan, months=months, currency="TON", tier=tier),
        )
    if tron:
        usd_usdt, _ = _calc(plan, months, "USDT_TRC20", promo, tier=tier)
        kb.button(
            text=f"💵 USDT TRC-20 — {usd_usdt:.2f} USDT",
            callback_data=SubCb(
                action="pay", plan=plan, months=months, currency="USDT_TRC20",
                tier=tier,
            ),
        )
    if card:
        usd_card, _ = _calc(plan, months, "USDT_TRC20", promo, tier=tier)
        kb.button(
            text=f"💳 Картой — {card_amount(usd_card, card[2]) // 100} {card[1]}",
            callback_data=SubCb(action="pay", plan=plan, months=months, currency=CARD,
                                tier=tier),
        )
    if stars_on and months == 1:
        usd_sub, _ = _calc(plan, 1, STARS_CURRENCY, 0, tier=tier)
        kb.button(
            text=f"🔁 Stars с автопродлением — {stars_amount(usd_sub)} ⭐/мес",
            callback_data=SubCb(action="pay", plan=plan, months=1, currency=STARS_SUB,
                                tier=tier),
        )
    if stars_on:
        usd_xtr, _ = _calc(plan, months, STARS_CURRENCY, promo, tier=tier)
        kb.button(
            text=f"⭐ Telegram Stars — {stars_amount(usd_xtr)} ⭐",
            callback_data=SubCb(
                action="pay", plan=plan, months=months, currency=STARS_CURRENCY,
                tier=tier,
            ),
        )
    kb.button(text="◀️ Назад", callback_data=SubCb(action="choose_plan", plan=plan, tier=tier))
    kb.adjust(1)
    usd_show, _ = _calc(plan, months, "USDT_TRC20", promo, tier=tier)
    promo_line = f"\n🔥 <i>Включена скидка −{promo}%</i>" if promo and months > 1 else ""
    await callback.message.edit_text(
        f"💳 <b>{em} {what} × {months} мес.</b>{promo_line}\n\n"
        f"Итого: <b>${usd_show}</b>\n\nВыберите способ оплаты:",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


# ── payment ──────────────────────────────────────────────────────────────────


@router.callback_query(SubCb.filter(F.action == "pay"))
async def cb_pay(
    callback: CallbackQuery, callback_data: SubCb, pool: asyncpg.Pool,
    http: aiohttp.ClientSession | None = None,
) -> None:
    plan = sub_utils.coerce_plan(callback_data.plan or "paid")
    if plan not in PLAN_PRICES_USD:
        plan = "paid"
    months = valid_period(callback_data.months)
    if months is None:
        await _reject_bad_period(callback)
        return
    currency = callback_data.currency or ""
    if spm.switched_off(currency):
        await callback.answer(spm.refused_text(), show_alert=True)
        return
    if currency == CARD:
        from services import tiers as _t
        await _pay_card(callback, pool, plan, months,
                        _t.coerce_tier(callback_data.tier) or _t.DEFAULT_TIER)
        return
    if currency == STARS_SUB:
        from services import tiers as _t
        await _pay_stars_sub(callback, pool, plan,
                             _t.coerce_tier(callback_data.tier) or _t.DEFAULT_TIER)
        return
    if currency not in ALLOWED_CURRENCIES:
        await callback.answer("Этот способ оплаты не поддерживается.", show_alert=True)
        return
    from services import tiers

    # Кнопка без тарифа — из сообщения, отправленного до тарифов: прежняя
    # цена 29 $ — это «Про».
    tier = tiers.coerce_tier(callback_data.tier) or tiers.DEFAULT_TIER
    if currency == STARS_CURRENCY:
        await _pay_stars(callback, pool, plan, months, tier)
        return
    wallet = _ton_wallet() if currency == "TON" else _tron_wallet()
    if not wallet:
        await callback.answer(
            "Кошелёк не настроен. Обратитесь к администратору.", show_alert=True
        )
        return
    await safe_answer(callback)

    promo, _ = await _get_promo(pool)
    # Курс фиксируется в счёте здесь: amount_crypto ниже — по нему.
    rate = await _live_ton_rate(http) if currency == "TON" else None
    if currency == "TON" and not rate:
        await callback.message.edit_text(
            "⏳ <b>Курс TON сейчас недоступен.</b>\n\n"
            "Счёт в TON не выставлен, чтобы не ошибиться с суммой. "
            "Попробуйте через несколько минут или оплатите в USDT.",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return
    try:
        usd, crypto = _calc(plan, months, currency, promo, rate, tier)
    except ValueError:
        log.error("cb_pay: нулевая или неверная цена plan=%s months=%s promo=%s",
                  plan, months, promo)
        await callback.message.edit_text(
            "❌ <b>Не удалось рассчитать цену.</b>\n\nОбратитесь в поддержку.",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return

    ref = _gen_ref()
    for _ in range(5):
        try:
            existing = await pool.fetchrow(
                "SELECT id FROM payments WHERE reference=$1", ref
            )
        except Exception:
            log.warning("cb_pay: DB error checking reference uniqueness", exc_info=True)
            existing = None
        if not existing:
            break
        ref = _gen_ref()

    from services import usdt_invoice

    try:
        if currency == "USDT_TRC20":
            # Сумма уникальна среди открытых счетов: перевод TRC-20 без
            # комментария привязывается к счёту только ею.
            crypto = await usdt_invoice.create_payment(
                pool,
                user_id=callback.from_user.id,
                plan=plan,
                period_months=months,
                base_usdt=crypto,
                amount_usd=usd,
                wallet=wallet,
                reference=ref,
                tier=tier,
            )
        else:
            await pool.execute(
                """INSERT INTO payments (user_id, plan, period_months, currency, amount_crypto, amount_usd,
                                          wallet_address, reference, expires_at, tier)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,
                           now() + make_interval(mins => $10), $9)""",
                callback.from_user.id,
                plan,
                months,
                currency,
                crypto,
                usd,
                wallet,
                ref,
                tier,
                TON_QUOTE_MINUTES,
            )
    except usdt_invoice.NoFreeAmountError as exc:
        await callback.message.edit_text(
            f"⏳ <b>Счёт не создан.</b>\n\n{owner_error(exc)}",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return
    except Exception:
        log_exc_swallow(log, "cb_pay: failed to insert payment record")
        await callback.message.edit_text(
            "❌ <b>Ошибка создания платежа.</b>\n\nПожалуйста, попробуйте позже или обратитесь в поддержку.",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return

    if currency == "TON":
        crypto_str = f"{crypto:.2f} TON"
        note = (
            f"⚠️ <b>Укажите комментарий к переводу (обязательно):</b>\n"
            f"<code>{ref}</code>\n\n"
            "Без комментария подписка не активируется автоматически.\n\n"
            f"Сумма в TON посчитана по курсу сейчас и действует "
            f"<b>{TON_QUOTE_MINUTES} минут</b>. Не успели — выставьте новый счёт."
        )
    else:
        crypto_str = f"{crypto:.2f} USDT"
        note = (
            f"Переведите ровно <b>{crypto:.2f} USDT</b> — до цента.\n"
            "По этой сумме мы узнаём ваш перевод: она закреплена только за этим "
            "счётом. Другая сумма автоматически не подтвердится.\n"
            "Сеть: <b>TRC-20 (TRON)</b>. Другие сети не принимаются."
        )

    kb = InlineKeyboardBuilder()
    kb.button(text="🔄 Проверить статус", callback_data=SubCb(action="check_status"))
    kb.button(text="◀️ Назад к планам", callback_data=SubCb(action="menu"))
    kb.adjust(1)

    await callback.message.edit_text(
        f"💳 <b>Оплата: тариф «{tiers.name(tier)}» на {months} мес.</b>\n\n"
        f"Сумма: <b>{crypto_str}</b> (≈ ${usd})\n"
        f"Кошелёк: <code>{wallet}</code>\n\n"
        f"{note}\n\n"
        f"⏱ Ожидание подтверждения: до 24 часов\n"
        f"Подписка активируется автоматически.\n\n"
        f"<i>ID платежа: {ref}</i>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


async def _unique_ref(pool: asyncpg.Pool) -> str:
    ref = _gen_ref()
    for _ in range(5):
        try:
            existing = await pool.fetchrow(
                "SELECT id FROM payments WHERE reference=$1", ref
            )
        except Exception:
            log.warning("subscription: DB error checking reference uniqueness", exc_info=True)
            existing = None
        if not existing:
            break
        ref = _gen_ref()
    return ref


async def _pay_stars(
    callback: CallbackQuery, pool: asyncpg.Pool, plan: str, months: int,
    tier: str | None = None,
) -> None:
    """Счёт подписки в Telegram Stars: строка payments + инвойс в чат.

    Сумма в звёздах фиксируется в payments.amount_crypto при выставлении, и
    pre_checkout сверяет с ней total_amount: сменил админ курс звезды после
    выставления — старый счёт всё равно оплачивается по своей цене.
    """
    per_usd = _stars_per_usd()
    if per_usd <= 0:
        await callback.answer("Оплата звёздами сейчас выключена.", show_alert=True)
        return
    await safe_answer(callback)
    promo, _ = await _get_promo(pool)
    try:
        usd, _ = _calc(plan, months, STARS_CURRENCY, promo, tier=tier)
    except ValueError:
        log.error("_pay_stars: нулевая или неверная цена plan=%s months=%s", plan, months)
        await callback.message.edit_text(
            "❌ <b>Не удалось рассчитать цену.</b>\n\nОбратитесь в поддержку.",
            parse_mode="HTML", reply_markup=terminal_kb(),
        )
        return
    stars = stars_amount(usd, per_usd)
    uid = callback.from_user.id
    ref = await _unique_ref(pool)
    try:
        await pool.execute(
            """INSERT INTO payments (user_id, plan, period_months, currency, amount_crypto,
                                      amount_usd, wallet_address, reference, expires_at, tier)
               VALUES ($1,$2,$3,$4,$5,$6,'telegram_stars',$7, now() + INTERVAL '24 hours', $8)""",
            uid, plan, months, STARS_CURRENCY, stars, usd, ref, tier,
        )
    except Exception:
        log_exc_swallow(log, "_pay_stars: failed to insert payment record")
        await callback.message.edit_text(
            "❌ <b>Ошибка создания платежа.</b>\n\nПопробуйте позже или обратитесь в поддержку.",
            parse_mode="HTML", reply_markup=terminal_kb(),
        )
        return
    from services import tiers

    title = f"Infragram «{tiers.name(tier)}» на {months} мес."
    try:
        await callback.message.answer_invoice(
            title=title,
            description=(
                f"Все функции, {tiers.cap_label(tier)}: CRM, воронки, рассылки, "
                "парсер и операции с аккаунтами. Подписка включится сразу после оплаты."
            ),
            payload=f"{uid}:{plan}:{months}:{ref}",
            currency=STARS_CURRENCY,
            prices=[LabeledPrice(label=title, amount=stars)],
        )
    except Exception:
        log_exc_swallow(log, "_pay_stars: send invoice failed")
        await pool.execute(
            "UPDATE payments SET status='failed' WHERE reference=$1 AND status='pending'", ref
        )
        await callback.message.edit_text(
            "❌ <b>Не удалось выставить счёт в Stars.</b>\n\nПопробуйте позже или выберите другой способ.",
            parse_mode="HTML", reply_markup=terminal_kb(),
        )
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад к планам", callback_data=SubCb(action="menu"))
    await callback.message.edit_text(
        f"⭐ <b>Счёт выставлен: {stars} ⭐</b> (≈ ${usd})\n\n"
        "Нажмите «Оплатить» в сообщении со счётом ниже. Подписка включится "
        "сразу после оплаты.\n\n"
        f"<i>ID платежа: {ref}</i>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


async def _pay_stars_sub(callback: CallbackQuery, pool: asyncpg.Pool, plan: str,
                         tier: str) -> None:
    """Подписка звёздами с автопродлением раз в 30 дней.

    Telegram выставляет такие счета только ссылкой (createInvoiceLink с
    subscription_period). Первый платёж подтверждается как обычный счёт Stars,
    каждое следующее списание приходит successful_payment с is_recurring —
    его ведёт renew_stars_subscription. Отключить — кнопка на экране подписки.
    """
    from services import tiers

    per_usd = _stars_per_usd()
    if per_usd <= 0:
        await callback.answer("Оплата звёздами сейчас выключена.", show_alert=True)
        return
    await safe_answer(callback)
    try:
        usd, _ = _calc(plan, 1, STARS_CURRENCY, 0, tier=tier)
    except ValueError:
        log.error("_pay_stars_sub: неверная цена plan=%s tier=%s", plan, tier)
        await callback.message.edit_text(
            "❌ <b>Не удалось рассчитать цену.</b>\n\nОбратитесь в поддержку.",
            parse_mode="HTML", reply_markup=terminal_kb())
        return
    stars = stars_amount(usd, per_usd)
    uid = callback.from_user.id
    ref = await _unique_ref(pool)
    title = f"Infragram «{tiers.name(tier)}» — каждый месяц"
    try:
        await pool.execute(
            """INSERT INTO payments (user_id, plan, period_months, currency, amount_crypto,
                                      amount_usd, wallet_address, reference, expires_at, tier)
               VALUES ($1,$2,1,$3,$4,$5,$6,$7, now() + INTERVAL '24 hours', $8)""",
            uid, plan, STARS_CURRENCY, stars, usd, STARS_SUB_WALLET, ref, tier,
        )
        link = await callback.bot.create_invoice_link(
            title=title,
            description=(f"Все функции, {tiers.cap_label(tier)}. Звёзды списываются раз "
                         "в 30 дней, отключить можно в любой момент в /subscription."),
            payload=f"{uid}:{plan}:1:{ref}",
            currency=STARS_CURRENCY,
            prices=[LabeledPrice(label=title, amount=stars)],
            subscription_period=STARS_SUB_PERIOD_S,
        )
    except Exception:
        log_exc_swallow(log, "_pay_stars_sub: счёт не выставлен")
        await pool.execute(
            "UPDATE payments SET status='failed' WHERE reference=$1 AND status='pending'", ref)
        await callback.message.edit_text(
            "❌ <b>Не удалось выставить подписку в Stars.</b>\n\n"
            "Попробуйте позже или оплатите срок разово.",
            parse_mode="HTML", reply_markup=terminal_kb())
        return
    kb = InlineKeyboardBuilder()
    kb.button(text=f"⭐ Оформить — {stars} ⭐/мес", url=link)
    kb.button(text="◀️ Назад к планам", callback_data=SubCb(action="menu"))
    kb.adjust(1)
    await callback.message.edit_text(
        f"🔁 <b>Подписка «{tiers.name(tier)}» с автопродлением</b>\n\n"
        f"{stars} ⭐ в месяц (≈ ${usd}). Telegram сам списывает звёзды раз в 30 дней, "
        "подписка продлевается без новых счетов. Отключить автопродление можно в "
        "любой момент на экране /subscription.\n\n"
        f"<i>ID платежа: {ref}</i>",
        parse_mode="HTML", reply_markup=kb.as_markup())


async def renew_stars_subscription(pool: asyncpg.Pool, user_id: int, payload: str,
                                   charge_id: str, total_amount: int):
    """Очередное автосписание подписки Stars → +1 месяц, одной транзакцией.

    Возвращает (expires_at, доля рефереру) или None — платёж уже учтён
    (повторная доставка) или исходной подписки нет. Каждое продление — своя
    строка payments (recurring_of = reference первого платежа, tx_hash = id
    списания): история оплат честная, а повтор отсекается по tx_hash.
    """
    from services import billing, referral_commission

    parsed = parse_stars_payload(payload)
    if not parsed or parsed[0] != user_id or not charge_id:
        return None
    origin_ref = parsed[3]
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", charge_id)
            if await conn.fetchval("SELECT 1 FROM payments WHERE tx_hash=$1", charge_id):
                return None
            origin = await conn.fetchrow(
                """SELECT plan, amount_usd, tier FROM payments
                    WHERE reference=$1 AND user_id=$2 AND currency=$3
                      AND wallet_address=$4 AND status='confirmed'""",
                origin_ref, user_id, STARS_CURRENCY, STARS_SUB_WALLET)
            if not origin:
                log.error("stars: продление без исходной подписки ref=%s user=%s",
                          origin_ref, user_id)
                return None
            ref = _gen_ref()
            await conn.execute(
                """INSERT INTO payments (user_id, plan, period_months, currency, amount_crypto,
                                          amount_usd, wallet_address, reference, expires_at,
                                          tier, status, tx_hash, confirmed_at, recurring_of)
                   VALUES ($1,$2,1,$3,$4,$5,$6,$7, now(), $8, 'confirmed', $9, now(), $10)""",
                user_id, origin["plan"], STARS_CURRENCY, int(total_amount),
                origin["amount_usd"], STARS_SUB_WALLET, ref, origin["tier"], charge_id,
                origin_ref)
            expires = await billing.activate_subscription(
                conn, user_id, origin["plan"], 1, origin["tier"])
            credited = await referral_commission.credit_in_tx(conn, user_id, ref, 1)
    return expires, credited


async def active_stars_subscription(pool: asyncpg.Pool, user_id: int):
    """Действующая подписка Stars с автопродлением: строка первого платежа или None."""
    try:
        return await pool.fetchrow(
            """SELECT reference, tx_hash, tier FROM payments
                WHERE user_id=$1 AND currency=$2 AND wallet_address=$3
                  AND status='confirmed' AND recurring_of IS NULL
                  AND recurring_canceled_at IS NULL AND tx_hash IS NOT NULL
                ORDER BY confirmed_at DESC LIMIT 1""",
            user_id, STARS_CURRENCY, STARS_SUB_WALLET)
    except Exception:
        log.warning("stars: подписка не прочитана user=%s", user_id, exc_info=True)
        return None


_ACTIVE_STARS_ORIGIN = """
    user_id=$1 AND currency=$2 AND wallet_address=$3
    AND status='confirmed' AND recurring_of IS NULL
    AND recurring_canceled_at IS NULL AND NULLIF(btrim(tx_hash), '') IS NOT NULL
"""
_STARS_CONTRACT_PAGE = 8


def _stars_owner_dm(callback: CallbackQuery) -> int | None:
    actor = callback.from_user
    message = callback.message
    if (actor.id > 0 and not actor.is_bot and isinstance(message, Message)
            and message.chat.type == "private" and message.chat.id == actor.id
            and not message.business_connection_id):
        return actor.id
    return None


async def _show_stars_contracts(callback: CallbackQuery, pool: asyncpg.Pool,
                                uid: int, before: int, notice: str = "") -> None:
    kb = InlineKeyboardBuilder()
    try:
        rows = await pool.fetch(
            f"""SELECT id, reference, confirmed_at, tx_hash FROM payments
                 WHERE {_ACTIVE_STARS_ORIGIN} AND ($4=0 OR id<$4)
                 ORDER BY id DESC LIMIT $5""",
            uid, STARS_CURRENCY, STARS_SUB_WALLET, before, _STARS_CONTRACT_PAGE + 1,
        )
    except Exception:
        log.warning("stars: список договоров недоступен user=%s", uid, exc_info=True)
        text = "⚠️ Не удалось проверить список подписок. Проверьте также «Мои звёзды» в Telegram."
        kb.button(text="↻ Повторить", callback_data=SubCb(action="stars_cancel"))
    else:
        text = ("Выберите, у какой подписки отключить автопродление. "
                "Это не отменяет оплаченный срок." if rows else
                "По данным Infragram, на этой странице нет подписок с автопродлением. "
                "Статус в Telegram можно проверить в разделе «Мои звёзды».")
        for row in rows[:_STARS_CONTRACT_PAGE]:
            date = row["confirmed_at"]
            when = f" · {date:%d.%m.%Y}" if date else ""
            kb.button(text=f"⏹ Отключить {row['reference'][:24]}{when}",
                      callback_data=SubCb(action="stars_cancel_id",
                                          plan=_stars_contract_token(row["id"], row["tx_hash"])))
        if len(rows) > _STARS_CONTRACT_PAGE:
            kb.button(text="Дальше →", callback_data=SubCb(
                action="stars_contract_page", plan=str(rows[_STARS_CONTRACT_PAGE - 1]["id"])))
        if before:
            kb.button(text="← В начало списка", callback_data=SubCb(action="stars_cancel"))
    kb.button(text="◀️ К подписке", callback_data=SubCb(action="menu"))
    kb.adjust(1)
    await callback.message.edit_text(f"{notice}\n\n{text}" if notice else text,
                                     reply_markup=kb.as_markup())


def _stars_contract_id(value: str | None) -> int | None:
    if not value or not re.fullmatch(r"[1-9][0-9]{0,9}", value):
        return None
    cid = int(value)
    return cid if cid <= 2_147_483_647 else None


def _stars_contract_token(cid: int, charge: str) -> str:
    # IDs can be reused after restore. Include a domain-specific 96-bit
    # fingerprint of the original provider charge without exposing the charge.
    digest = hashlib.sha256(b"infragram:stars-cancel:" + charge.encode()).hexdigest()[:24]
    return f"{cid}.{digest}"


@router.callback_query(SubCb.filter(F.action == "stars_cancel"))
async def cb_stars_cancel(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    # Previously sent callbacks have no contract ID. They open a fresh list,
    # not an instruction to cancel whichever charge is newest today.
    uid = _stars_owner_dm(callback)
    if uid is None:
        await callback.answer("Откройте подписку в личном чате с ботом.", show_alert=True)
        return
    await safe_answer(callback)
    await _show_stars_contracts(callback, pool, uid, 0)


@router.callback_query(SubCb.filter(F.action == "stars_contract_page"))
async def cb_stars_contract_page(callback: CallbackQuery, callback_data: SubCb,
                                 pool: asyncpg.Pool) -> None:
    uid = _stars_owner_dm(callback)
    before = _stars_contract_id(callback_data.plan)
    if uid is None or before is None:
        await callback.answer("Откройте список подписок заново.", show_alert=True)
        return
    await safe_answer(callback)
    await _show_stars_contracts(callback, pool, uid, before)


@router.callback_query(SubCb.filter(F.action == "stars_cancel_id"))
async def cb_stars_cancel_id(callback: CallbackQuery, callback_data: SubCb,
                             pool: asyncpg.Pool) -> None:
    uid = _stars_owner_dm(callback)
    target = callback_data.plan or ""
    bare_id, separator, fingerprint = target.partition(".")
    cid = _stars_contract_id(bare_id)
    if uid is None or cid is None or not separator or not re.fullmatch(r"[0-9a-f]{24}", fingerprint):
        await callback.answer("Откройте список подписок заново.", show_alert=True)
        return
    await safe_answer(callback)
    try:
        async with pool.acquire(timeout=5) as conn:
            async with conn.transaction():
                # Concurrent taps on the same charge must not send another
                # cancellation after the first one's local acknowledgement.
                await conn.execute("SET LOCAL lock_timeout TO '7s'")
                args = (uid, STARS_CURRENCY, STARS_SUB_WALLET, cid)
                charge = await conn.fetchval(
                    f"SELECT tx_hash FROM payments WHERE {_ACTIVE_STARS_ORIGIN} AND id=$4 FOR UPDATE",
                    *args)
                if charge is None or target != _stars_contract_token(cid, charge):
                    notice = "Выбранная подписка больше не доступна для отключения."
                else:
                    acknowledged = await asyncio.wait_for(
                        callback.bot.edit_user_star_subscription(
                            user_id=uid, telegram_payment_charge_id=charge, is_canceled=True),
                        timeout=5,
                    )
                    if acknowledged is not True:
                        raise RuntimeError("Stars cancellation was not acknowledged")
                    saved = await conn.fetchval(
                        f"""UPDATE payments SET recurring_canceled_at=now()
                             WHERE {_ACTIVE_STARS_ORIGIN} AND id=$4 AND tx_hash=$5 RETURNING id""",
                        *args, charge,
                    )
                    if saved != cid:
                        raise RuntimeError("Stars cancellation acknowledgement was not recorded")
                    notice = "⏹ Автопродление по выбранной подписке отключено."
    except Exception as exc:
        # API/driver errors can include the raw charge in request diagnostics.
        log.warning("stars: отключение не подтверждено user=%s id=%s error=%s",
                    uid, cid, type(exc).__name__)
        notice = "⚠️ Не удалось подтвердить отключение. Проверьте статус в «Моих звёздах» Telegram."
    # Read after commit; absence in this local list is not a Telegram-wide
    # guarantee, and other contracts may be added concurrently.
    await _show_stars_contracts(callback, pool, uid, 0, notice)


async def _pay_card(callback: CallbackQuery, pool: asyncpg.Pool, plan: str, months: int,
                    tier: str) -> None:
    """Счёт подписки на оплату картой через провайдера Telegram Payments."""
    from services import tiers

    cfg = card_config()
    if not cfg:
        await callback.answer("Оплата картой сейчас выключена.", show_alert=True)
        return
    token, cur, per_usd = cfg
    await safe_answer(callback)
    promo, _ = await _get_promo(pool)
    try:
        usd, _ = _calc(plan, months, "USDT_TRC20", promo, tier=tier)
    except ValueError:
        log.error("_pay_card: неверная цена plan=%s months=%s", plan, months)
        await callback.message.edit_text(
            "❌ <b>Не удалось рассчитать цену.</b>\n\nОбратитесь в поддержку.",
            parse_mode="HTML", reply_markup=terminal_kb())
        return
    amount = card_amount(usd, per_usd)
    uid = callback.from_user.id
    ref = await _unique_ref(pool)
    title = f"Infragram «{tiers.name(tier)}» на {months} мес."
    try:
        await pool.execute(
            """INSERT INTO payments (user_id, plan, period_months, currency, amount_crypto,
                                      amount_usd, wallet_address, reference, expires_at, tier)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8, now() + INTERVAL '24 hours', $9)""",
            uid, plan, months, cur, amount, usd, CARD_WALLET, ref, tier,
        )
        await callback.message.answer_invoice(
            title=title,
            description=(f"Все функции, {tiers.cap_label(tier)}. Подписка включится "
                         "сразу после оплаты."),
            payload=f"{uid}:{plan}:{months}:{ref}",
            provider_token=token,
            currency=cur,
            prices=[LabeledPrice(label=title, amount=amount)],
        )
    except Exception:
        log_exc_swallow(log, "_pay_card: счёт не выставлен")
        await pool.execute(
            "UPDATE payments SET status='failed' WHERE reference=$1 AND status='pending'", ref)
        await callback.message.edit_text(
            "❌ <b>Не удалось выставить счёт на оплату картой.</b>\n\n"
            "Попробуйте позже или выберите другой способ.",
            parse_mode="HTML", reply_markup=terminal_kb())
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад к планам", callback_data=SubCb(action="menu"))
    await callback.message.edit_text(
        f"💳 <b>Счёт выставлен: {amount // 100} {cur}</b> (≈ ${usd})\n\n"
        "Нажмите «Оплатить» в сообщении со счётом ниже. Подписка включится "
        "сразу после оплаты.\n\n"
        f"<i>ID платежа: {ref}</i>",
        parse_mode="HTML", reply_markup=kb.as_markup())


async def _stars_invoice_row(pool: asyncpg.Pool, payload: str, user_id: int):
    """Строка payments для payload счёта Stars этого пользователя или None."""
    parsed = parse_stars_payload(payload)
    if not parsed:
        return None
    uid, _plan, _months, ref = parsed
    if uid != user_id:
        return None
    # Счёт звёздами или картой (провайдер Telegram Payments) — оба выставлены
    # ботом в чат; крипто-счета сюда не попадают.
    # Check the existing origin in the same snapshot as the candidate invoice.
    # This is not a reservation: two as-yet-unsettled invoices can still race.
    return await pool.fetchrow(
        """SELECT invoice.*,
                  (invoice.wallet_address=$4 AND invoice.currency=$5 AND EXISTS (
                    SELECT 1 FROM payments origin
                     WHERE origin.user_id=invoice.user_id AND origin.wallet_address=$4
                       AND origin.currency=$5 AND origin.status='confirmed'
                       AND origin.confirmed_at IS NOT NULL
                       AND origin.recurring_of IS NULL AND origin.recurring_canceled_at IS NULL
                       AND NULLIF(btrim(origin.tx_hash),'') IS NOT NULL
                  )) AS existing_stars_origin
             FROM payments invoice
            WHERE invoice.reference=$1 AND invoice.user_id=$2
              AND invoice.wallet_address = ANY($3::text[])""",
        ref, user_id, [_STARS_WALLET, STARS_SUB_WALLET, CARD_WALLET],
        STARS_SUB_WALLET, STARS_CURRENCY,
    )


def precheckout_verdict(row, total_amount: int, currency: str, now=None) -> str | None:
    """None — счёт можно оплатить, иначе причина отказа по-русски. ЧИСТАЯ."""
    from datetime import datetime, timezone
    if row is None:
        return "Счёт не найден. Откройте /subscription и выставьте новый."
    expected = (row.get("currency") if hasattr(row, "get") else None) or STARS_CURRENCY
    if currency != expected:
        return "Этот счёт оплачивается в другой валюте. Откройте /subscription."
    if row["status"] != "pending":
        return "Этот счёт уже закрыт. Откройте /subscription и выставьте новый."
    now = now or datetime.now(timezone.utc)
    exp = row["expires_at"]
    if exp is not None:
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < now:
            return "Срок счёта истёк. Откройте /subscription и выставьте новый."
    if int(total_amount) != int(row["amount_crypto"]):
        return "Сумма счёта изменилась. Откройте /subscription и выставьте новый."
    if hasattr(row, "get") and row.get("existing_stars_origin"):
        return ("По данным Infragram, у вас уже есть договор Stars без отметки об отключении. "
                "Проверьте её в Telegram: Настройки → «Мои звёзды». "
                "Если автопродление уже отключено, обратитесь в поддержку или оплатите разово.")
    return None


@router.pre_checkout_query(F.invoice_payload.regexp(_STARS_PAYLOAD_RE))
async def on_stars_pre_checkout(query: PreCheckoutQuery, pool: asyncpg.Pool) -> None:
    """Последняя проверка счёта перед списанием звёзд (Telegram ждёт ответ 10 с)."""
    try:
        row = await _stars_invoice_row(pool, query.invoice_payload, query.from_user.id)
        reason = precheckout_verdict(row, query.total_amount, query.currency)
    except Exception:
        log_exc_swallow(log, "on_stars_pre_checkout: проверка счёта упала")
        reason = "Не удалось проверить счёт. Попробуйте через минуту."
    if reason:
        await query.answer(ok=False, error_message=reason)
    else:
        await query.answer(ok=True)


async def confirm_stars_payment(
    pool: asyncpg.Pool, user_id: int, payload: str, charge_id: str, total_amount: int,
    currency: str = STARS_CURRENCY,
):
    """Подтвердить оплату Stars и включить подписку одной транзакцией.

    Возвращает (expires_at, доля рефереру) или None — платёж уже был учтён
    (повторная доставка апдейта) или счёт не найден. Звёзды к этому моменту уже
    списаны, поэтому истёкший за время оплаты счёт тоже засчитывается.
    """
    from services import billing

    parsed = parse_stars_payload(payload)
    if not parsed or parsed[0] != user_id or not charge_id:
        return None
    ref = parsed[3]
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """UPDATE payments
                      SET status='confirmed', tx_hash=$3, confirmed_at=now()
                    WHERE reference=$1 AND user_id=$2 AND currency=$4
                      AND status IN ('pending','expired')
                      AND confirmed_at IS NULL
                RETURNING plan, period_months, amount_crypto, tier""",
                ref, user_id, charge_id, currency or STARS_CURRENCY,
            )
            if not row:
                return None
            if int(total_amount) != int(row["amount_crypto"]):
                log.error(
                    "stars: сумма оплаты %s не совпала со счётом %s (ref=%s) — "
                    "подписка всё равно включается, звёзды уже списаны",
                    total_amount, row["amount_crypto"], ref,
                )
            expires = await billing.activate_subscription(
                conn, user_id, row["plan"], int(row["period_months"]), row["tier"]
            )
            from services import referral_commission

            credited = await referral_commission.credit_in_tx(
                conn, user_id, ref, int(row["period_months"]))
    return expires, credited


async def _after_stars_payment(pool, bot, user_id: int, credited) -> None:
    """Реферальная часть оплаты Stars — та же, что у крипто-оплаты.

    Доля с каждого платежа уже начислена в транзакции; здесь уведомление и
    одноразовые пороговые награды за первую оплату приглашённого.
    """
    from services import referral_commission

    await referral_commission.notify(bot, credited)
    try:
        from database import db as _db

        referrer_id = await _db.mark_referral_paid(pool, user_id)
        if referrer_id:
            await _db.check_and_grant_rewards(pool, referrer_id, bot)
    except Exception:
        log.warning("stars: реферальные награды не проверены user=%s", user_id,
                    exc_info=True)


@router.message(F.successful_payment.invoice_payload.regexp(_STARS_PAYLOAD_RE))
async def on_stars_paid(message: Message, pool: asyncpg.Pool) -> None:
    sp = message.successful_payment
    try:
        confirmed = None
        if not (sp.is_recurring and not sp.is_first_recurring):
            confirmed = await confirm_stars_payment(
                pool, message.from_user.id, sp.invoice_payload,
                sp.telegram_payment_charge_id, sp.total_amount, sp.currency,
            )
        if confirmed is None and sp.is_recurring:
            # Очередное автосписание подписки Stars: исходный счёт уже закрыт.
            confirmed = await renew_stars_subscription(
                pool, message.from_user.id, sp.invoice_payload,
                sp.telegram_payment_charge_id, sp.total_amount,
            )
    except Exception:
        log.exception(
            "on_stars_paid: подтверждение не записано user=%s charge=%s",
            message.from_user.id, sp.telegram_payment_charge_id,
        )
        await message.answer(
            "⚠️ Оплата получена, но подписку не удалось включить автоматически. "
            "Напишите в поддержку и укажите ID платежа "
            f"<code>{sp.telegram_payment_charge_id}</code> — подписку включат вручную.",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return
    if confirmed is None:
        # Повторная доставка того же платежа — подписка уже включена.
        return
    expires, credited = confirmed
    await _after_stars_payment(pool, message.bot, message.from_user.id, credited)
    await message.answer(
        "✅ <b>Оплата получена, подписка активна.</b>\n\n"
        f"Действует до <b>{expires.strftime('%d.%m.%Y')}</b>.",
        parse_mode="HTML",
        reply_markup=terminal_kb(),
    )


@router.callback_query(SubCb.filter(F.action == "check_status"))
async def cb_check_status(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    try:
        row = await pool.fetchrow(
            "SELECT * FROM payments WHERE user_id=$1 "
            "AND status IN ('pending','confirming','confirmed') "
            "ORDER BY created_at DESC LIMIT 1",
            callback.from_user.id,
        )
    except Exception:
        log.warning(
            "cb_check_status: DB error for user_id=%s",
            callback.from_user.id,
            exc_info=True,
        )
        row = None
    if not row:
        kb = InlineKeyboardBuilder()
        kb.button(text="💳 К планам", callback_data=SubCb(action="menu"))
        await callback.message.edit_text(
            "❌ Активный платёж не найден.\n\nИспользуйте /subscription для оформления.",
            reply_markup=kb.as_markup(),
        )
        return

    labels = {
        "pending": "⏳ Ожидает оплаты",
        "confirming": "🔄 Подтверждается в блокчейне...",
        "confirmed": "✅ Подтверждён — подписка активирована!",
    }
    status = labels.get(row["status"], row["status"])
    kb = InlineKeyboardBuilder()
    if row["status"] in ("pending", "confirming"):
        kb.button(text="🔄 Обновить", callback_data=SubCb(action="check_status"))
    kb.button(text="◀️ Назад", callback_data=SubCb(action="menu"))
    kb.adjust(1)
    await callback.message.edit_text(
        f"💳 <b>Статус платежа</b>\n\n"
        f"Статус: {status}\n"
        f"План: <b>{sub_utils.plan_name_ru(row['plan'])}</b> на {row['period_months']} мес.\n"
        f"Сумма: <b>{float(row['amount_crypto']):.2f} "
        f"{'TON' if row['currency'] == 'TON' else 'USDT (TRC-20)'}</b>\n"
        f"Референс: <code>{row['reference']}</code>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


# ── request subscription (no wallets configured) ─────────────────────────────


@router.callback_query(SubCb.filter(F.action == "request_sub"))
async def cb_request_sub(callback: CallbackQuery, callback_data: SubCb) -> None:
    months = valid_period(callback_data.months)
    if months is None:
        await _reject_bad_period(callback)
        return
    await safe_answer(callback)
    plan = sub_utils.coerce_plan(callback_data.plan or "paid")
    if plan not in PLAN_PRICES_USD:
        plan = "paid"
    from services import tiers

    tier = tiers.coerce_tier(callback_data.tier) or tiers.DEFAULT_TIER
    usd, _ = _calc(plan, months, "USDT_TRC20", tier=tier)
    em = tiers.emoji(tier)
    uid = callback.from_user.id
    user_label = (
        f"@{callback.from_user.username}"
        if callback.from_user.username
        else callback.from_user.first_name or str(uid)
    )
    # Уходит админам с parse_mode=HTML, а имя пишет сам пользователь.
    user_label = _html.escape(user_label)

    admin_ids = [
        int(x.strip())
        for x in os.getenv("ADMIN_IDS", "").split(",")
        if x.strip().isdigit()
    ]
    if not admin_ids:
        log.warning(
            "subscription request cannot be delivered: ADMIN_IDS is empty user_id=%s plan=%s months=%s",
            uid,
            plan,
            months,
        )
        kb = InlineKeyboardBuilder()
        kb.button(text="💳 К тарифам", callback_data=SubCb(action="menu"))
        kb.adjust(1)
        await callback.message.edit_text(
            "⚠️ <b>Оплата пока не настроена</b>\n\n"
            "Администратор ещё не указал канал для заявок на подписку. "
            "Попробуйте позже или напишите владельцу сервиса напрямую.\n\n"
            f"Вы выбрали: <b>{em} тариф «{tiers.name(tier)}»</b> × {months} мес. — <b>${usd}</b>",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )
        return
    notify = (
        f"💳 <b>Запрос на подписку</b>\n\n"
        f"Пользователь: {user_label} (<code>{uid}</code>)\n"
        f"План: <b>{em} тариф «{tiers.name(tier)}»</b> × {months} мес.\n"
        f"Сумма: <b>${usd}</b>\n\n"
        f"Чтобы активировать после получения оплаты:\n"
        f"<b>/admin</b> → 💰 Выдать подписку →\n"
        f"<code>{uid} {plan} {months}</code>"
    )
    for admin_id in admin_ids:
        try:
            await callback.bot.send_message(admin_id, notify, parse_mode="HTML")
        except Exception:
            log_exc_swallow(
                log, "Ошибка отправки уведомления администратору о запросе подписки"
            )

    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ К планам", callback_data=SubCb(action="menu"))
    await callback.message.edit_text(
        f"✅ <b>Запрос отправлен!</b>\n\n"
        f"Администратор получил уведомление о вашем запросе:\n"
        f"<b>{em} тариф «{tiers.name(tier)}»</b> × {months} мес. — <b>${usd}</b>\n\n"
        f"Подписка будет активирована после подтверждения оплаты.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


# ── admin grant (self) ────────────────────────────────────────────────────────


@router.callback_query(SubCb.filter(F.action == "admin_grant"))
async def cb_admin_grant(
    callback: CallbackQuery, callback_data: SubCb, pool: asyncpg.Pool
) -> None:
    if not sub_utils.is_platform_admin(callback.from_user.id):
        await callback.answer("⛔️ Только для администратора.", show_alert=True)
        return
    months = valid_period(callback_data.months)
    if months is None:
        await _reject_bad_period(callback)
        return
    await safe_answer(callback)
    plan = sub_utils.coerce_plan(callback_data.plan or "paid")
    if plan not in PLAN_PRICES_USD:
        plan = "paid"
    from datetime import datetime, timedelta, timezone

    from services import tiers

    try:
        await pool.execute(
            """INSERT INTO subscriptions(user_id, plan, expires_at, is_active, tier)
               VALUES($1, $2, now() + ($3 || ' months')::INTERVAL, true, $4)
               ON CONFLICT(user_id) DO UPDATE
               SET plan      = EXCLUDED.plan,
                   tier      = EXCLUDED.tier,
                   is_active = true,
                   expires_at = CASE
                       WHEN subscriptions.expires_at > now()
                           THEN subscriptions.expires_at + ($3 || ' months')::INTERVAL
                       ELSE now() + ($3 || ' months')::INTERVAL
                   END""",
            callback.from_user.id,
            plan,
            str(months),
            tiers.coerce_tier(callback_data.tier),
        )
    except Exception:
        log_exc_swallow(log, "cb_admin_grant: failed to upsert subscription")
    try:
        await pool.execute(
            """UPDATE platform_users
               SET current_plan=$1,
                   plan_expires_at = CASE
                       WHEN plan_expires_at > now()
                           THEN plan_expires_at + ($2 || ' months')::INTERVAL
                       ELSE now() + ($2 || ' months')::INTERVAL
                   END
               WHERE user_id=$3""",
            plan,
            str(months),
            callback.from_user.id,
        )
    except Exception:
        log_exc_swallow(log, "cb_admin_grant: failed to sync platform_users.current_plan")
    sub_utils.invalidate_plan_cache(callback.from_user.id)
    try:
        row = await pool.fetchrow(
            "SELECT expires_at FROM subscriptions WHERE user_id=$1",
            callback.from_user.id,
        )
    except Exception:
        log.warning("cb_admin_grant: DB error fetching expires_at", exc_info=True)
        row = None
    expires = (
        row["expires_at"]
        if row
        else (datetime.now(timezone.utc) + timedelta(days=30 * months))
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Готово", callback_data=SubCb(action="menu"))
    await callback.message.edit_text(
        f"✅ <b>Подписка активирована!</b>\n\n"
        f"План: <b>{sub_utils.plan_name_ru(plan)}</b>\n"
        f"Срок: {months} мес. (до {expires.strftime('%d.%m.%Y')})",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


# ── payment settings (admin) ─────────────────────────────────────────────────


def _payment_settings_kb() -> object:
    kb = InlineKeyboardBuilder()
    for key, label in _PAY_SETTING_LABELS.items():
        # _pay_cfg (не голый os.getenv): значение может жить в _PAY_OVERRIDES
        # (кошельки, восстановленные из БД при старте), а не в os.environ —
        # иначе экран после рестарта показывал "❌ не задан" для кошелька,
        # который на самом деле активен и принимает платежи.
        val = _pay_cfg(key)
        kb.button(
            text=f"{label}: {_mask(val, key == 'CARD_PROVIDER_TOKEN')}",
            callback_data=SubCb(action="pay_edit", plan=key),
        )
    kb.button(text="🎁 Управление акцией", callback_data=SubCb(action="promo_settings"))
    kb.button(text="◀️ Назад к подписке", callback_data=SubCb(action="menu"))
    kb.adjust(1)
    return kb.as_markup()


def _payment_settings_text() -> str:
    ton_ok = bool(_ton_wallet())
    tron_ok = bool(_tron_wallet())
    key_ok = bool(_pay_cfg("TON_API_KEY"))
    from services import ton_rate as _tr
    rate, source = _tr.cached()
    manual = _tr.manual_rate()
    rate_line = (
        f"📊 Курс TON/USD: <b>${rate:.2f}</b> — {_tr.source_label(source)}"
        if rate else
        "⚠️ Курс TON/USD: рынок недоступен, ручного нет — TON не предлагается"
    )

    status_lines = [
        f"{'✅' if ton_ok else '❌'} TON кошелёк: {_mask(_ton_wallet())}",
        f"{'✅' if tron_ok else '❌'} USDT (TRC-20): {_mask(_tron_wallet())}",
        f"{'✅' if key_ok else '⚠️'} TON API ключ: {_mask(_pay_cfg('TON_API_KEY'))}",
        rate_line,
        f"🛟 Резервный курс: {('$%.2f' % manual) if manual else 'не задан'}",
    ]
    pay_ok = (ton_ok and spm.on("TON")) or (tron_ok and spm.on("USDT_TRC20"))
    return (
        "⚙️ <b>Настройка оплаты</b>\n\n" + spm.settings_block() + "\n\n"
        + "\n".join(status_lines)
        + "\n\n"
        + (
            "✅ Автооплата активна — пользователи могут платить самостоятельно.\n\n"
            if pay_ok
            else "❌ Кошельки не настроены — пользователи не могут оплатить автоматически.\n\n"
        )
        + "<b>Инструкция:</b>\n" + spm.settings_instruction()
        + "Нажмите на поле чтобы изменить."
    )


@router.callback_query(SubCb.filter(F.action == "payment_settings"))
async def cb_payment_settings(callback: CallbackQuery, state: FSMContext) -> None:
    if not sub_utils.is_platform_admin(callback.from_user.id):
        await callback.answer("⛔️ Только для администратора.", show_alert=True)
        return
    await safe_answer(callback)
    await state.clear()
    await callback.message.edit_text(
        _payment_settings_text(),
        parse_mode="HTML",
        reply_markup=_payment_settings_kb(),
    )


@router.callback_query(SubCb.filter(F.action == "pay_edit"))
async def cb_pay_edit(
    callback: CallbackQuery, callback_data: SubCb, state: FSMContext
) -> None:
    if not sub_utils.is_platform_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    key = callback_data.plan or ""  # reused field for the setting key
    if key not in _PAY_SETTING_LABELS:
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return
    await safe_answer(callback)

    label = _PAY_SETTING_LABELS[key]
    cur = _pay_cfg(key)
    masked = _mask(cur, key == "CARD_PROVIDER_TOKEN")

    hints = {
        "TON_WALLET": "Пример: <code>UQD...abc</code> (адрес TON-кошелька)",
        "TRON_WALLET": "Пример: <code>TXyz...abc</code> (адрес TRC-20 кошелька)",
        "TON_API_KEY": "Получить на tonconsole.com → API Keys",
        "STARS_PER_USD": (
            "Сколько звёзд брать за $1 цены подписки, целое число. Telegram "
            "оставляет себе часть звёзд, поэтому цену обычно ставят с наценкой. "
            "Пример: <code>77</code>. <code>0</code> — выключить оплату звёздами."
        ),
        "TON_RATE": (
            "Курс берётся с рынка автоматически. Это значение используется, "
            "только когда рынок недоступен больше 6 часов. Пример: <code>5.50</code>"
        ),
        "CARD_PROVIDER_TOKEN": (
            "Токен провайдера из @BotFather → ваш бот → Payments (ЮKassa, Stripe и "
            "др.). Хранится зашифрованным. Оплата картой включается, когда заданы "
            "токен, валюта и курс."
        ),
        "CARD_CURRENCY": "Код валюты провайдера из трёх букв. Пример: <code>RUB</code>",
        "CARD_PER_USD": (
            "Сколько единиц этой валюты брать за $1 цены подписки. Пример для "
            "рублей: <code>95</code>, для долларов: <code>1</code>."
        ),
    }

    await state.set_state(PaymentSettingsFSM.waiting_value)
    await state.update_data(key=key)

    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=SubCb(action="payment_settings"))
    await callback.message.edit_text(
        f"✏️ <b>{label}</b>\n\n"
        f"Текущее значение: {masked}\n\n"
        f"{hints.get(key, '')}\n\n"
        "Отправьте новое значение следующим сообщением.\n"
        "Или нажмите Отмена.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(PaymentSettingsFSM.waiting_value, F.text)
async def msg_payment_setting_value(
    message: Message, state: FSMContext, http: aiohttp.ClientSession, pool: asyncpg.Pool
) -> None:
    data = await state.get_data()
    key = data.get("key", "")
    if key not in _PAY_SETTING_LABELS:
        await state.clear()
        return

    value = message.text.strip()

    if key == "TON_RATE":
        try:
            rate = float(value)
            if rate <= 0:
                raise ValueError
            value = f"{rate:.4f}"
        except ValueError:
            kb = InlineKeyboardBuilder()
            kb.button(text="❌ Отмена", callback_data=SubCb(action="payment_settings"))
            await message.answer(
                "❌ Введите положительное число. Пример: <code>5.50</code>\n\n"
                "Попробуйте снова или нажмите Отмена.",
                parse_mode="HTML",
                reply_markup=kb.as_markup(),
            )
            return

    if key == "STARS_PER_USD":
        try:
            per_usd = int(value)
            if not 0 <= per_usd <= _STARS_MAX_PER_USD:
                raise ValueError
            value = str(per_usd)
        except ValueError:
            kb = InlineKeyboardBuilder()
            kb.button(text="❌ Отмена", callback_data=SubCb(action="payment_settings"))
            await message.answer(
                f"❌ Введите целое число от 0 до {_STARS_MAX_PER_USD}. Пример: <code>77</code>",
                parse_mode="HTML",
                reply_markup=kb.as_markup(),
            )
            return

    _card_err = None
    if key == "CARD_CURRENCY":
        value = value.upper()
        if not re.fullmatch(r"[A-Z]{3}", value):
            _card_err = "❌ Код валюты — три латинские буквы. Пример: <code>RUB</code>"
    elif key == "CARD_PER_USD":
        try:
            _r = float(value.replace(",", "."))
            if not 0 < _r <= 1_000_000:
                raise ValueError
            value = f"{_r:g}"
        except ValueError:
            _card_err = "❌ Введите положительное число. Пример: <code>95</code>"
    elif key == "CARD_PROVIDER_TOKEN" and len(value) < 10:
        _card_err = "❌ Токен провайдера слишком короткий. Скопируйте его из @BotFather."
    if _card_err:
        kb = InlineKeyboardBuilder()
        kb.button(text="❌ Отмена", callback_data=SubCb(action="payment_settings"))
        await message.answer(_card_err, parse_mode="HTML", reply_markup=kb.as_markup())
        return
    if key == "CARD_PROVIDER_TOKEN":
        # Токен — секрет: сообщение с ним не оставляем в чате.
        try:
            await message.delete()
        except Exception:
            log.debug("subscription: сообщение с токеном не удалено", exc_info=True)

    if key in ("TON_WALLET", "TRON_WALLET") and len(value) < 10:
        kb = InlineKeyboardBuilder()
        kb.button(text="❌ Отмена", callback_data=SubCb(action="payment_settings"))
        await message.answer(
            "❌ Адрес кошелька слишком короткий. Проверьте и отправьте снова.",
            reply_markup=kb.as_markup(),
        )
        return

    await state.clear()

    # Apply immediately in process (секреты провайдера — только в памяти
    # процесса через set_pay_config, не в окружении).
    if key not in _CARD_KEYS:
        os.environ[key] = value

    # Persist to platform_settings (переживает рестарт без Railway API) + применить
    # override для кошельков, чтобы _tron_wallet/_ton_wallet сразу видели значение.
    _DB_SETTING_KEYS = {
        "TON_WALLET": "pay_ton_wallet",
        "TRON_WALLET": "pay_tron_wallet",
        "TON_API_KEY": "pay_ton_api_key",
        "TON_RATE": "pay_ton_rate",
        "STARS_PER_USD": "pay_stars_per_usd",
        **_CARD_KEYS,
    }
    try:
        from database.db import set_platform_setting
        stored = value
        if key == "CARD_PROVIDER_TOKEN":
            from services.token_vault import encrypt_token
            stored = encrypt_token(value)
        await set_platform_setting(pool, _DB_SETTING_KEYS[key], stored)
        if key in ("TON_WALLET", "TRON_WALLET", "STARS_PER_USD") or key in _CARD_KEYS:
            set_pay_config({key: value})
    except Exception:
        log_exc_swallow(log, "Ошибка сохранения платёжной настройки в БД")

    # Save to Railway if configured
    railway_saved = False
    try:
        from services import railway_api

        if railway_api.is_configured() and key not in _CARD_KEYS:
            await railway_api.set_variable(http, key, value)
            railway_saved = True
    except Exception:
        log_exc_swallow(log, "Ошибка сохранения платёжной настройки в Railway API")

    label = _PAY_SETTING_LABELS[key]
    # Значение сохранено в БД (переживает рестарт). Railway-строка — доп. канал.
    note = (
        "\n\n💾 Сохранено в БД (переживёт перезапуск)."
        + ("" if railway_saved else " Railway API не настроен — переменная окружения не обновлена, но это не требуется.")
    )

    kb = InlineKeyboardBuilder()
    kb.button(
        text="⚙️ К настройкам оплаты", callback_data=SubCb(action="payment_settings")
    )
    kb.button(text="💳 К подписке", callback_data=SubCb(action="menu"))
    kb.adjust(1)
    await message.answer(
        f"✅ <b>{label}</b> обновлён{note}",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


# ── promo management (admin) ─────────────────────────────────────────────────


async def _promo_settings_text_kb(pool: asyncpg.Pool) -> tuple[str, object]:
    from database.db import get_platform_setting
    disc_str = await get_platform_setting(pool, "promo_discount", "0")
    until = await get_platform_setting(pool, "promo_until", "")
    try:
        disc = int(disc_str or "0")
    except (ValueError, TypeError):
        disc = 0
    active = _promo_active(disc, until)
    if active:
        status = f"🟢 <b>АКТИВНА</b> — скидка <b>−{disc}%</b> · до <b>{until}</b>"
        status += "\n<i>1 месяц — без акции. 3, 6, 12 мес — со скидкой.</i>"
    elif disc and until:
        status = f"🔴 Акция завершена (была −{disc}%, до {until})"
    else:
        status = "⚫️ Акция не настроена"
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Установить акцию", callback_data=SubCb(action="promo_set"))
    if disc:
        kb.button(text="🗑 Отключить акцию", callback_data=SubCb(action="promo_clear"))
    kb.button(text="◀️ Назад к настройкам", callback_data=SubCb(action="payment_settings"))
    kb.adjust(1)
    text = f"🎁 <b>Управление акцией</b>\n\n{status}"
    return text, kb.as_markup()


@router.callback_query(SubCb.filter(F.action == "promo_settings"))
async def cb_promo_settings(
    callback: CallbackQuery, pool: asyncpg.Pool, state: FSMContext
) -> None:
    if not sub_utils.is_platform_admin(callback.from_user.id):
        await callback.answer("⛔️ Только для администратора.", show_alert=True)
        return
    await safe_answer(callback)
    await state.clear()
    text, markup = await _promo_settings_text_kb(pool)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(SubCb.filter(F.action == "promo_clear"))
async def cb_promo_clear(
    callback: CallbackQuery, pool: asyncpg.Pool
) -> None:
    if not sub_utils.is_platform_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    await safe_answer(callback)
    from database.db import set_platform_setting
    await set_platform_setting(pool, "promo_discount", "0")
    await set_platform_setting(pool, "promo_until", "")
    text, markup = await _promo_settings_text_kb(pool)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(SubCb.filter(F.action == "promo_set"))
async def cb_promo_set(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not sub_utils.is_platform_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    await safe_answer(callback)
    await state.set_state(PromoSettingsFSM.waiting_discount)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=SubCb(action="promo_settings"))
    await callback.message.edit_text(
        "🎁 <b>Установить акцию</b>\n\n"
        "Шаг 1/2: введите процент скидки (только цифры).\n"
        "Например: <code>51</code>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(PromoSettingsFSM.waiting_discount, F.text)
async def msg_promo_discount(
    message: Message, state: FSMContext
) -> None:
    try:
        disc = int(message.text.strip())
        if not (1 <= disc <= 99):
            raise ValueError
    except (ValueError, TypeError):
        kb = InlineKeyboardBuilder()
        kb.button(text="❌ Отмена", callback_data=SubCb(action="promo_settings"))
        await message.answer(
            "❌ Введите целое число от 1 до 99. Пример: <code>51</code>",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )
        return
    await state.update_data(promo_disc=disc)
    await state.set_state(PromoSettingsFSM.waiting_until)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=SubCb(action="promo_settings"))
    await message.answer(
        f"🎁 Скидка <b>−{disc}%</b> сохранена.\n\n"
        "Шаг 2/2: введите дату окончания акции в формате <code>ГГГГ-ММ-ДД</code>.\n"
        "Например: <code>2026-06-22</code> (конец воскресенья)",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(PromoSettingsFSM.waiting_until, F.text)
async def msg_promo_until(
    message: Message, state: FSMContext, pool: asyncpg.Pool
) -> None:
    raw = message.text.strip()
    from datetime import datetime
    try:
        datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        kb = InlineKeyboardBuilder()
        kb.button(text="❌ Отмена", callback_data=SubCb(action="promo_settings"))
        await message.answer(
            "❌ Неверный формат. Введите дату как <code>ГГГГ-ММ-ДД</code>, например <code>2026-06-22</code>",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )
        return
    data = await state.get_data()
    disc = data.get("promo_disc", 0)
    await state.clear()
    from database.db import set_platform_setting
    await set_platform_setting(pool, "promo_discount", str(disc))
    await set_platform_setting(pool, "promo_until", raw)
    kb = InlineKeyboardBuilder()
    kb.button(text="🎁 К управлению акцией", callback_data=SubCb(action="promo_settings"))
    kb.button(text="💳 К подписке", callback_data=SubCb(action="menu"))
    kb.adjust(1)
    await message.answer(
        f"✅ <b>Акция запущена!</b>\n\n"
        f"Скидка: <b>−{disc}%</b> на 3, 6, 12 месяцев\n"
        f"Действует до: <b>{_html.escape(raw)}</b> (включительно)\n\n"
        f"<i>Пользователи увидят новые цены немедленно.</i>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )
