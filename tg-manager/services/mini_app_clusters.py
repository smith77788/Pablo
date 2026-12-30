"""Кластеры ботов — маршруты мини-аппа.

Кластер — это имя группы ботов (`managed_bots.cluster`), по которому идут
сетевые рассылки и маршрутизация. Мини-апп умел ПРИСВОИТЬ боту кластер
(`/api/miniapp/bot/{bot_id}/role`), но списка кластеров, их размеров и
создания в нём не было: имя приходилось вписывать вслепую и опечатка
создавала новый «кластер» из одного бота. Список, счётчики и создание жили
только в боте («Мои кластеры»).

Это замыслы 3 и 8 docs/INTENT.md: главный интерфейс и работающий ввод с
понятным выбором вместо слепого поля.

* `GET    /api/miniapp/clusters` — кластеры владельца с числом ботов и людей.
* `POST   /api/miniapp/cluster` — создать имя кластера.
* `DELETE /api/miniapp/cluster/{name}` — убрать имя и отвязать от него ботов.
"""
from __future__ import annotations

from aiohttp import web

NAME_MAX = 64


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты кластеров."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def clusters(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            used = await pool.fetch(
                """SELECT m.cluster AS name, COUNT(*) AS bots,
                          COALESCE(SUM(aud.cnt), 0) AS people
                     FROM managed_bots m
                     LEFT JOIN LATERAL (
                        SELECT NULLIF(COUNT(*), 0) AS cnt FROM bot_users x
                         WHERE x.bot_id = m.bot_id AND x.is_active) aud ON TRUE
                    WHERE m.added_by=$1 AND m.cluster IS NOT NULL
                      AND m.is_active=TRUE
                    GROUP BY m.cluster""", int(uid))
            declared = await pool.fetch(
                "SELECT name FROM clusters WHERE owner_id=$1 ORDER BY name", int(uid))
        except Exception as exc:
            log.exception("clusters uid=%d", uid)
            return _owner_reason.response(exc)
        by_name: dict[str, dict] = {}
        for r in declared:
            by_name[str(r["name"])] = {"name": str(r["name"]), "bots": 0,
                                       "people": 0, "declared": True}
        for r in used:
            name = str(r["name"])
            item = by_name.setdefault(name, {"name": name, "declared": False})
            item["bots"] = int(r["bots"] or 0)
            item["people"] = int(r["people"] or 0)
            # Имя, которым боты уже помечены, но которого нет в списке: так
            # выглядит опечатка в слепом поле. Экран скажет это вслух.
            item.setdefault("declared", False)
        out = sorted(by_name.values(), key=lambda c: (-c["bots"], c["name"]))
        return _json_resp({"clusters": out, "name_max": NAME_MAX})

    async def cluster_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return _err("Ожидается объект с именем кластера", 400)
        name = str(body.get("name") or "").strip()[:NAME_MAX]
        if not name:
            return _err("Впишите имя кластера", 400)
        try:
            made = await pool.fetchval(
                "INSERT INTO clusters(owner_id, name) VALUES($1,$2) "
                "ON CONFLICT (owner_id, name) DO NOTHING RETURNING id",
                int(uid), name)
        except Exception as exc:
            log.exception("cluster_create uid=%d", uid)
            return _owner_reason.response(exc)
        # Повтор — не ошибка: имя уже есть и дальше всё работает так же.
        return _json_resp({"name": name, "created": bool(made)})

    async def cluster_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        name = str(request.match_info.get("name") or "").strip()[:NAME_MAX]
        if not name:
            return _err("Не указан кластер", 400)
        try:
            # Сперва отвязываем ботов, потом убираем имя: бот без кластера
            # работает, а бот с именем, которого нет, попадает в рассылку по
            # кластеру, которого владелец больше не видит.
            detached = await pool.fetchval(
                "WITH upd AS (UPDATE managed_bots SET cluster=NULL "
                "WHERE added_by=$1 AND cluster=$2 RETURNING 1) "
                "SELECT COUNT(*) FROM upd", int(uid), name)
            gone = await pool.fetchval(
                "DELETE FROM clusters WHERE owner_id=$1 AND name=$2 RETURNING 1",
                int(uid), name)
        except Exception as exc:
            log.exception("cluster_delete uid=%d", uid)
            return _owner_reason.response(exc)
        if not gone and not detached:
            return _err("Такого кластера нет", 404)
        return _json_resp({"name": name, "deleted": bool(gone),
                           "detached": int(detached or 0)})

    app.router.add_get("/api/miniapp/clusters", clusters)
    app.router.add_post("/api/miniapp/cluster", cluster_create)
    app.router.add_delete("/api/miniapp/cluster/{name}", cluster_delete)
