"""CRM через @бот в любом чате: договорённость, товар, адрес — из самой переписки.

ЗАЧЕМ. Торговля идёт в переписке, а CRM открывают отдельно — поэтому туда
почти ничего не попадает. Здесь владелец набирает «@бот кофе 3 к пятнице»
прямо в чате с клиентом и одним касанием отправляет договорённость с
кнопками «✅ Верно / ✏️ Не так». Клиент нажимает там же; в CRM появляются
контакт, договорённость, подтверждённая обеими сторонами, и обещание с
напоминанием. Это договорённость как сообщение — между любыми двумя людьми,
без бота-продавца.

МЕНЮ (что видно сразу, без инструкций):
  • в чате с человеком: готовые договорённости по ходовым товарам, карточки
    товаров, «клиент назовёт свою цену», адрес представителя, «сохранить
    данные»; набранный текст сужает список (`кофе 3`, `3 шт по 50`, `адрес`);
  • в своём чате с ботом и в «Избранном»: поиск клиентов — их карточки в
    чат с клиентом не уходят никогда.
Каждая строка показывает ровно то, что получит клиент, а под ней — что
будет после касания.

БЕЗОПАСНОСТЬ. Сообщение отправляет сам владелец, и только то, что он видит
в строке. Договорённости — только когда общий рубильник отправки
договорённостей (DEAL_PACT_SEND_ENABLED) включён; «сохранить данные» — когда
включены рубильник профиля и переключатель владельца. Нажать «Верно» может
любой участник чата, кроме владельца, и только один раз.
"""
from __future__ import annotations

import html
import logging
import re
import secrets
from datetime import date, datetime
from typing import Optional

log = logging.getLogger(__name__)

CALLBACK_PREFIX = "ipc:"
HELP_START = "crmhelp"
CARD_START = "crm-"
WORD_START = "word-"
DRAFT_REUSE_MIN = 10
_MAX_PRODUCTS = 5
_MAX_QUICK = 3

_ADDR_WORDS = ("адрес", "ссылк", "представ")
_BLIND_WORDS = ("цен", "торг", "своя", "свою")
_PROFILE_WORDS = ("данн", "профил", "сохран")
_WORD_WORDS = ("слов", "репут", "отзыв", "довер")

HELP_TEXT = (
    "🤝 <b>CRM прямо в переписке</b>\n\n"
    "В чате с клиентом наберите <code>@{bot}</code> и пробел — и выберите строку. Примеры:\n\n"
    "• <code>@{bot} кофе 3</code> — договорённость по прайсу: «Кофе × 3 = …»\n"
    "• <code>@{bot} 3 шт по 50 к пятнице</code> — договорённость без прайса, со сроком\n"
    "• <code>@{bot} адрес</code> — ссылка на вашего представителя\n"
    "• <code>@{bot} анна</code> в чате с ботом — найти клиента и открыть карточку\n\n"
    "Клиент нажимает «✅ Верно» — договорённость и напоминание уже в CRM."
)


# ── Разбор: ЧИСТЫЕ функции ───────────────────────────────────────────────────

def _money(cents: int, currency: Optional[str]) -> str:
    from services.bot_sales_persona import format_price
    return format_price(int(cents), currency or "USD")


def pact_terms(query: str, products: list[dict], today: date) -> Optional[dict]:
    """Условия из набранного текста: товар из прайса и/или «N шт по M к сроку»."""
    from services import deal_pacts
    from services.bot_sales_persona import match_order_items
    q = (query or "").strip()
    if not q:
        return None
    t = deal_pacts.terms(q, today)
    items, _ = match_order_items(q, products or [])
    item = items[0] if len(items) == 1 else None
    out: dict = {"item": None, "qty": t.get("qty"), "unit_cents": t.get("unit_cents"),
                 "total_cents": t.get("total_cents"), "currency": t.get("currency"),
                 "due": t.get("due")}
    if item:
        product = next((p for p in products if (p.get("name") or "").strip()
                        == (item.get("product") or item["name"])), {})
        out["item"] = item["name"]
        out["qty"] = out["qty"] or item["qty"]
        if not out["unit_cents"] and not out["total_cents"]:
            out["unit_cents"] = item["price_cents"] or None
        out["currency"] = out["currency"] or product.get("currency")
        out["product"] = product
    if out["qty"] and out["unit_cents"]:
        out["total_cents"] = out["qty"] * out["unit_cents"]
    concrete = out["total_cents"] or out["unit_cents"] or (out["qty"] and (out["due"] or out["item"]))
    return out if concrete else None


def pact_summary(p: dict) -> str:
    """«Кофе 250 г × 3 = 36 $, к пт 26.12». ЧИСТАЯ."""
    parts = []
    name = p.get("item")
    if p.get("qty") and p.get("unit_cents"):
        parts.append(f"{name + ' ' if name else ''}{p['qty']} × {_money(p['unit_cents'], p.get('currency'))}")
    elif p.get("qty"):
        parts.append(f"{name + ' ' if name else ''}{p['qty']} шт")
    elif name:
        parts.append(name)
    if p.get("total_cents"):
        parts.append("= " + _money(p["total_cents"], p.get("currency")))
    elif p.get("unit_cents") and not p.get("qty"):
        parts.append("по " + _money(p["unit_cents"], p.get("currency")))
    s = " ".join(parts)
    due = p.get("due") or p.get("due_date")
    if due:
        d = due if isinstance(due, date) else date.fromisoformat(str(due)[:10])
        wd = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")[d.weekday()]
        s += f", к {wd} {d.strftime('%d.%m')}"
    return s.strip()


def floor_warning(p: dict, max_pct) -> Optional[str]:
    """Предупреждение владельцу, если цена ниже его же минимума. ЧИСТАЯ."""
    from services import deal_pacts
    product = p.get("product")
    if not product or not p.get("unit_cents"):
        return None
    ok, _why = deal_pacts.within_rules(p, product, max_pct)
    if ok:
        return None
    from services.blind_price import floor_cents
    floor = floor_cents(product.get("price_cents"), max_pct) or int(product.get("price_cents") or 0)
    return f"⚠️ ниже вашего минимума ({_money(floor, product.get('currency'))})"


def pact_text(p: dict, seller: str = "") -> str:
    """Сообщение, которое получит клиент (HTML). ЧИСТАЯ."""
    who = f" с {html.escape(seller)}" if seller else ""
    return f"🤝 <b>Договорённость{who}</b>\n{html.escape(pact_summary(p))}\n\nВсё верно?"


def pact_buttons(token: str) -> list[list[dict]]:
    return [[{"text": "✅ Верно", "callback": f"{CALLBACK_PREFIX}{token}:y"},
             {"text": "✏️ Не так", "callback": f"{CALLBACK_PREFIX}{token}:n"}]]


_GROUP_WORDS = ("вмест", "компан", "друз")


def wants(query: str, words: tuple) -> bool:
    q = (query or "").strip().casefold()
    return bool(q) and any(q.startswith(w) or f" {w}" in f" {q}" for w in words)


def filter_products(query: str, products: list[dict]) -> list[dict]:
    """Товары под набранное слово (по началу слов названия). ЧИСТАЯ."""
    words = [w for w in re.findall(r"[a-zа-яё]{2,}", (query or "").casefold())]
    live = [p for p in products if int(p.get("price_cents") or 0) > 0]
    if not words:
        return live[:_MAX_PRODUCTS]
    hit = [p for p in live if any(any(n.startswith(w) for n in re.findall(r"[a-zа-яё]+", (p.get("name") or "").casefold()))
                                  for w in words)]
    return hit[:_MAX_PRODUCTS]


def product_text(p: dict) -> str:
    desc = (p.get("description") or "").strip()
    return (f"📦 <b>{html.escape(p.get('name') or '')}</b> — {html.escape(_money(p['price_cents'], p.get('currency')))}"
            + (f"\n{html.escape(desc[:300])}" if desc else ""))


def article(rid: str, title: str, description: str, text: str, buttons=None) -> dict:
    return {"id": rid[:64], "title": title[:100], "description": description[:150], "text": text,
            "buttons": buttons or []}


def confirmed_line(name: str, at: datetime) -> str:
    return f"\n\n✅ Подтвердил: {html.escape(name)}, {at.strftime('%d.%m %H:%M')}"


# ── Данные владельца ─────────────────────────────────────────────────────────

async def _owner_ctx(pool, owner_id: int) -> dict:
    from services import client_profile, deal_pacts
    from services.bot_sales_persona import list_personas, list_products
    personas = await list_personas(pool, int(owner_id))
    persona = next((p for p in personas if p.get("is_active")), personas[0] if personas else None)
    products = await list_products(pool, int(persona["id"]), active_only=True) if persona else []
    seller_bot = ""
    if persona and persona.get("bot_id"):
        seller_bot = (await pool.fetchval("SELECT username FROM managed_bots WHERE bot_id=$1",
                                          int(persona["bot_id"]))) or ""
    return {
        "persona": persona, "products": products, "seller_bot": seller_bot,
        "seller": (persona or {}).get("company_name") or "",
        "pacts_on": deal_pacts.send_enabled(),
        "profile_on": bool(client_profile.enabled() and persona and persona.get("client_profile_enabled")),
        "blind_on": bool(persona and persona.get("blind_price_enabled")),
    }


def examples(ctx: dict, has_address: bool, word_shown: bool) -> list[dict]:
    """Примеры «@бот …» для мини-аппа — только то, что у владельца сейчас сработает.

    q — что подставить после имени бота; self — набирать в чате с самим ботом
    (поиск клиента), иначе — в чате с человеком.
    """
    products = ctx.get("products") or []
    word = ""
    if products:
        word = (str(products[0].get("name") or "").split() or [""])[0].lower()[:20]
    out: list[dict] = []
    if ctx.get("pacts_on"):
        if word:
            out.append({"q": f"{word} 2", "title": "🤝 Договорённость по прайсу",
                        "hint": "Клиент жмёт «Верно» — сделка и напоминание уже в CRM"})
        out.append({"q": "3 шт по 500 к пятнице", "title": "🤝 Договорённость со сроком",
                    "hint": "Без прайса: что, сколько и к какому дню"})
    elif word:
        out.append({"q": word, "title": "📦 Товар из прайса", "hint": "Карточка с ценой и кнопкой «Заказать»"})
    if has_address:
        out.append({"q": "адрес", "title": "🔗 Ссылка на представителя", "hint": "Ответит за вас, пока вы заняты"})
    if ctx.get("blind_on") and ctx.get("seller_bot") and products:
        out.append({"q": "цена", "title": "🤫 Пусть назовёт свою цену", "hint": "Узнаете её, только если она не ниже минимума"})
    if word_shown:
        out.append({"q": "слово", "title": "⭐ Держу слово", "hint": "Репутация с проверкой — лучше любых отзывов"})
    if ctx.get("profile_on") and ctx.get("seller_bot"):
        out.append({"q": "данные", "title": "👤 Сохранить данные клиента", "hint": "Клиент сам решит, что вам открыть"})
    out.append({"q": "", "self": True, "title": "🔎 Найти клиента",
                "hint": "В чате с ботом: имя — и карточка клиента"})
    return out


async def safe_examples(pool, owner_id: int, has_address: bool, word_shown: bool) -> list[dict]:
    """Как examples(), но без падения экрана: при ошибке — только поиск клиента."""
    try:
        return examples(await _owner_ctx(pool, int(owner_id)), has_address, word_shown)
    except Exception:
        log.warning("crm_inline: примеры недоступны", exc_info=True)
        return examples({}, False, False)


async def _draft(pool, owner_id: int, p: dict) -> str:
    """Черновик договорённости для кнопок: те же условия — тот же черновик,
    пока его не нажали (иначе каждая буква плодила бы строки)."""
    row = await pool.fetchval(
        "SELECT token FROM deal_pact_drafts WHERE owner_id=$1 AND used_at IS NULL "
        "AND item IS NOT DISTINCT FROM $2 AND qty IS NOT DISTINCT FROM $3 "
        "AND unit_cents IS NOT DISTINCT FROM $4 AND total_cents IS NOT DISTINCT FROM $5 "
        "AND currency IS NOT DISTINCT FROM $6 AND due_date IS NOT DISTINCT FROM $7 "
        "AND created_at > NOW() - make_interval(mins => $8) ORDER BY created_at DESC LIMIT 1",
        int(owner_id), p.get("item"), p.get("qty"), p.get("unit_cents"), p.get("total_cents"),
        p.get("currency"), p.get("due"), DRAFT_REUSE_MIN)
    if row:
        return row
    token = secrets.token_urlsafe(9)
    await pool.execute(
        "INSERT INTO deal_pact_drafts (token, owner_id, item, qty, unit_cents, total_cents, currency, "
        "due_date, quote) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
        token, int(owner_id), p.get("item"), p.get("qty"), p.get("unit_cents"), p.get("total_cents"),
        p.get("currency"), p.get("due"), pact_summary(p)[:200])
    return token


async def _agent_links(pool, owner_id: int) -> list[dict]:
    try:
        from services import agent_address as aa
        out = []
        for a in await aa.my_addresses(pool, int(owner_id)):
            if a.get("status") == "active":
                link = await aa.link_of(pool, a)
                if link:
                    out.append({"name": a.get("display_name") or "", "link": link, "id": a["id"]})
        return out[:3]
    except Exception:
        log.warning("crm_inline: адреса недоступны", exc_info=True)
        return []


async def word_token(pool, owner_id: int) -> str:
    """Постоянный случайный токен ссылки «Проверить» для владельца."""
    token = await pool.fetchval("SELECT token FROM pact_word_links WHERE owner_id=$1", int(owner_id))
    if token:
        return token
    token = secrets.token_urlsafe(9)
    return await pool.fetchval(
        "INSERT INTO pact_word_links (owner_id, token) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET owner_id = EXCLUDED.owner_id RETURNING token",
        int(owner_id), token)


def word_text(rep: dict, seller: str = "") -> str:
    """Карточка «Держу слово» для чата. ЧИСТАЯ."""
    who = html.escape(seller) if seller else "Я"
    verb = "держит" if seller else "держу"
    return (f"🤝 <b>{who} {verb} слово</b>\n"
            f"{int(rep['kept'])} из {int(rep['closed'])} договорённостей выполнены вовремя — "
            "их подтвердили сами клиенты. Нажмите «Проверить», чтобы увидеть это у Infragram.")


async def verify_word(pool, token: str) -> Optional[str]:
    """Ответ на «Проверить»: текущие цифры прямо из базы, без слов владельца."""
    from services import pact_reputation
    owner_id = await pool.fetchval("SELECT owner_id FROM pact_word_links WHERE token=$1", token)
    if not owner_id:
        return None
    rep = await pact_reputation.for_owner(pool, int(owner_id))
    seller = await pool.fetchval(
        "SELECT company_name FROM bot_sales_personas WHERE owner_id=$1 AND COALESCE(company_name,'') <> '' "
        "ORDER BY is_active DESC LIMIT 1", int(owner_id)) or "Этот продавец"
    if not rep["shown"]:
        return (f"🔎 {html.escape(seller)}: пока меньше {pact_reputation.MIN_CLOSED} закрытых договорённостей "
                "— цифре рано верить.")
    return (f"✅ <b>Проверено Infragram</b>\n{html.escape(seller)}: выполнено вовремя {rep['kept']} из "
            f"{rep['closed']} договорённостей, подтверждённых клиентами. Нарушено: {rep['broken']}. "
            f"Сейчас в работе: {rep['pending']}.")


# ── Меню ─────────────────────────────────────────────────────────────────────

async def chat_results(pool, owner_id: int, query: str, today: date) -> list[dict]:
    """Строки для чата с человеком. Пусто — CRM тут нечего предложить."""
    ctx = await _owner_ctx(pool, owner_id)
    persona, products = ctx["persona"], ctx["products"]
    max_pct = (persona or {}).get("discount_max_percent")
    q = (query or "").strip()
    out: list[dict] = []

    if ctx["pacts_on"]:
        typed = pact_terms(q, products, today)
        quick = [typed] if typed else []
        if not q:
            quick = [{"item": p["name"], "qty": 1, "unit_cents": int(p["price_cents"]),
                      "total_cents": int(p["price_cents"]), "currency": p.get("currency"), "product": p}
                     for p in filter_products("", products)[:_MAX_QUICK]]
        elif not typed:
            quick = [{"item": p["name"], "qty": 1, "unit_cents": int(p["price_cents"]),
                      "total_cents": int(p["price_cents"]), "currency": p.get("currency"), "product": p}
                     for p in filter_products(q, products)[:_MAX_QUICK]]
        for i, p in enumerate(quick):
            token = await _draft(pool, owner_id, p)
            warn = floor_warning(p, max_pct)
            hint = warn or ("Допишите: «кофе 3 к пятнице»" if not q else
                            "Клиент получит кнопки «Верно / Не так»")
            out.append(article(f"crm-pact-{token}", "🤝 " + pact_summary(p), hint,
                               pact_text(p, ctx["seller"]), pact_buttons(token)))

    from services import sales_group
    if ctx["seller_bot"] and sales_group.enabled(persona) and (not q or wants(q, _GROUP_WORDS)
                                                               or filter_products(q, products)):
        rest = " ".join(w for w in q.split() if not wants(w, _GROUP_WORDS))
        target = next((p for p in filter_products(rest, products) if sales_group.eligible(p)), None)
        if target:
            t = sales_group.terms(persona)
            low = _money(sales_group.price_at(target["price_cents"], t["percent"], t["size"], t["size"]),
                         target.get("currency"))
            out.append(article(
                f"crm-group-{target['id']}", f"👥 Вместе дешевле: {target['name']} — до {low}",
                "Клиент зовёт друзей, цена падает для всех",
                f"👥 <b>{html.escape(target['name'])}</b> — {html.escape(_money(target['price_cents'], target.get('currency')))}\n"
                f"Соберите компанию: чем больше людей, тем дешевле каждому. "
                f"Соберётесь {sales_group.people(t['size'])} — будет <b>{html.escape(low)}</b>.",
                [[{"text": "👥 Собрать компанию", "url": sales_group.new_link(ctx["seller_bot"], target["id"])}]]))

    plain = not q or not (wants(q, _ADDR_WORDS) or wants(q, _BLIND_WORDS) or wants(q, _PROFILE_WORDS))
    if plain:
        for p in filter_products(q, products):
            buttons = []
            if ctx["seller_bot"]:
                from services.sales_showcase import product_link
                buttons = [[{"text": "Заказать", "url": product_link(ctx["seller_bot"], p["id"])}]]
            out.append(article(f"crm-prod-{p['id']}", f"📦 {p['name']} — {_money(p['price_cents'], p.get('currency'))}",
                               "Карточка товара из прайса", product_text(p), buttons))

    if (not q or wants(q, _BLIND_WORDS)) and ctx["blind_on"] and ctx["seller_bot"]:
        from services.blind_price import floor_cents
        target = (filter_products(q, products) or products or [None])[0]
        if target and floor_cents(target.get("price_cents"), max_pct) is not None:
            out.append(article(
                f"crm-blind-{target['id']}", "🤫 Пусть клиент назовёт свою цену",
                f"За «{target['name']}». Узнаете цену, только если она не ниже минимума",
                f"🤫 Хотите предложить свою цену за <b>{html.escape(target['name'])}</b>? "
                "Назовите её тайно: если она нас устроит — договоримся, если нет — никто ничего не узнает.",
                [[{"text": "Назвать свою цену", "url": f"https://t.me/{ctx['seller_bot']}?start=bp-{int(target['id'])}"}]]))

    if not q or wants(q, _ADDR_WORDS):
        for a in await _agent_links(pool, owner_id):
            out.append(article(f"crm-addr-{a['id']}", "🔗 Мой адрес представителя",
                               a["link"], f"Мой представитель на связи круглосуточно: {html.escape(a['link'])}",
                               [[{"text": "Написать", "url": a["link"]}]]))

    if not q or wants(q, _WORD_WORDS):
        from services import pact_reputation
        rep = await pact_reputation.safe_for_owner(pool, int(owner_id)) or {}
        if rep.get("shown"):
            token = await word_token(pool, owner_id)
            out.append(article("crm-word", f"🤝 Держу слово: {rep['kept']} из {rep['closed']}",
                               "Репутация из подтверждённых клиентами договорённостей, с проверкой",
                               word_text(rep, ctx["seller"]),
                               [[{"text": "Проверить", "start": f"{WORD_START}{token}"}]]))

    if (not q or wants(q, _PROFILE_WORDS)) and ctx["profile_on"] and ctx["seller_bot"]:
        out.append(article("crm-profile", "👤 Предложить сохранить данные",
                           "Клиент сам сохранит имя, телефон и адрес и решит, открыть ли их вам",
                           "Чтобы в следующий раз не вводить имя, телефон и адрес заново, сохраните их один раз — "
                           "и откройте только тем магазинам, кому захотите.",
                           [[{"text": "👤 Сохранить мои данные", "url": f"https://t.me/{ctx['seller_bot']}?start=profile"}]]))
    return out


_CLIENTS_SQL = """
SELECT c.id, COALESCE(NULLIF(c.display_name, ''), NULLIF(TRIM(CONCAT_WS(' ', c.first_name, c.last_name)), ''),
                      c.username, 'Без имени') AS name, c.username,
       (SELECT COUNT(*) FROM crm_promises pr WHERE pr.owner_id = c.owner_id AND pr.contact_id = c.id
          AND pr.status = 'open') AS open_promises,
       (SELECT dp.quote FROM deal_pacts dp WHERE dp.owner_id = c.owner_id AND dp.contact_id = c.id
          AND dp.status <> 'dismissed' ORDER BY dp.updated_at DESC LIMIT 1) AS last_pact,
       GREATEST(c.updated_at, (SELECT MAX(dp.updated_at) FROM deal_pacts dp
          WHERE dp.owner_id = c.owner_id AND dp.contact_id = c.id)) AS touched
FROM unified_contacts c
WHERE c.owner_id = $1
  AND ($2 = '' OR c.display_name ILIKE $3 OR c.first_name ILIKE $3 OR c.last_name ILIKE $3
       OR c.username ILIKE $3)
ORDER BY touched DESC NULLS LAST
LIMIT 5
"""


def _like(q: str) -> str:
    """Шаблон ILIKE: %, _ и \\ из ввода — буквально. ЧИСТАЯ."""
    v = q.strip().lstrip("@").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{v}%"


async def self_results(pool, owner_id: int, query: str) -> list[dict]:
    """Строки в своём чате с ботом: поиск клиентов. Карточка — только владельцу."""
    q = (query or "").strip()
    if q and len(q) < 2:
        return []
    rows = await pool.fetch(_CLIENTS_SQL, int(owner_id), q, _like(q))
    out = []
    for r in rows:
        bits = []
        if int(r["open_promises"] or 0):
            bits.append(f"обещаний: {int(r['open_promises'])}")
        if r["last_pact"]:
            bits.append(str(r["last_pact"])[:60])
        desc = " · ".join(bits) or (("@" + r["username"]) if r["username"] else "Карточка клиента")
        text = f"👤 <b>{html.escape(r['name'])}</b>" + (f"\n{html.escape(' · '.join(bits))}" if bits else "")
        out.append(article(f"crm-client-{r['id']}", f"👤 {r['name']}", desc, text,
                           [[{"text": "📇 Открыть карточку", "start": f"{CARD_START}{r['id']}"}]]))
    return out


# ── Нажатие клиента ──────────────────────────────────────────────────────────

async def on_press(pool, token: str, yes: bool, presser: dict) -> dict:
    """«Верно / Не так» под договорённостью. Возвращает, что показать.

    {"alert": текст} — только нажавшему; {"edit": текст, "owner_id", "owner_note"} —
    сообщение меняется у всех, владелец получает уведомление."""
    from services import deal_pacts
    from services.contacts_hub.repository import ensure_contact_by_telegram_id
    d = await pool.fetchrow("SELECT * FROM deal_pact_drafts WHERE token=$1", token)
    if not d:
        return {"alert": "Эта договорённость устарела. Попросите прислать её заново."}
    d = dict(d)
    uid = int(presser.get("id") or 0)
    if uid == int(d["owner_id"]):
        return {"alert": "Это ваша договорённость — подтверждает её клиент."}
    claimed = await pool.fetchval(
        "UPDATE deal_pact_drafts SET used_at = NOW(), used_by = $2, answer = $3 "
        "WHERE token = $1 AND used_at IS NULL RETURNING 1", token, uid, "y" if yes else "n")
    if not claimed:
        return {"alert": "На эту договорённость уже ответили."}
    name = " ".join(x for x in (presser.get("first_name"), presser.get("last_name")) if x) \
        or (("@" + presser["username"]) if presser.get("username") else "Клиент")
    terms = {"item": d.get("item"), "qty": d.get("qty"), "unit_cents": d.get("unit_cents"),
             "total_cents": d.get("total_cents"), "currency": d.get("currency"), "due": d.get("due_date")}
    summary = pact_summary(terms)
    head = f"🤝 <b>Договорённость</b>\n{html.escape(summary)}"
    if not yes:
        return {"text": head + f"\n\n✏️ {html.escape(name)} просит уточнить условия.",
                "owner_id": int(d["owner_id"]),
                "owner_note": f"✏️ {name} просит уточнить договорённость: {summary}"}
    cid = await ensure_contact_by_telegram_id(pool, int(d["owner_id"]), uid,
                                              username=presser.get("username"),
                                              first_name=presser.get("first_name"),
                                              last_name=presser.get("last_name"))
    if cid:
        row = await pool.fetchrow(
            "INSERT INTO deal_pacts (owner_id, contact_id, peer_user_id, source, quote, quote_at, who, "
            "qty, unit_cents, total_cents, currency, due_date, status, token, fingerprint, "
            "owner_confirmed_at, client_confirmed_at) VALUES ($1, $2::uuid, $3, 'manual', $4, NOW(), 'us', "
            "$5, $6, $7, $8, $9, 'agreed', $10, $11, NOW(), NOW()) "
            "ON CONFLICT (owner_id, contact_id, fingerprint) DO NOTHING RETURNING *",
            int(d["owner_id"]), str(cid), uid, summary, d.get("qty"), d.get("unit_cents"),
            d.get("total_cents"), d.get("currency"), d.get("due_date"), secrets.token_urlsafe(9),
            "inline:" + token)
        if row:
            await deal_pacts._make_promises(pool, dict(row))
    from services.crm_promises import owner_tz
    now = datetime.now(await owner_tz(pool, int(d["owner_id"])))
    return {"text": head + confirmed_line(name, now),
            "owner_id": int(d["owner_id"]), "contact_id": str(cid) if cid else None,
            "owner_note": f"✅ {name} подтвердил договорённость: {summary}. Обещание и напоминание — в CRM."}
