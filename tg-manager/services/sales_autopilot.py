"""«Сделки на автопилоте»: одно место для всего, что бот делает за владельца.

ЗАЧЕМ. Договорённости, тайная цена, профиль клиента, репутация и адрес
представителя появились в четырёх разных местах: команда /agent в главном
боте, длинная форма «Менеджера продаж», карточка клиента и настройки
сервера. Владелец не знал, что они есть и где их включить. Здесь — один
экран: три переключателя простыми словами, что увидит клиент, и цифры.

Переключатели — на всех персонах владельца сразу (бот-продавец у бизнеса
обычно один, а «включить у одного и забыть у другого» — та же путаница).
Общие рубильники сервера (DEAL_PACT_SEND_ENABLED, CLIENT_PROFILE_ENABLED)
остаются выключателем администратора: пока он выключен, экран так и
пишет, чтобы владелец не гадал, почему ничего не происходит.
"""
from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger(__name__)

# key → (колонка персоны, заголовок, что увидит клиент)
SWITCHES = {
    "pacts": ("pact_autopropose_enabled", "Бот фиксирует договорённости",
              "Клиент согласился — бот присылает «3 шт × 50 = 150, к пт. Верно?». "
              "После «Верно» у вас обещание с напоминанием."),
    "blind": ("blind_price_enabled", "Клиент называет свою цену",
              "Тайно: не ниже вашего минимума — сделка, ниже — никто ничего не узнает."),
    "sealed": ("blind_price_sealed", "Цена с печатью, без торга",
               "Цена сделки выбрана и запечатана заранее, клиент называет максимум и платит "
               "запечатанную цену. Занижать незачем, после сделки клиент проверяет печать."),
    "group": ("group_buy_enabled", "Вместе дешевле: клиенты зовут друзей",
              "Клиент собирает компанию на товар, и с каждым новым человеком цена снижается для всех, "
              "до вашей макс. скидки. Бот сам считает людей, напоминает и создаёт заказы."),
    "wallet": ("wallet_enabled", "Клиенты продают друзьям",
               "После покупки бот даёт клиенту личную ссылку. Друг по ней купил — клиенту доля на баланс, "
               "он сам уменьшит его следующий заказ. Деньгами баланс не выводится."),
    "agents": ("agent_deals_enabled", "Сделки с ИИ-помощниками клиентов",
               "Помощник клиента берёт прайс и договаривается через посредника по цене с "
               "печатью, без торга. Заказ приходит вам, только когда сам клиент подтвердит "
               "сделку в боте."),
    "profile": ("client_profile_enabled", "Клиент хранит свои данные",
                "После заказа клиент один раз сохраняет имя, телефон и адрес и сам открывает их вам."),
}

# Числа механики — рядом с её переключателем: (колонка, подпись, от, до).
FIELDS = {
    "group": [("group_buy_percent", "Скидка полной компании, % (0 = как макс. скидка)", 0, 90),
              ("group_buy_size", "Человек в компании", 2, 50),
              ("group_buy_hours", "Сколько часов собирается", 1, 168)],
    "wallet": [("wallet_percent", "Клиенту с заказа друга, %", 0, 50),
               ("wallet_max_percent", "Балансом можно закрыть, % заказа", 0, 100)],
}

# Статичные запросы на каждую колонку: имя колонки не собирается из ввода.
_SET_SQL = {
    "pacts": "UPDATE bot_sales_personas SET pact_autopropose_enabled = $2 WHERE owner_id = $1",
    "blind": "UPDATE bot_sales_personas SET blind_price_enabled = $2 WHERE owner_id = $1",
    "sealed": "UPDATE bot_sales_personas SET blind_price_sealed = $2 WHERE owner_id = $1",
    "group": "UPDATE bot_sales_personas SET group_buy_enabled = $2 WHERE owner_id = $1",
    "wallet": "UPDATE bot_sales_personas SET wallet_enabled = $2 WHERE owner_id = $1",
    "agents": "UPDATE bot_sales_personas SET agent_deals_enabled = $2 WHERE owner_id = $1",
    "profile": "UPDATE bot_sales_personas SET client_profile_enabled = $2 WHERE owner_id = $1",
}

_STATE_SQL = ("SELECT id, discount_max_percent, pact_autopropose_enabled, blind_price_enabled, "
              "blind_price_sealed, agent_deals_enabled, client_profile_enabled, bot_id, "
              "group_buy_enabled, group_buy_percent, group_buy_size, group_buy_hours, "
              "wallet_enabled, wallet_percent, wallet_max_percent FROM bot_sales_personas WHERE owner_id = $1")


def platform_on(key: str) -> bool:
    """Общий рубильник администратора для функции, которая пишет клиентам."""
    if key == "pacts":
        from services import deal_pacts
        return deal_pacts.send_enabled()
    if key == "profile":
        from services import client_profile
        return client_profile.enabled()
    return True


def switch_view(key: str, personas: list[dict], platform: bool) -> dict:
    """Строка переключателя для экрана. ЧИСТАЯ."""
    col, title, hint = SWITCHES[key]
    on = bool(personas) and all(bool(p.get(col)) for p in personas)
    note = None
    if not personas:
        note = "Нужен бот-продавец."
    elif key == "sealed" and not all(p.get("blind_price_enabled") for p in personas):
        note = "Работает вместе с «Клиент называет свою цену»."
    elif key == "agents" and not any(p.get("bot_id") for p in personas):
        note = "Подключите бота к менеджеру продаж: через него клиент подтвердит сделку."
    elif key == "group" and not any(p.get("bot_id") for p in personas):
        note = "Подключите бота к менеджеру продаж: компании собираются в нём."
    elif key == "group" and not any(int(p.get("group_buy_percent") or 0) or int(p.get("discount_max_percent") or 0)
                                    for p in personas):
        note = "Задайте скидку полной компании: ниже неё цена не упадёт."
    elif key == "wallet" and not any(p.get("bot_id") for p in personas):
        note = "Подключите бота к менеджеру продаж: ссылки клиентов ведут в него."
    elif key == "wallet" and not any(int(p.get("wallet_percent") or 0) for p in personas):
        note = "Задайте, сколько клиент получает с заказа друга."
    elif key in ("blind", "sealed") and not any(int(p.get("discount_max_percent") or 0) > 0 for p in personas):
        note = "Нужна макс. скидка в «Менеджере продаж»: от неё считается минимум."
    elif on and not platform:
        note = "Включено у вас, ждёт администратора Infragram."
    return {"key": key, "title": title, "hint": hint, "on": on, "note": note,
            "works": on and platform and note is None,
            "fields": [{"k": k, "label": label, "min": lo, "max": hi, "value": int(personas[0].get(k) or 0)}
                       for k, label, lo, hi in FIELDS.get(key, [])] if personas else []}


async def state(pool, owner_id: int) -> dict:
    from services import pact_reputation
    from services import crm_today
    personas = [dict(r) for r in await pool.fetch(_STATE_SQL, int(owner_id))]
    out = {"today": await crm_today.safe_for_owner(pool, int(owner_id)),
           "has_persona": bool(personas),
           "switches": [switch_view(k, personas, platform_on(k)) for k in SWITCHES]}
    # Адрес посредника для ИИ-помощников клиентов — у включённого переключателя.
    agents = await _agent_link(pool, personas, out["switches"])
    for sw in out["switches"]:
        sw["link"] = agents if sw["key"] == "agents" else None
        sw["stat"] = await _growth_stat(pool, int(owner_id), sw["key"])
    try:
        out["agreed"] = int(await pool.fetchval(
            "SELECT COUNT(*) FROM deal_pacts WHERE owner_id = $1 AND status = 'agreed'", int(owner_id)) or 0)
    except Exception:
        log.warning("sales_autopilot: счёт договорённостей не удался", exc_info=True)
        out["agreed"] = 0
    rep = await pact_reputation.safe_for_owner(pool, int(owner_id)) or {}
    out["word"] = rep.get("line")
    out["word_kept"], out["word_closed"] = rep.get("kept"), rep.get("closed")
    out["word_shown"] = bool(rep.get("shown"))
    out["word_need"] = (None if rep.get("shown") else
                        f"Появится после {pact_reputation.MIN_CLOSED} закрытых договорённостей")
    out["addresses"] = await _addresses(pool, int(owner_id))
    out["agent_purposes"] = agent_purposes()
    out["agent_hosts"] = await host_state(pool, int(owner_id))
    from services import crm_inline
    out["inline"] = await crm_inline.safe_examples(
        pool, int(owner_id), any(a.get("status") == "active" and a.get("link") for a in out["addresses"]),
        out["word_shown"])
    return out


async def _growth_stat(pool, owner_id: int, key: str) -> Optional[str]:
    """Что механика уже принесла — строкой под её переключателем."""
    if key not in ("group", "wallet"):
        return None
    try:
        from services import sales_group, sales_wallet
        if key == "wallet":
            return await sales_wallet.stats_line(pool, owner_id)
        return sales_group.stats_line(await sales_group.stats(pool, owner_id))
    except Exception:
        log.warning("sales_autopilot: итог %s не посчитан", key, exc_info=True)
        return None


async def _agent_link(pool, personas: list[dict], switches: list[dict]) -> Optional[str]:
    """Адрес посредника (services/deal_mediator_http), если переключатель включён:
    его владелец даёт клиентам или ставит на сайт."""
    sw = next((s for s in switches if s["key"] == "agents" and s["on"]), None)
    bot = next((p.get("bot_id") for p in personas if p.get("bot_id")), None)
    if not sw or not bot:
        return None
    try:
        from services.integration_origin import configured_origin
        name = await pool.fetchval("SELECT username FROM managed_bots WHERE bot_id=$1", int(bot))
        origin = configured_origin()
        if name and origin:
            return f"{origin}/deal/{name}/offer"
    except Exception:
        log.warning("sales_autopilot: адрес посредника не собран", exc_info=True)
    return None


_STATUS = {"active": "работает", "paused": "на паузе",
           "suspended": "приостановлен из-за жалоб, ждёт проверки"}


async def _addresses(pool, owner_id: int) -> list[dict]:
    try:
        from services import agent_address as aa
        rows = await aa.my_addresses(pool, owner_id)
        return [{"id": int(a["id"]), "name": a.get("display_name") or "",
                 "link": await aa.link_of(pool, a), "status": a.get("status"),
                 "status_label": _STATUS.get(a.get("status"), a.get("status") or "")}
                for a in rows[:5]]
    except Exception:
        log.warning("sales_autopilot: адреса представителя недоступны", exc_info=True)
        return []


async def host_state(pool, owner_id: int) -> dict:
    """Есть ли куда поставить новый адрес, и что может администратор.

    {free, admin, candidates}: free — есть бот-хозяин с местом; admin —
    смотрит администратор платформы; candidates — его боты, которых можно
    сделать хозяином прямо в мини-аппе (владелец 21.12.2026: «всё в первую
    очередь из мини-аппа», а хозяина назначала только команда /agent_hosts)."""
    from services import agent_address as aa
    out = {"free": True, "admin": int(owner_id) in aa.admin_ids(), "candidates": []}
    try:
        out["free"] = aa.pick_host(await aa.list_hosts(pool)) is not None
        if out["admin"] and not out["free"]:
            out["candidates"] = await aa.host_candidates(pool, int(owner_id))
    except Exception:
        log.warning("sales_autopilot: боты-хозяева недоступны", exc_info=True)
    return out


async def make_host(pool, owner_id: int, bot_id: int) -> dict:
    """Администратор делает своего бота хозяином адресов из мини-аппа."""
    from services import agent_address as aa
    if int(owner_id) not in aa.admin_ids():
        raise ValueError("Назначать ботов для адресов может только администратор")
    if not await aa.add_host(pool, int(owner_id), int(bot_id)):
        raise ValueError("Нужен ваш активный бот из списка ботов")
    return await host_state(pool, int(owner_id))


def agent_purposes() -> list[dict]:
    """Согласия адреса для формы в мини-аппе: обязательное и по желанию."""
    from services import agent_address as aa
    return [{"key": k, "text": t, "required": k in aa.REQUIRED_PURPOSES} for k, t in aa.PURPOSES.items()]


def candidate_slugs(name: str, about: str = "") -> list[str]:
    """Имя адреса из имени владельца и запасные варианты с цифрой. ЧИСТАЯ."""
    from services import agent_address as aa
    base = aa.suggest_slug(name, about)
    out = [base] + [f"{base[:30]}{i}" for i in range(2, 10)]
    return [s for s in out if aa.validate_slug(s)[0]]


async def _prices(pool, owner_id: int) -> list[dict]:
    """Цены для адреса — из прайса бота-продавца, чтобы не вводить второй раз."""
    from services.bot_sales_persona import catalog_currency, list_personas, list_products
    out: list[dict] = []
    for persona in (await list_personas(pool, int(owner_id)))[:1]:
        for p in await list_products(pool, int(persona["id"]), active_only=True):
            if int(p.get("price_cents") or 0) > 0:
                out.append({"name": p.get("name") or "", "cents": int(p["price_cents"]),
                            "currency": catalog_currency(persona)})
    return out[:30]


async def create_agent(pool, owner_id: int, *, name: str, about: str, preset: str,
                       purposes: list[str]) -> list[dict]:
    """Адрес представителя за минуту прямо из мини-аппа (как /agent в боте)."""
    from services import agent_address as aa
    preset = preset if preset in ("collect", "prices") else "collect"
    prices = await _prices(pool, owner_id) if preset == "prices" else []
    if preset == "prices" and not prices:
        raise aa.AddressError("В прайсе бота-продавца пока нет цен — выберите «Собирать заявки».")
    rules = aa.default_rules(preset, prices=prices)
    last = None
    for slug in candidate_slugs(name, about):
        if not await aa.slug_free(pool, slug, int(owner_id)):
            continue
        try:
            await aa.create_address(pool, int(owner_id), name=name, about=about, slug=slug,
                                    kind="business", rules=rules, purposes=purposes)
            return await _addresses(pool, int(owner_id))
        except aa.AddressError as e:
            last = e
            if "занято" not in str(e):
                raise
    raise last or aa.AddressError("Не нашлось свободного имени адреса — напишите имя чуть иначе.")


async def pause_agent(pool, owner_id: int, address_id: int, paused: bool) -> list[dict]:
    from services import agent_address as aa
    if not await aa.set_paused(pool, int(owner_id), int(address_id), bool(paused)):
        raise ValueError("Сейчас это сделать нельзя")
    return await _addresses(pool, int(owner_id))


async def set_switch(pool, owner_id: int, key: str, on: bool) -> Optional[dict]:
    sql = _SET_SQL.get(key)
    if sql is None:
        raise ValueError("Неизвестный переключатель")
    await pool.execute(sql, int(owner_id), bool(on))
    return await state(pool, owner_id)


async def set_field(pool, owner_id: int, field: str, value) -> dict:
    """Число механики — на всех персонах владельца сразу, как и переключатель."""
    from services import bot_sales_persona as bsp
    spec = next((f for fs in FIELDS.values() for f in fs if f[0] == field), None)
    if spec is None:
        raise ValueError("Неизвестная настройка")
    _, label, lo, hi = spec
    try:
        v = int(str(value).strip())
    except ValueError:
        raise ValueError(f"{label}: нужно целое число") from None
    if not lo <= v <= hi:
        raise ValueError(f"{label}: от {lo} до {hi}")
    for p in await bsp.list_personas(pool, int(owner_id)):
        await bsp.update_persona(pool, p["id"], int(owner_id), **{field: v})
    return await state(pool, owner_id)
