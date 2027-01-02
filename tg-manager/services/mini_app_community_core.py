"""Ручки вкладки «Ядро» Конструктора сообществ (screens/community_core.js).

Владелец проверяется до чтения (`_own_cb_community`). Массовое — метки,
исключение не продливших, приглашение бывших — уходит операцией
`community_core`; здесь выполняются только решения по одному человеку.
"""
from __future__ import annotations

from typing import Any

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, _safe_fetchval, log
    from services import community_builder as cb
    from services import community_core as core

    async def _body(request: web.Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def _int(v: Any) -> int | None:
        try:
            n = int(str(v).strip())
        except (TypeError, ValueError):
            return None
        return n if abs(n) < 2 ** 63 else None

    async def _own_cb_community(request: web.Request) -> tuple[int | None, int | None, web.Response | None]:
        """Калитка каждой ручки: сообщество из адреса принадлежит uid."""
        uid = _get_uid(request)
        if not uid:
            return None, None, _err("Unauthorized", 401)
        cid = _int(request.match_info.get("cid"))
        if cid is None:
            return uid, None, _err("Неверный идентификатор сообщества", 400)
        if not await _safe_fetchval(pool, "SELECT 1 FROM cb_communities WHERE id=$1 AND owner_id=$2", cid, uid):
            return uid, None, _err("Сообщество не найдено", 404)
        return uid, cid, None

    async def _with_tg(action):
        """Вызов основным ботом; отказ Telegram — понятной фразой."""
        import aiohttp
        from config import BOT_TOKEN
        async with aiohttp.ClientSession() as sess:
            try:
                return await action(cb.BotApiTelegram(sess, BOT_TOKEN), int(str(BOT_TOKEN).split(":", 1)[0]))
            except cb.TgError as e:
                raise ValueError("Telegram: " + cb.describe_tg_error(e.description)) from None

    async def _retag(uid: int, cid: int, tg: int) -> None:
        com, s = await cb.get_community(pool, uid, cid), await core.active_settings(pool, cid)
        if not com or not s:
            return

        async def go(api, _bot_id):
            await core.sync_tag(pool, api, com, s, tg)
        try:
            await _with_tg(go)
        except Exception:  # noqa: BLE001 — решение записано, метку догонит фоновый проход
            log.warning("community_core: метка отложена community=%s", cid, exc_info=True)

    async def cb_core_get(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            return _json_resp(await core.overview(pool, uid, cid))
        except Exception as exc:
            log.exception("cb_core_get community=%s", cid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать сообщество.")

    async def cb_core_settings(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            await core.save_settings(pool, uid, cid, data)
            if data.get("enabled") is True:
                com = await cb.get_community(pool, uid, cid)

                async def go(api, bot_id):
                    await core.enable(pool, api, com, bot_id, quick=data.get("quick") is True)
                await _with_tg(go)
            elif data.get("enabled") is False:
                await core.disable(pool, cid)
            return _json_resp(await core.overview(pool, uid, cid))
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("cb_core_settings community=%s", cid)
            return _owner_reason.response(
                exc, fallback="Настройки сообщества не сохранены.")

    async def cb_core_launch(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            return _json_resp({"ok": True, **await core.seat_everyone(pool, cid)})
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("cb_core_launch community=%s", cid)
            return _owner_reason.response(
                exc, fallback="Сообщество не запущено.")

    async def cb_core_member(request: web.Request) -> web.Response:
        """Решение по одному человеку: место или статус."""
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        tg = _int(request.match_info.get("tg"))
        if not tg:
            return _err("Неверный участник", 400)
        data = await _body(request)
        what, decision = str(data.get("what") or ""), str(data.get("decision") or "")
        try:
            if what == "seat" and decision == "grant":
                if not await pool.fetchval("SELECT 1 FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                                           cid, tg):
                    return _err("Такого участника в сообществе нет", 404)
                if not await core.grant_seat(pool, cid, tg):
                    return _err("Свободных мест нет — увеличьте число мест", 409)
            elif what == "seat" and decision == "revoke":
                if not await core.revoke_seat(pool, cid, tg):
                    return _err("Места у участника уже нет", 409)
            elif not await core.decide_status(pool, cid, tg, what, decision):
                return _err("Уже решено — обновите экран", 409)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("cb_core_member community=%s", cid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать карточку участника.")
        await _retag(uid, cid, tg)
        return _json_resp({"ok": True})

    async def cb_core_returnees(request: web.Request) -> web.Response:
        _uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            n = await core.add_returnees(pool, cid, str((await _body(request)).get("text") or ""))
            return _json_resp({"ok": True, "added": n})
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("cb_core_returnees community=%s", cid)
            return _owner_reason.response(
                exc, fallback="Не удалось собрать список вернувшихся.")

    async def cb_core_run(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        action = str((await _body(request)).get("action") or "")
        if action not in core.ACTIONS:
            return _err("Неизвестное действие", 400)
        if not await core.active_settings(pool, cid):
            return _err("Сначала включите ядро сообщества", 409)
        from services import operation_bus
        try:
            op_id = await operation_bus.submit(pool, uid, "community_core", {"community_id": cid, "action": action})
        except PermissionError as exc:
            return _err(str(exc), 403)
        return _json_resp({"ok": True, "op_id": op_id})

    app.router.add_get("/api/miniapp/cb/community/{cid}/core", cb_core_get)
    app.router.add_post("/api/miniapp/cb/community/{cid}/core/settings", cb_core_settings)
    app.router.add_post("/api/miniapp/cb/community/{cid}/core/launch", cb_core_launch)
    app.router.add_post("/api/miniapp/cb/community/{cid}/core/member/{tg}", cb_core_member)
    app.router.add_post("/api/miniapp/cb/community/{cid}/core/returnees", cb_core_returnees)
    app.router.add_post("/api/miniapp/cb/community/{cid}/core/run", cb_core_run)
