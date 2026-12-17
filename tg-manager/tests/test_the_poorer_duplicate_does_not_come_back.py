"""Шесть удалённых путей не должны вернуться — ни руками, ни «на будущее».

29.11.2026 из слоя мини-аппа удалены шесть ручек, к которым не вело ни одной
двери и каждая из которых умела МЕНЬШЕ живого пути рядом:

  * `GET /api/miniapp/my_activity` — последние 50 строк журнала операций без
    смещения и без итога, то есть страница, выданная за весь журнал. Экран
    «Журнал действий» ходит в `/api/miniapp/audit`: тот страницами и с
    честным итогом.
  * `POST /api/miniapp/workflow/create` — беднее живого `POST
    /api/miniapp/workflows` (у того шаблон, тексты и привязка бота).
  * `GET /api/miniapp/ranking/positions`, `/ranking/alerts`, `/ranking/stats`
    — каждый отдавал подмножество свода `/api/miniapp/ranking`, к которому и
    ходит экран «Рейтинг».
  * `POST /api/miniapp/ranking/track` — алиас того же обработчика, что
    `POST /api/miniapp/ranking/keywords`.

ЗАЧЕМ сторож. Удобный мёртвый дубль не безобиден: агент, подключающий движок к
экрану, выбирает функцию по имени и подписи, а не по тому, кого уже зовут. В
этом продукте так уже уходили данные — все три реализации слияния контактов
удаляли вторую запись вместо переноса полей, и выбирали ту, что выглядела
удобнее. Поэтому возврат любого из этих путей — красное, а не «мелочь».

Почему удаление безопасно: ни один экран не звал их НИ РАЗУ за всю историю
репозитория (`git log -S` по mini_app/ — пусто), значит и долгий кэш мини-аппа
в Telegram их не спросит.
"""
from __future__ import annotations

import os
import re

from tests.miniapp_source import api_routes

GONE = (
    "/api/miniapp/my_activity",
    "/api/miniapp/workflow/create",
    "/api/miniapp/ranking/positions",
    "/api/miniapp/ranking/alerts",
    "/api/miniapp/ranking/stats",
    "/api/miniapp/ranking/track",
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_routes_are_gone_from_the_router():
    routes = api_routes()
    back = [p for p in GONE if p in routes]
    assert not back, (
        "вернулся путь без двери, который умеет меньше живого рядом: "
        + ", ".join(back))


def test_the_routes_are_gone_from_the_snapshot():
    """Слепок — то, по чему сверяют потерю маршрута; он обязан быть согласен."""
    snap = open(os.path.join(ROOT, "tests", "miniapp_routes_snapshot.txt"),
                encoding="utf-8").read()
    back = [p for p in GONE if re.search(rf"^\w+ {re.escape(p)}$", snap, re.M)]
    assert not back, "слепок помнит удалённые пути: " + ", ".join(back)


def test_the_living_paths_are_still_there():
    """Контроль: мерка смотрит на живой роутер, а не на пустоту.

    Без этого «путей нет» было бы правдой и при сломанном разборе.
    """
    routes = api_routes()
    for p in ("/api/miniapp/ranking",
              "/api/miniapp/ranking/keywords",
              "/api/miniapp/ranking/history/{keyword_id}",
              "/api/miniapp/audit",
              "/api/miniapp/workflows"):
        assert p in routes, f"живой путь пропал вместе с дублями: {p}"


def test_no_handler_body_is_left_behind():
    """Обработчик без маршрута — тот же мёртвый дубль, просто без адреса."""
    import glob

    srcs = {os.path.basename(f): open(f, encoding="utf-8").read()
            for f in glob.glob(os.path.join(ROOT, "services", "*.py")) + glob.glob(os.path.join(ROOT, "services", "op_drivers", "*.py"))}
    for name in ("async def user_activity_log(", "async def workflow_create(",
                 "async def ranking_positions(", "async def ranking_alerts(",
                 "async def ranking_stats("):
        where = [f for f, s in srcs.items() if name in s]
        assert not where, f"остался обработчик {name.strip()}…: {where}"
    # А живой тёзка с другим именем остаться обязан.
    assert "async def workflow_create_plural(" in srcs["mini_app_workflows.py"], (
        "удалён живой обработчик вместо дубля")
