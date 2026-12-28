"""«🔭 Радар ниши» в мини-аппе: каталог чужих ресурсов и присутствие в них.

Логика — services/niche_radar.py, работа — операции `niche_scan` и
`niche_presence` в op_worker. Здесь только двери: кампания, запуск поиска,
список найденного, запуск присутствия и журнал действий. Чужая кампания —
«не найдено».
"""
from __future__ import annotations

from aiohttp import web

# Причина ручного пропуска: по ней «Вернуть» отличает решение владельца от
# пропуска по правилам радара.
_MANUAL_SKIP = "убрано вручную"


def setup_routes(app: web.Application, pool) -> None:
    from services import niche_radar as nr
    from services import operation_bus as _obus
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
        _page_meta, _safe_count, bad_body_response, log,
    )
    from services.security import validate_integer

    async def _niche_body(request):
        try:
            data = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return None, (bad if bad is not None else _err("Не удалось разобрать запрос", 400))
        if not isinstance(data, dict):
            return None, _err("Не удалось разобрать запрос", 400)
        return data, None

    async def _own(uid: int, cid) -> dict | None:
        return await nr.get_campaign(pool, uid, cid)

    async def niche_overview(request: web.Request) -> web.Response:
        """Кампании ниши с итогами: сколько нашли, вступили, что сделали."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            # Страницами и с общим числом: было жёсткое LIMIT 50, и кампании
            # старше пятидесятой для экрана не существовали.
            limit = _list_limit(request, 20, 100)
            offset = _list_offset(request)
            total = await _safe_count(
                pool, "SELECT COUNT(*) FROM niche_campaigns "
                      "WHERE owner_id=$1 AND status <> 'archived'", uid)
            rows = await pool.fetch(
                "SELECT * FROM niche_campaigns WHERE owner_id=$1 AND status <> 'archived' "
                "ORDER BY created_at DESC, id DESC LIMIT $2 OFFSET $3", uid, limit, offset)
            items = []
            for r in rows:
                d = dict(r)
                d["stats"] = await nr.campaign_stats(pool, uid, int(d["id"]))
                d["tone_ru"] = nr.TONE_RU.get(d["tone"], d["tone"])
                items.append(d)
            accounts = int(await pool.fetchval(
                "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active "
                "AND session_str IS NOT NULL", uid) or 0)
        except Exception as exc:
            log.exception("niche_overview uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать сводку по нише.")
        return _json_resp({"campaigns": items, "accounts": accounts,
                           "page": _page_meta(offset, limit, len(items), total),
                           "tones": [{"key": k, "label": v} for k, v in nr.TONE_RU.items()]})

    async def niche_save(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _niche_body(request)
        if bad is not None:
            return bad
        try:
            c = nr.clean_campaign(data)
            cid = await nr.save_campaign(pool, uid, c, data.get("id") or None)
        except nr.NicheError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("niche_save uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Ниша не сохранена.")
        return _json_resp({"ok": True, "id": cid})

    async def niche_keywords(request: web.Request) -> web.Response:
        """Какие запросы уйдут в поиск — показать ДО запуска."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _niche_body(request)
        if bad is not None:
            return bad
        try:
            c = nr.clean_campaign(data)
        except nr.NicheError as exc:
            return _err(str(exc), 400)
        ai = await nr.ai_keywords(c["niche"], c["geo"]) if data.get("ai") else []
        words = nr.expand_keywords(c["niche"], c["geo"], c["keywords"] + ai)
        return _json_resp({"keywords": words, "ai": ai})

    async def _submit(uid: int, op_type: str, params: dict, label: str, total: int):
        return await _obus.submit(pool, uid, op_type, params, total_items=total, label=label)

    async def niche_scan(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        c = await _own(uid, request.match_info.get("cid"))
        if not c:
            return _err("Кампания не найдена", 404)
        try:
            op_id = await _submit(uid, "niche_scan", {"campaign_id": int(c["id"])},
                                  f"Радар ниши: {c['title']}"[:120], 1)
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception:
            log.exception("niche_scan uid=%s cid=%s", uid, c["id"])
            return _err("Не удалось поставить поиск в очередь", 500)
        return _json_resp({"ok": True, "op_id": op_id})

    async def niche_presence(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data, bad = await _niche_body(request)
        if bad is not None:
            return bad
        c = await _own(uid, request.match_info.get("cid"))
        if not c:
            return _err("Кампания не найдена", 404)
        actions = [a for a in (data.get("actions") or []) if a in ("join", "comment", "reaction")]
        if not actions:
            return _err("Выберите хотя бы одно действие", 400)
        ready = int(await pool.fetchval(
            "SELECT COUNT(*) FROM niche_assets WHERE owner_id=$1 AND campaign_id=$2 "
            "AND status IN ('found','joined')", uid, int(c["id"])) or 0)
        if not ready:
            return _err("В каталоге нет ресурсов — сначала запустите поиск", 400)
        acc_count = validate_integer(data.get("acc_count"), min_val=1, max_val=10) or 3
        limit = validate_integer(data.get("limit"), min_val=1, max_val=60) or 12
        params = {"campaign_id": int(c["id"]), "actions": actions,
                  "acc_count": int(acc_count), "limit": int(limit)}
        try:
            op_id = await _submit(uid, "niche_presence", params,
                                  f"Присутствие в нише: {c['title']}"[:120], int(limit))
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception:
            log.exception("niche_presence uid=%s cid=%s", uid, c["id"])
            return _err("Не удалось поставить присутствие в очередь", 500)
        return _json_resp({"ok": True, "op_id": op_id, "targets": min(ready, int(limit))})

    async def niche_assets(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        c = await _own(uid, request.match_info.get("cid"))
        if not c:
            return _err("Кампания не найдена", 404)
        q = request.rel_url.query
        limit = validate_integer(q.get("limit", "50"), min_val=1, max_val=100) or 50
        offset = validate_integer(q.get("offset", "0"), min_val=0) or 0
        status = str(q.get("status") or "")
        try:
            data = await nr.list_assets(pool, uid, int(c["id"]), status=status,
                                        limit=int(limit), offset=int(offset))
        except Exception as exc:
            log.exception("niche_assets uid=%s cid=%s", uid, c["id"])
            return _owner_reason.response(
                exc, fallback="Не удалось собрать материалы ниши.")
        data["stats"] = await nr.campaign_stats(pool, uid, int(c["id"]))
        return _json_resp(data)

    async def niche_log(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        c = await _own(uid, request.match_info.get("cid"))
        if not c:
            return _err("Кампания не найдена", 404)
        lim = _list_limit(request, 60, 200)
        off = _list_offset(request)
        rows = await pool.fetch(
            """SELECT a.kind, a.status, a.detail, a.created_at, n.title, n.username
                 FROM niche_asset_actions a JOIN niche_assets n ON n.id = a.asset_id
                WHERE a.owner_id=$1 AND n.campaign_id=$2
                ORDER BY a.created_at DESC, a.id DESC LIMIT $3 OFFSET $4""",
            uid, int(c["id"]), lim, off)
        total = await _safe_count(pool,
            """SELECT COUNT(*) FROM niche_asset_actions a
                 JOIN niche_assets n ON n.id = a.asset_id
                WHERE a.owner_id=$1 AND n.campaign_id=$2""", uid, int(c["id"]))
        return _json_resp({"items": [dict(r) for r in rows],
                           **_page_meta(off, lim, len(rows), total)})

    async def niche_asset_skip(request: web.Request) -> web.Response:
        """Убрать ресурс из работы: не наша тема, не хотим туда."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            aid = int(request.match_info["aid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        res = await pool.execute(
            "UPDATE niche_assets SET status='skipped', skip_reason=$3 "
            "WHERE id=$1 AND owner_id=$2", aid, uid, _MANUAL_SKIP)
        if res == "UPDATE 0":
            return _err("Ресурс не найден", 404)
        return _json_resp({"ok": True})

    async def niche_asset_unskip(request: web.Request) -> web.Response:
        """Вернуть в работу ресурс, убранный вручную («Не наше» по ошибке).

        Раньше «Не наше» было необратимым. Возвращается только то, что убрал
        сам владелец: пропуск по правилам радара (мало участников и т.п.)
        отсюда не снимается. Статус — тот, что был бы без пропуска: если флот
        уже вступал, «Вступили», иначе «Найден».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            aid = int(request.match_info["aid"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        row = await pool.fetchrow(
            "UPDATE niche_assets SET skip_reason='', "
            "status=CASE WHEN joined_at IS NOT NULL THEN 'joined' ELSE 'found' END "
            "WHERE id=$1 AND owner_id=$2 AND status='skipped' AND skip_reason=$3 "
            "RETURNING status", aid, uid, _MANUAL_SKIP)
        if not row:
            return _err("Этот ресурс не убирали вручную — возвращать нечего", 404)
        return _json_resp({"ok": True, "status": row["status"],
                           "status_ru": nr.STATUS_RU.get(row["status"], row["status"])})

    async def niche_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        c = await _own(uid, request.match_info.get("cid"))
        if not c:
            return _err("Кампания не найдена", 404)
        await pool.execute("DELETE FROM niche_campaigns WHERE id=$1 AND owner_id=$2",
                           int(c["id"]), uid)
        return _json_resp({"ok": True})

    app.router.add_get("/api/miniapp/niche/overview", niche_overview)
    app.router.add_post("/api/miniapp/niche/campaign", niche_save)
    app.router.add_post("/api/miniapp/niche/keywords", niche_keywords)
    app.router.add_get("/api/miniapp/niche/campaign/{cid}/assets", niche_assets)
    app.router.add_get("/api/miniapp/niche/campaign/{cid}/log", niche_log)
    app.router.add_post("/api/miniapp/niche/campaign/{cid}/scan", niche_scan)
    app.router.add_post("/api/miniapp/niche/campaign/{cid}/presence", niche_presence)
    app.router.add_post("/api/miniapp/niche/campaign/{cid}/delete", niche_delete)
    app.router.add_post("/api/miniapp/niche/asset/{aid}/skip", niche_asset_skip)
    app.router.add_post("/api/miniapp/niche/asset/{aid}/unskip", niche_asset_unskip)
