"""Слежение за объектами — в мини-аппе (S3, модуль reg_checker).

В боте у полного разбора объекта была кнопка «📌 Следить»: follow_checker
раз в круг сверяет имя и username каждого объекта из entity_follows и пишет
владельцу, когда они меняются. Список (/follows) и отписка жили только в боте,
а полный разбор в мини-аппе давал отчёт без возможности следить за объектом.

Здесь — список слежения, «следить» по @username или числовому номеру и
«не следить». Объект для слежения берём из entity_last_known: туда пишет
сам разбор, так что следить можно за тем, что уже разбирали. Неизвестный
username мы не угадываем — человеку говорим сначала сделать разбор.
"""
from __future__ import annotations

from aiohttp import web

TYPES = ("user", "bot", "channel", "group", "supergroup")
TYPE_RU = {"user": "Человек", "bot": "Бот", "channel": "Канал",
           "group": "Группа", "supergroup": "Группа"}
# Подпись изменения — по-русски и НА СЕРВЕРЕ: те же события печатает бот, и
# собери их экран сам, на новом типе два интерфейса сказали бы разное.
CHANGE_RU = {"username_changed": "Сменил юзернейм",
             "name_changed": "Сменил имя",
             "both_changed": "Сменил имя и юзернейм"}
LABEL_LEN = 60
MAX_FOLLOWS = 200


def parse_target(raw) -> tuple[str, int | str] | None:
    """Цель из тела: ('id', число) или ('username', строка без @). Иначе None."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return ("id", raw) if 0 < abs(raw) < 2**62 else None
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
    s = s.lstrip("@").split("/")[0].split("?")[0]
    if s.lstrip("-").isdigit():
        n = int(s)
        return ("id", n) if 0 < abs(n) < 2**62 else None
    if 4 <= len(s) <= 32 and all(c.isalnum() or c == "_" for c in s) and s.isascii():
        return ("username", s.lower())
    return None


def follow_row(r) -> dict:
    return {
        "entity_id": int(r["entity_id"]),
        "entity_type": r["entity_type"],
        "label": r["label"] or "",
        "username": r["username"] or "",
        "name": r["display_name"] or "",
        "since": r["created_at"].isoformat() if r["created_at"] else None,
        "checked_at": r["last_checked_at"].isoformat() if r["last_checked_at"] else None,
        # Те же значения под именами, которые читает вкладка «Наблюдение»
        # (mini_app/screens/follows.js). Один ответ на обе двери продукта:
        # окно из разбора и вкладка — иначе два экрана расходятся в словах.
        "id": int(r["id"]) if r.get("id") is not None else None,
        "display_name": r["display_name"] or "",
        "type_label": TYPE_RU.get(r["entity_type"], "Объект"),
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        "last_checked_at": (r["last_checked_at"].isoformat()
                            if r["last_checked_at"] else None),
    }


class FollowRefused(Exception):
    """Отказ поставить наблюдение: текст для владельца и код ответа."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


UNKNOWN_HINT = ("Объект ещё не разбирали — сделайте «📋 Полный разбор», "
                "и после него за ним можно следить")


async def _known_entity(pool, owner_id: int, kind: str, value):
    """Объект, который продукт уже видел: свой журнал проверок, затем общий кэш."""
    if kind == "id":
        # Свой журнал проверок (reg_check_views), а не общий кэш:
        # принимать произвольный номер нельзя — он ничего не значит без
        # разбора ссылки, и кнопка обещала бы наблюдение за объектом,
        # которого продукт не видел. Общая колонка `checked_by`
        # перезаписывается последним проверявшим, поэтому скоуп —
        # по owner_id.
        known = await pool.fetchrow(
            "SELECT v.entity_id, v.entity_type,"
            "       k.username, k.display_name"
            "  FROM reg_check_views v"
            "  LEFT JOIN entity_last_known k ON k.entity_id=v.entity_id"
            " WHERE v.owner_id=$1 AND v.entity_id=$2"
            " ORDER BY v.checked_at DESC LIMIT 1", owner_id, value)
        if known:
            return known
        return await pool.fetchrow(
            "SELECT entity_id, entity_type, username, display_name "
            "FROM entity_last_known WHERE entity_id=$1", value)
    return await pool.fetchrow(
        "SELECT entity_id, entity_type, username, display_name "
        "FROM entity_last_known WHERE lower(username)=$1 "
        "ORDER BY last_seen_at DESC LIMIT 1", value)


async def follow_known(pool, owner_id: int, entity_id: int, entity_type: str,
                       label: str | None) -> bool:
    """Поставить под наблюдение объект с известным номером и типом.

    True — поставлен, False — уже был под наблюдением. FollowRefused — тип,
    за которым следить нельзя, или список полон."""
    etype = str(entity_type or "user")
    # Тип сверяется со списком: CHECK таблицы отбил бы вставку целиком.
    if etype not in TYPES:
        raise FollowRefused("За этим объектом следить нельзя")
    count = await pool.fetchval(
        "SELECT COUNT(*) FROM entity_follows WHERE owner_id=$1", owner_id)
    if int(count or 0) >= MAX_FOLLOWS:
        raise FollowRefused(f"В списке слежения уже {MAX_FOLLOWS} объектов — "
                            "уберите лишние", 409)
    from database import db as _db
    return bool(await _db.follow_entity(pool, owner_id, int(entity_id), etype, label))


async def start_follow(pool, owner_id: int, raw_target, label: str | None = None,
                       *, check_unknown: bool = False) -> dict:
    """Поставить под наблюдение канал, чат или аккаунт по @username, ссылке или номеру.

    Объект, который уже разбирали, ставится сразу: {"status": "added"} или
    {"status": "already"}. Незнакомый @username или ссылка при check_unknown
    уходят на проверку даты регистрации, и она сама поставит объект под
    наблюдение, когда узнает его номер: {"status": "pending", "op_id": …}.
    Так наблюдение создаётся с экрана «Наблюдение» и командой /follow, без
    похода в историю проверок. Номер, который продукт не видел, не угадываем.
    """
    target = parse_target(raw_target)
    if target is None:
        raise FollowRefused("Укажите @username, ссылку или номер объекта")
    kind, value = target
    label = " ".join(str(label or "").split())[:LABEL_LEN] or None
    known = await _known_entity(pool, owner_id, kind, value)
    if known:
        added = await follow_known(pool, owner_id, int(known["entity_id"]),
                                   known["entity_type"], label)
        return {"status": "added" if added else "already",
                "entity_id": int(known["entity_id"])}
    if not check_unknown:
        raise FollowRefused(UNKNOWN_HINT, 404)
    if kind != "username":
        raise FollowRefused("По номеру незнакомый объект не найти — "
                            "введите @username или ссылку", 404)
    count = await pool.fetchval(
        "SELECT COUNT(*) FROM entity_follows WHERE owner_id=$1", owner_id)
    if int(count or 0) >= MAX_FOLLOWS:
        raise FollowRefused(f"В списке слежения уже {MAX_FOLLOWS} объектов — "
                            "уберите лишние", 409)
    from services import operation_bus as _obus
    target_text = f"@{value}"
    op_id = await _obus.submit(
        pool, owner_id, "reg_check",
        {"target": target_text, "follow": True, "follow_label": label},
        total_items=1, label=f"Проверка и наблюдение: {target_text}")
    return {"status": "pending", "op_id": op_id}


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _list(uid: int) -> list[dict]:
        from database import db as _db
        return [follow_row(r) for r in await _db.get_follows(pool, uid, limit=MAX_FOLLOWS)]

    async def follows_list(request: web.Request) -> web.Response:
        """За чем следит владелец: имя и username на последней проверке.

        Страницами и с ЧЕСТНЫМ итогом: окно из разбора берёт первую страницу
        и ничего не листает, а вкладка «Наблюдение» листает до конца — и обе
        должны видеть, сколько объектов есть на самом деле.
        """
        from services.mini_app_api import _list_limit, _list_offset, _page_meta
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lim = _list_limit(request, 50, MAX_FOLLOWS)
        off = _list_offset(request)
        try:
            from database import db as _db
            rows = await _db.get_follows(pool, uid, lim, off)
            items = [follow_row(r) for r in rows]
            total = await _db.count_follows(pool, uid)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("entity_follows_list uid=%d", uid)
            return _owner_reason.response(exc, fallback="Не удалось загрузить список слежения")
        return _json_resp({"items": items, "follows": items, "total": int(total),
                           **_page_meta(off, lim, len(items), int(total))})

    async def follows_changes(request: web.Request) -> web.Response:
        """Что изменилось у объектов под наблюдением — весь журнал, не только
        непрочитанное: уведомление приходит один раз, а решение по нему
        владелец принимает позже."""
        from services.mini_app_api import _list_limit, _list_offset, _page_meta
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lim = _list_limit(request, 50, 200)
        off = _list_offset(request)
        try:
            from database import db as _db
            rows = await _db.get_follow_changes(pool, uid, lim, off)
            total = await _db.count_follow_changes(pool, uid)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("entity_follow_changes uid=%d", uid)
            return _owner_reason.response(exc, fallback="Не удалось загрузить журнал изменений")
        items = [{
            "id": int(r["id"]),
            "entity_id": int(r["entity_id"]),
            "entity_type": r["entity_type"],
            "type_label": TYPE_RU.get(r["entity_type"], "Объект"),
            "label": r["label"],
            "change": r["change_type"],
            "change_label": CHANGE_RU.get(r["change_type"], "Изменился"),
            "old_username": r["old_username"],
            "new_username": r["new_username"],
            "old_name": r["old_name"],
            "new_name": r["new_name"],
            "detected_at": (r["detected_at"].isoformat()
                            if r["detected_at"] else None),
        } for r in rows]
        return _json_resp({"items": items, "changes": items, "total": int(total),
                           **_page_meta(off, lim, len(items), int(total))})

    async def follow_add(request: web.Request) -> web.Response:
        """Следить за объектом, который уже разбирали: по @username или номеру."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — неразборчивое тело
            body = None
        if not isinstance(body, dict):
            return _err("Укажите @username или номер объекта", 400)
        # Вкладка «Наблюдение» ставит слежение из истории проверок, где номер
        # объекта уже известен, поэтому цель принимается и как `entity_id`.
        # С `check: true` незнакомый @username или ссылка уходят на проверку,
        # которая сама поставит объект под наблюдение.
        raw = body.get("target") if body.get("target") is not None else body.get("entity_id")
        if parse_target(raw) is None:
            return _err("Укажите @username или номер объекта", 400)
        try:
            res = await start_follow(pool, uid, raw, body.get("label"),
                                     check_unknown=body.get("check") is True)
            items = await _list(uid)
        except FollowRefused as exc:
            return _err(str(exc), exc.status)
        except PermissionError as exc:
            # Отказ по тарифу на проверку — честный 403 с причиной.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("entity_follow_add uid=%d", uid)
            return _owner_reason.response(exc, fallback="Не удалось добавить в слежение")
        if res["status"] == "pending":
            log.info("entity_follow_add uid=%d pending op=%s via=app", uid, res["op_id"])
            return _json_resp({"ok": True, "added": False, "following": False,
                               "pending": True, "op_id": res["op_id"],
                               "total": len(items), "items": items})
        added = res["status"] == "added"
        log.info("entity_follow_add uid=%d entity=%d added=%s via=app",
                 uid, res["entity_id"], added)
        # `added=False` значит «уже под наблюдением», а не отказ: кнопка
        # идемпотентна, и повторное нажатие не должно выглядеть ошибкой.
        return _json_resp({"ok": True, "added": bool(added), "following": True,
                           "total": len(items),
                           "entity_id": res["entity_id"], "items": items})

    async def follow_remove(request: web.Request) -> web.Response:
        """Перестать следить за объектом."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            entity_id = int(request.match_info["entity_id"])
        except (KeyError, ValueError):
            return _err("Неверный номер объекта", 400)
        if not 0 < abs(entity_id) < 2**62:
            return _err("Неверный номер объекта", 400)
        try:
            from database import db as _db
            removed = await _db.unfollow_entity(pool, uid, entity_id)
            items = await _list(uid)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("entity_follow_remove uid=%d entity=%d", uid, entity_id)
            return _owner_reason.response(exc, fallback="Не удалось убрать из слежения")
        if not removed:
            return _err("Этого объекта нет в списке слежения", 404)
        log.info("entity_follow_remove uid=%d entity=%d via=app", uid, entity_id)
        return _json_resp({"ok": True, "items": items})

    # Литеральный маршрут — ДО шаблонного.
    app.router.add_get("/api/miniapp/follows/changes", follows_changes)
    app.router.add_get("/api/miniapp/follows", follows_list)
    app.router.add_post("/api/miniapp/follows", follow_add)
    app.router.add_delete("/api/miniapp/follows/{entity_id}", follow_remove)
