"""Рабочие пространства, папки чатов и память ассистента — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 13 маршрутов трёх блоков про
обустройство рабочего места владельца.

* `/api/miniapp/workspace*` — пространства: список, создание, карточка с
  участниками, приглашение, вход по приглашению, исключение участника и
  выход. Приглашение живёт ограниченное время
  (`tests/test_workspace_invite_expires.py`), а участники обязаны быть видны
  в приложении (`tests/test_workspace_members_visible_in_app.py`).
* `/api/miniapp/chatlist_folders*` — папки чатов: список, создание, удаление.
* `/api/miniapp/ai_memory*` — заметки ассистента: список, добавление,
  удаление.

Вместе с обработчиками уехал словарь `_WS_REMOVE_ERR` — РУССКИЕ причины
отказа при исключении участника вместе с кодом ответа, по одной на каждый
исход движка. Он на уровне `setup_routes`, а не внутри обработчика, потому
что причина отказа — часть договора экрана с ручкой, и держать её рядом с
единственным её читателем честнее, чем прятать в тело.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import uuid

import asyncpg
from aiohttp import web

# Типы записей ИИ-памяти. Ассистент видит тип рядом с текстом записи
# (ai_memory.format_for_prompt), поэтому «правило» и «заметка» для него разные.
_MEM_KINDS = ("note", "instruction", "fact", "rule")


def _memory_fields(body: dict) -> tuple[dict, str | None]:
    """Проверить и привести поля записи; вторым — текст ошибки для экрана."""
    from services.ai_memory import _normalize_tags
    mem_body = str(body.get("body") or "").strip()
    if not mem_body:
        return {}, "Заполните содержимое"
    if len(mem_body) > 8000:
        return {}, "Слишком длинно: не больше 8000 знаков"
    title = str(body.get("title") or "").strip()
    if len(title) > 180:
        return {}, "Заголовок длиннее 180 знаков"
    kind = str(body.get("kind") or "note").strip()
    if kind not in _MEM_KINDS:
        return {}, "Неизвестный тип записи"
    tags = body.get("tags")
    if not isinstance(tags, (list, str)) and tags is not None:
        tags = None
    return {"body": mem_body, "title": title, "kind": kind,
            "tags": _normalize_tags(tags), "pinned": bool(body.get("pinned"))}, None


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты пространств, папок чатов и памяти ассистента."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
        _safe_count,
        _safe_fetch, log,
    )
    from services.security import validate_string

    def workspace_unavailable() -> web.Response:
        response = _err("Рабочие пространства временно недоступны. Повторите через несколько секунд.", 503)
        response.headers.update({"Cache-Control": "no-store", "Retry-After": "2"})
        return response

    _workspace_unavailable_errors = (
        ConnectionError, TimeoutError, asyncpg.PostgresConnectionError,
        asyncpg.CannotConnectNowError, asyncpg.AdminShutdownError,
        asyncpg.CrashShutdownError,
    )

    _WS_REMOVE_ERR = {
        "forbidden": ("Исключать участников может только владелец или "
                      "администратор пространства", 403),
        "not_found": ("Участник не найден", 404),
        "owner": ("Владельца пространства исключить нельзя — пространство "
                  "осталось бы без хозяина", 400),
        "self": ("Себя исключить нельзя: выйдите из пространства", 400),
    }

    async def ai_memory_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            # Поиск по заголовку, тексту и тегам и фильтр по типу. Итог считается
            # тем же фильтром, что и страница, — иначе «Показать ещё» врёт.
            q = (request.query.get("q") or "").strip()[:100]
            kind = (request.query.get("kind") or "").strip()
            if kind and kind not in _MEM_KINDS:
                kind = ""
            like = "%" + q.replace("\\", "").replace("%", "").replace("_", "") + "%"
            tag = q.lower().lstrip("#")
            rows = await pool.fetch(
                "SELECT id, kind, title, body, tags, pinned, source, created_at, updated_at "
                "FROM botmother_memory WHERE owner_id=$1 AND ($2 = '' OR kind = $2) "
                "AND ($3 = '' OR title ILIKE $4 OR body ILIKE $4 OR $5 = ANY(tags)) "
                "ORDER BY pinned DESC, updated_at DESC, id DESC LIMIT $6 OFFSET $7",
                uid, kind, q, like, tag,
                _list_limit(request, 50, 1000), _list_offset(request),
            )
            total = await _safe_count(pool,
                "SELECT COUNT(*) FROM botmother_memory WHERE owner_id=$1 "
                "AND ($2 = '' OR kind = $2) "
                "AND ($3 = '' OR title ILIKE $4 OR body ILIKE $4 OR $5 = ANY(tags))",
                uid, kind, q, like, tag)
            pinned_total = await _safe_count(pool,
                "SELECT COUNT(*) FROM botmother_memory WHERE owner_id=$1 AND pinned", uid)
            return _json_resp({"total": total, "pinned_total": pinned_total, "memories": [
                {
                    **dict(r),
                    "tags": list(r["tags"] or []),
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
                }
                for r in rows
            ]})
        except Exception as exc:
            log.exception("ai_memory_list uid=%d", uid)
            return _owner_reason.response(exc)

    async def ai_memory_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        fields, err = _memory_fields(body if isinstance(body, dict) else {})
        if err:
            return _err(err, 400)
        try:
            from services import ai_memory as _aim
            item = await _aim.remember(
                pool, uid, fields["body"], title=fields["title"], kind=fields["kind"],
                tags=fields["tags"], source="miniapp", pinned=fields["pinned"])
            return _json_resp({"id": item.id})
        except Exception as exc:
            log.exception("ai_memory_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def ai_memory_update(request: web.Request) -> web.Response:
        """Правка записи. Раньше запись можно было только удалить и написать
        заново — опечатка в инструкции ассистенту стоила потери закрепления."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mem_id = int(request.match_info["mem_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор записи", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        body = body if isinstance(body, dict) else {}
        try:
            cur = await pool.fetchrow(
                "SELECT kind, title, body, tags, pinned FROM botmother_memory "
                "WHERE id=$1 AND owner_id=$2", mem_id, uid)
            if not cur:
                return _err("Запись не найдена", 404)
            merged = {"kind": cur["kind"], "title": cur["title"], "body": cur["body"],
                      "tags": list(cur["tags"] or []), "pinned": cur["pinned"]}
            merged.update({k: v for k, v in body.items() if k in merged})
            fields, err = _memory_fields(merged)
            if err:
                return _err(err, 400)
            await pool.execute(
                "UPDATE botmother_memory SET kind=$3, title=$4, body=$5, tags=$6, "
                "pinned=$7, updated_at=NOW() WHERE id=$1 AND owner_id=$2",
                mem_id, uid, fields["kind"], fields["title"], fields["body"],
                fields["tags"], fields["pinned"])
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("ai_memory_update uid=%d mem=%d", uid, mem_id)
            return _owner_reason.response(exc)

    async def ai_memory_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mem_id = int(request.match_info["mem_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор записи", 400)
        try:
            await pool.execute(
                "DELETE FROM botmother_memory WHERE id=$1 AND owner_id=$2", mem_id, uid
            )
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("ai_memory_delete uid=%d mem=%d", uid, mem_id)
            return _owner_reason.response(exc)

    async def chatlist_folders_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        rows = await _safe_fetch(pool,
            """SELECT id, title, chat_count, chat_ids, status, invite_link, error,
                      instance_id, join_count, created_at
                 FROM chatlist_folders WHERE owner_id=$1
                ORDER BY created_at DESC, id DESC
                LIMIT $2 OFFSET $3""", uid, _list_limit(request, 100, 2000),
            _list_offset(request))
        out = []
        for r in (rows or []):
            d = dict(r)
            d["created_at"] = d["created_at"].isoformat() if d.get("created_at") else None
            # Состав нужен экрану для «Собрать заново»: та же подборка с правкой.
            d["chat_ids"] = [int(x) for x in (d.get("chat_ids") or [])]
            out.append(d)
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM chatlist_folders WHERE owner_id=$1", uid)
        return _json_resp({"ok": True, "folders": out, "total": total})

    async def chatlist_folder_create(request: web.Request) -> web.Response:
        """Собрать папку из своих каналов/чатов и поставить экспорт ссылки в очередь.

        Пригодность набора проверяем СРАЗУ (пусто/слишком много/непригодные) —
        отказ до операции; сам экспорт ссылки идёт операцией (сессия аккаунта,
        баноопасность, Premium-гейт Telegram)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        from services import chatlist_folders as cf

        # Разрешаем два источника набора: явные chat_ids ИЛИ узлы связки.
        chat_ids = list(body.get("chat_ids") or [])
        instance_id = body.get("instance_id")
        # Своя карта каналов: id строки И telegram channel_id → channel_id.
        # Соглашение ref_id в узлах связки неоднозначно (id строки vs channel_id),
        # поэтому резолвим против ОБОИХ и берём настоящий channel_id.
        owned_rows = await _safe_fetch(pool,
            "SELECT id, channel_id, title FROM managed_channels WHERE owner_id=$1", uid)
        by_row_id, by_chan_id, owned_ids = {}, {}, set()
        for r in (owned_rows or []):
            cid = int(r["channel_id"])
            owned_ids.add(cid)
            by_chan_id[cid] = cid
            by_row_id[int(r["id"])] = cid

        # Сборка из связки: если явных чатов нет, а есть instance_id — тянем узлы
        # (owner-scoped) и резолвим их ref_id в свои каналы. Так «развернул
        # связку → раздал папку» становится одной цепочкой, а не двумя экранами.
        auto_title = None
        if not chat_ids and instance_id:
            from services import network_builder as _nb

            detail = await _nb.get_instance_detail(pool, uid, int(instance_id))
            if not detail:
                return _err("Связка не найдена", 404)
            auto_title = (detail.get("instance") or {}).get("name")
            for n in detail.get("nodes") or []:
                if str(n.get("node_type") or "").lower() not in ("channel", "group", "supergroup", "chat"):
                    continue
                ref = n.get("ref_id")
                try:
                    ref = int(ref)
                except (TypeError, ValueError):
                    continue
                cid = by_chan_id.get(ref) or by_row_id.get(ref)
                if cid:
                    chat_ids.append(cid)
            if not chat_ids:
                return _err("В связке нет ваших каналов, пригодных для папки.", 400)

        # Отбор своих чатов, запись папки и постановка экспорта — одна дорога
        # со связками модулей (op_chain «создал каналы → собрал папку»).
        try:
            r = await cf.submit_folder(pool, uid, chat_ids,
                                       body.get("title") or auto_title or "Подборка",
                                       acc_id=body.get("acc_id"), instance_id=instance_id)
        except PermissionError as exc:
            # Отказ по тарифу — не сбой: честный 403 с причиной, чтобы платная
            # функция не выглядела сломанной.
            return _err(str(exc) or "Требуется подписка", 403)
        if not r.get("ok"):
            return _err(r.get("reason") or "Папку собрать не удалось", r.get("status") or 400)
        return _json_resp({"ok": True, "folder_id": r["folder_id"], "op_id": r["op_id"],
                           "chat_count": r["chat_count"]})

    async def chatlist_folder_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            fid = int(request.match_info["folder_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор папки", 400)
        row = await pool.fetchrow(
            "DELETE FROM chatlist_folders WHERE id=$1 AND owner_id=$2 RETURNING id",
            fid, uid)
        if not row:
            return _err("Папка не найдена", 404)
        return _json_resp({"ok": True})

    async def workspaces_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await pool.fetch(
                """SELECT w.id, w.name, w.description,
                          (SELECT COUNT(*) FROM workspace_members WHERE workspace_id=w.id) AS member_count,
                          wm.role
                   FROM workspaces w
                   JOIN workspace_members wm ON wm.workspace_id=w.id AND wm.user_id=$1
                   WHERE w.is_active=TRUE ORDER BY w.created_at DESC""",
                uid,
            )
        except _workspace_unavailable_errors:
            return workspace_unavailable()
        except Exception as exc:
            log.exception("workspaces_list uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({"workspaces": [
            {
                "id": r["id"], "name": r["name"] or "",
                "description": r["description"] or "",
                "member_count": int(r["member_count"] or 0),
                "role": r["role"] or "member",
            }
            for r in rows
        ]})

    async def create_workspace(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
            name = str(body.get("name", "")).strip()[:100]
            description = str(body.get("description", "")).strip()[:500]
        except Exception:
            return _err("Неверное тело запроса", 400)
        if not name:
            return _err("Укажите название рабочего пространства", 400)
        request_id = None
        if body.get("request_id") is not None:
            raw_key = body.get("request_id")
            if not isinstance(raw_key, str) or len(raw_key) != 36:
                return _err("Некорректный ключ запроса", 400)
            try:
                request_id = uuid.UUID(raw_key)
            except ValueError:
                return _err("Некорректный ключ запроса", 400)
        from database.db import WorkspaceCreateConflict, create_workspace as create_workspace_with_owner
        try:
            ws_id = await create_workspace_with_owner(pool, uid, name, description or None,
                                                       request_id=request_id)
        except WorkspaceCreateConflict:
            return _err("Запрос уже обработан с другими данными или пространство удалено. "
                        "Проверьте список и откройте форму заново.", 409)
        except _workspace_unavailable_errors:
            return workspace_unavailable()
        except Exception as exc:
            log.exception("create_workspace uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "ws_id": ws_id})

    async def leave_workspace(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ws_id = int(request.match_info["ws_id"])
            if not 0 < ws_id < 2**63:
                raise ValueError
        except (KeyError, ValueError):
            return _err("Неверный идентификатор рабочего пространства", 400)
        try:
            from database.db import record_manual_action

            async with pool.acquire() as conn:
                async with conn.transaction():
                    # Serialize changes to this workspace with its owner-delete
                    # path. Check membership again under a row lock so a removal
                    # or role change cannot leave a stale decision.
                    owner_id = await conn.fetchval(
                        "SELECT owner_id FROM workspaces WHERE id=$1 AND EXISTS ("
                        "SELECT 1 FROM workspace_members WHERE workspace_id=$1 AND user_id=$2"
                        ") FOR UPDATE", ws_id, uid,
                    )
                    if owner_id is None:
                        return _err("Вы не участник", 404)
                    role = await conn.fetchval(
                        "SELECT role FROM workspace_members WHERE workspace_id=$1 AND user_id=$2 FOR UPDATE",
                        ws_id, uid,
                    )
                    if not role:
                        return _err("Вы не участник", 404)
                    is_owner = uid == owner_id
                    if is_owner != (role == "owner"):
                        return _err("Роль изменилась. Обновите карточку пространства.", 409)
                    if is_owner:
                        deleted = await conn.fetchval(
                            "DELETE FROM workspaces WHERE id=$1 AND owner_id=$2 RETURNING id",
                            ws_id, uid,
                        )
                        action, target = "workspace_delete", f"ws:{ws_id}"
                    else:
                        deleted = await conn.fetchval(
                            "DELETE FROM workspace_members WHERE workspace_id=$1 AND user_id=$2 RETURNING id",
                            ws_id, uid,
                        )
                        action, target = "workspace_member_leave", f"ws:{ws_id} user:{uid}"
                    if deleted is None:
                        return _err("Вы не участник", 404)
                    await record_manual_action(conn, uid, action, target=target, require_audit=True)
            return _json_resp({"ok": True})
        except _workspace_unavailable_errors:
            return workspace_unavailable()
        except Exception as exc:
            log.exception("leave_workspace uid=%d ws=%d", uid, ws_id)
            return _owner_reason.response(exc)

    async def workspace_detail(request: web.Request) -> web.Response:
        """Load active workspace, membership and counters from one DB snapshot."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ws_id = int(request.match_info["ws_id"])
            if not 0 < ws_id < 2**63:
                raise ValueError
        except (KeyError, ValueError):
            return _err("Неверный идентификатор рабочего пространства", 400)
        try:
            from database.db import WORKSPACE_INVITE_ROLES, WORKSPACE_INVITE_TTL_DAYS

            # All member data is reachable only through a visible workspace.
            # Separate reads could span a role change and contradict each other.
            row = await pool.fetchrow(
                """
                WITH visible_workspace AS MATERIALIZED (
                    SELECT w.id, w.name, w.description, w.created_at, viewer.role
                    FROM workspaces w
                    JOIN workspace_members viewer
                      ON viewer.workspace_id=w.id AND viewer.user_id=$2
                    WHERE w.id=$1 AND w.is_active=TRUE
                )
                SELECT w.*,
                       (SELECT COUNT(*) FROM workspace_invites wi
                        WHERE wi.workspace_id=w.id AND wi.uses_left>0
                          AND now() < COALESCE(wi.expires_at,
                              wi.created_at + make_interval(days => $3::int))) AS live_invites,
                       (SELECT json_agg(json_build_object(
                                   'user_id', m.user_id, 'role', m.role,
                                   'username', u.username, 'first_name', u.first_name,
                                   'joined_at', m.joined_at)
                                   ORDER BY m.joined_at, m.user_id)
                        FROM workspace_members m
                        LEFT JOIN platform_users u ON u.user_id=m.user_id
                        WHERE m.workspace_id=w.id) AS members
                FROM visible_workspace w
                """,
                ws_id, uid, WORKSPACE_INVITE_TTL_DAYS,
            )
            if not row:
                return _err("Пространство не найдено", 404)
            members = row["members"]
            if isinstance(members, str):
                members = json.loads(members)
            role = row["role"]
            return _json_resp({
                "workspace": {
                    "id": ws_id,
                    "name": row["name"] or "",
                    "description": row["description"] or "",
                    "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                },
                "my_role": role,
                "can_invite": role in WORKSPACE_INVITE_ROLES,
                "invite_ttl_days": WORKSPACE_INVITE_TTL_DAYS,
                "live_invites": row["live_invites"],
                "members": [
                    {
                        "user_id": m["user_id"],
                        "role": m["role"] or "member",
                        "username": m["username"] or "",
                        "first_name": m["first_name"] or "",
                        "joined_at": datetime.fromisoformat(m["joined_at"]).astimezone(timezone.utc).isoformat()
                                     if m["joined_at"] else None,
                        "is_me": int(m["user_id"]) == int(uid),
                    }
                    for m in (members or [])
                ],
            })
        except _workspace_unavailable_errors:
            return workspace_unavailable()
        except Exception as exc:
            log.exception("workspace_detail uid=%d ws=%d", uid, ws_id)
            return _owner_reason.response(exc)

    async def workspace_invite_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ws_id = int(request.match_info["ws_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор рабочего пространства", 400)
        try:
            from database.db import WORKSPACE_INVITE_TTL_DAYS, create_workspace_invite

            # Право приглашать проверяет сама create_workspace_invite — она
            # единственный источник правды и для бота тоже.
            code = await create_workspace_invite(pool, ws_id, uid)
            if code is None:
                return _err("Приглашать может только владелец или администратор "
                            "пространства", 403)
            return _json_resp({"ok": True, "code": code,
                               "ttl_days": WORKSPACE_INVITE_TTL_DAYS, "uses": 5})
        except Exception as exc:
            log.exception("workspace_invite_create uid=%d ws=%d", uid, ws_id)
            return _owner_reason.response(exc)

    async def workspace_join(request: web.Request) -> web.Response:
        """Войти по коду приглашения — то же, что «Войти по коду» в боте."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        code = validate_string(body.get("code") if isinstance(body, dict) else None, 100, required=True)
        if not code:
            return _err("Введите код приглашения", 400)
        try:
            from database.db import use_workspace_invite

            ws_id = await use_workspace_invite(pool, code, uid)
            if not ws_id:
                return _err("Код неверный или истёк", 404)
            return _json_resp({"ok": True, "ws_id": ws_id})
        except _workspace_unavailable_errors:
            return workspace_unavailable()
        except Exception as exc:
            log.exception("workspace_join uid=%d", uid)
            return _owner_reason.response(exc)

    async def workspace_member_remove(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ws_id = int(request.match_info["ws_id"])
            member_id = int(request.match_info["member_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        try:
            from database.db import remove_workspace_member

            res = await remove_workspace_member(pool, ws_id, uid, member_id)
            if res != "ok":
                msg, code = _WS_REMOVE_ERR.get(res, ("Не удалось исключить", 400))
                return _err(msg, code)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("workspace_member_remove uid=%d ws=%d member=%d",
                          uid, ws_id, member_id)
            return _owner_reason.response(exc)

    app.router.add_get("/api/miniapp/workspaces", workspaces_list)
    app.router.add_post("/api/miniapp/workspace", create_workspace)
    app.router.add_delete("/api/miniapp/workspace/{ws_id}", leave_workspace)
    app.router.add_get("/api/miniapp/workspace/{ws_id}", workspace_detail)
    app.router.add_post("/api/miniapp/workspace/{ws_id}/invite", workspace_invite_create)
    app.router.add_post("/api/miniapp/workspace/join", workspace_join)
    app.router.add_delete("/api/miniapp/workspace/{ws_id}/member/{member_id}", workspace_member_remove)
    app.router.add_get("/api/miniapp/chatlist_folders", chatlist_folders_list)
    app.router.add_post("/api/miniapp/chatlist_folders", chatlist_folder_create)
    app.router.add_delete("/api/miniapp/chatlist_folders/{folder_id}", chatlist_folder_delete)
    app.router.add_get("/api/miniapp/ai_memory", ai_memory_list)
    app.router.add_post("/api/miniapp/ai_memory", ai_memory_create)
    app.router.add_delete("/api/miniapp/ai_memory/{mem_id}", ai_memory_delete)
    app.router.add_put("/api/miniapp/ai_memory/{mem_id}", ai_memory_update)
