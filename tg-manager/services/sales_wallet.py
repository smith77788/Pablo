"""Кошелёк скидок: каждый клиент продаёт магазин друзьям и получает с этого долю.

ЗАЧЕМ. Личная ссылка клиента уже есть (crm_word_of_mouth: t.me/<бот>?start=ref<id>),
но звать по ней было незачем. Здесь у каждого клиента свой баланс: друг пришёл по
ссылке и купил — доля его заказа приходит позвавшему, с каждого заказа, а не
один раз. Баланс сам уменьшает следующий заказ. Отдельного действия не нужно
ни клиенту, ни владельцу: после выполненного заказа бот сам предлагает
рассказать друзьям и сам считает, кто кого привёл.

ПРАВИЛА.
* Включает владелец (wallet_enabled): доля с заказа друга — wallet_percent,
  какую часть своего заказа можно закрыть балансом — wallet_max_percent.
* Начисление — только с выполненного заказа: брошенный или отменённый не считается.
* Друг должен быть новым: у прежнего покупателя ссылка ничего не начисляет, иначе
  двое постоянных клиентов «пригласили» бы друг друга.
* Один уровень: доля только тому, кто позвал сам, без процентов с чужих приглашений.
* Это скидка в этом магазине, а не деньги: вывести или передать её нельзя.
* Позвавшему не сообщается, кто купил и что именно.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Optional
from urllib.parse import quote

log = logging.getLogger(__name__)

_ASK = re.compile(r"/balance|/invite|(?:мой\s+|какой\s+(?:у\s+меня\s+)?)?баланс|моя\s+ссылка|"
                  r"(?:как\s+)?пригласить\s+друга", re.I)


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def enabled(persona: Optional[dict]) -> bool:
    return bool(persona and persona.get("is_active", True) and persona.get("wallet_enabled")
                and share_percent(persona) > 0)


def share_percent(persona: dict) -> int:
    return max(0, min(50, _int(persona.get("wallet_percent"))))


def max_percent(persona: dict) -> int:
    return max(0, min(100, _int(persona.get("wallet_max_percent"))))


def asks(text: str) -> bool:
    """Клиент спрашивает о своём балансе или ссылке. ЧИСТАЯ."""
    return bool(_ASK.fullmatch((text or "").strip().rstrip("?!. ")))


def spendable(balance: int, base_cents: int, persona: dict) -> int:
    """Сколько баланса уходит в заказ: не больше доли владельца. ЧИСТАЯ."""
    if not enabled(persona):
        return 0
    return max(0, min(int(balance), int(base_cents) * max_percent(persona) // 100))


def _money(cents: int, currency: str) -> str:
    from services.bot_sales_persona import format_price
    return format_price(int(cents), currency or "USD")


def share_text(product: str, seller: str, paid: bool) -> str:
    """Готовая рекомендация: клиент сам решает, отправить ли и что поправить.

    О своей выгоде сказано прямо: скрытая реклама обманывала бы друзей. ЧИСТАЯ."""
    what = f"«{product}»" if product else "здесь"
    where = f" в «{seller}»" if seller else ""
    tail = " По этой ссылке мне начислят скидку." if paid else ""
    return f"Заказывал(а) {what}{where}, советую.{tail}"


def share_button(link: str, text: str) -> dict:
    return {"text": "📣 Рассказать друзьям",
            "url": f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text, safe='')}"}


async def balance(pool, bot_id: int, chat_id: int, currency: str, *, besides: int = 0) -> int:
    """Баланс клиента в этом магазине; besides — не считать списание этого заказа."""
    return max(0, int(await pool.fetchval(
        "SELECT COALESCE(SUM(cents), 0) FROM sales_wallet_moves WHERE bot_id=$1 AND chat_id=$2 "
        "AND currency=$3 AND NOT (kind='spend' AND order_id=$4)",
        int(bot_id), int(chat_id), currency, int(besides)) or 0))


async def available(pool, order: dict, persona: dict) -> int:
    """Баланс, который можно применить к этому заказу. Сбой — заказ без баланса."""
    if not enabled(persona):
        return 0
    try:
        from services.bot_sales_persona import catalog_currency
        return await balance(pool, order["bot_id"], order["customer_chat_id"], catalog_currency(persona),
                             besides=order["id"])
    except Exception:
        log.warning("sales_wallet: баланс не прочитан", exc_info=True)
        return 0


# Кто позвал: только если до прихода по ссылке человек здесь ничего не заказывал.
_REFERRER_SQL = """
SELECT r.referrer_user_id FROM referrals r
 WHERE r.bot_id=$1 AND r.referred_user_id=$2 AND r.referrer_user_id <> $2 AND r.created_at <= $3
   AND NOT EXISTS (SELECT 1 FROM bot_sales_orders o WHERE o.bot_id=$1 AND o.customer_chat_id=$2
                    AND o.status <> 'cancelled' AND o.created_at < r.created_at)
"""


async def sync(pool, order_id: int) -> None:
    """Привести кошельки к заказу: подтверждён — баланс списан, выполнен —
    позвавшему начислено, отменён — всё возвращено. Повтор ничего не меняет."""
    from services.bot_sales_persona import catalog_currency
    o = await pool.fetchrow("SELECT * FROM bot_sales_orders WHERE id=$1", int(order_id))
    if not o or o["persona_id"] is None:
        return
    persona = await pool.fetchrow("SELECT * FROM bot_sales_personas WHERE id=$1", o["persona_id"])
    if not persona:
        return
    persona, cur = dict(persona), catalog_currency(dict(persona))
    if o["status"] in ("confirmed", "shipping", "done") and o["wallet_cents"] > 0:
        await pool.execute(
            "INSERT INTO sales_wallet_moves(owner_id, bot_id, chat_id, order_id, kind, cents, currency) "
            "VALUES($1,$2,$3,$4,'spend',$5,$6) ON CONFLICT (order_id, kind) DO UPDATE SET cents=EXCLUDED.cents",
            o["owner_id"], o["bot_id"], o["customer_chat_id"], o["id"], -int(o["wallet_cents"]), cur)
    else:
        await pool.execute("DELETE FROM sales_wallet_moves WHERE order_id=$1 AND kind='spend'", o["id"])
    if o["status"] != "done":
        await pool.execute("DELETE FROM sales_wallet_moves WHERE order_id=$1 AND kind='earn'", o["id"])
        return
    if not enabled(persona):
        return
    who = await pool.fetchval(_REFERRER_SQL, o["bot_id"], o["customer_chat_id"], o["created_at"])
    cents = goods_paid(dict(o)) * share_percent(persona) // 100
    if who and cents > 0:
        await pool.execute(
            "INSERT INTO sales_wallet_moves(owner_id, bot_id, chat_id, order_id, kind, cents, currency) "
            "VALUES($1,$2,$3,$4,'earn',$5,$6) ON CONFLICT (order_id, kind) DO NOTHING",
            o["owner_id"], o["bot_id"], int(who), o["id"], cents, cur)


def goods_paid(order: dict) -> int:
    """Заплачено за товары: без доставки и скидок. ЧИСТАЯ."""
    from services import sales_cart
    goods = sales_cart.goods_total(sales_cart._json(order.get("items"), []))
    return max(0, min(goods - _int(order.get("discount_cents")), _int(order.get("total_cents"))))


async def _link(pool, bot_id: int, chat_id: int) -> Optional[str]:
    from services.crm_word_of_mouth import friend_link
    return friend_link(await pool.fetchval("SELECT username FROM managed_bots WHERE bot_id=$1", int(bot_id)), chat_id)


async def answer(pool, persona: dict, bot_id: int, chat_id: int) -> Optional[str]:
    """Ответ на «мой баланс»: сумма, ссылка и что по ней уже пришло."""
    if not enabled(persona):
        return None
    link = await _link(pool, bot_id, chat_id)
    if not link:
        return None
    from services.bot_sales_persona import catalog_currency
    cur = catalog_currency(persona)
    r = await pool.fetchrow(
        "SELECT (SELECT COUNT(*) FROM referrals WHERE bot_id=$1 AND referrer_user_id=$2) AS came, "
        "COUNT(*) AS bought, COALESCE(SUM(cents),0) AS cents FROM sales_wallet_moves "
        "WHERE bot_id=$1 AND chat_id=$2 AND kind='earn' AND currency=$3", int(bot_id), int(chat_id), cur)
    return (f"💰 Ваш баланс: {_money(await balance(pool, bot_id, chat_id, cur), cur)}. Он сам уменьшит следующий "
            f"заказ, до {max_percent(persona)}% его суммы.\n"
            f"По вашей ссылке пришло: {int(r['came'])}, заказов: {int(r['bought'])}, начислено "
            f"{_money(int(r['cents']), cur)}.\n\n"
            f"С каждого выполненного заказа друга — {share_percent(persona)}% вам. Ваша ссылка:\n{link}")


async def after_done(pool, http, token: str, order: dict) -> tuple[str, Optional[dict]]:
    """Заказ выполнен: позвавшему — «друг купил», клиенту — чем поделиться.

    Возвращает (добавка к сообщению клиенту, кнопки). Сбой — без добавки."""
    try:
        from services import sales_showcase
        from services import bot_sales_persona as bsp
        from services.sales_cart import _json
        persona = await bsp.get_persona_for_bot(pool, int(order["bot_id"]))
        if not persona or int(persona["owner_id"]) != int(order["owner_id"]):
            return "", None
        await _tell_referrer(pool, http, token, persona, int(order["id"]))
        chat = int(order["customer_chat_id"])
        link = await _link(pool, order["bot_id"], chat)
        if not link:
            return "", None
        first = next((i.get("product") or i.get("name") for i in _json(order.get("items"), []) if i.get("name")), "")
        pid = await pool.fetchval("SELECT id FROM bot_sales_products WHERE persona_id=$1 AND name=$2 AND is_active "
                                  "ORDER BY id LIMIT 1", persona["id"], first or "")
        if pid:
            link = sales_showcase.product_link(link.split("/")[3].split("?")[0], pid, chat)
        on = enabled(persona)
        kb = {"inline_keyboard": [[share_button(link, share_text(first, persona.get("company_name") or "", on))]]}
        if not on:
            return "", kb
        cur = bsp.catalog_currency(persona)
        return (f"\n\n🎁 Понравилось — расскажите друзьям: с каждого их заказа вам {share_percent(persona)}% на баланс. "
                f"Сейчас на балансе {_money(await balance(pool, order['bot_id'], chat, cur), cur)}, "
                "он сам уменьшит следующий заказ."), kb
    except Exception:
        log.warning("sales_wallet: предложение после заказа не собрано", exc_info=True)
        return "", None


async def _tell_referrer(pool, http, token: str, persona: dict, order_id: int) -> None:
    from services import bot_api, contact_opt_out
    # Отметка раньше отправки: смена статуса туда-обратно не повторит сообщение.
    m = await pool.fetchrow("UPDATE sales_wallet_moves SET notified_at=now() WHERE order_id=$1 AND kind='earn' "
                            "AND notified_at IS NULL RETURNING *", order_id)
    if not m:
        return
    quiet = await contact_opt_out.load_opted_out(pool, m["owner_id"], strict=True)
    if str(m["chat_id"]) in quiet:
        return
    total = await balance(pool, m["bot_id"], m["chat_id"], m["currency"])
    await bot_api.send_message(
        http, token, int(m["chat_id"]),
        f"💰 Ваш друг сделал заказ: вам <b>+{html.escape(_money(m['cents'], m['currency']))}</b>. "
        f"На балансе {html.escape(_money(total, m['currency']))}, он сам уменьшит ваш следующий заказ.")


async def stats_line(pool, owner_id: int) -> Optional[str]:
    """Итог за 30 дней под переключателем. None — начислений ещё не было."""
    rows = await pool.fetch(
        "SELECT currency, COUNT(*) AS n, COUNT(DISTINCT chat_id) AS people, SUM(cents) AS cents "
        "FROM sales_wallet_moves WHERE owner_id=$1 AND kind='earn' AND created_at > now() - INTERVAL '30 days' "
        "GROUP BY currency ORDER BY SUM(cents) DESC", int(owner_id))
    if not rows:
        return None
    return (f"За 30 дней: заказов от друзей {sum(r['n'] for r in rows)}, позвали клиентов: "
            f"{sum(r['people'] for r in rows)}, начислено "
            + ", ".join(_money(int(r["cents"]), r["currency"]) for r in rows))
