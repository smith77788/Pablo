"""«Хранилище» (Echo Vault): архив деловой переписки, строго по владельцу.

Бизнес-соединение бота складывает переписку в `vault_messages`; эти
обработчики её показывают, ищут по ней, отдают медиа, экспортируют и позволяют
ответить из мини-аппа. Вся работа с данными — в `services/vault_service.py`,
аналитика — в `services/vault_analytics.py`; на соседей по `mini_app_api`
группа опирается только общими помощниками.

Вынесено из `services/mini_app_api.py`: тот файл — больше 23 тысяч строк и 926
маршрутов, зарегистрированных в одной функции.

Что маршруты не потерялись, стережёт слепок в
`tests/test_miniapp_routes_are_not_lost.py`.
"""
from __future__ import annotations

import json

from aiohttp import web

# Что показываем на месте, а не отдаём файлом. Список намеренно короткий и
# закрытый: тип приходит от собеседника, и всё незнакомое безопаснее отдать
# вложением. `image/svg+xml` здесь НЕТ — SVG исполняет скрипты.
_INLINE_SAFE_MIME = frozenset({
    "image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp",
    "image/heic", "image/heif", "image/avif",
    "video/mp4", "video/webm", "video/quicktime", "video/3gpp",
    "audio/mpeg", "audio/ogg", "audio/mp4", "audio/aac", "audio/wav",
    "audio/webm", "audio/flac", "audio/x-wav",
    "application/pdf",
})


async def _vault_private_response(request: web.Request, response: web.StreamResponse) -> None:
    # A browser's private HTTP cache can reuse the same URL across Authorization
    # changes. Every archive response must pass the current owner/session check.
    if request.path.startswith("/api/miniapp/vault/"):
        response.headers["Cache-Control"] = "private, no-store"


def setup_routes(app: web.Application, pool) -> None:
    """Регистрирует маршруты «Хранилища» на общем приложении мини-аппа."""
    app.on_response_prepare.append(_vault_private_response)
    # Общие помощники живут в mini_app_api, а он импортирует этот модуль —
    # импорт сверху дал бы цикл. К моменту вызова mini_app_api уже загружен.
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _bot_token,
        _err,
        _get_uid,
        _is_admin,
        _json_resp,
        _list_limit,
        _list_offset,
        _owner_ru,
        _page_meta,
        _resolve_bot_username,
        _vault_export_html,
        log, deny_admin,
    )

    def _vault_owner(
        request: web.Request, viewer_id: int
    ) -> tuple[int | None, web.Response | None]:
        """Resolve the archive owner without ever widening tenant scope implicitly."""
        raw = (request.query.get("owner_id") or "").strip()
        if not raw:
            return viewer_id, None
        try:
            owner_id = int(raw)
        except (TypeError, ValueError):
            return None, _err("Неверный идентификатор владельца", 400)
        if owner_id <= 0 or owner_id > 9_223_372_036_854_775_807:
            return None, _err("Неверный идентификатор владельца", 400)
        if owner_id != viewer_id and not _is_admin(viewer_id):
            return None, _err("Недостаточно прав для просмотра этого хранилища", 403)
        if owner_id != viewer_id:
            log.info(
                "vault admin view viewer=%s owner=%s path=%s",
                viewer_id, owner_id, request.path,
            )
        return owner_id, None

    # Ошибка чтения может содержать приватный текст, SQL-параметры или
    # ссылку на вложение. В журнале только фиксированный код причины.
    async def vault_owners(request: web.Request) -> web.Response:
        """Archives available to a platform administrator.

        The list contains only users who connected Vault or already have archived
        messages, plus the administrator themselves. This keeps the selector useful
        even when the platform has a large number of unrelated users.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        if not _is_admin(uid):
            return await deny_admin(pool, request, uid, "vault")
        try:
            rows = await pool.fetch(
                """WITH owner_ids AS (
                       SELECT owner_id FROM business_connections
                       UNION
                       SELECT owner_id FROM vault_messages
                       UNION
                       SELECT $1::bigint AS owner_id
                   ), message_stats AS (
                       SELECT owner_id, COUNT(*)::int AS messages,
                              COUNT(DISTINCT chat_id)::int AS chats,
                              MAX(msg_date) AS last_message_at
                       FROM vault_messages GROUP BY owner_id
                   ), connection_stats AS (
                       SELECT owner_id, BOOL_OR(is_enabled) AS connected,
                              MAX(updated_at) AS last_connection_at
                       FROM business_connections GROUP BY owner_id
                   )
                   SELECT ids.owner_id, pu.username, pu.first_name,
                          COALESCE(ms.chats, 0) AS chats,
                          COALESCE(ms.messages, 0) AS messages,
                          COALESCE(cs.connected, FALSE) AS connected,
                          GREATEST(ms.last_message_at,
                                   cs.last_connection_at) AS last_activity
                   FROM owner_ids ids
                   LEFT JOIN platform_users pu ON pu.user_id=ids.owner_id
                   LEFT JOIN message_stats ms ON ms.owner_id=ids.owner_id
                   LEFT JOIN connection_stats cs ON cs.owner_id=ids.owner_id
                   ORDER BY (ids.owner_id=$1) DESC,
                            GREATEST(ms.last_message_at,
                                     cs.last_connection_at) DESC NULLS LAST,
                            ids.owner_id""",
                uid,
            )
        except Exception as exc:
            log.error("vault_owners failed (%s)", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать список владельцев хранилища.")
        return _json_resp({"owners": [dict(row) for row in rows], "viewer_id": uid})

    async def vault_status(request: web.Request) -> web.Response:
        """Подключено ли бизнес-соединение + инструкция, если нет."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        from services import vault_service as _v
        try:
            conn = await _v.active_connection_for_owner(pool, owner_id)
            botname = await _resolve_bot_username()
            prefs = await _v.get_notify_prefs(pool, owner_id)
        except Exception as exc:
            # Не выдаём сбой основного чтения за отключённое хранилище.
            log.error("vault_status failed (%s)", _owner_reason.classify(exc).code)
            return _err("Не удалось прочитать состояние хранилища.", 500)
        # Диагностика «зависания»: почему нет свежих диалогов (отключено / тихо
        # отвалилось / нет Premium). Fail-open — статус не должен падать из-за неё.
        try:
            diag = await _v.diagnostics(pool, owner_id)
        except Exception as exc:
            log.error("vault diagnostics failed (%s)", _owner_reason.classify(exc).code)
            diag = {}
        read_only = owner_id != uid
        return _json_resp({
            "connected": bool(conn),
            "can_reply": (
                bool(conn.get("can_reply")) if conn and not read_only else False
            ),
            "bot_username": botname,
            "notify_deleted": prefs["notify_deleted"],
            "notify_edited": prefs["notify_edited"],
            "diagnostics": diag,
            "is_admin": _is_admin(uid),
            "viewer_id": uid,
            "owner_id": owner_id,
            "read_only": read_only,
        })

    async def vault_analytics(request: web.Request) -> web.Response:
        """Exact conversation metrics for the resolved archive owner."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        try:
            days = int(request.query.get("days", "30"))
        except (TypeError, ValueError):
            days = 30
        days = max(1, min(days, 180))
        try:
            from services.vault_analytics import dialog_report

            response = _json_resp(await dialog_report(pool, owner_id, days))
            response.headers["Cache-Control"] = "private, no-store"
            return response
        except Exception as exc:
            log.error("vault_analytics failed (%s)", _owner_reason.classify(exc).code)
            return _err("Аналитика хранилища временно недоступна", 503)

    async def vault_messages(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        try:
            chat_id = int(request.match_info["chat_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор чата", 400)
        try:
            # max(1, ...) обязателен: без него ?limit=-5 уезжал в SQL как
            # LIMIT -5, Postgres отвечал ошибкой, и экран отдавал 500 вместо
            # данных — то есть параметр из запроса ронял эндпоинт.
            limit = max(1, min(int(request.query.get("limit", 200)), 1000))
            offset = max(int(request.query.get("offset", 0)), 0)
        except (TypeError, ValueError):
            limit, offset = 200, 0
        q = request.query
        filters = {
            "media_only": q.get("media_only") in ("1", "true"),
            "deleted_only": q.get("deleted_only") in ("1", "true"),
            "edited_only": q.get("edited_only") in ("1", "true"),
            "direction": (
                q.get("direction") if q.get("direction") in ("in", "out") else None
            ),
        }
        from services import vault_service as _v
        try:
            # По умолчанию отдаём КОНЕЦ переписки: раньше всегда шли первые 200
            # с начала архива, и в длинном чате свежие сообщения были
            # недостижимы вовсе. offset здесь — шаг назад по истории.
            res = await _v.list_messages(
                pool,
                owner_id,
                chat_id,
                limit=limit,
                offset=offset,
                filters=filters,
                newest_first=True,
            )
        except Exception as exc:
            log.error("vault_messages failed (%s)", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать сообщения диалога.")
        return _json_resp({"messages": res["messages"], "has_more": res["has_more"],
                           "limit": limit, "offset": offset})

    async def vault_recent(request: web.Request) -> web.Response:
        """Лента «Недавно удалённое/изменённое» по всем чатам (экран «ловца»)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        kind = request.query.get("type", "deleted")
        if kind not in ("deleted", "edited"):
            kind = "deleted"
        from services import vault_service as _v
        lim = _list_limit(request, 100, 500)
        off = _list_offset(request)
        try:
            items = await _v.recent_activity(pool, owner_id, kind, limit=lim, offset=off)
            total = await _v.recent_activity_total(pool, owner_id, kind)
        except Exception as exc:
            log.error("vault_recent failed (%s)", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать последние сообщения хранилища.")
        return _json_resp({"items": items, "kind": kind,
                           **_page_meta(off, lim, len(items), total)})

    async def vault_settings(request: web.Request) -> web.Response:
        """GET — текущие настройки уведомлений; POST — переключить."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        if request.method == "POST" and owner_id != uid:
            return _err("Чужое хранилище доступно только для просмотра", 403)
        from services import vault_service as _v
        writing = False
        deleted = edited = None
        if request.method == "POST":
            try:
                body = await request.json()
            except Exception:
                return _err("Неверный запрос", 400)
            if not isinstance(body, dict):
                return _err("Неверный запрос", 400)
            deleted, edited = body.get("notify_deleted"), body.get("notify_edited")
            if any(value is not None and not isinstance(value, bool)
                   for value in (deleted, edited)):
                return _err("Настройки уведомлений должны быть логическими значениями", 400)
            writing = deleted is not None or edited is not None
            if writing:
                try:
                    await _v.set_notify_prefs(pool, owner_id, notify_deleted=deleted,
                                              notify_edited=edited)
                except Exception as exc:
                    # An exception could follow a committed UPDATE. Do not invite
                    # a blind retry or log the private contents of the exception.
                    log.error("vault_settings_write reason=%s", _owner_reason.classify(exc).code)
                    return _json_resp({"error": "Не удалось проверить сохранение настроек. "
                                       "Обновите данные хранилища.",
                                       "code": "settings_write_unknown"}, 500)
        try:
            prefs = await _v.get_notify_prefs(pool, owner_id)
            if writing:
                # Disabled/missing connections produce default prefs, not a saved
                # receipt. A concurrent edit may also supersede the requested values.
                reason = None
                if not prefs["active_connection"]:
                    reason = "no_active_connection"
                elif (deleted is not None and prefs["notify_deleted"] is not deleted
                      or edited is not None and prefs["notify_edited"] is not edited):
                    reason = "mismatch"
                if reason:
                    log.warning("vault_settings_readback reason=%s", reason)
                    return _json_resp({"error": "Не удалось проверить сохранение настроек. "
                                       "Обновите данные хранилища.",
                                       "code": "settings_write_unknown"}, 409)
            return _json_resp({"notify_deleted": prefs["notify_deleted"],
                               "notify_edited": prefs["notify_edited"]})
        except Exception as exc:
            log.error("vault_settings_read reason=%s", _owner_reason.classify(exc).code)
            if writing:
                return _json_resp({"error": "Не удалось проверить сохранение настроек. "
                                   "Обновите данные хранилища.",
                                   "code": "settings_write_unknown"}, 500)
            return _json_resp({"error": "Не удалось прочитать настройки уведомлений.",
                               "code": "settings_read_failed"}, 500)

    async def vault_export(request: web.Request) -> web.Response:
        """Экспорт архива (весь или ?chat_id=) в файл: format=json|html."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        chat_id = None
        if request.query.get("chat_id"):
            try:
                chat_id = int(request.query["chat_id"])
            except (TypeError, ValueError):
                return _err("Неверный идентификатор чата", 400)
        fmt = request.query.get("format", "html")
        from services import vault_service as _v
        try:
            data = await _v.export_data(pool, owner_id, chat_id)
        except Exception as exc:
            log.error("vault_export failed (%s)", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Не удалось выгрузить переписку.")
        if fmt == "json":
            body = json.dumps(data, ensure_ascii=False, indent=2)
            ctype, ext = "application/json; charset=utf-8", "json"
        else:
            body = _vault_export_html(data)
            ctype, ext = "text/html; charset=utf-8", "html"
        return web.Response(
            body=body.encode("utf-8"), content_type=ctype.split(";")[0],
            charset="utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="vault_export.{ext}"',
                "X-Export-Truncated": "1" if data.get("truncated") else "0",
                "X-Export-Count": str(data.get("exported", 0)),
                "Cache-Control": "private, no-store",
            })

    async def vault_search(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        q = (request.query.get("q") or "").strip()
        if len(q) < 2:
            return _err("Запрос слишком короткий (минимум 2 символа)", 400)
        from services import vault_service as _v
        try:
            res = await _v.search_messages(pool, owner_id, q, limit=100)
        except Exception as exc:
            log.error("vault_search failed (%s)", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Не удалось выполнить поиск по хранилищу.")
        # complete=False → архив просмотрен не до конца. Без этого «ничего не
        # найдено» было бы неправдой: раньше поиск молча брал только последние
        # 4000 сообщений.
        return _json_resp({
            "results": res["results"],
            "total": len(res["results"]),
            "scanned": res["scanned"],
            "archive_total": res["total"],
            "complete": res["complete"],
        })

    async def vault_media(request: web.Request) -> web.Response:
        """Отдать вложение из архива.

        media_file_id писался в базу с самого начала и не отдавался наружу
        ничем: в архиве была видна подпись «📷 Фото», а самого файла не
        существовало ни в одном экране. Для сообщений, которые собеседник
        УДАЛИЛ, это ломало главное обещание хранилища.

        Файл проксируем через сервер: прямая ссылка Telegram содержит токен
        бота, отдавать её в мини-апп нельзя.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        try:
            chat_id = int(request.match_info["chat_id"])
            msg_id = int(request.match_info["msg_id"])
        except (KeyError, ValueError):
            return _err("Неверный запрос", 400)
        token = _bot_token()
        if not token:
            return _err("Бот не настроен", 500)
        from aiogram import Bot as _Bot

        from services import vault_service as _v

        _b = _Bot(token=token)
        try:
            res = await _v.fetch_media(pool, _b, owner_id, chat_id, msg_id)
        except Exception as exc:
            log.error("vault_media failed (%s)", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Не удалось получить вложение.")
        finally:
            try:
                await _b.session.close()
            except Exception:
                pass
        if not res.get("ok"):
            return _err(res.get("error") or "Не удалось получить файл",
                        int(res.get("status") or 404))
        name = str(res.get("filename") or "file")
        # Имя файла задаёт собеседник — в заголовок оно уходить как есть не
        # должно (перевод строки/кавычка ломают ответ). Кладём безопасный ASCII
        # плюс RFC 5987 для юникодного имени.
        import urllib.parse as _up
        ascii_name = (
            "".join(c for c in name if 32 <= ord(c) < 127 and c not in '"\\')
            or "file"
        )
        # Тип файла тоже задаёт собеседник. Показывать на месте (`inline`) можно
        # только то, что браузер не исполняет: иначе присланный `.html` или
        # `.svg` выполнится на НАШЕМ origin, а там в localStorage лежит
        # `ig_device_token` — ключ автономного входа в аккаунт.
        mime = (str(res.get("mime") or "").split(";")[0]).strip().lower()
        inline = mime in _INLINE_SAFE_MIME
        return web.Response(
            body=res["data"],
            headers={
                "Content-Type": mime if inline else "application/octet-stream",
                "Content-Disposition":
                    f'{"inline" if inline else "attachment"}; '
                    f'filename="{ascii_name}"; '
                    f"filename*=UTF-8''{_up.quote(name)}",
                # Браузер не должен передумывать насчёт типа сам: иначе
                # «текстовый» файл с разметкой внутри он покажет как страницу.
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )

    async def vault_reply(request: web.Request) -> web.Response:
        """Ответ собеседнику ОТ ИМЕНИ пользователя через бизнес-соединение."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        if owner_id != uid:
            return _err("Чужое хранилище доступно только для просмотра", 403)
        try:
            chat_id = int(request.match_info["chat_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            return _err("Введите текст сообщения", 400)
        text = body["text"].strip()
        if not text:
            return _err("Введите текст сообщения", 400)
        from services import vault_service as _v
        token = _bot_token()
        if not token:
            return _err("Бот не настроен", 500)
        from aiogram import Bot as _Bot
        try:
            _b = _Bot(token=token)
        except Exception as exc:
            log.error("vault reply bot unavailable (%s)", _owner_reason.classify(exc).code)
            return _json_resp({"error": "Бот недоступен. Ответ не отправлялся.",
                               "code": "reply_bot_unavailable"}, 503)
        try:
            res = await _v.send_reply(pool, _b, owner_id, chat_id, text)
        except Exception as exc:
            log.error("vault_reply outcome unknown (%s)", _owner_reason.classify(exc).code)
            res = _v.reply_unknown()
        finally:
            try:
                await _b.session.close()
            except Exception:
                pass
        res = _v.reply_receipt(res)
        if not res.get("ok"):
            if res.get("code"):
                return _json_resp({"error": _owner_ru(res["error"]), "code": res["code"]}, res["status"])
            return _err(res.get("error") or "Не отправлено", 400)
        response = {"ok": True, "message_id": res.get("message_id")}
        if res.get("archive_recorded") is False:
            response["archive_recorded"] = False
        return _json_resp(response)

    async def vault_dialogs(request: web.Request) -> web.Response:
        """Список диалогов как в Telegram: папки, непрочитанные, ждущие ответа.

        ?folder=all|unread|waiting|deleted|archived, ?q= — поиск по имени,
        нику, превью и заметке. counts — числа для всех вкладок сразу."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        q = request.query
        try:
            limit = max(1, min(int(q.get("limit", 200)), 500))
            offset = max(int(q.get("offset", 0)), 0)
        except (TypeError, ValueError):
            limit, offset = 200, 0
        from services import vault_dialogs as _vd
        try:
            res = await _vd.dialogs(pool, owner_id, folder=q.get("folder", "all"),
                                    q=(q.get("q") or "")[:100], limit=limit,
                                    offset=offset)
        except Exception as exc:
            log.error("vault_dialogs failed (%s)", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать список диалогов.")
        return _json_resp(res)

    async def vault_dialog_info(request: web.Request) -> web.Response:
        """Карточка одного диалога: объёмы, даты, скорость ответа, CRM."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        try:
            chat_id = int(request.match_info["chat_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор чата", 400)
        from services import vault_dialogs as _vd
        try:
            info = await _vd.dialog_info(pool, owner_id, chat_id)
        except Exception as exc:
            log.error("vault_dialog_info failed (%s)", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать карточку диалога.")
        if not info:
            return _err("Диалог не найден", 404)
        return _json_resp(info)

    async def vault_dialog_state(request: web.Request) -> web.Response:
        """Действия над диалогом: прочитано, отвечено, купил, закрепить,
        в архив, без напоминаний, заметка. Только своё хранилище."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        owner_id, owner_err = _vault_owner(request, uid)
        if owner_err is not None:
            return owner_err
        if owner_id != uid:
            return _err("Чужое хранилище доступно только для просмотра", 403)
        try:
            chat_id = int(request.match_info["chat_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if (not -9_223_372_036_854_775_808 <= chat_id <= 9_223_372_036_854_775_807
                or chat_id == 0):
            return _err("Неверный идентификатор чата", 400)
        from services import vault_dialogs as _vd
        try:
            changes = _vd.validate_state_changes(body)
        except ValueError:
            return _err("Некорректные поля состояния диалога", 400)
        try:
            st = await _vd.set_state(pool, owner_id, chat_id, **changes)
            if not _vd.state_confirms_changes(st, changes):
                raise _vd.DialogStateUnknown("receipt_mismatch")
        except Exception as exc:
            code = (exc.code if isinstance(exc, _vd.DialogStateUnknown)
                    else _owner_reason.classify(exc).code)
            log.warning("vault_dialog_state_unknown code=%s", code)
            return _json_resp({
                "error": "Изменение состояния не подтверждено. Обновите данные диалога перед новой попыткой.",
                "code": "dialog_state_unknown",
            }, 409)
        return _json_resp({"ok": True, "state": st})

    # «Хранилище» (Echo Vault)
    app.router.add_get("/api/miniapp/vault/owners", vault_owners)
    app.router.add_get("/api/miniapp/vault/dialogs", vault_dialogs)
    app.router.add_get("/api/miniapp/vault/chat/{chat_id}/info", vault_dialog_info)
    app.router.add_post("/api/miniapp/vault/chat/{chat_id}/state", vault_dialog_state)
    app.router.add_get("/api/miniapp/vault/status", vault_status)
    app.router.add_get("/api/miniapp/vault/analytics", vault_analytics)
    app.router.add_get("/api/miniapp/vault/chat/{chat_id}/messages", vault_messages)
    app.router.add_get("/api/miniapp/vault/search", vault_search)
    app.router.add_get("/api/miniapp/vault/recent", vault_recent)
    app.router.add_get("/api/miniapp/vault/export", vault_export)
    app.router.add_get("/api/miniapp/vault/settings", vault_settings)
    app.router.add_post("/api/miniapp/vault/settings", vault_settings)
    app.router.add_post("/api/miniapp/vault/chat/{chat_id}/reply", vault_reply)
    app.router.add_get("/api/miniapp/vault/media/{chat_id}/{msg_id}", vault_media)

    async def vault_telegram_compose(request):
        from services.telegram_ai_compose import handle
        return await handle(request, pool, vault=True)

    app.router.add_post("/api/miniapp/vault/chat/{chat_id}/telegram-compose", vault_telegram_compose)
