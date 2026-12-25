"""Темы уведомлений — маршруты мини-аппа (services/notify_topics.py).

GET  /api/miniapp/notify_topics        — настройки, темы со ссылками, группы-кандидаты, проекты
POST /api/miniapp/notify_topics        — сохранить режим (off / dm / group), виды и ветки проектов
POST /api/miniapp/notify_topics/check  — создать темы сейчас и прислать в каждую проверку
POST /api/miniapp/notify_topics/reset  — забыть темы (удалённые руками создадутся заново)
POST /api/miniapp/notify_topics/mode   — режим темы: со звуком / без звука / сводкой раз в час

Группу можно подключить и из самой группы: ссылка «добавить бота» или /topics
(bot/handlers/notify_topics_setup.py).

Группа — только из тех, где ГЛАВНЫЙ бот админ и которые этот владелец подключил
(guard_chats пишется при выдаче боту админки). Перед сохранением — живая
проверка: группа с темами, у бота право «Управление темами», владелец — админ.
Темы в личке — только если у бота включён Threaded Mode (getMe →
has_topics_enabled); включает его владелец бота в @BotFather.
"""
from __future__ import annotations

import time

from aiohttp import web

from services import notify_topics as T

_DM_TTL_S = 300.0
_dm_cache: dict[str, float | bool] = {}


# Адаптер Bot API живёт в notify_topics: им же шлют фоновые уведомления.
TopicApiError = T.TopicApiError
ApiBot = T.ApiBot


async def _dm_topics_available(call) -> bool | None:
    """Включён ли у бота Threaded Mode. None — не узнали (Telegram не ответил)."""
    if "value" in _dm_cache and time.monotonic() - float(_dm_cache.get("at", 0)) < _DM_TTL_S:
        return bool(_dm_cache["value"])
    try:
        r = await call("getMe")
    except Exception:
        return None
    if not r.get("ok"):
        return None
    value = bool((r.get("result") or {}).get("has_topics_enabled"))
    _dm_cache.update(value=value, at=time.monotonic())
    return value


def normalize(body: dict) -> tuple[dict | None, str | None]:
    """Тело запроса → настройки или текст ошибки. ЧИСТАЯ."""
    mode = str(body.get("mode") or "off")
    if mode not in T.MODES:
        return None, "Неизвестный режим тем"
    group = body.get("group_chat_id")
    try:
        group = int(group) if group not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        return None, "Неверная группа"
    if mode == "group" and not group:
        return None, "Выберите группу для тем"
    per_project = body.get("per_project", True)
    if not isinstance(per_project, bool):
        return None, "Неверное значение «ветки проектов»"
    cats = body.get("categories")
    if cats is not None:
        if not isinstance(cats, list) or not all(isinstance(c, str) for c in cats):
            return None, "Неверный список видов"
        unknown = [c for c in cats if c not in T.CATEGORIES]
        if unknown:
            return None, "Неизвестный вид уведомлений"
        if mode != "off" and not cats:
            return None, "Выберите хотя бы один вид для тем или выключите темы"
        # Все виды — то же, что «по умолчанию»: новые виды тоже попадут в темы.
        cats = None if set(cats) == set(T.CATEGORIES) else [c for c in T.CATEGORIES if c in cats]
    return {"mode": mode, "group_chat_id": group if mode == "group" else None,
            "per_project": per_project, "categories": cats}, None


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import (
        _err,
        _get_uid,
        _json_resp,
        _safe_fetch,
        _safe_fetchrow,
        log,
    )
    from services.mini_app_notify_routes import _main_call, _main_username

    async def _groups(uid: int) -> list[dict]:
        rows = await _safe_fetch(pool,
            "SELECT chat_id, title, username FROM guard_chats "
            "WHERE owner_id=$1 AND is_active AND chat_id < 0 ORDER BY title, chat_id", uid)
        return [{"chat_id": int(r["chat_id"]),
                 "title": r.get("title") or (("@" + r["username"]) if r.get("username")
                                             else str(r["chat_id"]))}
                for r in rows]

    async def _projects(uid: int) -> tuple[list[str], int]:
        """Несколько названий проектов для подсказки и сколько их всего."""
        rows = await _safe_fetch(pool,
            "SELECT title, count(*) OVER () AS total FROM ("
            "  SELECT DISTINCT btrim(project) AS title FROM tg_accounts "
            "   WHERE owner_id=$1 AND COALESCE(btrim(project), '') <> '' "
            "  UNION SELECT btrim(name) FROM network_instances "
            "   WHERE owner_id=$1 AND COALESCE(btrim(name), '') <> '') p "
            "ORDER BY title LIMIT 8", uid)
        return [str(r["title"]) for r in rows], int(rows[0]["total"]) if rows else 0

    async def _settings_row(uid: int) -> dict:
        row = await _safe_fetchrow(pool,
            "SELECT mode, group_chat_id, group_title, per_project, last_error, last_error_at, "
            "categories, topic_modes FROM notification_topic_settings WHERE owner_id=$1", uid)
        return row or {"mode": "off", "group_chat_id": None, "group_title": "",
                       "per_project": True, "last_error": None, "last_error_at": None,
                       "categories": None, "topic_modes": None}

    async def topics_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        s = await _settings_row(uid)
        chat_id = int(s["group_chat_id"]) if s["mode"] == "group" and s["group_chat_id"] else uid
        made = await T.list_threads(pool, uid, chat_id)
        uname = await _main_username()
        chosen = T.parse_categories(s.get("categories"))
        groups = await _groups(uid)
        if s["mode"] == "group" and s["group_chat_id"] and not any(
                g["chat_id"] == int(s["group_chat_id"]) for g in groups):
            # Группа подключена командой /topics и не числится в «Модераторе чатов».
            groups.append({"chat_id": int(s["group_chat_id"]),
                           "title": s.get("group_title") or str(s["group_chat_id"])})
        projects, projects_total = await _projects(uid)
        modes = T.parse_topic_modes(s.get("topic_modes"))
        counts = await T.counts_24h(pool, uid) if made else {}
        at = s.get("last_error_at")
        return _json_resp({
            "ok": True,
            "mode": s["mode"], "group_chat_id": s["group_chat_id"],
            "group_title": s.get("group_title") or "", "per_project": bool(s["per_project"]),
            "last_error": s.get("last_error"),
            "last_error_at": at.isoformat() if hasattr(at, "isoformat") else None,
            "categories": [{"key": k, "title": v[0], "hint": T.CATEGORY_HINTS.get(k, ""),
                            "on": chosen is None or k in chosen}
                           for k, v in T.CATEGORIES.items()],
            "topics": [{"key": t["key"], "title": t["title"],
                        "url": T.topic_link(s["mode"], chat_id, t["thread_id"], uname),
                        "mode": modes.get(t["key"], "loud"),
                        "count_24h": int(counts.get(t["key"], 0))}
                       for t in made] if s["mode"] != "off" else [],
            "topic_modes": [{"key": m, "title": T.TOPIC_MODE_LABELS[m]} for m in T.TOPIC_MODES],
            "digest_unconfirmed": await T.held_unconfirmed_count(pool, uid),
            "groups": groups,
            "projects": projects, "projects_total": projects_total,
            "dm_available": await _dm_topics_available(_main_call),
            "bot_username": uname,
            "add_url": (f"https://t.me/{uname}?startgroup=topics"
                        "&admin=manage_topics+post_messages+delete_messages+pin_messages"
                        if uname else ""),
        })

    async def _check_group(uid: int, chat_id: int) -> str | None:
        """Текст отказа или None. Fail closed: сбой связи — не разрешение писать в чат."""
        try:
            me = await _main_call("getMe")
            bot_id = int((me.get("result") or {}).get("id") or 0)
            if not me.get("ok") or not bot_id:
                return "Не удалось проверить права бота. Попробуйте позже"
            chat = await _main_call("getChat", chat_id=chat_id)
            if not chat.get("ok"):
                return "Группа недоступна боту — добавьте его туда администратором"
            if not (chat.get("result") or {}).get("is_forum"):
                return "В группе выключены темы — включите «Темы» в настройках группы"
            m = await _main_call("getChatMember", chat_id=chat_id, user_id=bot_id)
            res = m.get("result") or {}
            if not m.get("ok"):
                return "Не удалось проверить права бота в группе. Попробуйте позже"
            if res.get("status") != "creator" and (
                    res.get("status") != "administrator" or not res.get("can_manage_topics")):
                return "Дайте боту в группе право администратора «Управление темами»"
            actor = await _main_call("getChatMember", chat_id=chat_id, user_id=uid)
            if not actor.get("ok"):
                return "Не удалось проверить ваши права в группе. Попробуйте позже"
            if (actor.get("result") or {}).get("status") not in ("administrator", "creator"):
                return "Настраивать темы в группе может только её администратор"
        except Exception:
            log.warning("notify_topics: права группы не проверены owner=%s", uid)
            return "Не удалось проверить группу. Попробуйте позже"
        return None

    async def topics_save(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        cfg, err = normalize(body if isinstance(body, dict) else {})
        if err:
            return _err(err, 400)
        title = ""
        if cfg["mode"] == "dm":
            available = await _dm_topics_available(_main_call)
            if available is None:
                return _err("Не удалось проверить бота. Попробуйте позже", 503)
            if not available:
                return _err("Темы в личке выключены у бота. Их включают в @BotFather → "
                            "Bot Settings → Threaded Mode, либо выберите группу с темами", 400)
        if cfg["mode"] == "group":
            groups = {g["chat_id"]: g["title"] for g in await _groups(uid)}
            cur = await _settings_row(uid)
            if (cur.get("mode") == "group" and cur.get("group_chat_id")
                    and int(cur["group_chat_id"]) == cfg["group_chat_id"]):
                groups.setdefault(cfg["group_chat_id"], cur.get("group_title") or "")
            if cfg["group_chat_id"] not in groups:
                return _err("Эта группа не подключена: добавьте в неё бота администратором", 400)
            refusal = await _check_group(uid, cfg["group_chat_id"])
            if refusal:
                return _err(refusal, 400)
            title = groups[cfg["group_chat_id"]]
        try:
            await pool.execute(
                "INSERT INTO notification_topic_settings "
                "  (owner_id, mode, group_chat_id, group_title, per_project, categories, "
                "   last_error, updated_at) "
                "VALUES ($1, $2, $3, $4, $5, $6::text[], NULL, now()) "
                "ON CONFLICT (owner_id) DO UPDATE SET mode=EXCLUDED.mode, "
                "  group_chat_id=EXCLUDED.group_chat_id, group_title=EXCLUDED.group_title, "
                "  per_project=EXCLUDED.per_project, categories=EXCLUDED.categories, "
                "  last_error=NULL, updated_at=now()",
                uid, cfg["mode"], cfg["group_chat_id"], title[:200], cfg["per_project"],
                cfg["categories"])
        except Exception:
            log.exception("notify_topics save uid=%s", uid)
            return _err("Не удалось сохранить", 500)
        T.invalidate(uid)
        return _json_resp({"ok": True, "mode": cfg["mode"]})

    async def topics_check(request: web.Request) -> web.Response:
        """Создать темы всех видов сейчас и прислать в каждую, что в ней будет."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        T.invalidate(uid)
        settings = await T.load_settings(pool, uid)
        if not settings:
            return _err("Темы выключены — сначала выберите, где их вести", 400)
        bot = ApiBot(_main_call)
        chat_id = uid if settings["mode"] == "dm" else int(settings["group_chat_id"])
        sent = 0
        chosen = settings.get("categories")
        for key, (title, _color) in T.CATEGORIES.items():
            if chosen is not None and key not in chosen:
                continue
            text = (f"✅ <b>Проверка темы «{title}»</b>: уведомления сюда доходят.\n"
                    "Режим темы — кнопками ниже.")
            mode = T.topic_mode(settings, "c:" + key)
            try:
                for attempt in (1, 2):
                    thread_id = await T.ensure_thread(pool, bot, uid, chat_id, "c:" + key)
                    try:
                        await bot.send_message(chat_id, text, parse_mode="HTML",
                                               message_thread_id=thread_id,
                                               reply_markup=T.mode_keyboard(thread_id, mode))
                        break
                    except Exception as exc:
                        if attempt == 2 or not T.is_thread_gone(exc):
                            raise
                        # Тему удалили руками — создадим заново.
                        await T._forget_thread(pool, uid, chat_id, "c:" + key, thread_id)
                sent += 1
            except Exception as exc:
                reason = T.topic_error_ru(exc, settings["mode"])
                await T._mark_error(pool, uid, reason)
                return _err(reason, 400)
        await T._mark_error(pool, uid, None)
        return _json_resp({"ok": True, "sent": sent})

    app.router.add_get("/api/miniapp/notify_topics", topics_get)
    app.router.add_post("/api/miniapp/notify_topics", topics_save)
    async def topics_reset(request: web.Request) -> web.Response:
        """Забыть темы текущего места: удалённые руками создадутся заново."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        T.invalidate(uid)
        settings = await T.load_settings(pool, uid)
        if not settings:
            return _err("Темы выключены — забывать нечего", 400)
        chat_id = uid if settings["mode"] == "dm" else int(settings["group_chat_id"])
        try:
            n = await T.forget_threads(pool, uid, chat_id)
        except Exception:
            log.exception("notify_topics reset uid=%s", uid)
            return _err("Не удалось сбросить темы", 500)
        return _json_resp({"ok": True, "forgotten": n})

    async def topics_mode(request: web.Request) -> web.Response:
        """Режим одной темы владельца: loud / quiet / batch."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        body = body if isinstance(body, dict) else {}
        key, mode = str(body.get("key") or ""), str(body.get("mode") or "")
        if mode not in T.TOPIC_MODES:
            return _err("Неизвестный режим темы", 400)
        T.invalidate(uid)
        settings = await T.load_settings(pool, uid)
        if not settings:
            return _err("Темы выключены — сначала выберите, где их вести", 400)
        chat_id = uid if settings["mode"] == "dm" else int(settings["group_chat_id"])
        if not any(t["key"] == key for t in await T.list_threads(pool, uid, chat_id)):
            return _err("Такой темы нет — обновите экран", 404)
        try:
            if not await T.set_topic_mode(pool, uid, key, mode):
                return _err("Режим темы не подтверждён — обновите экран", 409)
        except Exception:
            log.exception("notify_topics mode uid=%s", uid)
            return _err("Не удалось сменить режим", 500)
        return _json_resp({"ok": True, "key": key, "mode": mode})

    app.router.add_post("/api/miniapp/notify_topics/check", topics_check)
    app.router.add_post("/api/miniapp/notify_topics/mode", topics_mode)
    app.router.add_post("/api/miniapp/notify_topics/reset", topics_reset)
