"""Полезные страницы для поиска: /guides и /guides/<ниша>, плюс /sitemap.xml и /robots.txt.

ЗАЧЕМ. Владелец: «если никто не будет привлекать трафик, то и продавать будет
некому». Поиск — бесплатный и постоянный источник людей, которые сами ищут
«как принимать заказы в Telegram». Здесь — по странице на нишу: кофейня,
магазин одежды, услуги по записи, доставка еды и канал-магазин. Каждая
страница отвечает на вопрос человека и ведёт в бота с меткой своей ниши
(`src-igcguide<ниша>`), чтобы утренний отчёт агента видел, какая приводит людей.

ТЕКСТ НЕ ВЫДУМЫВАЕТСЯ. Что спрашивает менеджер и когда зовёт человека — из
сценария ниши (services/sales_niche), цены тарифов и пробный период — из тех же
мест, что и счёт (services/platform_agent.product_facts). Страницы статические:
без скриптов, форм и данных пользователя. Генерации на лету нет: мусорные
страницы поиск наказывает, а человеку они ничего не дают.
"""
from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

SITE_TITLE = "Infragram — продажи в Telegram"

# slug → (ключ сценария в sales_niche или None, заголовок, вопрос человека, вступление)
GUIDES: dict[str, tuple[str | None, str, str, str]] = {
    "coffee": ("coffee", "Заказы для кофейни в Telegram",
               "Как принимать заказы кофейни в Telegram и не отвечать на каждое сообщение самому",
               "Гости пишут «латте с собой к восьми» в личку, а бариста занят. Бот кофейни "
               "принимает такой заказ сам и уточняет то, что обычно забывают."),
    "clothes": ("clothes", "Магазин одежды в Telegram",
                "Как продавать одежду в Telegram-канале, если покупатели спрашивают размер в личке",
                "В магазине одежды половина вопросов — про размер и цвет. Менеджер продаж "
                "уточняет их до заказа, а обмен и брак сразу передаёт вам."),
    "services": ("services", "Запись клиентов через Telegram",
                 "Как записывать клиентов на услуги через Telegram-бота без путаницы с временем",
                 "Салону или мастеру важно не пообещать занятое время. Менеджер собирает "
                 "услугу и удобное время и честно говорит, что запись подтвердит человек."),
    "food": ("food", "Доставка еды через Telegram",
             "Как принимать заказы доставки еды в Telegram и не терять адреса",
             "В доставке ошибка в адресе или составе стоит денег. Менеджер уточняет состав, "
             "адрес и время, а при блюдах с орехами, молоком или глютеном спрашивает про "
             "аллергию."),
    "channel-shop": (None, "Магазин из Telegram-канала",
                     "Как сделать магазин из своего Telegram-канала за несколько минут",
                     "Если товары уже выложены в канале, отдельный сайт не нужен. Пришлите боту "
                     "ссылку на канал, прайс текстом или его фото, и витрина соберётся сама."),
}


def source_of(slug: str) -> str:
    """Метка ниши для учёта источников: cguide<ниша без дефисов>. ЧИСТАЯ."""
    return "cguide" + slug.replace("-", "")[:18]


def bot_link(slug: str) -> str:
    from services import platform_acquisition as pacq
    from services.brand_injection import PROMO_USERNAME
    return pacq.start_link(PROMO_USERNAME, source_of(slug))


def _e(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


_CSS = (
    "body{margin:0;font:17px/1.6 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#1c1c1e;"
    "background:#f5f6f8}main{max-width:760px;margin:0 auto;padding:32px 16px 48px}"
    "h1{font-size:30px;line-height:1.25;margin:0 0 14px}h2{margin:30px 0 10px;font-size:21px}"
    "li{margin:6px 0}.muted{color:#6b6b70;font-size:15px}a{color:#2a8bf2}"
    ".btn{display:inline-block;background:#2a8bf2;color:#fff;text-decoration:none;padding:12px 20px;"
    "border-radius:12px;font-weight:600;margin:14px 0}"
    "@media (prefers-color-scheme:dark){body{background:#111;color:#eee}.muted{color:#a0a0a6}}"
)


def _page(title: str, description: str, body: str, canonical: str = "") -> str:
    canon = f'<link rel="canonical" href="{_e(canonical)}">' if canonical else ""
    return (f'<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{_e(title)}</title><meta name=\"description\" content=\"{_e(description)}\">"
            f"{canon}<style>{_CSS}</style></head><body><main>{body}</main></body></html>")


def _steps(slug: str) -> list[str]:
    from services.sales_niche import NICHES
    key = GUIDES[slug][0]
    if key is None:
        return ["Откройте бота Infragram по кнопке ниже.",
                "Пришлите ссылку на свой канал, прайс текстом или фото прайса.",
                "Проверьте витрину: новые товары из канала попадут в неё сами, «продано» их снимет.",
                "Дайте покупателям ссылку на витрину: они выбирают товар и отправляют номер кнопкой."]
    niche = NICHES[key]
    fields = ", ".join(niche.get("order_fields") or [])
    return ["Откройте бота Infragram и подключите своего бота по токену из @BotFather.",
            f"В мастере менеджера продаж выберите «{niche['title'].split(' ', 1)[-1]}».",
            "Добавьте свой прайс и часы работы: цены менеджер берёт только из прайса.",
            f"При заказе менеджер спросит: {fields}." if fields else
            "Проверьте, какие вопросы менеджер задаёт при заказе."]


def render_guide(slug: str, base_url: str = "") -> str:
    """Страница ниши. ЧИСТАЯ (кроме чтения фактов о тарифах)."""
    from services import platform_agent
    from services.sales_niche import NICHES
    key, h1, question, intro = GUIDES[slug]
    niche = NICHES.get(key or "", {})
    rules = (niche.get("fields") or {}).get("order_rules", "")
    handoff = (niche.get("fields") or {}).get("handoff_triggers", "")
    steps = "".join(f"<li>{_e(s)}</li>" for s in _steps(slug))
    facts = "".join(f"<p>{_e(line)}</p>" for line in platform_agent.product_facts().split("\n")[1:])
    link = _e(bot_link(slug))
    body = (f"<h1>{_e(question)}</h1><p>{_e(intro)}</p>"
            f'<a class="btn" href="{link}">Попробовать в Telegram</a>'
            f"<h2>Как настроить</h2><ol>{steps}</ol>")
    if rules:
        body += f"<h2>Что менеджер уточняет сам</h2><p>{_e(rules)}</p>"
    if handoff:
        body += (f"<h2>Когда зовёт вас</h2><p>Если клиент пишет про {_e(handoff)}, менеджер "
                 f"передаёт разговор человеку. На вопрос «вы бот?» он честно отвечает, что он "
                 f"ИИ-помощник.</p>")
    body += (f"<h2>Сколько стоит</h2>{facts}"
             f'<a class="btn" href="{link}">Открыть бота</a>'
             f'<p class="muted"><a href="/guides">Все инструкции</a> · <a href="/pricing">Цены</a></p>')
    canonical = f"{base_url}/guides/{slug}" if base_url else ""
    return _page(f"{h1} — Infragram", question, body, canonical)


def render_index(base_url: str = "") -> str:
    items = "".join(f'<li><a href="/guides/{_e(s)}">{_e(g[2])}</a></li>' for s, g in GUIDES.items())
    body = (f"<h1>Как продавать в Telegram: инструкции по нишам</h1>"
            f"<p>Короткие инструкции: как принимать заказы и вести клиентов в Telegram с помощью "
            f"бота и ИИ-менеджера продаж Infragram.</p><ul>{items}</ul>"
            f'<p class="muted"><a href="/pricing">Цены и тарифы</a></p>')
    return _page(SITE_TITLE, "Инструкции: заказы, запись и магазин в Telegram с ботом и ИИ-менеджером.",
                 body, f"{base_url}/guides" if base_url else "")


def sitemap(base_url: str) -> str:
    urls = [f"{base_url}/pricing", f"{base_url}/guides"] + [f"{base_url}/guides/{s}" for s in GUIDES]
    locs = "".join(f"<url><loc>{_e(u)}</loc></url>" for u in urls)
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</urlset>')


def robots(base_url: str) -> str:
    lines = ["User-agent: *", "Allow: /guides", "Allow: /pricing", "Disallow: /api/",
             "Disallow: /miniapp"]
    if base_url:
        lines.append(f"Sitemap: {base_url}/sitemap.xml")
    return "\n".join(lines) + "\n"


def _base() -> str:
    from config import env_text
    base = env_text("PUBLIC_BASE_URL").strip().rstrip("/")
    return base if base.startswith("https://") else ""


def add_routes(app) -> None:
    from aiohttp import web
    cache = {"Cache-Control": "public, max-age=3600"}

    async def index(_request: web.Request) -> web.Response:
        return web.Response(text=render_index(_base()), content_type="text/html", headers=cache)

    async def guide(request: web.Request) -> web.Response:
        slug = request.match_info.get("slug", "")
        if slug not in GUIDES:
            raise web.HTTPNotFound()
        try:
            body = render_guide(slug, _base())
        except Exception:
            log.warning("guide_pages: страница не собралась slug=%s", slug, exc_info=True)
            raise web.HTTPFound("/pricing")
        return web.Response(text=body, content_type="text/html", headers=cache)

    async def sitemap_xml(_request: web.Request) -> web.Response:
        base = _base()
        if not base:
            raise web.HTTPNotFound()
        return web.Response(text=sitemap(base), content_type="application/xml", headers=cache)

    async def robots_txt(_request: web.Request) -> web.Response:
        return web.Response(text=robots(_base()), content_type="text/plain", headers=cache)

    app.router.add_get("/guides", index)
    app.router.add_get("/guides/{slug}", guide)
    app.router.add_get("/sitemap.xml", sitemap_xml)
    app.router.add_get("/robots.txt", robots_txt)
