"""Шаблоны операций: «сохранить как шаблон» и запуск из шаблона (ТЗ 27.05, раздел 05).

ТЗ требует у каждой операции «save as template» и повторяемость: сделали
удачную волну — запустили такую же завтра, на другой экосистеме. Шаблон —
тип операции и её настройки под именем (таблица op_templates, schema_v731).

Запуск из шаблона идёт той же дверью шины (operation_bus.submit), что любой
запуск: тариф, предохранители, окно двойного нажатия и предпросмотр
(маршрут в services/op_preview.PREVIEW_ROUTES, до submit он только читает).
Цели — те же, что в шаблоне, или общий выбор целей (channel_select /
account_select, services/target_sets.py), который middleware уже превратил
в список id владельца. Шире шаблона сверх RETARGET_GROWTH_FLOOR запуск не
растёт: он идёт мимо экрана действия с его лимитами.

Типы с отдельной проверкой копии (публикация каталога, развёртывание
проекта, публикация сообщества) в шаблон не сохраняются: у них своя
сверка при повторе, и обходить её шаблоном нельзя.
"""
from __future__ import annotations

import json
import logging

from aiohttp import web

log = logging.getLogger(__name__)

NAME_MAX = 60
MAX_TEMPLATES = 100
_SPECIAL = frozenset({"deploy_network", "community_publish"})


def _stored_params(raw) -> dict:
    try:
        p = raw if isinstance(raw, dict) else json.loads(raw or "{}")
    except (TypeError, ValueError):
        p = {}
    return p if isinstance(p, dict) else {}


def can_template(op_type: str) -> bool:
    from services import operation_bus as obus

    return (op_type in obus.OP_REGISTRY and op_type not in _SPECIAL
            and op_type not in obus.CATALOG_PUBLICATION_TYPES)


def setup_routes(app: web.Application, pool) -> None:
    from services import op_params_view as opv
    from services import operation_bus as obus
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def _body(request):
        try:
            data = await request.json()
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    async def save_template(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            op_id = int(request.match_info["op_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор операции", 400)
        data = await _body(request)
        if data is None:
            return _err("Некорректный запрос", 400)
        name = str(data.get("name") or "").strip()
        if not name or len(name) > NAME_MAX:
            return _err(f"Назовите шаблон: от 1 до {NAME_MAX} знаков", 400)
        try:
            row = await pool.fetchrow(
                "SELECT op_type, params, total_items FROM operation_queue WHERE id=$1 AND owner_id=$2",
                op_id, uid)
            if not row:
                return _err("Не найдено", 404)
            if not can_template(row["op_type"]):
                return _err("Эту операцию в шаблон не сохранить: у её повтора своя проверка", 400)
            params = opv.clone_params(row["op_type"], _stored_params(row["params"]), None)
            count = await pool.fetchval("SELECT COUNT(*) FROM op_templates WHERE owner_id=$1", uid)
            if int(count or 0) >= MAX_TEMPLATES:
                return _err(f"Шаблонов уже {MAX_TEMPLATES}. Удалите ненужные", 409)
            tpl_id = await pool.fetchval(
                "INSERT INTO op_templates (owner_id, name, op_type, params, total_items, source_op) "
                "VALUES ($1, $2, $3, $4::jsonb, $5, $6) ON CONFLICT (owner_id, name) DO NOTHING RETURNING id",
                uid, name, row["op_type"], json.dumps(params, ensure_ascii=False),
                int(row["total_items"] or 0), op_id)
            if tpl_id is None:
                return _err("Шаблон с таким именем уже есть", 409)
            return _json_resp({"ok": True, "id": tpl_id})
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("шаблоны операций: save_template упал")
            return _owner_reason.response(exc)

    async def list_templates(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await pool.fetch(
                "SELECT id, name, op_type, params, total_items, created_at FROM op_templates "
                "WHERE owner_id=$1 ORDER BY created_at DESC, id DESC LIMIT $2", uid, MAX_TEMPLATES)
        except Exception as exc:
            log.exception("шаблоны операций: list_templates упал")
            return _owner_reason.response(exc)
        out = []
        for r in rows:
            title = str((obus.OP_REGISTRY.get(r["op_type"]) or {}).get("description") or r["op_type"])
            rt = opv.retarget_field(_stored_params(r["params"]))
            out.append({"id": r["id"], "name": r["name"], "op_type": r["op_type"], "title": title,
                        "total_items": int(r["total_items"] or 0), "retarget": rt[1] if rt else None,
                        "created_at": r["created_at"].isoformat() if r["created_at"] else None})
        return _json_resp({"templates": out})

    async def delete_template(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tpl_id = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный шаблон", 400)
        try:
            gone = await pool.fetchval(
                "DELETE FROM op_templates WHERE id=$1 AND owner_id=$2 RETURNING id", tpl_id, uid)
        except Exception as exc:
            log.exception("шаблоны операций: delete_template упал")
            return _owner_reason.response(exc)
        return _json_resp({"ok": True}) if gone else _err("Не найдено", 404)

    async def launch_template(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tpl_id = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный шаблон", 400)
        data = await _body(request)
        if data is None:
            return _err("Некорректный запрос", 400)
        try:
            row = await pool.fetchrow(
                "SELECT name, op_type, params, total_items FROM op_templates WHERE id=$1 AND owner_id=$2",
                tpl_id, uid)
            if not row:
                return _err("Не найдено", 404)
            if not can_template(row["op_type"]):
                return _err("Этот тип операций из шаблона больше не запускается", 400)
            try:
                params = opv.clone_params(row["op_type"], _stored_params(row["params"]), data.get("changes"))
            except ValueError as exc:
                return _err(str(exc), 400)
            total = int(row["total_items"] or 0)
            new_targets = [k for k, _ in opv.RETARGET_FIELDS if k in data]
            if new_targets:
                rt = opv.retarget_field(params)
                if rt is None or new_targets != [rt[0]]:
                    return _err("У этой операции цели задаются по-другому — на другие цели её не запустить", 400)
                old_ids = params[rt[0]]
                try:
                    ids = await opv.owned_retarget_ids(pool, uid, rt[0], data[rt[0]])
                except ValueError as exc:
                    return _err(str(exc), 400)
                if len(ids) > max(len(old_ids), opv.RETARGET_GROWTH_FLOOR):
                    return _err(f"Целей {len(ids)} — больше, чем в шаблоне ({len(old_ids)}). "
                                "Запустите с экрана действия: там свои ограничения", 400)
                params[rt[0]] = ids
                if total == len(old_ids):
                    total = len(ids)
            params["from_template"] = tpl_id
            try:
                new_id = await obus.submit(pool, uid, row["op_type"], params, total_items=total,
                                           label=f"Шаблон «{row['name']}»"[:120])
            except PermissionError as exc:
                return _err(str(exc) or "Требуется подписка", 403)
            except ValueError:
                return _err("Этот тип операций больше не поддерживается", 400)
            return _json_resp({"ok": True, "new_id": new_id})
        except Exception as exc:
            log.exception("шаблоны операций: launch_template упал")
            return _owner_reason.response(exc)

    app.router.add_post("/api/miniapp/operation/{op_id}/save_template", save_template)
    app.router.add_get("/api/miniapp/op_templates", list_templates)
    app.router.add_delete("/api/miniapp/op_template/{tpl_id}", delete_template)
    app.router.add_post("/api/miniapp/op_template/{tpl_id}/launch", launch_template)
