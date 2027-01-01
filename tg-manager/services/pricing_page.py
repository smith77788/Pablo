"""Публичная страница с ценами: /pricing.

ЗАЧЕМ. Корень сайта уводит в мини-апп, а мини-апп открывается только через
Telegram. Человек, пришедший по ссылке из поста, статьи или от знакомого, не
видел ни цен, ни того, что продукт делает, пока не запустит бота. Эта страница
отвечает на три вопроса до входа: что я получу, сколько это стоит и как
попробовать бесплатно.

ЦИФРЫ НЕ ПИШУТСЯ РУКАМИ. Цены и лимиты тарифов — services/tiers.py, скидки за
срок — config.PERIOD_DISCOUNTS, бесплатный уровень — bot/utils/tariffs.py и
services/free_quota.py, длина триала — services/trial.py, способы оплаты —
services/sub_pay_methods.py, курс звёзд — настройка оплаты. Поменяли цену в
окружении — страница показывает новую, расходиться с /subscription нечему
(та же беда, что описана у tariffs.plan_matrix: витрина, написанная руками,
обещала не то, что продаётся).

Страница статическая: без скриптов, форм и данных пользователя. Кнопки ведут
в бота со стартовой меткой `src-igcpricing`, чтобы учёт источников видел, что
человек пришёл с этой страницы.
"""
from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

START_PARAM = "src-igcpricing"  # кампания «pricing» в учёте источников (platform_acquisition)

# Что продукт делает для продавца — теми же словами, что и выбор цели в
# онбординге (services/onboarding.GOALS), чтобы страница не обещала больше.
_USES: tuple[tuple[str, str], ...] = (
    ("🛍 Магазин из вашего канала",
     "Пришлите боту ссылку на канал, прайс или его фото — витрина соберётся сама. "
     "Бот отвечает покупателям и принимает заказы."),
    ("🤖 ИИ-менеджер в вашем боте",
     "Готовые настройки под кофейню, одежду, услуги и электронику. Менеджер "
     "отвечает клиентам, когда вы заняты, а диалоги видны во «Входящих»."),
    ("📇 Клиенты в CRM",
     "Стадии сделок и напоминания, когда пора написать клиенту."),
)


def _bot_url() -> str:
    from services.brand_injection import PROMO_USERNAME
    return f"https://t.me/{PROMO_USERNAME}?start={START_PARAM}"


def _stars(usd: float) -> int:
    """Цена в звёздах или 0, если Stars сейчас не продаются."""
    try:
        from bot.handlers import subscription as sh
        from services import sub_pay_methods as spm
        return sh.stars_amount(usd) if spm.on(spm.STARS) else 0
    except Exception:
        log.warning("pricing_page: stars price unavailable", exc_info=True)
        return 0


def facts() -> dict:
    """Все цифры страницы из их источников. ЧИСТАЯ относительно окружения."""
    from bot.utils import tariffs
    from config import PERIOD_DISCOUNTS
    from services import free_quota, sub_pay_methods, tiers, trial

    plans = []
    for t in tiers.TIERS:
        usd = tiers.price_usd(t)
        plans.append({"key": t, "name": tiers.name(t), "emoji": tiers.emoji(t),
                      "usd": usd, "stars": _stars(usd), "cap": tiers.cap_label(t)})
    return {
        "plans": plans,
        "trial_days": trial.trial_days(),
        "discounts": {m: d for m, d in sorted(PERIOD_DISCOUNTS.items()) if d > 0},
        "free": {"bots": tariffs.format_limit(tariffs.resource_limit("bots", "free")),
                 "channels": tariffs.format_limit(tariffs.resource_limit("channels", "free")),
                 "ops": free_quota.monthly_limit()},
        "pay": sub_pay_methods.label(),
        "bot_url": _bot_url(),
    }


def _e(v) -> str:
    return html.escape(str(v), quote=True)


def render(f: dict) -> str:
    """HTML страницы по снимку facts(). ЧИСТАЯ."""
    trial_days = int(f.get("trial_days") or 0)
    cta = (f"Попробовать {trial_days} дней бесплатно" if trial_days > 0
           else "Открыть бота")
    uses = "".join(f"<div class='card'><h3>{_e(t)}</h3><p>{_e(d)}</p></div>"
                   for t, d in _USES)
    rows = []
    for p in f.get("plans") or []:
        stars = (f"<div class='muted'>или {int(p['stars']):,} ⭐ в месяц</div>".replace(",", " ")
                 if p.get("stars") else "")
        rows.append(
            f"<div class='card plan'><h3>{_e(p['emoji'])} {_e(p['name'])}</h3>"
            f"<div class='price'>{_e(p['usd'])} $<span> / мес</span></div>{stars}"
            f"<p>Все возможности, {_e(p['cap'])} Telegram</p></div>")
    disc = f.get("discounts") or {}
    disc_line = ""
    if disc:
        parts = ", ".join(f"{_e(m)} мес. — −{_e(d)} %" for m, d in disc.items())
        disc_line = f"<p class='muted'>Оплата на срок дешевле: {parts}.</p>"
    fr = f.get("free") or {}
    free_line = (f"<p class='muted'>Без подписки бесплатно навсегда: до {_e(fr.get('bots'))} "
                 f"ботов, до {_e(fr.get('channels'))} каналов и {_e(fr.get('ops'))} "
                 f"действий в месяц.</p>") if fr else ""
    trial_line = (f"<p>Первые {trial_days} дней все возможности открыты бесплатно: "
                  f"подключите бота или аккаунт, карта не нужна.</p>" if trial_days > 0 else "")
    pay = f"<p class='muted'>Оплата: {_e(f.get('pay'))}.</p>" if f.get("pay") else ""
    url = _e(f.get("bot_url") or "")
    return f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Infragram — цены и тарифы</title>
<meta name="description" content="Бот-магазин и ИИ-менеджер для вашего Telegram-канала. Тарифы от {_e(min((p['usd'] for p in f.get('plans') or []), default=''))} $ в месяц, пробный период бесплатно.">
<style>
body{{margin:0;font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#1c1c1e;background:#f5f6f8}}
main{{max-width:880px;margin:0 auto;padding:32px 16px 48px}}
h1{{font-size:30px;line-height:1.2;margin:0 0 12px}} h2{{margin:36px 0 12px;font-size:22px}}
h3{{margin:0 0 6px;font-size:18px}} p{{margin:6px 0}} .muted{{color:#6b6b70;font-size:14px}}
.grid{{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}}
.card{{background:#fff;border-radius:14px;padding:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
.price{{font-size:28px;font-weight:700}} .price span{{font-size:15px;font-weight:400;color:#6b6b70}}
.btn{{display:inline-block;background:#2a8bf2;color:#fff;text-decoration:none;padding:12px 20px;border-radius:12px;font-weight:600;margin-top:12px}}
@media (prefers-color-scheme:dark){{body{{background:#111;color:#eee}}.card{{background:#1e1e20;box-shadow:none}}.muted,.price span{{color:#a0a0a6}}}}
</style></head><body><main>
<h1>Бот-магазин и ИИ-менеджер для вашего Telegram-канала</h1>
<p>Infragram отвечает покупателям, принимает заказы и ведёт клиентов, пока вы заняты.</p>
<a class="btn" href="{url}">{_e(cta)}</a>
<h2>Что вы получаете</h2><div class="grid">{uses}</div>
<h2>Тарифы</h2>{trial_line}<div class="grid">{''.join(rows)}</div>
{disc_line}{free_line}{pay}
<a class="btn" href="{url}">{_e(cta)}</a>
</main></body></html>"""


def add_routes(app) -> None:
    from aiohttp import web

    async def pricing(request: web.Request) -> web.Response:
        try:
            body = render(facts())
        except Exception:
            # Страница для гостей: без цифр лучше отправить в бота, чем 500.
            log.warning("pricing_page: render failed", exc_info=True)
            raise web.HTTPFound(_bot_url())
        return web.Response(text=body, content_type="text/html",
                            headers={"Cache-Control": "public, max-age=300"})

    app.router.add_get("/pricing", pricing)
