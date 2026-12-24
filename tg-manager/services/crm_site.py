"""Сайт из CRM (план CRM, Р9), первая версия без ИИ.

ЗАЧЕМ. У многих небольших продавцов нет сайта: каталог живёт в боте, а
человеку из поиска или из ссылки в профиле некуда зайти и посмотреть, что
продаётся. Здесь из того, что уже есть в CRM, собирается одна страница:
название и описание бизнеса, город, товары с ценами из каталога
бота-продавца и кнопка «Написать в Telegram». Кнопка ведёт в бота с меткой
«Сайт», поэтому в недельной сводке «Откуда клиенты» видно, сколько людей
пришло со страницы и сколько из них заказали.

ПРАВИЛА.
* Публикует только владелец: команда /site в чате с Infragram показывает,
  что попадёт на страницу, и кнопку «Опубликовать». Снять — одной кнопкой.
  Пока страница не опубликована, адрес отвечает 404.
* На странице только то, что владелец сам внёс в каталог и профиль
  бота-продавца. Никаких данных клиентов, отзывов или переписки.
* Весь текст экранируется; страница статическая, без скриптов.
* Без ИИ.
"""
from __future__ import annotations

import html
import logging
import re
import secrets
from typing import Optional

log = logging.getLogger(__name__)

START_PARAM = "site"
LINK_NAME = "Сайт"
MAX_PRODUCTS = 60
_SLUG = re.compile(r"^[a-z0-9]{6,16}$")
_USERNAME = re.compile(r"^[A-Za-z0-9_]{5,32}$")

_PERSONA_SQL = """
SELECT p.id, p.company_name, p.company_about, COALESCE(p.city, '') AS city, b.bot_id, b.username
  FROM bot_sales_personas p
  LEFT JOIN managed_bots b ON b.bot_id = p.bot_id AND b.added_by = p.owner_id
                          AND b.is_active AND b.deleted_at IS NULL
 WHERE p.owner_id = $1
 ORDER BY (b.username IS NOT NULL) DESC, p.id
 LIMIT 1
"""

_PRODUCTS_SQL = f"""
SELECT name, description, price_cents, currency, in_stock
  FROM bot_sales_products
 WHERE owner_id = $1 AND persona_id = $2 AND is_active
 ORDER BY in_stock DESC, name
 LIMIT {MAX_PRODUCTS}
"""

_SITE_SQL = "SELECT slug, published FROM crm_sites WHERE owner_id = $1"
_BY_SLUG_SQL = "SELECT owner_id FROM crm_sites WHERE slug = $1 AND published"
_PUBLISH_SQL = """
INSERT INTO crm_sites (owner_id, slug, published, published_at, updated_at)
VALUES ($1, $2, $3, CASE WHEN $3 THEN NOW() END, NOW())
ON CONFLICT (owner_id) DO UPDATE
   SET published = EXCLUDED.published,
       published_at = CASE WHEN EXCLUDED.published THEN NOW() ELSE crm_sites.published_at END,
       updated_at = NOW()
RETURNING slug, published
"""
_LINK_SQL = """
INSERT INTO bot_deep_links (bot_id, name, start_param) VALUES ($1, $2, $3)
ON CONFLICT (bot_id, start_param) DO NOTHING
"""


def new_slug() -> str:
    """Случайный адрес страницы: из него ничего не узнать о владельце."""
    return secrets.token_hex(5)


def contact_url(username: Optional[str]) -> Optional[str]:
    u = (username or "").lstrip("@")
    return f"https://t.me/{u}?start={START_PARAM}" if _USERNAME.match(u) else None


def _price(cents, currency) -> str:
    try:
        v = int(cents or 0) / 100
    except (TypeError, ValueError):
        return ""
    if v <= 0:
        return ""
    num = f"{v:,.0f}" if v == int(v) else f"{v:,.2f}"
    return f"{num.replace(',', ' ')} {currency or ''}".strip()


_CSS = (
    "body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f6f6f4;"
    "color:#1d1d1b}main{max-width:760px;margin:0 auto;padding:24px 16px 48px}"
    "h1{font-size:28px;margin:0 0 4px}.city{color:#6b6b66;margin:0 0 12px}"
    ".about{white-space:pre-line;line-height:1.5;margin:0 0 20px}"
    ".cta{display:inline-block;background:#2a7ae2;color:#fff;text-decoration:none;padding:12px 20px;"
    "border-radius:10px;font-weight:600;margin:0 0 24px}"
    ".grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px}"
    ".card{background:#fff;border-radius:12px;padding:14px;border:1px solid #e6e6e1}"
    ".card h2{font-size:16px;margin:0 0 6px}.card p{font-size:14px;color:#4a4a46;margin:0 0 8px;"
    "line-height:1.4}.price{font-weight:600}.out{color:#a0a09a;font-size:13px}"
    "footer{margin-top:32px;color:#9a9a94;font-size:12px}"
)


def render(d: dict) -> str:
    """HTML страницы. ЧИСТАЯ: весь текст экранирован, скриптов нет."""
    e = html.escape
    title = d.get("company_name") or "Магазин"
    about = (d.get("company_about") or "").strip()
    summary = about if len(about) <= 160 else about[:159] + "…"
    og = (f"<meta property=\"og:type\" content=\"website\"><meta property=\"og:title\" content=\"{e(title)}\">"
          + (f"<meta name=\"description\" content=\"{e(summary)}\">"
             f"<meta property=\"og:description\" content=\"{e(summary)}\">" if summary else ""))
    parts = [f"<!DOCTYPE html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
             f"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
             f"<title>{e(title)}</title>{og}<style>{_CSS}</style></head><body><main>",
             f"<h1>{e(title)}</h1>"]
    if d.get("city"):
        parts.append(f"<p class=\"city\">{e(d['city'])}</p>")
    if d.get("company_about"):
        parts.append(f"<p class=\"about\">{e(d['company_about'])}</p>")
    if d.get("contact_url"):
        parts.append(f"<a class=\"cta\" href=\"{e(d['contact_url'])}\" rel=\"nofollow\">Написать в Telegram</a>")
    cards = []
    for p in d.get("products") or []:
        price = _price(p.get("price_cents"), p.get("currency"))
        desc = (p.get("description") or "").strip()
        desc = desc if len(desc) <= 240 else desc[:239] + "…"
        cards.append("<div class=\"card\">"
                     f"<h2>{e(p.get('name') or '')}</h2>"
                     + (f"<p>{e(desc)}</p>" if desc else "")
                     + (f"<div class=\"price\">{e(price)}</div>" if price else "")
                     + ("" if p.get("in_stock", True) else "<div class=\"out\">Нет в наличии</div>")
                     + "</div>")
    if cards:
        parts.append("<div class=\"grid\">" + "".join(cards) + "</div>")
    else:
        parts.append("<p class=\"about\">Каталог скоро появится."
                     + (" Напишите нам в Telegram, расскажем, что есть сейчас." if d.get("contact_url") else "")
                     + "</p>")
    parts.append("<footer>Страница собрана в Infragram</footer></main></body></html>")
    return "".join(parts)


async def gather(pool, owner_id: int) -> Optional[dict]:
    """Всё для страницы. None — у владельца нет бота-продавца."""
    p = await pool.fetchrow(_PERSONA_SQL, int(owner_id))
    if not p:
        return None
    products = [dict(r) for r in await pool.fetch(_PRODUCTS_SQL, int(owner_id), int(p["id"]))]
    return {"company_name": (p["company_name"] or "").strip(), "company_about": (p["company_about"] or "").strip(),
            "city": (p["city"] or "").strip(), "contact_url": contact_url(p["username"]),
            "bot_id": p["bot_id"], "products": products}


def preview(d: Optional[dict], url: Optional[str], published: bool) -> str:
    """Что владелец видит по /site. ЧИСТАЯ."""
    if not d:
        return ("Для сайта нужен бот-продавец с каталогом. Подключите его в разделе «Боты», "
                "и /site соберёт страницу из каталога.")
    n = len(d.get("products") or [])
    missing = [w for w, k in (("название", "company_name"), ("описание", "company_about"))
               if not d.get(k)]
    lines = ["<b>Сайт из CRM</b>",
             f"Название: {html.escape(d.get('company_name') or 'не указано')}",
             f"Товаров на странице: {n}",
             "Кнопка «Написать в Telegram»: " + ("ведёт в вашего бота" if d.get("contact_url")
                                                 else "нет, у бота не указано имя")]
    if not n:
        lines.append("В каталоге бота-продавца пока нет товаров: страница покажет «Каталог скоро появится».")
    if missing:
        lines.append("Не заполнено в профиле бота-продавца: " + ", ".join(missing)
                     + ". Без этого страница выглядит пустой.")
    if published and url:
        lines.append(f"\nОпубликовано: {html.escape(url)}")
    else:
        lines.append("\nСтраница пока не опубликована. На ней будет только то, что вы сами внесли "
                     "в профиль и каталог бота-продавца, без данных клиентов.")
    return "\n".join(lines)


async def state(pool, owner_id: int) -> tuple[Optional[str], bool]:
    row = await pool.fetchrow(_SITE_SQL, int(owner_id))
    return (row["slug"], bool(row["published"])) if row else (None, False)


async def set_published(pool, owner_id: int, on: bool) -> str:
    """Опубликовать или снять. Адрес сохраняется между публикациями."""
    slug, _ = await state(pool, owner_id)
    row = await pool.fetchrow(_PUBLISH_SQL, int(owner_id), slug or new_slug(), bool(on))
    if on:
        d = await gather(pool, owner_id)
        if d and d.get("bot_id") and d.get("contact_url"):
            await pool.execute(_LINK_SQL, int(d["bot_id"]), LINK_NAME, START_PARAM)
    return row["slug"]


def page_url(base: str, slug: str) -> str:
    return f"{base.rstrip('/')}/p/{slug}"


def setup_routes(app, pool) -> None:
    """Публичная страница GET /p/{slug}: только опубликованная, иначе 404."""
    from aiohttp import web

    async def site_page(request):
        slug = request.match_info.get("slug", "")
        if not _SLUG.match(slug):
            return web.Response(status=404, text="Страница не найдена")
        try:
            owner = await pool.fetchval(_BY_SLUG_SQL, slug)
            d = await gather(pool, int(owner)) if owner else None
        except Exception:
            log.exception("crm_site: страница %s", slug)
            return web.Response(status=503, text="Страница временно недоступна")
        if not d:
            return web.Response(status=404, text="Страница не найдена")
        return web.Response(text=render(d), content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "public, max-age=300",
                                     "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    app.router.add_get("/p/{slug}", site_page)
