"""Общие рубильники платформы для функций, которые пишут клиентам.

Раньше их можно было включить только переменной окружения на сервере
(DEAL_PACT_SEND_ENABLED, CLIENT_PROFILE_ENABLED) — из мини-аппа никак. Теперь
администратор платформы переключает их в мини-аппе (CRM → «Сегодня»), значение
хранится в platform_settings и важнее переменной окружения. Пока никто не
переключал — действует переменная окружения, а без неё рубильник выключен.

Ролей и реплик может быть несколько (INFRAGRAM_ROLE), поэтому источник правды —
база: load() при старте каждого процесса, дальше значение перечитывается не
реже раза в 30 секунд (выключение доходит до всех процессов за это время).
"""
from __future__ import annotations

import logging
import time
from typing import Optional

log = logging.getLogger(__name__)

#: ключ → (переменная окружения, название, что включает)
SWITCHES: dict[str, tuple[str, str, str]] = {
    "pacts": ("DEAL_PACT_SEND_ENABLED", "Договорённости в чатах",
              "Клиенты получают договорённость с кнопками «Верно / Не так»."),
    "profile": ("CLIENT_PROFILE_ENABLED", "Профиль клиента",
                "Клиентам предлагают сохранить свои данные и самим решать, кому их открыть."),
    # Магазин «Услуги и поставщики» (services/mp_shop.py): деньги покупателей и поставщиков.
    "mp_sales": ("MP_SHOP_SALES_ENABLED", "Продажи в магазине услуг",
                 "Покупатели платят звёздами Telegram, деньги держит площадка до выдачи."),
    "mp_payouts": ("MP_SHOP_PAYOUTS_ENABLED", "Выплаты поставщикам",
                   "Поставщики подают заявку на выплату заработанного, а вы её проводите."),
    # Ответ потоком (services/draft_stream.py): клиент видит ответ сразу и как
    # он дописывается, вместо трёх-восьми секунд тишины.
    "draft_stream": ("DRAFT_STREAM_ENABLED", "Ответ потоком",
                     "Клиент видит ответ менеджера сразу и как он дописывается, "
                     "а не ждёт в тишине."),
}
#: рубильники магазина показываются в его «Модерации», а не в CRM
SHOP_KEYS = ("mp_sales", "mp_payouts")

_OVERRIDE: dict[str, bool] = {}
_TRUE = ("1", "true", "yes", "on")
_REFRESH_SEC = 30.0
_STATE: dict = {"pool": None, "at": 0.0}


def _setting_key(env_name: str) -> str:
    return "switch:" + env_name.lower()


def on(env_name: str) -> bool:
    """Включён ли рубильник: значение из мини-аппа, иначе переменная окружения."""
    _maybe_refresh()
    if env_name in _OVERRIDE:
        return _OVERRIDE[env_name]
    from config import env_text
    return env_text(env_name, "").strip().lower() in _TRUE


def _maybe_refresh() -> None:
    """Перечитать базу в фоне, если значения старше _REFRESH_SEC."""
    if _STATE["pool"] is None or time.monotonic() - _STATE["at"] < _REFRESH_SEC:
        return
    _STATE["at"] = time.monotonic()
    from services.bg_tasks import spawn
    try:
        spawn(_reload(), name="platform_switches_reload")
    except RuntimeError:
        pass  # нет цикла событий — перечитаем при следующем вызове в цикле


async def _reload() -> None:
    try:
        await load(_STATE["pool"])
    except Exception:
        log.warning("platform_switches: база недоступна, держу прежние значения", exc_info=True)


async def load(pool) -> None:
    """Подтянуть значения, выставленные в мини-аппе (при старте и раз в 30 с)."""
    from database import db
    for env_name, _t, _h in SWITCHES.values():
        val = (await db.get_platform_setting(pool, _setting_key(env_name), "")).strip().lower()
        if val in ("on", "off"):
            _OVERRIDE[env_name] = val == "on"
        else:
            _OVERRIDE.pop(env_name, None)
    _STATE["pool"], _STATE["at"] = pool, time.monotonic()


def view(shop: bool = False) -> list[dict]:
    """Рубильники одного экрана: CRM (по умолчанию) или магазина услуг."""
    return [{"key": k, "title": t, "hint": h, "on": on(env)}
            for k, (env, t, h) in SWITCHES.items() if (k in SHOP_KEYS) == shop]


async def set_switch(pool, key: str, value: bool, by_uid: Optional[int] = None) -> list[dict]:
    if key not in SWITCHES:
        raise ValueError("Неизвестный переключатель")
    from database import db
    env_name = SWITCHES[key][0]
    await db.set_platform_setting(pool, _setting_key(env_name), "on" if value else "off")
    _OVERRIDE[env_name] = bool(value)
    log.warning("platform switch %s → %s (admin %s)", env_name, "on" if value else "off", by_uid)
    return view(shop=key in SHOP_KEYS)
