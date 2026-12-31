"""Перехват ключевых слов во внешних чатах — двери мини-аппа.

РАЗРЫВ, который закрывает этот модуль. `services/keyword_watcher` — готовая
лидогенерация: аккаунт, который уже состоит в целевом чате, периодически
читает НОВЫЕ сообщения и ловит те, где встречается ключевое слово владельца
(«ищу подрядчика», «нужен бот»). Совпадения пишутся в `keyword_hits` и
пересылаются в Telegram. Движок с фоновым циклом, курсором, карантином
аккаунта и идемпотентностью был написан, запускается из `main.py` — и дверь к
нему была ОДНА, в Telegram-боте (`bot/handlers/keyword_interceptor.py`). В
мини-аппе ни экрана, ни ручки не было: владелец, который живёт в мини-аппе, о
функции не знал вовсе.

Что здесь делается, а чего нет. Создание, пауза, удаление и чтение лидов —
обычные операции над своими строками, идут напрямую. Сам поллинг остаётся
фоновым циклом движка: второго планировщика не заводим.
"""
from __future__ import annotations

from aiohttp import web

from services import keyword_watcher as _kw


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
        _page_meta, _safe_count, _safe_fetch, _safe_fetchrow,
        bad_body_response, log,
    )
    from services.security import validate_string

    _STATUS_RU = {"active": "🟢 Ловит", "paused": "⏸ Пауза"}

    async def watchers_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 50, 200)
        offset = _list_offset(request)
        rows = await _safe_fetch(pool,
            """SELECT w.id, w.account_id, w.chat_ref, w.chat_title, w.keywords,
                      w.status, w.hits_count, w.last_checked_at, w.last_error,
                      w.created_at,
                      COALESCE(NULLIF(a.first_name,''), a.phone, '') AS account_name
                 FROM keyword_watchers w
                 LEFT JOIN tg_accounts a
                        ON a.id = w.account_id AND a.owner_id = w.owner_id
                WHERE w.owner_id=$1
                ORDER BY w.created_at DESC, w.id DESC
                LIMIT $2 OFFSET $3""", uid, limit, offset) or []
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM keyword_watchers WHERE owner_id=$1", uid)
        # Подписи статуса — на сервере: в боте такой же список, и собери их
        # экран у себя, на новом статусе два экрана сказали бы разное.
        return _json_resp({
            "items": [{**dict(r),
                       "status_label": _STATUS_RU.get(r["status"], "⚪ Неизвестно")}
                      for r in rows],
            "total": max(int(total or 0), len(rows) + offset),
            "hits_total": await _kw.count_hits(pool, uid),
            "page": _page_meta(offset, limit, len(rows),
                               max(int(total or 0), len(rows) + offset))})

    async def hits_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 30, 200)
        offset = _list_offset(request)
        try:
            rows = await _kw.list_hits(pool, uid, limit=limit, offset=offset)
            total = await _kw.count_hits(pool, uid)
        except Exception as exc:
            log.exception("keyword hits uid=%d", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать упоминания слов.")
        return _json_resp({"items": rows, "total": total,
                           "page": _page_meta(offset, limit, len(rows), total)})

    async def watcher_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception as exc:
            return bad_body_response(request, exc) or _err("Неверный запрос", 400)
        try:
            account_id = int(body.get("account_id"))
        except (TypeError, ValueError):
            return _err("Выберите аккаунт, который уже состоит в этом чате", 400)
        chat_ref = validate_string(body.get("chat_ref"), max_len=160) or ""
        if not chat_ref.strip():
            return _err("Укажите чат: @имя, ссылка t.me/… или числовой id", 400)
        # Аккаунт обязан быть СВОИМ: id аккаунта — обычное целое, его
        # перебирают, а watcher с чужим аккаунтом заставил бы читать чат чужой
        # сессией. Скоуп держит запрос, а не обработчик.
        acc = await _safe_fetchrow(pool,
            "SELECT id FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active"
            " AND session_str IS NOT NULL AND session_str <> ''",
            account_id, uid)
        if not acc:
            return _err("Аккаунт не найден или без сессии — перехват читать нечем", 400)
        try:
            wid = await _kw.create_watcher(
                pool, uid, account_id, chat_ref,
                body.get("keywords"),
                validate_string(body.get("chat_title"), max_len=160) or None)
        except _kw.WatcherExists as exc:
            # Не отказ, а развилка: отдаём существующий перехват и его слова,
            # чтобы экран предложил добавить новые слова туда, а не заводить
            # второй перехват того же чата тем же аккаунтом.
            return _json_resp({"error": str(exc), "watcher_id": exc.watcher_id,
                               "keywords": exc.keywords,
                               "chat_title": exc.chat_title}, status=409)
        except ValueError as exc:
            # Движок сам проверяет чат и список ключей, и его сообщения уже
            # по-русски: своей второй проверки здесь не заводим.
            return _err(str(exc), 400)
        except Exception:
            log.exception("watcher_create uid=%d", uid)
            return _err("Не удалось создать перехват", 500)
        return _json_resp({"ok": True, "id": wid})

    async def watcher_status(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            wid = int(request.match_info["watcher_id"])
            body = await request.json()
        except Exception as exc:
            return bad_body_response(request, exc) or _err("Неверный запрос", 400)
        status = str(body.get("status") or "").strip()
        try:
            ok = await _kw.set_status(pool, uid, wid, status)
        except ValueError:
            return _err("Статус бывает только «ловит» или «пауза»", 400)
        except Exception as exc:
            log.exception("watcher_status uid=%d w=%d", uid, wid)
            return _owner_reason.response(
                exc, fallback="Состояние наблюдателя не изменено.")
        if not ok:
            return _err("Перехват не найден", 404)
        return _json_resp({"ok": True, "status": status})

    async def watcher_keywords(request: web.Request) -> web.Response:
        """Поменять слова перехвата, не теряя его и пойманное."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            wid = int(request.match_info["watcher_id"])
            body = await request.json()
        except Exception as exc:
            return bad_body_response(request, exc) or _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        try:
            kws = await _kw.update_keywords(pool, uid, wid, body.get("keywords"))
        except ValueError as exc:
            # Движок говорит по-русски сам: второй проверки здесь не заводим.
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("watcher_keywords uid=%d w=%d", uid, wid)
            return _owner_reason.response(
                exc, fallback="Слова перехвата не изменены.")
        if kws is None:
            return _err("Перехват не найден — возможно, он удалён", 404)
        return _json_resp({"ok": True, "keywords": kws})

    async def watcher_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            wid = int(request.match_info["watcher_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор перехвата", 400)
        try:
            ok = await _kw.delete_watcher(pool, uid, wid)
        except Exception as exc:
            log.exception("watcher_delete uid=%d w=%d", uid, wid)
            return _owner_reason.response(
                exc, fallback="Наблюдатель не удалён.")
        if not ok:
            return _err("Перехват не найден", 404)
        return _json_resp({"ok": True})

    app.router.add_get("/api/miniapp/keyword_watchers", watchers_list)
    app.router.add_get("/api/miniapp/keyword_hits", hits_list)
    app.router.add_post("/api/miniapp/keyword_watcher", watcher_create)
    app.router.add_post("/api/miniapp/keyword_watcher/{watcher_id}/status",
                        watcher_status)
    app.router.add_post("/api/miniapp/keyword_watcher/{watcher_id}/keywords",
                        watcher_keywords)
    app.router.add_delete("/api/miniapp/keyword_watcher/{watcher_id}",
                          watcher_delete)
