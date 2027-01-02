"""Синтетический проект и снимок фактов для тестов geo_os."""
from __future__ import annotations

CITIES = [("ru:moscow", "Moscow", "Москва", "ru", "Russia", "Москва", "Europe/Moscow"),
          ("ru:tver", "Tver", "Тверь", "ru", "Russia", "Тверская область", "Europe/Moscow"),
          ("de:berlin", "Berlin", "Берлин", "de", "Germany", "Berlin", "Europe/Berlin")]


def raw_design(**extra) -> dict:
    return {
        "defaults": {"name": "Новости {{CITY_NAME}}", "role": "main"},
        "roles": [{"key": "main", "title": "Создатели", "accounts": [1, 2, 3]}],
        "components": [
            {"key": "news", "kind": "channel", "title": "Новости", "settings": {"username": "geo_news_{{CITY_SLUG}}"}},
            {"key": "chat", "kind": "group", "title": "Чат", "needs": ["news"],
             "settings": {"name": "Чат {{CITY_NAME}}", "username": "geo_chat_{{CITY_SLUG}}"}}],
        "places": [{"id": i, "city": c, "city_native": n, "city_slug": i.partition(":")[2], "country_code": cc,
                    "country": country, "region": r, "language": cc, "timezone": tz}
                   for i, c, n, cc, country, r, tz in CITIES],
        "overrides": {}, "laws": {}, **extra}


def account(country: str = "RU", usable: bool = True, proxy: int | None = None) -> dict:
    return {"label": f"Аккаунт {country}", "country": country, "proxy": proxy, "usable": usable,
            "reason": None if usable else "на карантине"}


def facts(**extra) -> dict:
    return {"observed_at": "2026-12-24T00:00:00+00:00", "bindings": {}, "taken": {},
            "accounts": {"1": account("RU"), "2": account("RU"), "3": account("DE")}, **extra}


def binding(status: str = "done", *, result: str | None = "-100", seen: str | None = "2026-12-23T00:00:00+00:00",
            in_flight: bool = False, error: str | None = None, **obj) -> dict:
    """Привязка ресурса к цели запуска; `obj` меняет поля объекта каталога."""
    base = {"id": 7, "object_id": result, "title": "Новости Москва", "username": "geo_news_moskva", "about": None,
            "acc_id": 1, "right": "creator", "blocked": False, "blocked_at": None, "block_reason": None,
            "deleted": False, "doubt": None, "seen_at": seen}
    return {"source": "launch", "removed": None, "object": {**base, **obj} if result else None,
            "op": {"id": 5, "status": "running" if in_flight else "done",
                   "finished_at": None if in_flight else "2026-12-23T00:00:00+00:00", "in_flight": in_flight},
            "target": {"id": 9, "status": status, "error": error, "cancelled": False, "result_id": result,
                       "planned_username": "geo_news_moskva", "account_id": 1}}
