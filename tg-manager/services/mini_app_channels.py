"""Каналы и группы владельца — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 15 маршрутов `/api/miniapp/channel/*`
и `/api/miniapp/channels/*` и 16 функций. Вместе с ними уехало замыкание
`_mass_membership_op` — массовое вступление и выход флотом; его единственные
потребители это `channels_bulk_join` и `channels_bulk_leave`.

В монолите остались `channels_bulk_edit` и `channels_import_all`: это
двухстрочные обёртки над ОБЩИМИ замыканиями `_bulk_edit_op` и `_import_all_op`,
которыми пользуются ещё боты, профили аккаунтов и группы — переносить вместе с
ними пришлось бы и их.

Здесь — только разбор запроса, скоуп владельца, русские ошибки и постановка
операции через `operation_bus`; работа с Telegram живёт в
`services/account_manager.py` и `services/channel_*`. Поведение при переносе не
менялось: тела обработчиков и строки регистрации маршрутов перенесены дословно.
"""
from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
import re
import time
from uuid import UUID

from aiohttp import web

from services import tg_block as _tg_block


def _channel_photo_peer(channel_id: int, kind: str) -> int | None:
    """Canonicalize only known Telegram peer types; never resolve a username."""
    if not -(2**52) < channel_id < 2**52 or not channel_id:
        return None
    marker = 10**12
    if kind in ("channel", "supergroup"):
        peer = -(marker + channel_id) if channel_id > 0 else channel_id
        return peer if -(2**52) < peer < -marker else None
    if kind in ("group", "chat"):
        return -abs(channel_id) if 0 < abs(channel_id) < marker else None
    return None


async def _telegram_channel_thumbnail(token: str, peer: int) -> bytes | None:
    import aiohttp
    from services import bot_api
    from services.mini_app_bots import _telegram_thumbnail_file

    async with asyncio.timeout(6), aiohttp.ClientSession() as session:
        reply = await bot_api._call(session, token, "getChat", chat_id=peer)
        chat = reply.get("result") if reply.get("ok") is True else None
        if not isinstance(chat, dict) or type(chat.get("id")) is not int or chat["id"] != peer:
            return None
        allowed = {"channel", "supergroup"} if peer < -(10**12) else {"group"}
        if chat.get("type") not in allowed:
            return None
        photo = chat.get("photo")
        file_id = photo.get("small_file_id") if isinstance(photo, dict) else None
        if not isinstance(file_id, str) or not file_id:
            return None
        return await _telegram_thumbnail_file(session, token, file_id)


# Предохранитель выгрузки, как у истории операций: файл больше этого не
# собираем в памяти, а об обрезке пишем последней строкой самого файла.
_EXPORT_CAP = 50_000
_TG_PEER_MARK = 10**12


def _export_link(row: dict) -> dict:
    """Ссылка на канал по данным базы — без запроса в Telegram.

    `username` хранится без «@», но старые строки попадаются и с ним, и с
    готовым `t.me/…`: режем всё это, иначе в файле окажется `t.me/@имя`.
    Номер приватного канала лежит то в «голом» виде, то как peer `-100…`;
    для `t.me/c/` нужен голый. У обычной (не супер) группы такой ссылки нет.
    """
    name = str(row.get("username") or "").strip()
    name = re.sub(r"^(https?://)?(t\.me/|telegram\.me/)?@?", "", name, flags=re.I).strip("/")
    if name and re.fullmatch(r"[A-Za-z0-9_]{4,32}", name):
        return {"link": f"https://t.me/{name}", "note": ""}
    try:
        cid = int(row.get("channel_id") or 0)
    except (TypeError, ValueError):
        cid = 0
    if row.get("type") in ("group", "chat"):
        return {"link": "", "note": "приватная группа — ссылка-приглашение не сохранена"}
    internal = -cid - _TG_PEER_MARK if cid < -_TG_PEER_MARK else cid
    if internal > 0:
        return {"link": f"https://t.me/c/{internal}",
                "note": "приватный — ссылка открывается только участникам"}
    return {"link": "", "note": "ссылка неизвестна"}


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты каналов и групп на приложении мини-аппа."""
    from services import operation_bus as _obus
    from services import postbot as _postbot
    from services import post_format as _post_format
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _CHANNEL_IS_GROUP_SQL, _CHANNELS_ONE_ROW_SQL, _cached_user, _channel_filter_sql, _csv_resp, _err, _get_uid, _json_resp,
        _list_limit, _list_offset, _page_meta, _mark_degraded, DEGRADED_HEADER,
        _safe_count, _safe_fetch, _safe_fetchrow, channel_edit_worker_op, log,
        _CHANNEL_IRREVERSIBLE_OPS, CHANNEL_CONFIRM_WORD, channel_clear_limit,
        channel_manage_confirmed, channel_manage_worker_op, managed_channel_role,
    )
    from services.security import (
        selection_ids, tg_id, validate_integer, validate_string,
    )

    # Режимы задержки массового вступления. Единственный потребитель —
    # `_mass_membership_op`, уехавший сюда вместе с ручками.
    _JOIN_DELAY_MODES = ("fast", "normal", "slow", "smart")
    # Какие аккаунты вообще возьмёт массовое вступление/выход — ОДИН отбор
    # на продукт: его читает и прогноз, и сам запуск. Два одинаковых запроса
    # рядом означали бы, что число в подтверждении и число в работе могут
    # разойтись после любой правки одного из них.
    _READY_ACCOUNTS_SQL = (
        "SELECT id FROM tg_accounts WHERE id = ANY($1::bigint[]) AND owner_id=$2 "
        "AND is_active AND session_str IS NOT NULL"
    )

    @_cached_user()
    async def channels(request: web.Request) -> web.Response:
        """Каналы владельца: страница + срез + поиск + честные счётчики срезов.

        Поиск и срезы (каналы/группы/мои/чужие) раньше считались на клиенте по
        уже загруженным страницам. У кого каналов больше страницы, поиск по
        каналу со следующей страницы не находил ничего, а чип «👑 Мои 500»
        показывал не сколько их, а сколько успело загрузиться — рядом с
        заголовком, где стояло настоящее общее число.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = request.rel_url.query
        try:
            limit = min(validate_integer(q.get("limit", "500"), min_val=1, max_val=5000) or 500, 5000)
        except (ValueError, TypeError):
            limit = 500
        try:
            offset = max(validate_integer(q.get("offset", "0"), min_val=0) or 0, 0)
        except (ValueError, TypeError):
            offset = 0
        kind = q.get("kind") if q.get("kind") in ("channel", "group") else None
        role = q.get("role") if q.get("role") in ("mine", "foreign") else None
        search = (q.get("search") or "").strip()[:100] or None

        cond, extra = _channel_filter_sql(kind, role, search, next_param=4)
        from services import list_sort
        order = list_sort.order_by("channels", q.get("sort"), q.get("dir"))
        # Страница, итог, счётчики чипов и сводка блокировок независимы —
        # одним кругом (база в другом регионе, ~145 мс на запрос; 17.12.2026).
        from services import tg_block_watch
        rows_coro = pool.fetch(
            f"""WITH visible AS ({_CHANNELS_ONE_ROW_SQL})
               SELECT channel_id AS id, channel_id, username, title, member_count,
                      type, added_at, is_admin, is_creator,
                      tg_blocked_at, tg_block_reason, tg_replaced_by,
                      tg_partial_reason, tg_search_hidden_at,
                      CASE
                          WHEN is_creator THEN 'owner'
                          WHEN is_admin THEN 'admin'
                          WHEN is_admin IS FALSE THEN 'member'
                          ELSE 'unknown'
                      END AS role
               FROM visible
               WHERE TRUE{cond}
               ORDER BY {order}, channel_id
               LIMIT $2 OFFSET $3""", uid, limit, offset, *extra)
        # Считаем ТО ЖЕ, что показывает список: он отдаёт DISTINCT channel_id, а
        # счётчик брал DISTINCT id (первичный ключ строки). Один и тот же канал
        # лежит в managed_channels отдельной строкой у каждого владельца, а выборка
        # тянет ещё и чужие строки — из экосистем и рабочих пространств. Общий
        # канал попадал в список один раз, а в счётчик — столько раз, сколько у
        # него владельцев: шапка писала «47 каналов» там, где их 40, и кнопка
        # «Загрузить ещё» предлагала догрузить то, чего нет. То же правило — и в
        # счётчиках чипов ниже: они стоят рядом с этой же шапкой.
        #
        # Сколько каналов отвечает ТЕКУЩЕМУ срезу: по нему считается «загрузить
        # ещё», и он обязан совпадать с тем, что реально отдаётся страницами.
        cond_total, extra_total = _channel_filter_sql(kind, role, search, next_param=2)
        total_coro = pool.fetchval(
            f"""WITH visible AS ({_CHANNELS_ONE_ROW_SQL})
                SELECT COUNT(*) FROM visible WHERE TRUE{cond_total}""",
            uid, *extra_total)
        # Счётчики чипов — по ВСЕМ видимым каналам (и с учётом поиска, если он
        # есть), одним запросом вместо подсчёта загруженного на клиенте.
        cond_counts, extra_counts = _channel_filter_sql(None, None, search, next_param=2)
        counts_coro = pool.fetchrow(
            f"""WITH visible AS ({_CHANNELS_ONE_ROW_SQL})
                SELECT COUNT(*) AS all_n,
                       COUNT(*) FILTER (WHERE {_CHANNEL_IS_GROUP_SQL}) AS group_n,
                       COUNT(*) FILTER (WHERE NOT {_CHANNEL_IS_GROUP_SQL}) AS channel_n,
                       COUNT(*) FILTER (WHERE is_creator IS TRUE) AS mine_n,
                       COUNT(*) FILTER (WHERE is_admin IS FALSE) AS foreign_n
                  FROM visible
                 WHERE TRUE{cond_counts}""", uid, *extra_counts)
        rows, total, crow, blocks = await asyncio.gather(
            rows_coro, total_coro, counts_coro,
            tg_block_watch.block_summary(pool, uid, strict=True), return_exceptions=True)
        # An unreadable catalogue is not an empty catalogue. Wait for all
        # independent reads to settle; never cache a manufactured zero.
        for result in (rows, total, crow, blocks):
            if isinstance(result, asyncio.CancelledError):
                raise result
        try:
            if not isinstance(rows, list) or type(total) is not int or total < 0 or crow is None:
                raise ValueError("invalid catalogue receipt")
            counts = {name: crow[name + "_n"] for name in ("all", "channel", "group", "mine", "foreign")}
            if any(type(n) is not int or n < 0 for n in counts.values()):
                raise ValueError("invalid counter receipt")
            rows = [{**dict(row), "channel_id_text": str(row["channel_id"]),
                     "tg_block": _tg_block.describe_block(dict(row)),
                     "tg_limits": _tg_block.describe_limits(dict(row))}
                    for row in rows]
        except Exception:
            _mark_degraded()
            log.warning("channels: catalogue unavailable")
            return _err("Каталог каналов временно недоступен", 503)
        if not isinstance(blocks, dict):
            blocks = None
        # Блокировка Telegram — отдельное состояние канала (не пауза и не сбой
        # сети): метка, причина и с какого времени. И сводка для шапки: сколько
        # заблокировано и не было ли недавно волны «упало N разом».
        response = _json_resp({"channels": rows, "total": total,
                               "resource_menu": True, "blocks": blocks,
                               "counts": counts, "offset": offset, "limit": limit})
        if blocks is None:
            # Preserve the partial-read indicator on cached responses too.
            _mark_degraded()
            response.headers[DEGRADED_HEADER] = "1"
        return response

    async def channels_export(request: web.Request) -> web.Response:
        """Выгрузка СВОИХ каналов и ссылок на них: CSV-файл или список ссылок.

        «Свои» — где аккаунт владельца создатель или администратор (`role=owner`
        сужает до одних созданных). Чужие каналы, где аккаунт только подписчик,
        в выгрузку не попадают: файл несут наружу как список своей сети.
        Ссылку строим из того, что уже лежит в базе, без похода в Telegram:
        публичный — `t.me/имя`, приватный — `t.me/c/номер` (открывается только
        участникам, об этом пишем в колонке «Примечание», а не молчим).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        q = request.rel_url.query
        kind = q.get("kind") if q.get("kind") in ("channel", "group", "all") else "channel"
        owner_only = q.get("role") == "owner"
        cond, extra = _channel_filter_sql(None if kind == "all" else kind,
                                          "mine" if owner_only else None, None,
                                          next_param=3)
        if not owner_only:
            cond += " AND (is_creator IS TRUE OR is_admin IS TRUE)"
        cap = _EXPORT_CAP
        try:
            rows = await pool.fetch(
                f"""WITH visible AS ({_CHANNELS_ONE_ROW_SQL})
               SELECT channel_id, username, title, member_count, type,
                      is_creator, is_admin, tg_blocked_at
                 FROM visible
                WHERE TRUE{cond}
                ORDER BY lower(COALESCE(title, '')), channel_id
                LIMIT $2""", uid, cap + 1, *extra)
            rows = [dict(r) for r in rows]
        except Exception:
            _mark_degraded()
            log.warning("channels_export: unavailable")
            return _err("Выгрузка каналов временно недоступна", 503)
        truncated = len(rows) > cap
        rows = rows[:cap]
        items = [{**_export_link(r),
                  "title": r.get("title") or "",
                  "kind": "group" if r.get("type") in ("supergroup", "group", "chat") else "channel",
                  "role": "owner" if r.get("is_creator") else "admin",
                  "username": r.get("username") or "",
                  "members": int(r.get("member_count") or 0),
                  "channel_id": str(r.get("channel_id")),
                  "blocked": bool(r.get("tg_blocked_at"))}
                 for r in rows]
        if q.get("format") == "json":
            return _json_resp({"items": items, "total": len(items), "truncated": truncated})
        header = ["Название", "Тип", "Роль", "Ссылка", "Имя (@)", "Участников", "ID", "Примечание"]
        data = []
        for it in items:
            note = [it["note"]] if it["note"] else []
            if it["blocked"]:
                note.append("заблокирован Telegram")
            data.append([it["title"], "Группа" if it["kind"] == "group" else "Канал",
                         "Владелец" if it["role"] == "owner" else "Администратор",
                         it["link"], ("@" + it["username"]) if it["username"] else "",
                         it["members"], it["channel_id"], "; ".join(note)])
        if truncated:
            data.append(["", "", f"Выгрузка неполная: показаны первые {cap} строк."]
                        + [""] * (len(header) - 3))
        return _csv_resp("my_channels.csv", header, data)

    async def post_to_channel(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        text = validate_string(body.get("text"), max_len=4096)
        if not text:
            return _err("Нужен текст")
        if _postbot.has_explicit_intent(text) and not _postbot.parse_reference(text):
            return _err("Неверный формат: укажите @PostBot и один код публикации", 400)
        if len(text) > 4096:
            return _err("Сообщение длиннее 4096 символов")
        ch = await _safe_fetchrow(pool,
            "SELECT channel_id, title, acc_id, access_hash FROM managed_channels WHERE channel_id=$1 AND owner_id=$2",
            ch_id, uid)
        if not ch:
            return _err("Канал не найден", 404)
        if not ch.get("acc_id"):
            return _err("У канала нет привязанного аккаунта", 400)
        # Отложенная публикация: schedule_minutes минут от текущего момента.
        try:
            schedule_minutes = max(0, min(int(body.get("schedule_minutes") or 0), 60 * 24 * 30))
        except (TypeError, ValueError):
            schedule_minutes = 0
        sched = None
        if schedule_minutes > 0:
            # Округление до минуты обязательно: «сейчас + N минут» у двух тапов
            # различается микросекундами, окно идемпотентности сравнивает
            # scheduled_for точно и не срабатывает ни разу — в канал уходит
            # второй такой же пост.
            from services.operation_bus import quantized_schedule_iso
            sched = quantized_schedule_iso(schedule_minutes)
        try:
            from services.operation_bus import submit
            # Пост в свой канал — та же операция, что единая публикация
            # (mass_publish): гейт запрещённого контента и правила редактора
            # канала стоят только в ней. bulk_post_to_channel — это «несколько
            # аккаунтов в один чужой чат», и карточке своего канала он не нужен.
            op_id = await submit(pool, uid, "mass_publish", {
                "account_ids": [int(ch["acc_id"])],
                "channel_ids": [int(ch_id)],
                "text": text,
                "target": "all",
            }, total_items=1, scheduled_for=sched,
                label=f"Пост в канал «{(ch.get('title') or ch_id)}»")
            return _json_resp({"ok": True, "op_id": op_id, "scheduled_minutes": schedule_minutes})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception:
            log.exception("post_to_channel ch=%d uid=%d", ch_id, uid)
            return _err("Не удалось поставить публикацию в очередь", 500)

    async def pin_channel_last_post(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        ch_id = tg_id(request.match_info.get("ch_id"))
        if ch_id is None:
            return _err("Неверный идентификатор канала", 400)
        ch = await _safe_fetchrow(pool,
            "SELECT id, acc_id FROM managed_channels "
            "WHERE channel_id=$1 AND owner_id=$2", ch_id, uid)
        if not ch:
            return _err("Канал не найден", 404)
        if not ch.get("acc_id"):
            return _err("У канала нет привязанного аккаунта", 400)
        try:
            from services.operation_bus import submit
            op_id = await submit(pool, uid, "pin_last_post", {
                "channel_ref": int(ch_id),
                "account_id": int(ch["acc_id"]),
                "managed_channel_row_id": int(ch["id"]),
            }, total_items=1)
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception:
            log.exception("pin_channel_last_post ch=%d uid=%d", ch_id, uid)
            return _err("Не удалось поставить закрепление в очередь", 500)

    async def channel_invite_link(request: web.Request) -> web.Response:
        """Сгенерировать/получить инвайт-ссылку канала (инлайн, один Telethon-вызов).
        Возможность account_manager.get_channel_invite_link раньше была недоступна в UI."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор канала", 400)
        ch = await _safe_fetchrow(pool,
            "SELECT channel_id, title, acc_id, access_hash FROM managed_channels "
            "WHERE channel_id=$1 AND owner_id=$2", ch_id, uid)
        if not ch:
            return _err("Канал не найден", 404)
        if not ch.get("acc_id"):
            return _err("У канала нет привязанного аккаунта", 400)
        acc = await _safe_fetchrow(pool,
            "SELECT id, session_str, device_model, system_version, app_version, "
            "lang_code, system_lang_code, "
            "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE", int(ch["acc_id"]), uid)
        if not acc or not acc.get("session_str"):
            return _err("Привязанный аккаунт недоступен", 400)
        try:
            from services import account_manager
            link = await account_manager.get_channel_invite_link(
                acc["session_str"], int(ch_id), _acc=dict(acc),
                access_hash=int(ch.get("access_hash") or 0),
            )
            if not link:
                return _err("Не удалось получить ссылку (нужны права администратора у аккаунта)", 400)
            return _json_resp({"ok": True, "invite_link": link, "title": ch.get("title") or ""})
        except Exception:
            log.exception("channel_invite_link ch=%d uid=%d", ch_id, uid)
            return _err("Ошибка получения ссылки", 500)

    async def _settings_target(request: web.Request):
        """Канал владельца + его аккаунт для чтения/правки настроек.

        (uid, ch, acc, None) или (.., ошибка-ответ)."""
        uid = _get_uid(request)
        if not uid:
            return None, None, None, _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
        except (KeyError, ValueError):
            return uid, None, None, _err("Неверный идентификатор канала", 400)
        ch = await _safe_fetchrow(pool,
            "SELECT channel_id, title, username, type, acc_id, access_hash "
            "FROM managed_channels WHERE channel_id=$1 AND owner_id=$2", ch_id, uid)
        if not ch:
            return uid, None, None, _err("Канал не найден", 404)
        if not ch.get("acc_id"):
            return uid, ch, None, _err("У канала нет привязанного аккаунта", 400)
        acc = await _safe_fetchrow(pool,
            "SELECT id, session_str, device_model, system_version, app_version, "
            "lang_code, system_lang_code, "
            "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE",
            int(ch["acc_id"]), uid)
        if not acc or not acc.get("session_str"):
            return uid, ch, None, _err("Привязанный аккаунт недоступен", 400)
        return uid, ch, acc, None

    async def _discussion_groups(uid: int, acc_id: int) -> list[dict]:
        """Группы владельца, которые ЭТОТ ЖЕ аккаунт может сделать обсуждением."""
        rows = await _safe_fetch(pool,
            "SELECT channel_id, title, username FROM managed_channels "
            "WHERE owner_id=$1 AND acc_id=$2 AND type IN ('supergroup','group') "
            "AND COALESCE(is_admin, TRUE) ORDER BY title NULLS LAST LIMIT 200",
            uid, acc_id)
        return [{"channel_id": int(r["channel_id"]),
                 "title": r.get("title") or (("@" + r["username"]) if r.get("username") else str(r["channel_id"]))}
                for r in rows]

    async def channel_settings_get(request: web.Request) -> web.Response:
        """Настройки канала/группы из Telegram (через аккаунт-владельца)."""
        uid, ch, acc, bad = await _settings_target(request)
        if bad is not None:
            return bad
        from services import channel_settings as _cs
        try:
            snap = await _cs.read_settings(
                acc["session_str"], int(ch["channel_id"]), acc=dict(acc),
                access_hash=int(ch.get("access_hash") or 0), username=ch.get("username") or "")
        except Exception as e:
            log.warning("channel_settings_get ch=%s: %s", ch["channel_id"], e)
            return _err(_cs.error_ru(e) or "Не удалось прочитать настройки", 400)
        groups = [] if snap.get("is_group") else await _discussion_groups(uid, int(acc["id"]))
        return _json_resp({"ok": True, "settings": snap, "groups": groups,
                           "perm_labels": _cs.PERM_LABELS})

    async def channel_settings_set(request: web.Request) -> web.Response:
        """Поменять ОДНУ настройку. Ответ — снимок после правки (что реально стоит)."""
        uid, ch, acc, bad = await _settings_target(request)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        from services import channel_settings as _cs
        from services import infra_memory as _im
        key = str(body.get("key") or "")
        is_group = (ch.get("type") or "") in ("supergroup", "group")
        if "is_group" in body:
            is_group = bool(body.get("is_group"))
        value, verr = _cs.validate(key, body.get("value"), is_group=is_group)
        if verr:
            return _err(verr, 400)
        if await _im.is_account_quarantined(pool, int(acc["id"])):
            return _err("Аккаунт канала под ограничением Telegram — правки отложены, "
                        "чтобы не усугубить", 409)
        group_ref = None
        if key == "discussion" and value:
            allowed = {g["channel_id"] for g in await _discussion_groups(uid, int(acc["id"]))}
            if value not in allowed:
                return _err("Группа должна быть вашей и под тем же аккаунтом, что и канал", 400)
            g = await _safe_fetchrow(pool,
                "SELECT access_hash FROM managed_channels WHERE channel_id=$1 AND owner_id=$2",
                value, uid)
            group_ref = (value, int((g or {}).get("access_hash") or 0))
        try:
            snap = await _cs.apply_setting(
                acc["session_str"], int(ch["channel_id"]), key, value, acc=dict(acc),
                access_hash=int(ch.get("access_hash") or 0),
                username=ch.get("username") or "", group_ref=group_ref)
        except Exception as e:
            log.warning("channel_settings_set ch=%s key=%s: %s", ch["channel_id"], key, e)
            return _err(_cs.error_ru(e) or "Не удалось применить", 400)
        if key == "username":
            try:
                await pool.execute(
                    "UPDATE managed_channels SET username=$3 WHERE channel_id=$1 AND owner_id=$2",
                    int(ch["channel_id"]), uid, snap.get("username") or None)
            except Exception:
                log.warning("channel_settings_set: username в каталоге не обновлён", exc_info=True)
        return _json_resp({"ok": True, "settings": snap})

    avatar_cache: OrderedDict[tuple[int, int, int], tuple[float, str | None]] = OrderedDict()
    avatar_slot = asyncio.Semaphore(1)

    async def channel_avatar(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Нужна авторизация", 401)
        raw = request.match_info.get("ch_id", "")
        if not re.fullmatch(r"-?[1-9][0-9]{0,15}", raw) or not -(2**52) < int(raw) < 2**52:
            return _err("Неверный идентификатор канала или чата", 400)
        ch_id = int(raw)

        async def owner_row():
            # Catalogue visibility can also come from a workspace; this read
            # needs the direct tenant record with existing admin/owner access.
            return await _safe_fetchrow(pool,
                """SELECT type FROM managed_channels WHERE channel_id=$1 AND owner_id=$2
                   AND (is_creator IS TRUE OR is_admin IS TRUE)""", ch_id, uid)

        def thumbnail(value):
            res = _json_resp({"avatar": value})
            res.headers["Cache-Control"] = "private, no-store"
            return res

        row = await owner_row()
        if not row:
            return _err("Канал или чат не найден", 404)
        peer = _channel_photo_peer(ch_id, row["type"])
        if peer is None:
            return thumbnail(None)
        key = (uid, ch_id, peer)
        cached = avatar_cache.get(key)
        if cached and cached[0] > time.monotonic():
            avatar_cache.move_to_end(key)
            return thumbnail(cached[1])
        if avatar_slot.locked():
            return thumbnail(None)
        from config import BOT_TOKEN

        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", BOT_TOKEN or ""):
            return thumbnail(None)
        async with avatar_slot:
            try:
                data = await _telegram_channel_thumbnail(BOT_TOKEN, peer)
            except Exception:
                data = None
            same = await owner_row()
            if not same or _channel_photo_peer(ch_id, same["type"]) != peer:
                return _err("Канал или чат не найден", 404)
            value = base64.b64encode(data).decode("ascii") if data else None
            avatar_cache[key] = (time.monotonic() + (60 if value else 30), value)
            avatar_cache.move_to_end(key)
            if len(avatar_cache) > 64:
                avatar_cache.popitem(last=False)
            return thumbnail(value)

    async def channel_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор канала", 400)
        ch = await _safe_fetchrow(pool,
            """SELECT channel_id, username, title, type,
                      COALESCE(members_count, 0) AS member_count,
                      acc_id, added_at, is_admin, is_creator,
                      tg_blocked_at, tg_block_reason, tg_replaced_by,
                      tg_partial_reason, tg_search_hidden_at
               FROM managed_channels WHERE channel_id=$1 AND owner_id=$2""", ch_id, uid)
        if not ch:
            return _err("Канал не найден", 404)
        acc = None
        if ch and ch.get("acc_id"):
            acc = await _safe_fetchrow(pool,
                "SELECT id, phone, first_name, username FROM tg_accounts WHERE id=$1 AND owner_id=$2",
                ch["acc_id"], uid)
        # Card preview, not the workspace-wide operations list. Use only typed
        # targets written by the corresponding producer. Titles, usernames and
        # operation_log.target do not prove a link; some "channel_ids" are row IDs.
        try:
            recent_ops = [dict(row) for row in await pool.fetch(
                """WITH recent AS MATERIALIZED (
                       SELECT id, op_type, label, status, done_items, total_items,
                              created_at, params
                       FROM operation_queue WHERE owner_id=$1
                       ORDER BY created_at DESC, id DESC LIMIT 512
                   )
                   SELECT id, op_type, label, status, done_items, total_items, created_at
                   FROM recent
                   WHERE CASE
                       WHEN op_type IN ('mass_publish', 'bulk_seo_apply', 'check_owned_restrictions')
                           THEN params->'channel_ids' @> jsonb_build_array($2::bigint)
                       WHEN op_type='bulk_chan_exec'
                           THEN params->'channel_acc_pairs'
                                @> jsonb_build_array(jsonb_build_object('channel_id', $2::bigint))
                       WHEN op_type='promote_all_admins'
                           THEN params->'channel_id'=to_jsonb($2::bigint)
                       WHEN op_type='pin_last_post'
                           THEN params->'channel_ref' IN (to_jsonb($2::bigint), to_jsonb($2::bigint::text))
                       WHEN op_type='bulk_create_channels'
                           THEN params->'replaces_channel_id'=to_jsonb($2::bigint)
                       ELSE FALSE
                   END
                   ORDER BY created_at DESC, id DESC LIMIT 8""", uid, ch_id)]
        except Exception as exc:
            log.warning("channel_detail: resource journal unavailable error_type=%s", type(exc).__name__)
            recent_ops = None
        # ── Статистика роста участников (снимок за день + дельты) ─────────────
        mc = int(ch.get("member_count") or 0)
        if mc > 0:
            try:
                await pool.execute(
                    """INSERT INTO channel_member_history(owner_id, channel_id, members_count)
                       VALUES($1,$2,$3)
                       ON CONFLICT (owner_id, channel_id, captured_on)
                       DO UPDATE SET members_count=EXCLUDED.members_count, captured_at=NOW()""",
                    uid, ch_id, mc)
            except Exception:
                log.debug("channel_detail: member snapshot failed ch=%d", ch_id)
        hist = await _safe_fetch(pool,
            """SELECT members_count, captured_on FROM channel_member_history
               WHERE owner_id=$1 AND channel_id=$2
               ORDER BY captured_on DESC LIMIT 30""", uid, ch_id)
        def _delta(days):
            from datetime import date as _date, timedelta as _tdd
            cutoff = _date.today() - _tdd(days=days)
            for r in hist:
                if r["captured_on"] <= cutoff:
                    return mc - int(r["members_count"])
            return None
        member_growth = {
            "current": mc,
            "points": len(hist),
            "d1": _delta(1),
            "d7": _delta(7),
            "d30": _delta(30),
            "series": [
                {"d": r["captured_on"].isoformat(), "c": int(r["members_count"])}
                for r in reversed(hist)
            ],
        }
        # Публикаций через нас — из channel_service (единственный источник этой метрики).
        posts_published = 0
        try:
            from services import channel_service
            stats = await channel_service.get_channel_stats(pool, ch_id, uid)
            posts_published = int(stats.get("posts_published") or 0)
        except Exception:
            log.debug("channel_detail: posts_published failed ch=%d", ch_id)
        return _json_resp({
            "channel": {**dict(ch), "channel_id_text": str(ch["channel_id"]),
                        "role": managed_channel_role(ch),
                        "tg_block": _tg_block.describe_block(dict(ch)),
                        "tg_limits": _tg_block.describe_limits(dict(ch))},
            "linked_account": acc,
            "recent_ops": recent_ops,
            "member_growth": member_growth,
            "posts_published": posts_published,
        })

    async def channel_edit(request: web.Request) -> web.Response:
        """Изменить название/описание/username канала (op: title|about|username).
        Маппится на op_type=bulk_chan_exec (per-channel пара)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        op = body.get("op")
        value = (body.get("value") or "").strip()
        worker_op = channel_edit_worker_op(op)
        if not worker_op or not value:
            return _err("Укажите, что менять (название, описание, @username или аватар), и новое значение", 400)
        if op == "title" and len(value) > 128:
            return _err("Название канала — до 128 символов", 400)
        if op == "avatar" and not value.lower().startswith(("http://", "https://")):
            # value — ссылка на картинку (её подставляет загрузчик файла или
            # вводит владелец). Исполнитель качает её по SSRF-гарду.
            return _err("Аватар — ссылка на изображение (http/https) или загрузите файл", 400)
        ch = await _safe_fetchrow(pool,
            "SELECT channel_id, title, acc_id FROM managed_channels WHERE channel_id=$1 AND owner_id=$2",
            ch_id, uid)
        if not ch:
            return _err("Канал не найден", 404)
        if not ch.get("acc_id"):
            return _err("У канала нет привязанного аккаунта", 400)
        params = {
            "op": worker_op,
            "value": value,
            "base_uname": value,
            "channel_acc_pairs": [{"channel_id": ch_id, "acc_id": int(ch["acc_id"]), "title": ch.get("title") or ""}],
        }
        try:
            op_id = await _obus.submit(
                pool, uid, "bulk_chan_exec", params,
                total_items=1, label=f"Канал: {op}")
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channel_edit uid=%d ch=%d op=%s", uid, ch_id, op)
            return _owner_reason.response(exc)

    async def channel_identity_history(request: web.Request) -> web.Response:
        """Как менялось название канала — и чем вернуть прежнее.

        Таблицу `channel_identity_history` писал исполнитель переименования с
        самого её появления, и НЕ ЧИТАЛ никто: ни ручки, ни экрана. Владелец
        переименовал сеть каналов массовой операцией и не мог узнать, как они
        назывались до неё — прежнее название не хранилось больше нигде
        (`managed_channels.title` переписывается тем же исполнителем). Колонка
        `reverted_at` в таблице говорит, что возврат задумывался, но его тоже
        не было.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор канала", 400)
        limit = _list_limit(request, 20, 200)
        offset = _list_offset(request)
        rows = await _safe_fetch(pool,
            """SELECT id, old_title, new_title, source, operation_id,
                      reverted_at, created_at
                 FROM channel_identity_history
                WHERE owner_id=$1 AND channel_id=$2
                ORDER BY created_at DESC, id DESC
                LIMIT $3 OFFSET $4""",
            uid, ch_id, limit, offset) or []
        total = await _safe_count(pool,
            "SELECT COUNT(*) FROM channel_identity_history"
            " WHERE owner_id=$1 AND channel_id=$2", uid, ch_id)
        return _json_resp({
            "items": [dict(r) for r in rows],
            "total": max(total, len(rows) + offset),
            "page": _page_meta(offset, limit, len(rows),
                               max(total, len(rows) + offset))})

    async def channel_identity_revert(request: web.Request) -> web.Response:
        """Вернуть каналу прежнее название по строке его истории.

        Идёт тем же путём, что обычная правка названия (`bulk_chan_exec`,
        op=chan_title): второго способа переименовать канал не заводим — у
        первого есть и аренда аккаунта, и флуд-пауза, и журнал. Отметку
        «отменено» ставит ИСПОЛНИТЕЛЬ после успешного переименования: поставь
        её здесь, и история утверждала бы отмену, которой не было (операция
        ждёт свободный аккаунт и может не состояться вовсе).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            hist_id = int(body.get("history_id"))
        except (TypeError, ValueError):
            return _err("Укажите, какую запись истории отменить", 400)
        row = await _safe_fetchrow(pool,
            "SELECT id, old_title FROM channel_identity_history"
            " WHERE id=$1 AND owner_id=$2 AND channel_id=$3",
            hist_id, uid, ch_id)
        if not row:
            return _err("Запись истории не найдена", 404)
        old_title = str(row["old_title"] or "").strip()
        if not old_title:
            return _err("В этой записи прежнее название не сохранилось", 400)
        if len(old_title) > 128:
            return _err("Прежнее название длиннее 128 символов — Telegram его "
                        "больше не примет", 400)
        ch = await _safe_fetchrow(pool,
            "SELECT channel_id, title, acc_id FROM managed_channels"
            " WHERE channel_id=$1 AND owner_id=$2", ch_id, uid)
        if not ch:
            return _err("Канал не найден", 404)
        if not ch.get("acc_id"):
            return _err("У канала нет привязанного аккаунта", 400)
        if str(ch.get("title") or "").strip() == old_title:
            return _err("Канал уже называется так", 400)
        params = {
            "op": "chan_title",
            "value": old_title,
            "base_uname": old_title,
            "revert_of": hist_id,
            "channel_acc_pairs": [{"channel_id": ch_id,
                                   "acc_id": int(ch["acc_id"]),
                                   "title": ch.get("title") or ""}],
        }
        try:
            op_id = await _obus.submit(
                pool, uid, "bulk_chan_exec", params,
                total_items=1, label=f"Вернуть название: {old_title[:40]}")
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channel_identity_revert uid=%d ch=%d", uid, ch_id)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "op_id": op_id, "value": old_title})

    async def channel_promote(request: web.Request) -> web.Response:
        """Назначить все аккаунты администраторами канала (promote_all_admins)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор канала", 400)
        ch = await _safe_fetchrow(pool,
            "SELECT channel_id, acc_id FROM managed_channels WHERE channel_id=$1 AND owner_id=$2",
            ch_id, uid)
        if not ch:
            return _err("Канал не найден", 404)
        if not ch.get("acc_id"):
            return _err("У канала нет привязанного аккаунта (создателя)", 400)
        params = {"channel_id": ch_id, "owner_acc_id": int(ch["acc_id"])}
        try:
            op_id = await _obus.submit(
                pool, uid, "promote_all_admins", params,
                total_items=1, label="Назначение админов")
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channel_promote uid=%d ch=%d", uid, ch_id)
            return _owner_reason.response(exc)

    async def channel_promote_one(request: web.Request) -> web.Response:
        """Назначить ОДНОГО администратора: аккаунт флота (account_id) или
        пользователя по @username. Инлайн — немедленный результат. Повышает
        аккаунт-создатель канала (у него есть право «Назначать админов»).
        Аккаунт флота при необходимости сначала вступает в чат."""
        import asyncio as _asyncio
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("тело не объект")
            account_id = int(body.get("account_id") or 0)
        except Exception:
            return _err("Неверный запрос", 400)
        username = str(body.get("username") or "").strip().lstrip("@")
        if not account_id and not username:
            return _err("Укажите аккаунт флота или @юзернейм", 400)
        ch = await _safe_fetchrow(pool,
            "SELECT channel_id, acc_id, access_hash FROM managed_channels "
            "WHERE channel_id=$1 AND owner_id=$2", ch_id, uid)
        if not ch:
            return _err("Канал не найден", 404)
        if not ch.get("acc_id"):
            return _err("У канала нет привязанного аккаунта-создателя — назначать некем", 400)
        from database import db as _db
        from services import account_manager as _am
        from services.op_worker import try_claim_account, release_accounts
        promoter = await _db.get_account_for_telethon(pool, int(ch["acc_id"]), uid)
        if not promoter or not promoter.get("session_str"):
            return _err("Аккаунт-создатель недоступен", 400)
        _hash = int(ch.get("access_hash") or 0)
        claimed: list[int] = []
        try:
            target_uid = 0
            target_label = ""
            target_tel = None
            if account_id:
                if account_id == int(ch["acc_id"]):
                    return _json_resp({"ok": True, "label": "Это аккаунт-создатель — он уже администратор"})
                trow = await _safe_fetchrow(pool,
                    "SELECT tg_user_id, phone, first_name FROM tg_accounts "
                    "WHERE id=$1 AND owner_id=$2 AND is_active=TRUE", account_id, uid)
                if not trow or not trow.get("tg_user_id"):
                    return _err("Аккаунт не найден или без Telegram id", 400)
                target_uid = int(trow["tg_user_id"])
                target_label = trow.get("phone") or trow.get("first_name") or f"#{account_id}"
                target_tel = await _db.get_account_for_telethon(pool, account_id, uid)
            else:
                r = await _asyncio.wait_for(
                    _am.resolve_user_id_by_username(promoter["session_str"], username, dict(promoter)),
                    timeout=30)
                if not r.get("ok"):
                    return _err(r.get("error") or "Пользователь не найден", 400)
                target_uid = int(r["user_id"])
                target_label = "@" + (r.get("username") or username)
            if not await try_claim_account(int(promoter["id"])):
                return _err("Аккаунт-создатель занят другой операцией — повторите позже", 409)
            claimed.append(int(promoter["id"]))
            ok, why = await _asyncio.wait_for(
                _am.promote_to_admin_ex(promoter["session_str"], ch_id, target_uid,
                                        _acc=dict(promoter), access_hash=_hash, pool=pool),
                timeout=45)
            # Аккаунт флота ещё не в чате — вступаем его сессией и повторяем раз.
            if not ok and why == "not_participant" and target_tel and target_tel.get("session_str"):
                if await try_claim_account(account_id):
                    claimed.append(account_id)
                try:
                    jr = await _asyncio.wait_for(
                        _am.join_channel_by_id(target_tel["session_str"], ch_id, _hash, dict(target_tel)),
                        timeout=30)
                except Exception:
                    jr = {"ok": False}
                if jr.get("ok"):
                    await _asyncio.sleep(2.0)
                    ok, why = await _asyncio.wait_for(
                        _am.promote_to_admin_ex(promoter["session_str"], ch_id, target_uid,
                                                _acc=dict(promoter), access_hash=_hash, pool=pool),
                        timeout=45)
            if ok:
                return _json_resp({"ok": True, "label": f"👑 {target_label} — назначен администратором"})
            _why_ru = {
                "not_participant": "Пользователь не состоит в чате — добавьте его туда и повторите",
                "no_add_admins": "У аккаунта-создателя нет права «Назначать админов»",
                "rights_forbidden": "Аккаунт-создатель не может передать эти права — "
                                    "админ выдаёт только те права, что есть у него самого",
                "admins_too_much": "У чата кончились места админа (лимит Telegram ~50)",
                "flood": "Telegram попросил паузу — повторите позже",
            }
            return _err(_why_ru.get(why, "Не удалось выдать права администратора"), 400)
        except _asyncio.TimeoutError:
            return _err("Аккаунт не ответил вовремя — проверьте прокси/сессию", 400)
        except Exception:
            log.exception("channel_promote_one uid=%d ch=%d", uid, ch_id)
            return _err("Ошибка назначения администратора", 400)
        finally:
            if claimed:
                try:
                    await release_accounts(claimed)
                except Exception:
                    pass

    async def _submit_channel_manage(uid: int, op: str, chans: list, body: dict) -> web.Response:
        """Общий путь одиночного и массового удаления/очистки/выхода."""
        worker_op = channel_manage_worker_op(op)
        if not worker_op:
            return _err("Неизвестная операция", 400)
        if not channel_manage_confirmed(op, body):
            return _err(f"Подтвердите действие: введите слово «{CHANNEL_CONFIRM_WORD}»", 400)
        params = {
            "op": worker_op,
            "channel_acc_pairs": [{
                "channel_id": int(c["channel_id"]), "acc_id": int(c["acc_id"]),
                "title": c.get("title") or "",
                "access_hash": int(c.get("access_hash") or 0),
                "username": c.get("username") or "",
                "type": c.get("type") or "",
            } for c in chans],
        }
        if op in _CHANNEL_IRREVERSIBLE_OPS:
            params["confirmed"] = True
        if op == "clear":
            limit = channel_clear_limit(body)
            if limit < 0:
                return _err("Число постов — целое от 1 до 100000 (или «все»)", 400)
            params["clear_limit"] = limit
        n = len(chans)
        label = {"delete": "💥 Удаление в Telegram", "clear": "🧹 Очистка постов",
                 "leave": "🚪 Выход из каналов"}[op]
        op_id = await _obus.submit(
            pool, uid, "bulk_chan_exec", params, total_items=n, label=f"{label}: {n}")
        return _json_resp({"ok": True, "op_id": op_id, "count": n})

    async def channel_manage(request: web.Request) -> web.Response:
        """Удалить канал в Telegram / очистить посты / выйти из канала.
        body: {op: delete|clear|leave, confirm?: "УДАЛИТЬ", clear_limit?: int}"""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        ch = await _safe_fetchrow(pool,
            "SELECT channel_id, title, acc_id, access_hash, username, type "
            "FROM managed_channels WHERE channel_id=$1 AND owner_id=$2", ch_id, uid)
        if not ch:
            return _err("Канал не найден", 404)
        if not ch.get("acc_id"):
            return _err("У канала нет привязанного аккаунта", 400)
        try:
            return await _submit_channel_manage(uid, body.get("op"), [ch], body)
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channel_manage uid=%d ch=%d", uid, ch_id)
            return _owner_reason.response(exc)

    async def channel_autoposts(request: web.Request) -> web.Response:
        """Действующий автопостинг владельца: цепочки публикаций с повтором,
        которые ещё ждут следующего круга. ?channel_id= — только этого канала."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        ch_raw = request.query.get("channel_id") or ""
        ch_filter = ""
        args: list = [uid]
        if ch_raw:
            if not ch_raw.lstrip("-").isdigit():
                return _err("Неверный идентификатор канала", 400)
            ch_filter = (" AND (params->'channel_ids' @> jsonb_build_array($2::bigint)"
                         " OR params->>'channel_ref' = $2::text)")
            args.append(int(ch_raw))
        # Потолок был 50 и молчал. Это не виджет сводки: по этому списку
        # владелец смотрит, ЧТО выйдет в каналы и чего не должно выйти, —
        # пятьдесят первая цепочка публикаций становилась невидимой, а
        # остановить невидимое нельзя. Итог считается ТЕМ ЖЕ условием, что и
        # список, иначе шапка и список описывают разные наборы.
        limit = _list_limit(request, 50, 500)
        offset = _list_offset(request)
        _where = (
            "FROM operation_queue WHERE owner_id=$1 "
            "  AND status IN ('pending','scheduled','running','paused') "
            "  AND op_type IN ('quick_post','mass_publish','bulk_post_to_channel','bulk_post_chans') "
            "  AND COALESCE((params->>'repeat_interval_min')::int, 0) > 0" + ch_filter)
        total = await _safe_count(pool, f"SELECT COUNT(*) {_where}", *args)
        # Один литерал на весь запрос: SELECT, сортировка и сдвиг рядом. Хвост
        # «ORDER BY … LIMIT … OFFSET», склеенный отдельной строкой, сторож
        # листания читает как запрос без SELECT (см. его докстринг).
        rows = await _safe_fetch(pool, f"""
            SELECT id, op_type, status, label, scheduled_for, created_at,
                   params->>'text' AS text, params->>'text_to_post' AS text_to_post,
                   (params->>'repeat_interval_min')::int AS repeat_interval_min,
                   params->>'repeat_count' AS repeat_count,
                   COALESCE(jsonb_array_length(CASE WHEN jsonb_typeof(params->'channel_ids')='array'
                            THEN params->'channel_ids' END), 1) AS channels
            {_where}
             ORDER BY scheduled_for NULLS FIRST, id
             LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}""",
            *args, limit, offset)
        out = []
        for r in rows or []:
            d = dict(r)
            d["text"] = (d.pop("text") or d.pop("text_to_post", None) or "")[:200]
            d.pop("text_to_post", None)
            for k in ("scheduled_for", "created_at"):
                if hasattr(d.get(k), "isoformat"):
                    d[k] = d[k].isoformat()
            out.append(d)
        return _json_resp({
            "ok": True, "autoposts": out, "total": int(total or 0),
            "page": _page_meta(offset, limit, len(out), total),
        })

    async def channels_scheduled_fill(request: web.Request) -> web.Response:
        """Автопостинг отложенными публикациями: срок × постов в день (или снять)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        from services import scheduled_fill
        try:
            res = await scheduled_fill.submit(pool, uid, body)
        except PermissionError as exc:
            # PlanRequiredError — наследник PermissionError: отказ по тарифу.
            plan = getattr(exc, "required_plan", "")
            return _err(f"Отложенные публикации доступны на тарифе «{plan}» и выше" if plan
                        else (str(exc) or "Требуется подписка"), 403)
        except Exception as exc:
            log.exception("channels_scheduled_fill uid=%d", uid)
            return _owner_reason.response(exc)
        if not res.get("ok"):
            return _err(res.get("error") or "Не поставлено", 400)
        return _json_resp(res)

    async def channels_scheduled_posts(request: web.Request) -> web.Response:
        """Что стоит в отложенных публикациях и когда выйдет. ?channel_id= — один канал."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        ch_raw = request.query.get("channel_id") or ""
        if ch_raw and not ch_raw.lstrip("-").isdigit():
            return _err("Неверный идентификатор канала", 400)
        from services import scheduled_fill
        try:
            items, total = await scheduled_fill.list_upcoming(
                pool, uid, int(ch_raw) if ch_raw else None, limit=_list_limit(request, 200, 500))
        except Exception as exc:
            log.exception("channels_scheduled_posts uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "items": items, "total": total})

    async def channels_scheduled_problems(request: web.Request) -> web.Response:
        """Посты, которые НЕ встали в отложенные: отказы и зависшие слоты.

        Экран отложенных показывал только будущее, поэтому непоставленные
        посты были не видны совсем. ?channel_id= — один канал, ?days= — окно.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        ch_raw = request.query.get("channel_id") or ""
        if ch_raw and not ch_raw.lstrip("-").isdigit():
            return _err("Неверный идентификатор канала", 400)
        try:
            days = int(request.query.get("days") or 7)
        except (TypeError, ValueError):
            return _err("Неверное число дней", 400)
        if not 1 <= days <= 365:
            return _err("Окно — от 1 до 365 дней", 400)
        limit = _list_limit(request, 20, 200)
        offset = _list_offset(request)
        from services import scheduled_fill
        try:
            data = await scheduled_fill.list_problems(
                pool, uid, int(ch_raw) if ch_raw else None,
                days=days, limit=limit, offset=offset)
        except Exception as exc:
            log.exception("channels_scheduled_problems uid=%d", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось посмотреть непоставленные посты.")
        return _json_resp({"ok": True, **data,
                           **_page_meta(offset, limit,
                                        len(data["items"]), data["total"])})

    async def channel_description_plan_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import channel_description_intents as plans

        try:
            body = await request.json()
        except (ValueError, TypeError):
            return _err("Не удалось прочитать настройки плана. Откройте форму и повторите.", 400)

        try:
            raw = body.get("channel_ids") if isinstance(body, dict) else None
            if not isinstance(raw, list) or not 1 <= len(raw) <= 50:
                return _err("Выберите от 1 до 50 каналов", 400)
            if any(not isinstance(i, str) or not re.fullmatch(r"-?[0-9]{1,19}", i) for i in raw):
                return _err("Неверный идентификатор канала", 400)
            ids = [int(i) for i in raw]
            if any(i == 0 or not -(2**63) <= i < 2**63 for i in ids):
                return _err("Неверный идентификатор канала", 400)
            result = await plans.new_plan(pool, uid, ids, body.get("value"))
        except (ValueError, TypeError):
            return _err("Проверьте идентификаторы и описание (до 255 знаков)", 400)
        except plans.DescriptionPlanConflict:
            return _err("Данные парка изменились. Постройте план заново.", 409)
        except Exception as exc:
            log.exception("channel_description_plan_create uid=%s", uid)
            return _owner_reason.response(exc)
        response = _json_resp(result)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def channel_description_plan_save(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import channel_description_intents as plans

        try:
            body = await request.json()
        except (ValueError, TypeError):
            return _err("Не удалось прочитать этап плана. Откройте форму и повторите.", 400)

        try:
            key = UUID(request.match_info["plan_id"])
            stage = body.get("stage") if isinstance(body, dict) else None
            if stage not in ("canary", "remaining"):
                return _err("Укажите пробный канал или оставшуюся группу", 400)
            result = await plans.save_stage(pool, uid, key, stage)
        except (ValueError, KeyError):
            return _err("Неверный запрос", 400)
        except plans.DescriptionPlanMissing:
            return _err("План не найден", 404)
        except plans.DescriptionPlanConflict:
            return _err("План устарел, или пробный шаг ещё не сохранён. Проверьте план.", 409)
        except Exception as exc:
            log.exception("channel_description_plan_save uid=%s", uid)
            return _owner_reason.response(exc)
        response = _json_resp(result)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def channel_description_plan_probe(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import channel_description_probe_service as checks

        try:
            key = UUID(request.match_info["plan_id"])
            body = await request.json()
            bot = body.get("bot_id") if isinstance(body, dict) else None
            if not isinstance(bot, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", bot) or int(bot) >= 2**63:
                return _err("Выберите своего подключённого бота", 400)
            result = await checks.inspect_canary(pool, uid, key, int(bot))
        except (ValueError, KeyError, TypeError):
            return _err("Неверный запрос проверки", 400)
        except checks.ProbeScopeUnavailable:
            return _err("Пробный канал или бот недоступен. Проверьте план и подключение.", 404)
        except Exception:
            # The scoped lookup and adapter handle protected credentials.
            log.warning("channel_description_plan_probe unavailable uid=%s", uid)
            return _err("Проверка временно недоступна. Попробуйте позже.", 503)
        response = _json_resp(result)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def channels_mass(request: web.Request) -> web.Response:
        """Массовое действие над выбранными каналами.
        body: {op: post|title|about|username|welcome|welcome_off|promote|delete|clear|leave,
               channel_ids: [..], value?/text?/confirm?/clear_limit?}"""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        op = body.get("op")
        ids_in, _sel_err = selection_ids(body, "channel_ids", what="канал")
        if not ids_in:
            return _err(_sel_err if _sel_err and "Неверный" in _sel_err
                        else "Выберите каналы", 400)
        chans = await _safe_fetch(pool,
            "SELECT channel_id, title, acc_id, access_hash, username, type FROM managed_channels "
            "WHERE owner_id=$1 AND channel_id = ANY($2::bigint[])", uid, ids_in)
        chans = [c for c in (chans or []) if c.get("acc_id")]
        if not chans:
            return _err("Каналы не найдены или нет привязанного аккаунта", 404)
        n = len(chans)
        try:
            if channel_edit_worker_op(op):
                value = (body.get("value") or "").strip()
                if not value:
                    return _err("Укажите значение", 400)
                if op == "title" and len(value) > 128:
                    return _err("Название канала — до 128 символов", 400)
                if op == "title" and len(chans) != 1:
                    return _err("Название можно менять только у одного явно выбранного канала", 400)
                worker_op = channel_edit_worker_op(op)
                pairs = [{"channel_id": int(c["channel_id"]), "acc_id": int(c["acc_id"]),
                          "title": c.get("title") or "",
                          "access_hash": int(c.get("access_hash") or 0),
                          "username": c.get("username") or ""} for c in chans]
                params = {"op": worker_op, "value": value, "base_uname": value,
                          "channel_acc_pairs": pairs}
                op_id = await _obus.submit(
                    pool, uid, "bulk_chan_exec", params,
                    total_items=n, label=f"Каналы ({op}): {n}")
                return _json_resp({"ok": True, "op_id": op_id, "count": n})
            if op == "post":
                text = (body.get("text") or "").strip()
                if not text:
                    return _err("Введите текст поста", 400)
                if _postbot.has_explicit_intent(text) and not _postbot.parse_reference(text):
                    return _err("Неверный формат: укажите @PostBot и один код публикации", 400)
                if len(text) > 4096:
                    return _err("Слишком длинный текст (макс. 4096)", 400)
                # Разметку владельца — в безопасный HTML Telegram (жирный,
                # курсив, ссылки, цитата, спойлер). Ссылку на PostBot НЕ трогаем:
                # это команда-ссылка, а не текст поста. Спинтакс {A|B} переживает
                # перевод — фигурные скобки форматтер не трогает.
                if not _postbot.parse_reference(text):
                    text = _post_format.to_telegram_html(text)
                # ОДНА операция на все каналы, а не по одной на канал. Цикл
                # submit плодил десятки «Массовая публикация в канал» в
                # диспетчере: у каждой свой предохранитель и пейсинг, общий
                # разнос (в т.ч. анти-детект ссылок) ломался, а прогресс и отчёт
                # дробились. mass_publish публикует в channel_ids от управляющего
                # аккаунта КАЖДОГО канала (mc.acc_id) одной операцией — с единым
                # пейсингом, идемпотентностью повтора, spintax и варьированием
                # ссылок. target="all": пользователь выбрал каналы явно, среди
                # них могут быть и группы — по типу не отсекаем.
                acc_ids = sorted({int(c["acc_id"]) for c in chans})
                ch_ids = [int(c["channel_id"]) for c in chans]
                op_id = await _obus.submit(
                    pool, uid, "mass_publish",
                    {"text": text, "channel_ids": ch_ids,
                     "account_ids": acc_ids, "target": "all"},
                    total_items=n, label=f"Публикация в каналы: {n}")
                return _json_resp(
                    {"ok": True, "op_id": op_id, "op_ids": [op_id], "count": n})
            if op in ("welcome", "welcome_off"):
                # Родное «Приветствие» Telegram: ставит аккаунт канала
                # (services/channel_welcome.py), текст — как ввёл владелец.
                from services import channel_welcome as _cw
                value = ""
                if op == "welcome":
                    value = str(body.get("text") or "").strip()
                    _html_ok, werr = _cw.prepare(value)
                    if werr:
                        return _err(werr, 400)
                pairs = [{"channel_id": int(c["channel_id"]), "acc_id": int(c["acc_id"]),
                          "title": c.get("title") or "",
                          "access_hash": int(c.get("access_hash") or 0),
                          "username": c.get("username") or ""} for c in chans]
                op_id = await _obus.submit(
                    pool, uid, "bulk_chan_exec",
                    {"op": "chan_welcome" if op == "welcome" else "chan_welcome_off",
                     "value": value, "channel_acc_pairs": pairs},
                    total_items=n, label=f"Приветствие каналов: {n}")
                return _json_resp({"ok": True, "op_id": op_id, "count": n})
            if channel_manage_worker_op(op):
                return await _submit_channel_manage(uid, op, chans, body)
            if op == "promote":
                op_ids = []
                for c in chans:
                    oid = await _obus.submit(
                        pool, uid, "promote_all_admins",
                        {"channel_id": int(c["channel_id"]),
                         "owner_acc_id": int(c["acc_id"])},
                        total_items=1,
                        label=f"Админы: {c.get('title') or c['channel_id']}")
                    op_ids.append(int(oid))
                return _json_resp({"ok": True, "op_ids": op_ids, "count": n})
            return _err("Неизвестная операция", 400)
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channels_mass uid=%d op=%s", uid, op)
            return _owner_reason.response(exc)

    async def channels_welcome(request: web.Request) -> web.Response:
        """Каналы для редактора приветствия: все с аккаунтом, роль и 👋."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import channel_welcome as _cw
        rows = await _safe_fetch(pool,
            "SELECT channel_id, title, username, type, is_admin, is_creator FROM managed_channels "
            "WHERE owner_id=$1 AND acc_id IS NOT NULL ORDER BY lower(coalesce(title,'')), channel_id",
            uid)
        try:
            states = await _cw.states(pool, uid)
        except Exception:
            log.warning("channels_welcome: состояние не прочитано uid=%s", uid, exc_info=True)
            states = {}
        items = []
        for r in rows or ():
            st = states.get(int(r["channel_id"])) or {}
            items.append({"channel_id": int(r["channel_id"]),
                          "channel_id_text": str(r["channel_id"]),
                          "title": r.get("title") or "", "username": r.get("username") or "",
                          "type": r.get("type") or "", "role": managed_channel_role(r),
                          "welcome_on": bool(st.get("on")), "welcome_text": st.get("text") or ""})
        return _json_resp({"items": items, "total": len(items),
                           "supported": _cw.ephemeral_api() is not None})

    async def channel_add(request: web.Request) -> web.Response:
        """Вступить в существующий канал/группу по ссылке и добавить в управление."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверное тело запроса", 400)
        link = validate_string(body.get("channel_identifier"), max_len=500)
        if not link:
            return _err("Нужен идентификатор канала")
        # Validate URL format for channel identifier
        if not link.startswith(("http", "@", "t.me")):
            return _err("Неверный формат идентификатора канала")
        try:
            from bot.utils.subscription import get_channel_limit, get_effective_channel_count
            _lim = await get_channel_limit(pool, uid)
            if await get_effective_channel_count(pool, uid) >= _lim:
                return _err(f"Достигнут лимит каналов ({_lim}) для вашего тарифа. Оформите подписку для снятия ограничений.", 403)
            op_id = await _obus.submit(
                pool, uid, "channel_add", {"channel_identifier": link},
                total_items=1, label=f"Добавить канал: {link}")
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channel_add uid=%d", uid)
            return _owner_reason.response(exc)

    async def channel_remove(request: web.Request) -> web.Response:
        """Удалить канал/чат из системы: из списков, импорта и работы.

        Раньше это был голый DELETE строки, и следующий «Импорт каналов»
        возвращал канал обратно — удалить его насовсем было нельзя. Теперь
        удаление запоминается (removed_channels), импорт его уважает, а вернуть
        канал можно из раздела удалённых.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            ch_id = int(request.match_info["ch_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор канала", 400)
        try:
            from database.db import remove_managed_channel

            if not await remove_managed_channel(pool, uid, ch_id):
                return _err("Канал не найден", 404)
            # Канал — владеемый ресурс, и убрать его может не только хозяин:
            # доступ даётся и через workspace, и через экосистему. Без записи
            # на вопрос «куда делся канал» в системе нет ответа.
            from database.db import record_manual_action

            await record_manual_action(
                pool, uid, "channel_remove", target=str(ch_id))
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("channel_remove uid=%d ch=%d", uid, ch_id)
            return _owner_reason.response(exc)

    async def channels_removed(request: web.Request) -> web.Response:
        """Удалённые владельцем и пропавшие в Telegram каналы/чаты."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        raw_id = request.query.get("channel_id")
        channel_id = tg_id(raw_id) if raw_id is not None else None
        if raw_id is not None and (channel_id is None or len(request.query.getall("channel_id")) != 1):
            return _err("Неверный идентификатор канала", 400)
        lim = _list_limit(request, 200, 500)
        off = _list_offset(request)
        try:
            from database.db import count_removed_channels, list_removed_channels

            rows = await list_removed_channels(
                pool, uid, limit=lim, channel_id=channel_id, offset=off)
            total = await count_removed_channels(pool, uid, channel_id=channel_id)
        except Exception as exc:
            log.exception("channels_removed uid=%d", uid)
            return _owner_reason.response(exc)
        # Старый числовой ID оставляем для клиентов. Новый экран использует
        # точную строку, поскольку JavaScript округляет большие Telegram ID.
        return _json_resp({"channels": [
            {**row, "channel_id_text": str(row["channel_id"])} for row in rows
        ], **_page_meta(off, lim, len(rows), total)})

    async def channel_restore(request: web.Request) -> web.Response:
        """Вернуть удалённый канал/чат в систему."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        ch_id = tg_id(request.match_info.get("ch_id"))
        if ch_id is None:
            return _err("Неверный идентификатор канала", 400)
        from database.db import ManagedChannelLimitError, RemovedChannelAccountError, restore_removed_channel

        try:
            if not await restore_removed_channel(pool, uid, ch_id, enforce_limit=True):
                return _err("Канал не найден среди удалённых", 404)
            return _json_resp({"ok": True})
        except RemovedChannelAccountError as exc:
            return _err(str(exc), 409)
        except ManagedChannelLimitError as exc:
            return _err(f"Достигнут лимит каналов ({exc.limit}) для вашего тарифа. Оформите подписку для снятия ограничений.", 403)
        except Exception as exc:
            log.exception("channel_restore uid=%d ch=%d", uid, ch_id)
            return _owner_reason.response(exc)

    async def channel_replace(request: web.Request) -> web.Response:
        """Заменить канал, заблокированный Telegram, — только по кнопке владельца.

        Ставит обычную операцию создания канала (со всеми её защитами) с тем же
        названием, описанием и типом и пометкой replaces_channel_id; после
        создания исполнитель передаёт новому каналу ведение старого
        (tg_block_watch.adopt_replacement). Создание канала необратимо, поэтому
        нужен явный confirm и второй тап не ставит вторую замену.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        ch_id = tg_id(request.match_info.get("ch_id"))
        if ch_id is None:
            return _err("Неверный идентификатор канала", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not (isinstance(body, dict) and body.get("confirm") is True):
            return _err("Подтвердите замену канала", 400)
        ch = await _safe_fetchrow(pool,
            "SELECT channel_id, title, username, about, type, acc_id, "
            "tg_blocked_at, tg_replaced_by FROM managed_channels "
            "WHERE owner_id=$1 AND channel_id=$2", uid, ch_id)
        if not ch:
            return _err("Канал не найден", 404)
        if not ch.get("tg_blocked_at"):
            return _err("Канал не заблокирован Telegram — заменять нечего", 400)
        if ch.get("tg_replaced_by"):
            return _err("Канал уже заменён", 409)
        from services import tg_block_watch
        try:
            pending = await tg_block_watch.pending_replacement_op(pool, uid, ch_id)
        except Exception:
            log.exception("channel_replace uid=%d ch=%d: очередь замен не прочитана", uid, ch_id)
            return _err("Не удалось проверить очередь — попробуйте ещё раз", 503)
        if pending:
            return _json_resp({"ok": True, "op_id": int(pending), "already": True})
        from services import account_status as _acc_status
        acc = await _safe_fetchrow(pool,
            "SELECT id FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE "
            "AND session_str IS NOT NULL AND " + _acc_status.sql_not_dead() + " "
            "ORDER BY (id = $2) DESC, COALESCE(trust_score, 0) DESC, id LIMIT 1",
            uid, int(ch.get("acc_id") or 0))
        if not acc:
            return _err("Нет живого аккаунта, которым можно создать канал", 400)
        title = (ch.get("title") or (f"@{ch['username']}" if ch.get("username") else "")
                 or "Канал")[:128]
        is_group = (ch.get("type") or "channel") not in ("channel", "broadcast")
        try:
            op_id = await _obus.submit(
                pool, uid, "bulk_create_channels",
                {"account_ids": [int(acc["id"])], "title": title,
                 "about": (ch.get("about") or "")[:255], "channel_count": 1,
                 "name_mode": "none", "is_group": is_group,
                 "replaces_channel_id": int(ch_id)},
                total_items=1, label=f"Замена заблокированного канала: {title[:60]}")
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channel_replace uid=%d ch=%d", uid, ch_id)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "op_id": op_id})

    async def channels_bulk_delete(request: web.Request) -> web.Response:
        """Удалить из системы несколько каналов разом (паритет с channel_remove).

        Каждый канал идёт через remove_managed_channel: голый DELETE строк
        вернул бы каналы следующим импортом с аккаунтов. Сам канал в Telegram
        не трогаем. Идемпотентно: повтор по уже удалённым = 0, а не ошибка.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Некорректный запрос", 400)
        raw = body.get("channel_ids")
        if not isinstance(raw, list) or not raw:
            return _err("Не выбран ни один канал", 400)
        try:
            ch_ids = [int(x) for x in raw]
        except (TypeError, ValueError):
            return _err("Неверный идентификатор канала", 400)
        try:
            from database.db import record_manual_action, remove_managed_channel

            deleted = 0
            for ch_id in dict.fromkeys(ch_ids):
                if await remove_managed_channel(pool, uid, ch_id):
                    deleted += 1

            await record_manual_action(
                pool, uid, "channels_bulk_delete",
                target=",".join(str(c) for c in ch_ids[:50]))
            return _json_resp({"ok": True, "deleted": deleted, "requested": len(ch_ids)})
        except Exception as exc:
            log.exception("channels_bulk_delete uid=%d n=%d", uid, len(ch_ids))
            return _owner_reason.response(exc)

    async def _channel_slots_left(uid: int) -> int | None:
        """Сколько каналов владелец ещё может завести по своему тарифу.

        РАЗРЫВ. Лимит каналов тарифа (`get_channel_limit`) проверялся в трёх
        местах — при импорте чужих каналов, в боте и в мёртвой одиночной
        ручке `channel_factory/submit`, — и НИ РАЗУ на живом пути создания:
        «Фабрика каналов» ставит `bulk_create_channels` и у него гейта не
        было ни в ручке, ни в исполнителе. То есть платный лимит нельзя было
        превысить одним каналом и можно было превысить сразу сотней.

        Владелец платформы не ограничен (`get_channel_limit` отдаёт
        UNLIMITED, счёт — 0), так что гейт его не касается.

        Возвращаем None, если посчитать не удалось: закрывать создание из-за
        сбоя подсчёта нельзя — это fail-open по смыслу, лимит тарифа не
        защитный предохранитель, а условие продажи.
        """
        try:
            from bot.utils.subscription import get_channel_limit, get_effective_channel_count
            limit = await get_channel_limit(pool, uid)
            used = await get_effective_channel_count(pool, uid)
            return max(0, int(limit) - int(used))
        except Exception:
            log.warning("channel slots uid=%d: посчитать лимит не удалось", uid)
            return None

    async def channels_bulk_create(request: web.Request) -> web.Response:
        """Массовое создание каналов аккаунтом (паритет с ботом).

        Контракт параметров совпадает с ботовым путём (bot/handlers —
        bulk_create_confirm), чтобы не плодить второй источник правды.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)

        # ── Мульти-аккаунт: создаём у КАЖДОГО выбранного аккаунта (Фабрика в
        # мини-аппе). Тот же op bulk_create_channels — при наличии account_ids
        # исполнитель уходит в multi-путь (_exec_bulk_create_channels_multi). ──
        if not isinstance(data, dict):
            return _err("Не удалось разобрать запрос", 400)

        from services.factory_launch_receipts import (
            FactoryReceiptConflict, factory_receipt_response, find_factory_receipt, inspect_factory_launch,
        )

        try:
            launch, receipt, read_only = await inspect_factory_launch(pool, uid, "bulk_create_channels", data)
        except FactoryReceiptConflict as exc:
            return _err(str(exc), 409)
        except ValueError as exc:
            return _err(str(exc), 400)
        if receipt is not None:
            return _json_resp(factory_receipt_response(receipt))
        if read_only:
            return _err("Подтверждение пока не найдено", 404)
        exact = data.get("username_exact") is True
        if exact and (not isinstance(data.get("account_ids"), list) or not 1 <= len(data["account_ids"]) <= 200
                      or validate_integer(data.get("channel_count", 1), min_val=1, max_val=20) is None):
            return _err("Для точного формата выберите аккаунты и от 1 до 20 ресурсов на аккаунт", 400)
        if "account_ids" in data:
            from services.factory_roster import parse_factory_roster, selected_factory_roster
            from services.account_status import sql_dead_list

            try:
                acc_ids = parse_factory_roster(data["account_ids"])
            except ValueError as exc:
                return _err(str(exc), 400)
            title = validate_string(data.get("title") or data.get("prefix"), max_len=128)
            if not title:
                return _err("Укажите название", 400)
            about = validate_string(data.get("about"), max_len=255) or ""
            channel_count = min(max(validate_integer(data.get("channel_count", 1), min_val=1, max_val=20) or 1, 1), 20)
            name_mode = (data.get("name_mode") or "num")
            if name_mode not in ("num", "acc", "none", "keywords"):
                name_mode = "num"
            # SEO-массив: имя как набор ключей (перестановки) + шаблон @юзернейма,
            # который тоже вращается по ключам (@Dostavka_Moskva → @Moskva_Dostavka,
            # @Dostavkaj_Moskva …). Публичные @ занимают много мест в поиске.
            username_template = validate_string(data.get("username_template"), max_len=64) or ""
            # Автопосев + первый контент — настраиваются ДО старта (автоматизация).
            first_post = validate_string(data.get("first_post"), max_len=4000) or ""
            pin_first_post = bool(data.get("pin_first_post"))
            seed_count = min(max(validate_integer(data.get("seed_count", 0), min_val=0, max_val=200) or 0, 0), 200)
            engage_count = min(max(validate_integer(data.get("engage_count", 0), min_val=0, max_val=200) or 0, 0), 200)
            is_group = bool(data.get("is_group"))
            # Оставляем только СВОИ активные аккаунты с сессией.
            rows = await _safe_fetch(
                pool,
                "SELECT id FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[]) "
                "AND is_active=TRUE AND session_str IS NOT NULL "
                "AND COALESCE(acc_status,'active') NOT IN (" + sql_dead_list() + ")",
                uid, acc_ids)
            try:
                owned = selected_factory_roster(acc_ids, rows)
            except ValueError as exc:
                return _err(str(exc), 409)
            total = len(owned) * channel_count
            ordered_names = None
            if not exact and name_mode == "keywords" and username_template:
                from services.factory_ordered_plan import build_factory_name_plan

                if seed_count or engage_count:
                    return _err("Перестановку @ используйте без автопосева и искусственного оживления", 400)
                try:
                    ordered_names = build_factory_name_plan(title, username_template, total)
                except ValueError as exc:
                    return _err(str(exc), 400)
            if not is_group:
                _left = await _channel_slots_left(uid)
                if _left is not None and total > _left:
                    return _err(
                        f"По тарифу осталось мест под каналы: {_left}, "
                        f"а в задании {total}. Уменьшите количество или "
                        f"оформите подписку.", 403)
            strict_usernames = None
            if exact:
                from services.strict_username_format import UsernameFormatError, exact_username_plan

                if name_mode == "keywords" or seed_count or engage_count:
                    return _err("Точный @ используйте без перестановки, автопосева и оживления", 400)
                if total > 500:
                    return _err("Точный формат проверяется для плана до 500 ресурсов", 400)
                try:
                    strict_usernames = exact_username_plan(data.get("username_template"), (
                        {"INDEX": i} for i in range(1, total + 1)))
                except UsernameFormatError as exc:
                    return _err(str(exc), 400)
            try:
                from services import operation_bus
                op_id = await operation_bus.submit(
                    pool, uid, "bulk_create_channels",
                    {
                        "account_ids": owned,
                        "title": title,
                        "about": about,
                        "channel_count": channel_count,
                        "name_mode": name_mode,
                        "username_template": username_template,
                        **({"strict_usernames": strict_usernames} if strict_usernames is not None else {}),
                        **({"ordered_name_plan": ordered_names} if ordered_names is not None else {}),
                        "first_post": first_post,
                        "pin_first_post": pin_first_post,
                        "seed_count": seed_count,
                        "engage_count": engage_count,
                        "is_group": is_group,
                    },
                    total_items=total,
                    factory_launch=launch,
                    label=f"Массовое создание {'групп' if is_group else 'каналов'}: "
                          f"{total} шт. на {len(owned)} акк.",
                )
                if not op_id and launch:
                    row = await find_factory_receipt(pool, uid, "bulk_create_channels", launch.key)
                    return _json_resp(factory_receipt_response(row))
                return _json_resp({"ok": True, "op_id": op_id, "operation_id": str(op_id), "count": total})
            except FactoryReceiptConflict as exc:
                return _err(str(exc), 409)
            except PermissionError as exc:
                return _err(str(exc) or "Требуется подписка", 403)
            except Exception as exc:
                log.exception("channels_bulk_create(multi) uid=%d", uid)
                return _owner_reason.response(exc)

        acc_id = validate_integer(data.get("acc_id"), min_val=1)
        if not acc_id:
            return _err("Выберите аккаунт, который создаст каналы", 400)
        prefix = validate_string(data.get("prefix"), max_len=128)
        if not prefix:
            return _err("Укажите название/префикс канала", 400)
        about = validate_string(data.get("about"), max_len=255) or ""
        uname_pattern = validate_string(data.get("username_pattern"), max_len=32) or ""
        count = min(max(validate_integer(data.get("count", 1), min_val=1, max_val=20) or 1, 1), 20)

        acc = await _safe_fetchrow(
            pool,
            "SELECT id, is_active, session_str FROM tg_accounts WHERE id=$1 AND owner_id=$2",
            int(acc_id), uid,
        )
        if not acc:
            return _err("Аккаунт не найден", 404)
        if not acc["is_active"] or not acc["session_str"]:
            return _err("Аккаунт неактивен или без сессии — выберите другой", 400)

        _left = await _channel_slots_left(uid)
        if _left is not None and count > _left:
            return _err(
                f"По тарифу осталось мест под каналы: {_left}, а в задании "
                f"{count}. Уменьшите количество или оформите подписку.", 403)
        try:
            from services import operation_bus
            op_id = await operation_bus.submit(
                pool, uid, "bulk_create_channels",
                {
                    "prefix": prefix,
                    "count": count,
                    "about": about,
                    "username_pattern": uname_pattern,
                    "acc_id": int(acc_id),
                },
                total_items=count,
                factory_launch=launch,
                label=f"Создание каналов: {count} шт. через аккаунт #{acc_id}",
            )
            if not op_id and launch:
                row = await find_factory_receipt(pool, uid, "bulk_create_channels", launch.key)
                return _json_resp(factory_receipt_response(row))
            return _json_resp({"ok": True, "op_id": op_id, "operation_id": str(op_id), "count": count})
        except FactoryReceiptConflict as exc:
            return _err(str(exc), 409)
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channels_bulk_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def channels_bulk_membership_preview(request: web.Request) -> web.Response:
        """Сколько займёт массовое вступление/выход и чем рискует.

        POST /api/miniapp/channels/bulk_membership/preview — ТОЛЬКО чтение:
        операция не ставится. Подтверждение называло «всего действий: N» и
        молчало о времени и о флуд-риске, хотя бот перед таким запуском
        показывает прогноз (services/capacity_planner). Отбор аккаунтов — тот
        же, что у самого запуска: число в прогнозе и число в работе совпадают.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        kind = "leave" if str(data.get("kind") or "join") == "leave" else "join"
        raw = data.get("targets") or data.get("links") or data.get("channels") or []
        if isinstance(raw, str):
            raw = re.split(r"[\s,;]+", raw)
        targets = [t.strip() for t in raw if isinstance(t, str) and t.strip()][:500]
        if not targets:
            return _err("Укажите хотя бы один канал/группу", 400)
        acc_ids = [int(x) for x in (data.get("account_ids") or []) if str(x).isdigit()]
        if not acc_ids:
            return _err("Выберите хотя бы один аккаунт", 400)
        rows = await _safe_fetch(pool, _READY_ACCOUNTS_SQL, acc_ids, uid)
        ready_ids = [r["id"] for r in (rows or [])]
        if not ready_ids:
            return _err("Нет доступных активных аккаунтов из выбранных", 400)
        total = len(targets) * len(ready_ids)
        try:
            from services import capacity_planner, infra_orchestrator
            plan = await capacity_planner.plan_operation(
                pool, uid, "join", total, account_ids=ready_ids)
            when, why = await infra_orchestrator.start_time_for_op(
                pool, uid, "bulk_join" if kind == "join" else "bulk_leave")
        except Exception as exc:
            log.exception("channels_bulk_membership_preview uid=%d", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось рассчитать прогноз операции.")
        return _json_resp({
            "ok": True, "kind": kind, "targets": len(targets),
            "accounts": len(ready_ids), "skipped_accounts": len(acc_ids) - len(ready_ids),
            "total_items": total, "risk_level": plan.risk_level,
            "estimated_minutes": int(round(plan.estimated_minutes)),
            "recommended_accounts": plan.recommended_accounts,
            "warnings": list(plan.warnings),
            "words": capacity_planner.plan_words(plan),
            **infra_orchestrator.deferred_fields(when, why),
        })

    async def _mass_membership_op(request: web.Request, kind: str) -> web.Response:
        """Массовое вступление/выход по списку чатов (паритет с ботом).

        kind='join'  → op bulk_join,  список зовётся "links";
        kind='leave' → op bulk_leave, список зовётся "channels".
        Имена параметров и total_items = цели × аккаунты повторяют ботовый путь
        (bot/handlers/mass_ops.py) — второй источник правды не плодим.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)

        raw = data.get("targets") or data.get("links") or data.get("channels") or []
        if isinstance(raw, str):
            raw = re.split(r"[\s,;]+", raw)
        targets = [t.strip() for t in raw if isinstance(t, str) and t.strip()][:500]
        if not targets:
            return _err("Укажите хотя бы один канал/группу", 400)

        acc_ids = [int(x) for x in (data.get("account_ids") or []) if str(x).isdigit()]
        if not acc_ids:
            return _err("Выберите хотя бы один аккаунт", 400)

        delay_mode = str(data.get("delay_mode") or "smart")
        if delay_mode not in _JOIN_DELAY_MODES:
            delay_mode = "smart"

        # Аккаунты — только свои и живые, иначе операция провалится уже в
        # воркере. Отбор общий с прогнозом (_READY_ACCOUNTS_SQL).
        rows = await _safe_fetch(pool, _READY_ACCOUNTS_SQL, acc_ids, uid)
        acc_ids = [r["id"] for r in (rows or [])]
        if not acc_ids:
            return _err("Нет доступных активных аккаунтов из выбранных", 400)

        # Ban-safety: массовый join/leave — рисковая операция, и бот проверяет
        # давление инфраструктуры ПЕРЕД постановкой. Мини-апп обязан так же,
        # иначе через второй вход тот же аккаунт получит больше нагрузки.
        # Высокое давление — не отказ 429, а отложенный запуск: ограничение
        # остаётся, но повторять запуск руками не нужно (start_time_for_op).
        from services import infra_orchestrator
        when, why = await infra_orchestrator.start_time_for_op(
            pool, uid, "bulk_join" if kind == "join" else "bulk_leave")

        op_type = "bulk_join" if kind == "join" else "bulk_leave"
        key = "links" if kind == "join" else "channels"
        params = {key: targets, "account_ids": acc_ids, "delay_mode": delay_mode}
        try:
            from services import operation_bus
            op_id = await operation_bus.submit(
                pool, uid, op_type, params,
                total_items=len(targets) * len(acc_ids), scheduled_for=when,
                label=(f"{'Вступление в' if kind == 'join' else 'Выход из'} "
                       f"{len(targets)} чатов × {len(acc_ids)} акк."),
            )
            return _json_resp({
                "ok": True, "op_id": op_id,
                "targets": len(targets), "accounts": len(acc_ids),
                **infra_orchestrator.deferred_fields(when, why),
            })
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("_mass_membership_op(%s) uid=%d", kind, uid)
            return _owner_reason.response(exc)

    async def channels_bulk_post(request: web.Request) -> web.Response:
        """Пост во все (или выбранные) каналы одного аккаунта (паритет с ботом)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)

        acc_id = validate_integer(data.get("acc_id"), min_val=1)
        if not acc_id:
            return _err("Выберите аккаунт", 400)
        text = validate_string(data.get("text"), max_len=4096)
        if not text:
            return _err("Введите текст поста", 400)
        if _postbot.has_explicit_intent(text) and not _postbot.parse_reference(text):
            return _err("Неверный формат: укажите @PostBot и один код публикации", 400)

        # Ключа нет — все каналы аккаунта; пустой или битый список — отказ.
        wanted, _sel_err = selection_ids(data, "channel_ids", what="канал")
        if _sel_err:
            return _err(_sel_err, 400)
        rows = await _safe_fetch(
            pool,
            "SELECT channel_id FROM managed_channels WHERE owner_id=$1 AND acc_id=$2"
            + (" AND channel_id = ANY($3::bigint[])" if wanted else ""),
            *([uid, int(acc_id), wanted] if wanted else [uid, int(acc_id)]),
        )
        channel_ids = [int(r["channel_id"]) for r in (rows or [])]
        if not channel_ids:
            return _err("У этого аккаунта нет каналов — сначала импортируйте их", 400)

        try:
            from services import operation_bus
            # Одна операция публикации в каналы — mass_publish (см.
            # tests/test_channel_publish_one_op.py).
            op_id = await operation_bus.submit(
                pool, uid, "mass_publish",
                {"account_ids": [int(acc_id)], "channel_ids": channel_ids,
                 "text": text, "target": "all"},
                total_items=len(channel_ids),
                label=f"Пост · каналов: {len(channel_ids)} · аккаунт #{acc_id}",
            )
            return _json_resp({"ok": True, "op_id": op_id, "channels": len(channel_ids)})
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channels_bulk_post uid=%d", uid)
            return _owner_reason.response(exc)

    async def channels_reclassify(request: web.Request) -> web.Response:
        """Переопределить «мою инфраструктуру»: живыми сессиями проставить роль
        каждой строке managed_channels и убрать чужие (только участник). Чинит
        уже накопленную засорённость списка чужими подписками."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        rows = await _safe_fetch(
            pool,
            "SELECT id FROM tg_accounts WHERE owner_id=$1 AND is_active "
            "AND session_str IS NOT NULL ORDER BY id",
            uid,
        )
        acc_ids = [int(r["id"]) for r in (rows or [])]
        if not acc_ids:
            return _err("Нет активных аккаунтов с сессией", 400)
        prune = True
        try:
            body = await request.json()
            if isinstance(body, dict) and "prune" in body:
                prune = bool(body["prune"])
        except Exception:
            pass
        try:
            from services import operation_bus
            op_id = await operation_bus.submit(
                pool, uid, "reclassify_channels",
                {"prune": prune},
                total_items=len(acc_ids),
                label="Переопределение моей инфраструктуры",
            )
            return _json_resp({"ok": True, "op_id": op_id, "accounts": len(acc_ids)})
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("channels_reclassify uid=%d", uid)
            return _owner_reason.response(exc)

    async def channels_bulk_join(request: web.Request) -> web.Response:
        return await _mass_membership_op(request, "join")

    async def channels_bulk_leave(request: web.Request) -> web.Response:
        return await _mass_membership_op(request, "leave")

    app.router.add_post("/api/miniapp/channels/bulk_create", channels_bulk_create)
    app.router.add_post("/api/miniapp/channels/reclassify", channels_reclassify)
    app.router.add_post("/api/miniapp/channels/bulk_post", channels_bulk_post)
    app.router.add_post("/api/miniapp/channels/bulk_membership/preview",
                        channels_bulk_membership_preview)
    app.router.add_post("/api/miniapp/channels/bulk_join", channels_bulk_join)
    app.router.add_post("/api/miniapp/channels/bulk_leave", channels_bulk_leave)
    app.router.add_get("/api/miniapp/channels", channels)
    app.router.add_get("/api/miniapp/channels/export", channels_export)
    app.router.add_get("/api/miniapp/channel/{ch_id}", channel_detail)
    app.router.add_get("/api/miniapp/channel/{ch_id}/avatar", channel_avatar)
    app.router.add_post("/api/miniapp/channel/{ch_id}/post", post_to_channel)
    app.router.add_post("/api/miniapp/channel/{ch_id}/pin", pin_channel_last_post)
    app.router.add_get("/api/miniapp/channel/{ch_id}/invite_link", channel_invite_link)
    app.router.add_get("/api/miniapp/channel/{ch_id}/settings", channel_settings_get)
    app.router.add_post("/api/miniapp/channel/{ch_id}/settings", channel_settings_set)
    app.router.add_post("/api/miniapp/channel/add", channel_add)
    app.router.add_post("/api/miniapp/channel/{ch_id}/edit", channel_edit)
    app.router.add_get("/api/miniapp/channel/{ch_id}/identity_history",
                       channel_identity_history)
    app.router.add_post("/api/miniapp/channel/{ch_id}/identity_revert",
                        channel_identity_revert)
    app.router.add_post("/api/miniapp/channel/{ch_id}/promote", channel_promote)
    app.router.add_post("/api/miniapp/channel/{ch_id}/promote_one", channel_promote_one)
    app.router.add_post("/api/miniapp/channels/description_plan", channel_description_plan_create)
    app.router.add_post("/api/miniapp/channels/description_plan/{plan_id}/save", channel_description_plan_save)
    app.router.add_post("/api/miniapp/channels/description_plan/{plan_id}/probe", channel_description_plan_probe)
    app.router.add_post("/api/miniapp/channels/mass", channels_mass)
    app.router.add_get("/api/miniapp/channels/welcome", channels_welcome)
    app.router.add_post("/api/miniapp/channels/bulk_delete", channels_bulk_delete)
    app.router.add_delete("/api/miniapp/channel/{ch_id}", channel_remove)
    app.router.add_post("/api/miniapp/channel/{ch_id}/manage", channel_manage)
    app.router.add_get("/api/miniapp/channels/autoposts", channel_autoposts)
    app.router.add_post("/api/miniapp/channels/scheduled_fill", channels_scheduled_fill)
    app.router.add_get("/api/miniapp/channels/scheduled_posts", channels_scheduled_posts)
    app.router.add_get("/api/miniapp/channels/scheduled_problems", channels_scheduled_problems)
    app.router.add_get("/api/miniapp/channels/removed", channels_removed)
    app.router.add_post("/api/miniapp/channel/{ch_id}/restore", channel_restore)
    app.router.add_post("/api/miniapp/channel/{ch_id}/replace", channel_replace)
