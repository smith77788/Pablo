"""Присутствие: пакеты, глобальное присутствие, призрачный режим.

Вынесено из `services/mini_app_api.py`: 18 маршрутов — пакеты присутствия
(`/presence_pack/*`), глобальное присутствие (`/global_presence/*`:
гео-пресеты, план, запуск, состояние) и призрачный режим (`/ghost/*`).

Вместе с ручками уехали `_presence_pack_dict`, `_ghost_fields` и словари
русских названий действий и результатов призрачного режима
(`_GHOST_ACTION_RU`, `_GHOST_RESULT_RU`): владелец читает журнал на русском, и
словари обязаны жить рядом с ручкой, которая его отдаёт.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re

from aiohttp import web


async def _duplicate_title_launch_review(conn, owner_id: int, plan_id: int) -> dict | None:
    """Fingerprint exact duplicate titles of new objects, not the current page."""
    groups = await conn.fetch(
        """SELECT t.planned_name COLLATE "C" AS title, count(*) AS copies
             FROM global_presence_targets t
             JOIN global_presence_plans p ON p.id=t.plan_id
            WHERE p.owner_id=$1 AND p.id=$2 AND NULLIF(t.planned_name,'') IS NOT NULL
              AND t.role IS DISTINCT FROM '__existing_channel'
            GROUP BY t.planned_name COLLATE "C"
           HAVING count(*) > 1
            ORDER BY title""",
        owner_id, plan_id,
    )
    if not groups:
        return None
    entries = [(row["title"], row["copies"]) for row in groups]
    identity = json.dumps([owner_id, plan_id, entries], separators=(",", ":"), ensure_ascii=False)
    return {
        "duplicate_title_extras": sum(copies - 1 for _, copies in entries),
        "revision": hashlib.sha256(identity.encode()).hexdigest(),
    }


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты экранов присутствия на приложении мини-аппа."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp,
        _jlist, _list_limit, _list_offset, _safe_count, _safe_fetch,
        _safe_fetchrow, int_field, log,
    )
    from services.security import validate_integer, validate_string

    geo_rollout_builds = asyncio.Semaphore(2)

    _GHOST_PERSONAS = ("ghost", "watcher", "active")


    _GHOST_ACTION_RU = {
        "update_status": "обновил статус «в сети»",
        "read_dialogs": "прочитал диалоги",
        "react": "поставил реакцию",
        "forward_saved": "переслал в «Избранное»",
    }
    _GHOST_RESULT_RU = {"ok": "выполнено", "skip": "пропущено", "error": "ошибка"}

    async def ghost_profiles(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await pool.fetch(
                """SELECT gp.id, gp.personality, gp.enabled, gp.daily_cap,
                          gp.active_hours_start, gp.active_hours_end, gp.created_at,
                          ta.phone, ta.first_name, ta.username
                   FROM ghost_profiles gp
                   JOIN tg_accounts ta ON ta.id = gp.account_id
                   WHERE gp.owner_id=$1 ORDER BY gp.created_at DESC""",
                uid,
            )
            return _json_resp({"profiles": [
                {**dict(r), "created_at": r["created_at"].isoformat() if r["created_at"] else None}
                for r in rows
            ]})
        except Exception as exc:
            log.exception("ghost_profiles uid=%d", uid)
            return _owner_reason.response(exc)

    async def ghost_toggle(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            profile_id = int(request.match_info["profile_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор профиля", 400)
        try:
            row = await pool.fetchrow(
                "SELECT id, enabled FROM ghost_profiles WHERE id=$1 AND owner_id=$2", profile_id, uid
            )
            if not row:
                return _err("Не найдено", 404)
            new_val = not row["enabled"]
            await pool.execute(
                "UPDATE ghost_profiles SET enabled=$1, updated_at=now() WHERE id=$2 AND owner_id=$3", new_val, profile_id, uid
            )
            return _json_resp({"enabled": new_val})
        except Exception as exc:
            log.exception("ghost_toggle uid=%d profile=%d", uid, profile_id)
            return _owner_reason.response(exc)

    async def ghost_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            profile_id = int(request.match_info["profile_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор профиля", 400)
        try:
            await pool.execute(
                "DELETE FROM ghost_profiles WHERE id=$1 AND owner_id=$2", profile_id, uid
            )
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("ghost_delete uid=%d profile=%d", uid, profile_id)
            return _owner_reason.response(exc)

    def _ghost_fields(data: dict) -> tuple[dict | None, str]:
        """Разобрать настройки призрачного профиля. Возвращает (поля, ошибка).

        Часы и потолок приходят из формы: без проверки диапазона в базу уезжали
        «часы 99» и «1000 действий в день», а движок потом молча не находил
        окна активности.
        """
        personality = str(data.get("personality") or "ghost").strip()
        if personality not in _GHOST_PERSONAS:
            return None, "Характер: ghost, watcher или active"
        start = validate_integer(data.get("active_hours_start", 9), min_val=0, max_val=23)
        end = validate_integer(data.get("active_hours_end", 23), min_val=0, max_val=23)
        if start is None or end is None:
            return None, "Часы активности — целые числа от 0 до 23"
        if start == end:
            return None, "Окно активности пустое: начало и конец совпадают"
        cap = validate_integer(data.get("daily_cap", 8), min_val=1, max_val=200)
        if cap is None:
            return None, "Действий в день — от 1 до 200"
        cooldown = validate_integer(data.get("cooldown_minutes", 60), min_val=1, max_val=1440)
        if cooldown is None:
            return None, "Пауза между действиями — от 1 до 1440 минут"
        return {"personality": personality, "active_hours_start": start,
                "active_hours_end": end, "daily_cap": cap,
                "cooldown_minutes": cooldown}, ""

    async def ghost_detail(request: web.Request) -> web.Response:
        """Профиль + что он реально делал. Журнал действий вёлся, но экран
        его не показывал: владелец не мог проверить, работает ли призрак."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            profile_id = int(request.match_info["profile_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор профиля", 400)
        try:
            row = await _safe_fetchrow(pool,
                """SELECT gp.*, ta.phone, ta.first_name, ta.username, ta.is_active
                     FROM ghost_profiles gp
                     JOIN tg_accounts ta ON ta.id = gp.account_id
                    WHERE gp.id=$1 AND gp.owner_id=$2""", profile_id, uid)
            if not row:
                return _err("Профиль не найден", 404)
            today = await _safe_count(pool,
                "SELECT COUNT(*) FROM ghost_action_log WHERE ghost_profile_id=$1 "
                "AND result='ok' AND executed_at >= date_trunc('day', now())", profile_id)
            limit = _list_limit(request, 30, 200)
            logs = await _safe_fetch(pool,
                """SELECT action_type, target, result, error_msg, executed_at
                     FROM ghost_action_log WHERE ghost_profile_id=$1
                    ORDER BY executed_at DESC LIMIT $2""",
                profile_id, limit)
            # Журнал приезжает последними тридцатью записями. Владелец открывает
            # его, чтобы проверить, работает ли призрак и на чём спотыкается, —
            # значит экран обязан сказать, что видит не весь журнал.
            log_total = await _safe_count(pool,
                "SELECT COUNT(*) FROM ghost_action_log WHERE ghost_profile_id=$1",
                profile_id)
            prof = dict(row)
            for key in ("created_at", "updated_at"):
                if prof.get(key):
                    prof[key] = prof[key].isoformat()
            return _json_resp({
                "profile": prof,
                "today_actions": int(today or 0),
                "log_total": int(log_total or 0),
                "limit": limit,
                "log": [{
                    "action_type": r["action_type"],
                    "action_ru": _GHOST_ACTION_RU.get(r["action_type"], r["action_type"]),
                    "target": r["target"],
                    "result": r["result"],
                    "result_ru": _GHOST_RESULT_RU.get(r["result"], r["result"]),
                    "error_msg": r["error_msg"],
                    "executed_at": r["executed_at"].isoformat() if r["executed_at"] else None,
                } for r in (logs or [])],
            })
        except Exception as exc:
            log.exception("ghost_detail uid=%d profile=%d", uid, profile_id)
            return _owner_reason.response(exc)

    async def ghost_update(request: web.Request) -> web.Response:
        """Поменять настройки профиля. Раньше их можно было только пересоздать."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            profile_id = int(request.match_info["profile_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор профиля", 400)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        fields, err = _ghost_fields(data)
        if err:
            return _err(err, 400)
        try:
            upd = await _safe_fetchrow(pool,
                """UPDATE ghost_profiles
                      SET personality=$3, active_hours_start=$4, active_hours_end=$5,
                          daily_cap=$6, cooldown_minutes=$7, updated_at=now()
                    WHERE id=$1 AND owner_id=$2 RETURNING id""",
                profile_id, uid, fields["personality"], fields["active_hours_start"],
                fields["active_hours_end"], fields["daily_cap"], fields["cooldown_minutes"])
            if not upd:
                return _err("Профиль не найден", 404)
            return _json_resp({"ok": True, **fields})
        except Exception as exc:
            log.exception("ghost_update uid=%d profile=%d", uid, profile_id)
            return _owner_reason.response(exc)

    async def ghost_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        if not data.get("account_id"):
            return _err("Выберите аккаунт", 400)
        # Нечисловой id раньше доходил до `int()` внутри try и выпадал
        # пятисоткой: «внутренняя ошибка сервера» вместо «неверный аккаунт».
        account_id = validate_integer(data.get("account_id"), min_val=1)
        if not account_id:
            return _err("Неверный идентификатор аккаунта", 400)
        _f, _ferr = _ghost_fields(data)
        if _ferr:
            return _err(_ferr, 400)
        personality = _f["personality"]
        active_hours_start = _f["active_hours_start"]
        active_hours_end = _f["active_hours_end"]
        daily_cap = _f["daily_cap"]
        cooldown_minutes = _f["cooldown_minutes"]
        try:
            acc = await pool.fetchrow(
                "SELECT id FROM tg_accounts WHERE id=$1 AND owner_id=$2", int(account_id), uid
            )
            if not acc:
                return _err("Аккаунт не найден", 404)
            pid = await pool.fetchval(
                """INSERT INTO ghost_profiles
                   (owner_id, account_id, personality, active_hours_start, active_hours_end,
                    daily_cap, cooldown_minutes)
                   VALUES ($1, $2, $3, $4, $5, $6, $7)
                   ON CONFLICT (owner_id, account_id) DO UPDATE
                     SET personality=EXCLUDED.personality,
                         active_hours_start=EXCLUDED.active_hours_start,
                         active_hours_end=EXCLUDED.active_hours_end,
                         daily_cap=EXCLUDED.daily_cap,
                         cooldown_minutes=EXCLUDED.cooldown_minutes,
                         updated_at=now()
                   RETURNING id""",
                uid, int(account_id), personality,
                active_hours_start, active_hours_end, daily_cap, cooldown_minutes,
            )
            return _json_resp({"id": pid, "ok": True})
        except Exception as exc:
            log.exception("ghost_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def ghost_bulk_create(request: web.Request) -> web.Response:
        """Призрак на все рабочие аккаунты без профиля — одним нажатием.

        Профиль заводился по одному аккаунту за раз: на флоте в сорок
        аккаунтов это сорок одинаковых форм. Здесь те же поля и та же
        проверка, что у одиночного создания, а цели — активные аккаунты
        владельца, у которых профиля ещё нет. Существующие профили НЕ
        трогаются (DO NOTHING): их настройки владелец мог уже подобрать.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        _f, _ferr = _ghost_fields(data if isinstance(data, dict) else {})
        if _ferr:
            return _err(_ferr, 400)
        try:
            rows = await pool.fetch(
                """INSERT INTO ghost_profiles
                   (owner_id, account_id, personality, active_hours_start, active_hours_end,
                    daily_cap, cooldown_minutes)
                   SELECT $1, a.id, $2, $3, $4, $5, $6
                     FROM tg_accounts a
                    WHERE a.owner_id = $1 AND a.is_active = TRUE
                      AND NOT EXISTS (SELECT 1 FROM ghost_profiles g
                                       WHERE g.owner_id = $1 AND g.account_id = a.id)
                   ON CONFLICT (owner_id, account_id) DO NOTHING
                   RETURNING id""",
                uid, _f["personality"], _f["active_hours_start"], _f["active_hours_end"],
                _f["daily_cap"], _f["cooldown_minutes"],
            )
            return _json_resp({"ok": True, "created": len(rows)})
        except Exception as exc:
            log.exception("ghost_bulk_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def ghost_bulk_toggle(request: web.Request) -> web.Response:
        """Включить или выключить ВСЕ профили призрака владельца.

        Остановить присутствие флота (например, на время волны банов) можно
        было только нажимая «Выкл» на каждой строке.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        enabled = data.get("enabled") if isinstance(data, dict) else None
        if not isinstance(enabled, bool):
            return _err("Укажите, включить или выключить", 400)
        try:
            n = await pool.fetchval(
                """WITH u AS (UPDATE ghost_profiles SET enabled=$2, updated_at=now()
                               WHERE owner_id=$1 AND enabled IS DISTINCT FROM $2
                               RETURNING 1)
                   SELECT count(*) FROM u""",
                uid, enabled,
            )
            return _json_resp({"ok": True, "enabled": enabled, "changed": int(n or 0)})
        except Exception as exc:
            log.exception("ghost_bulk_toggle uid=%d", uid)
            return _owner_reason.response(exc)

    async def presence_map_overview(request: web.Request) -> web.Response:
        """Карта присутствия: флот по странам + активы (каналы/боты) + пробелы.

        Аккаунты по гео — geo_router; активы — счётчики; планы присутствия —
        presence_map.summarize_targets. Fail-open поблочно."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import geo_router, presence_map
        # Флот по странам.
        geo = {}
        try:
            dist = await geo_router.get_geo_distribution(pool, uid)
            geo = geo_router.summarize_distribution(dist)
            geo["by_country"] = dist
        except Exception:
            log.debug("presence_map: geo failed uid=%s", uid)
        # Страны флота с русскими названиями и раздельным счётом «всего/активных»:
        # столбик на карте показывал только активных, а открыть страну списком
        # было нечем — теперь строка ведёт в аккаунты с тем же срезом.
        countries_fleet = []
        try:
            crows = await _safe_fetch(pool,
                """SELECT COALESCE(UPPER(p.geo_country), 'UNKNOWN') AS cc,
                          COUNT(*) AS total,
                          COUNT(*) FILTER (WHERE a.is_active) AS active
                     FROM tg_accounts a
                     LEFT JOIN user_proxies p ON p.id = a.proxy_id
                    WHERE a.owner_id = $1
                 GROUP BY cc ORDER BY total DESC""", uid)
            for r in (crows or []):
                ru = presence_map.country_ru(r["cc"])
                countries_fleet.append({**ru, "accounts": int(r["total"] or 0),
                                        "active": int(r["active"] or 0)})
        except Exception:
            log.debug("presence_map: fleet countries failed uid=%s", uid)
        # Активы.
        channels = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1", uid)
        bots = await _safe_count(pool,
            "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1", uid)
        # Планы присутствия по странам → покрытие/пробелы.
        targets = {"countries": {}, "gaps": []}
        try:
            trows = await _safe_fetch(pool,
                """SELECT t.country, t.country_code, t.status,
                          p.id AS plan_id, p.name_pattern AS plan_name
                   FROM global_presence_targets t
                   JOIN global_presence_plans p ON p.id = t.plan_id
                   WHERE p.owner_id=$1""", uid)
            targets = presence_map.summarize_targets([dict(r) for r in trows])
        except Exception:
            log.debug("presence_map: targets failed uid=%s", uid)
        cov = presence_map.coverage_score(int(geo.get("distinct", 0) or 0),
                                          len(targets.get("gaps", [])))
        geo["countries"] = countries_fleet
        return _json_resp({"geo": geo, "assets": {"channels": channels, "bots": bots},
                           "presence": targets, "coverage": cov})

    async def presence_pack_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        name = (body.get("name") or "").strip()
        description = (body.get("description") or "").strip()
        target_url = (body.get("target_url") or "").strip()
        target_label = (body.get("target_label") or "").strip()
        bot_id = body.get("bot_id") or None
        if not name:
            return _err("Нужно название")
        if bot_id:
            try:
                bot_id = int(bot_id)
            except (TypeError, ValueError):
                bot_id = None
        try:
            # Через db.create_presence_pack, а не своим INSERT: там же проверка,
            # что бот наш (правка состава её делает, создание — не делало).
            from database import db as _db

            pack_id = await _db.create_presence_pack(
                pool, uid, name,
                description=description or None,
                target_url=target_url or None,
                target_label=target_label or None,
                bot_id=bot_id,
            )
            if pack_id is None:
                return _err("Бот не найден или не принадлежит вам", 404)
            return _json_resp({"ok": True, "id": pack_id})
        except Exception as exc:
            log.exception("presence_pack_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def presence_pack_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pack_id = int(request.match_info["pack_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор пакета", 400)
        try:
            await pool.execute(
                "DELETE FROM presence_packs WHERE id=$1 AND owner_id=$2", pack_id, uid
            )
            from database.db import record_manual_action

            await record_manual_action(
                pool, uid, "presence_pack_delete", target=str(pack_id))
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("presence_pack_delete uid=%d", uid)
            return _owner_reason.response(exc)

    def _presence_pack_dict(pack) -> dict:
        d = dict(pack)
        d["channel_ids"] = _jlist(pack.get("channel_ids"))
        d["group_ids"] = _jlist(pack.get("group_ids"))
        return d

    async def presence_pack_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pack_id = int(request.match_info["pack_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор пакета", 400)
        try:
            from database import db
            pack = await db.get_presence_pack(pool, pack_id, uid)
            if not pack:
                return _err("Пакет не найден", 404)
            return _json_resp(_presence_pack_dict(pack))
        except Exception as exc:
            log.exception("presence_pack_detail uid=%d pack_id=%d", uid, pack_id)
            return _owner_reason.response(exc)

    async def presence_pack_config(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pack_id = int(request.match_info["pack_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор пакета", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        try:
            from database import db
            pack = await db.get_presence_pack(pool, pack_id, uid)
            if not pack:
                return _err("Пакет не найден", 404)

            if "bot_id" in body:
                bot_id = body.get("bot_id") or None
                bot_username = None
                if bot_id:
                    try:
                        bot_id = int(bot_id)
                    except (TypeError, ValueError):
                        return _err("Неверный идентификатор бота", 400)
                    # Owner-scope: привязывать к паку можно ТОЛЬКО свой бот
                    # (added_by=uid), иначе — линковка чужого bot_id в свой пак.
                    bot_row = await pool.fetchrow(
                        "SELECT username FROM managed_bots WHERE bot_id=$1 AND added_by=$2",
                        bot_id, uid,
                    )
                    if not bot_row:
                        return _err("Бот не найден или не принадлежит вам", 404)
                    bot_username = bot_row["username"]
                await pool.execute(
                    "UPDATE presence_packs SET bot_id=$3, bot_username=$4 WHERE id=$1 AND owner_id=$2",
                    pack_id, uid, bot_id, bot_username,
                )

            if "channel_ids" in body or "group_ids" in body:
                cur = _jlist(pack.get("channel_ids"))
                grp = _jlist(pack.get("group_ids"))
                channel_ids = body.get("channel_ids", cur)
                group_ids = body.get("group_ids", grp)
                if not isinstance(channel_ids, list) or not isinstance(group_ids, list):
                    return _err("Каналы и группы должны передаваться списками", 400)
                _res = await db.update_presence_pack_channels(
                    pool, pack_id, uid,
                    [int(x) for x in channel_ids],
                    [int(x) for x in group_ids],
                )
                if not _res.get("ok"):
                    # Ровно как с чужим bot_id рядом: отказ, а не молчаливая
                    # запись чужого канала в свой пакет.
                    return _err("Канал или чат не найден или не принадлежит вам", 404)

            updated = await db.get_presence_pack(pool, pack_id, uid)
            return _json_resp(_presence_pack_dict(updated))
        except Exception as exc:
            log.exception("presence_pack_config uid=%d pack_id=%d", uid, pack_id)
            return _owner_reason.response(exc)

    async def presence_pack_seed(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pack_id = int(request.match_info["pack_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор пакета", 400)
        try:
            from database import db
            pack = await db.get_presence_pack(pool, pack_id, uid)
            if not pack:
                return _err("Пакет не найден", 404)
            ch_ids = _jlist(pack.get("channel_ids"))
            if not ch_ids:
                return _err("Нет каналов в пакете", 400)
            from services.operation_bus import submit
            op_id = await submit(
                pool, uid, "seed_presence_pack", {"pack_id": pack_id},
                total_items=len(ch_ids),
            )
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("presence_pack_seed uid=%d pack_id=%d", uid, pack_id)
            return _owner_reason.response(exc)

    async def presence_pack_promote(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pack_id = int(request.match_info["pack_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор пакета", 400)
        try:
            from database import db
            pack = await db.get_presence_pack(pool, pack_id, uid)
            if not pack:
                return _err("Пакет не найден", 404)
            if not pack.get("bot_id"):
                return _err("Нет бота в пакете. Привяжите бот перед назначением admin.", 400)
            ch_ids = _jlist(pack.get("channel_ids"))
            gr_ids = _jlist(pack.get("group_ids"))
            all_asset_ids = ch_ids + gr_ids
            if not all_asset_ids:
                return _err("Нет каналов/групп в пакете", 400)
            from services.operation_bus import submit
            op_id = await submit(
                pool, uid, "promote_presence_pack",
                {
                    "pack_id": pack_id,
                    "bot_tg_id": pack["bot_id"],
                    "channel_ids": all_asset_ids,
                },
                total_items=len(all_asset_ids),
            )
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("presence_pack_promote uid=%d pack_id=%d", uid, pack_id)
            return _owner_reason.response(exc)

    async def global_presence_plans(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        lim = _list_limit(request, 20, 200)
        off = _list_offset(request)
        from services.op_status import IN_FLIGHT
        from services.operation_bus import _PRESENCE_CREATION_TYPES

        try:
            rows = await pool.fetch(
                """
                WITH roots AS NOT MATERIALIZED (
                    SELECT id,asset_type,name_pattern,status,created_at,updated_at,
                           geo_selection->>'rollout_key' AS family
                      FROM global_presence_plans
                     WHERE owner_id=$1 AND COALESCE(geo_selection->>'rollout_wave','1')='1'
                ), visible AS (
                    SELECT * FROM roots ORDER BY created_at DESC,id DESC LIMIT $2 OFFSET $3
                ), members AS (
                    SELECT v.id AS root_id,p.id,p.status,p.updated_at
                      FROM visible v
                      JOIN global_presence_plans p ON p.owner_id=$1 AND
                           (p.id=v.id OR v.family IS NOT NULL AND p.geo_selection->>'rollout_key'=v.family)
                ), receipts AS (
                    SELECT DISTINCT ON (q.params->>'plan_id')
                           q.params->>'plan_id' AS plan_id,q.status
                      FROM operation_queue q
                      JOIN (SELECT DISTINCT id::text AS plan_id FROM members) m
                        ON m.plan_id=q.params->>'plan_id'
                     WHERE q.owner_id=$1 AND q.op_type=ANY($4::text[])
                     ORDER BY q.params->>'plan_id',(q.status=ANY($5::text[])) DESC,q.id DESC
                ), states AS (
                    SELECT m.root_id,m.id,m.updated_at,COALESCE(r.status,m.status) AS status,
                           r.plan_id IS NOT NULL AS accepted
                      FROM members m LEFT JOIN receipts r ON r.plan_id=m.id::text
                ), page AS (
                SELECT v.id,v.asset_type,v.name_pattern,v.created_at,MAX(p.updated_at) AS updated_at,
                       CASE WHEN v.family IS NULL THEN MAX(CASE WHEN p.status IN ('scheduled','waiting_approval')
                                                                 THEN 'pending' ELSE p.status END)
                            WHEN bool_or(p.status='running') THEN 'running'
                            WHEN bool_or(p.accepted AND p.status IN ('pending','scheduled','waiting_approval'))
                                 OR bool_or(p.status='queued') THEN 'pending'
                            WHEN bool_or(p.status='paused') THEN 'paused'
                            WHEN bool_and(p.status='done') THEN 'done'
                            WHEN bool_or(p.status='cancelled') THEN 'cancelled'
                            WHEN bool_or(p.status='partial') THEN 'partial'
                            WHEN bool_or(p.status IN ('pending','draft')) THEN 'pending'
                            ELSE 'failed' END AS status,
                       COUNT(t.id) AS total_targets,
                       COUNT(t.id) FILTER (WHERE t.status='done') AS done_targets,
                       COUNT(t.id) FILTER (WHERE t.status='failed') AS failed_targets
                  FROM visible v
                  JOIN states p ON p.root_id=v.id
                  LEFT JOIN global_presence_targets t ON t.plan_id=p.id
                 GROUP BY v.id,v.asset_type,v.name_pattern,v.created_at,v.family
                )
                SELECT page.*, totals.root_total
                  FROM (SELECT COUNT(*) AS root_total FROM roots) totals
                  LEFT JOIN page ON TRUE
                 ORDER BY page.created_at DESC,page.id DESC
                """,
                uid, lim, off, list(_PRESENCE_CREATION_TYPES), sorted(IN_FLIGHT),
            )
            # One SQL snapshot for the rows and the total. LEFT JOIN retains
            # the real total for an empty/out-of-range page.
            total = rows[0]["root_total"]
            plans = []
            for row in rows:
                if row["id"] is not None:
                    plan = dict(row)
                    del plan["root_total"]
                    plans.append(plan)
            return _json_resp({
                "plans": plans, "total": total,
                "page": {"limit": lim, "offset": off,
                         "has_more": off + len(plans) < total},
            })
        except Exception as exc:
            log.exception("global_presence_plans uid=%d", uid)
            return _owner_reason.response(exc)

    async def global_presence_plan_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор плана", 400)
        t_lim = _list_limit(request, 100, 500)
        t_off = _list_offset(request)
        query = (request.query.get("q") or "").strip()
        link_state = request.query.get("link", "")
        if len(query) > 100 or link_state not in ("", "linked", "missing", "unavailable"):
            return _err("Уточните поиск по целям", 400)
        needle = query.removeprefix("@").casefold()
        try:
            # Freeze progress, membership and targets for this one read. No worker rows are locked.
            async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
                plan = await conn.fetchrow(
                    "SELECT * FROM global_presence_plans WHERE id=$1 AND owner_id=$2", plan_id, uid
                )
                if not plan:
                    return _err("Не найдено", 404)
                # Сводка оформления: «создано» и «оформлено» — разные числа, и
                # объект без аватара/username хуже ранжируется.
                dressing = await conn.fetchrow(
                    "SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE status='done') AS done, "
                    "       COUNT(*) FILTER (WHERE status='pending') AS pending, "
                    "       COUNT(*) FILTER (WHERE status='done' AND avatar_applied) AS with_avatar, "
                    "       COUNT(*) FILTER (WHERE status='done' AND final_username IS NOT NULL) AS with_username, "
                    "       COUNT(*) FILTER (WHERE status='done' AND asset_type<>'bot') AS applicable, "
                    "       COUNT(NULLIF(planned_name,'')) - "
                    "         COUNT(DISTINCT NULLIF(planned_name,'')) AS duplicate_title_extras "
                    "  FROM global_presence_targets WHERE plan_id=$1",
                    plan_id,
                )
                title_review = (await _duplicate_title_launch_review(conn, uid, plan_id)
                                if dressing and dressing.get("duplicate_title_extras") else None)
                from services.geo_va_link import config_from_plan
                admin_coverage = None
                if config_from_plan(plan["geo_selection"]):
                    admin_coverage = await conn.fetchrow(
                        "SELECT COUNT(*) AS eligible, "
                        "COUNT(va.channel_id) AS installed, "
                        "COUNT(*) FILTER (WHERE va.enabled) AS enabled "
                        "FROM global_presence_targets t "
                        "JOIN managed_channels m ON m.owner_id=$1 AND m.channel_id=t.result_asset_id "
                        "  AND m.type='channel' "
                        "LEFT JOIN va_channel_admin va ON va.owner_id=$1 AND va.channel_id=t.result_asset_id "
                        "WHERE t.plan_id=$2 AND t.status='done' "
                        "  AND t.role IS DISTINCT FROM '__existing_channel'",
                        uid, plan_id,
                    )
                from services.operation_bus import get_presence_creation_operation

                from services.geo_destination import geo_destination
                from services.geo_membership import membership_snapshot

                creation = await get_presence_creation_operation(conn, uid, plan_id)
                destination = await geo_destination(conn, uid, plan_id)
                membership, by_target = None, {}
                if destination and destination["active_id"]:
                    try:
                        async with conn.transaction():
                            membership, by_target = await membership_snapshot(conn, uid, plan_id, destination["active_id"])
                    except Exception:
                        log.exception("geo ecosystem membership read failed plan=%d uid=%d", plan_id, uid)
                        membership = {"unavailable_check": True}
                if link_state and not membership:
                    return _err("Выберите доступную экосистему для фильтра связей", 409)
                if link_state and membership.get("unavailable_check"):
                    return _err("Не удалось проверить связи. Повторите поиск.", 503)
                matches = None
                if needle or link_state:
                    matches = [
                        row["id"] for row in await conn.fetch(
                            "SELECT id, country, region, city, planned_name, "
                            "COALESCE(final_username,planned_username) AS username "
                            "FROM global_presence_targets WHERE plan_id=$1 ORDER BY country, city, id",
                            plan_id,
                        )
                        if (not link_state or by_target.get(row["id"]) == link_state)
                        and (not needle or any(needle in (row[field] or "").casefold()
                                               for field in ("country", "region", "city", "planned_name", "username")))
                    ]
                targets = await conn.fetch(
                    "SELECT id, country, region, city, language, asset_type, planned_name, status, "
                    "       error_message, NULLIF(role,'__existing_channel') AS role, level, "
                    # Фактический username: запланированный мог быть занят и
                    # заменён вариантом — ссылка обязана вести на реальный объект.
                    "       COALESCE(final_username, planned_username) AS username, "
                    "       final_username, avatar_applied, result_asset_id::text AS result_asset_id_text, "
                    "       CASE WHEN role='__existing_channel' THEN 'existing' ELSE 'new' END AS source "
                    "FROM global_presence_targets WHERE plan_id=$1 AND ($4::int[] IS NULL OR id=ANY($4)) "
                    "ORDER BY country, city, id LIMIT $2 OFFSET $3",
                    plan_id, t_lim, t_off, matches,
                )
                targets_total = len(matches) if matches is not None else dressing["total"]
                raw_settings = plan["geo_selection"]
                rollout_spec = json.loads(raw_settings) if isinstance(raw_settings, str) else raw_settings
                rollout_key = rollout_spec.get("rollout_key") if isinstance(rollout_spec, dict) else None
                rollout = None
                if rollout_key:
                    from services.geo_channel_rollout import list_waves

                    rollout = await list_waves(conn, uid, rollout_key)
            # Filter membership can still change between requests. Signal that the client
            # must replace, not append to, a page from a different result set.
            revision = (hashlib.sha256(json.dumps(matches, separators=(",", ":")).encode()).hexdigest()
                        if matches is not None else None)
            public_plan = dict(plan)
            if creation:
                public_plan["status"] = creation["status"]
            settings = public_plan.get("geo_selection")
            if isinstance(settings, str):
                try:
                    settings = json.loads(settings)
                except (TypeError, ValueError):
                    settings = None
            target_rows = [{**t, "ecosystem_link": by_target.get(t["id"])} for t in targets]
            if isinstance(settings, dict):
                public_plan["geo_selection"] = {
                    key: value for key, value in settings.items()
                    if key not in ("username_alternatives", "existing_digest", "mixed_digest", "preview")}
                if settings.get("channel_source") == "existing":
                    for row in target_rows:
                        row["source"] = "existing"
            return _json_resp(
                {
                    "plan": public_plan,
                    "ecosystem_destination": (
                        str(destination["active_id"]) if destination and destination["active_id"] else None
                    ),
                    "ecosystem_name": destination["active_name"] if destination else None,
                    "ecosystem_unavailable": bool(
                        destination and destination["required"] and destination["active_id"] is None
                    ),
                    "creation_operation": (
                        {"id": str(creation["id"]), "status": creation["status"]} if creation else None
                    ),
                    "targets": target_rows,
                    "targets_total": targets_total,
                    "targets_page": {"limit": t_lim, "offset": t_off, "revision": revision,
                                     "has_more": t_off + len(targets) < targets_total},
                    "dressing": dict(dressing) if dressing else {},
                    "title_review": title_review,
                    "virtual_admin_coverage": dict(admin_coverage) if admin_coverage else None,
                    "ecosystem_membership": membership, "rollout": rollout,
                }
            )
        except Exception as exc:
            log.exception("global_presence_plan_detail uid=%d plan=%d", uid, plan_id)
            return _owner_reason.response(exc)

    async def global_presence_create(request: web.Request) -> web.Response:
        """Create a new Global Presence plan with channels/groups/bots."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        
        if not isinstance(body, dict):
            return _err("Проверьте данные плана")
        asset_type = body.get("asset_type", "channel")
        mixed = "existing_assignments" in body
        staged = asset_type == "channel" and not mixed and body.get("staged_channels") is True
        from services.geo_channel_rollout import MAX_ROLLOUT_TARGETS, save_rollout
        if mixed and asset_type != "channel":
            return _err("Смешанный план доступен только для каналов")
        name_pattern = (body.get("name_pattern") or "").strip()
        username_exact = body.get("username_exact") is True
        username_pattern = str(body.get("username_pattern") or "").strip()
        description = (body.get("description") or "").strip()
        short_desc = (body.get("short_description") or "").strip()
        account_ids = body.get("account_ids") or []
        ecosystem_id = body.get("ecosystem_id")
        if ecosystem_id not in (None, ""):
            if (type(ecosystem_id) not in (str, int)
                    or not str(ecosystem_id).isascii() or not str(ecosystem_id).isdigit()
                    or len(str(ecosystem_id)) > 19 or not 0 < int(ecosystem_id) < 2**63):
                return _err("Неверная экосистема")
            ecosystem_id = int(ecosystem_id)
        else:
            ecosystem_id = None

        # ── Референс-унификация: из образца названия/username + города-образца
        # автоматически выводим паттерн ('Новости Москва' + 'Москва' → 'Новости
        # {{CITY_NAME}}'). Если явный паттерн не задан, но задан референс — деривуем.
        from services.presence_planner import (
            build_targets, derive_pattern_from_reference, render_pattern,
        )
        ref_name = (body.get("reference_name") or "").strip()
        ref_username = (body.get("reference_username") or "").strip()
        ref_city = (body.get("reference_city") or "").strip()
        ref_city_slug = (body.get("reference_city_slug") or "").strip()
        if not name_pattern and ref_name:
            name_pattern = derive_pattern_from_reference(ref_name, ref_city, "{{CITY_NAME}}")
        if not username_exact and not username_pattern and ref_username:
            username_pattern = derive_pattern_from_reference(
                ref_username, ref_city_slug or ref_city, "{{CITY_SLUG}}")

        if asset_type not in ("channel", "group", "bot", "package", "full_package"):
            return _err("Неверный тип ресурса: допустимы channel, group, bot, package, full_package", 400)
        if not name_pattern:
            return _err("Укажите паттерн названия или референс", 400)

        # ── Гео: пресет (страны/города мира) ИЛИ свой список городов ИЛИ страны.
        from services.geo_data import (
            GEO_PRESETS, parse_custom_geo_list, enrich_geo_list,
        )
        geo_preset = (body.get("geo_preset") or "").strip()
        custom_cities = (body.get("custom_cities") or "").strip()
        countries = body.get("countries") or []
        preset_cities = body.get("preset_cities")  # выбранное подмножество городов пресета
        geo_list: list = []
        geo_source = ""
        if mixed and (bool(geo_preset) == bool(custom_cities) or
                      (geo_preset and geo_preset not in GEO_PRESETS)):
            return _err("Для смешанного плана выберите каталог городов или свой список")
        if geo_preset and geo_preset in GEO_PRESETS:
            from services.geo_selection import resolve_selection
            try:
                geo_list = await asyncio.to_thread(
                    resolve_selection, geo_preset, preset_cities,
                    explicit=True, maximum=MAX_ROLLOUT_TARGETS if staged else None,
                )
            except ValueError as exc:
                return _err(str(exc), 400)
            geo_source = geo_preset
        elif custom_cities:
            geo_list = parse_custom_geo_list(custom_cities)
            geo_source = "custom"
        elif countries:
            # Фолбэк на старый ввод: страны как «города» (минимальные geo-словари).
            geo_list = enrich_geo_list([
                {"country": str(c).strip(), "city": str(c).strip()} for c in countries if str(c).strip()
            ])
            geo_source = "countries"
        if not geo_list:
            return _err("Выберите гео-пресет, свои города или страны", 400)
        # Число ресурсов на город + SEO-перестановка ключей (ровно то, чего не
        # хватало гео-сети против Фабрики). per_city множит цели, поэтому лимит
        # считаем по ИТОГУ (города × per_city), а не по числу городов.
        from services.presence_planner import MAX_PER_CITY
        try:
            per_city = int(body.get("per_city") or 1)
        except (TypeError, ValueError):
            per_city = 1
        per_city = max(1, min(per_city, MAX_PER_CITY))
        seo_permute = bool(body.get("seo_permute"))
        # Настройки роста (паритет с Фабрикой): первый пост + закреп, автопосев,
        # оживление. Исполнитель применит их к каждому созданному ресурсу.
        first_post = (body.get("first_post") or "").strip()[:4000]
        pin_first_post = bool(body.get("pin_first_post"))
        try:
            seed_count = max(0, min(int(body.get("seed_count") or 0), 200))
        except (TypeError, ValueError):
            seed_count = 0
        try:
            engage_count = max(0, min(int(body.get("engage_count") or 0), 200))
        except (TypeError, ValueError):
            engage_count = 0
        if mixed and (seed_count or engage_count):
            return _err("Для смешанной сети недоступны искусственные вступления и реакции")
        from services.geo_va_link import MAX_GEO_TARGETS, validate_config
        total_planned = len(geo_list) * per_city
        target_cap = MAX_ROLLOUT_TARGETS if staged else MAX_GEO_TARGETS
        if total_planned > target_cap:
            return _err(
                f"В одном задании не более {target_cap} ресурсов "
                f"(городов {len(geo_list)} × {per_city} на город = {total_planned})",
                400)
        staged = staged and total_planned > MAX_GEO_TARGETS
        if staged and (seed_count or engage_count):
            return _err("Большое задание создаёт каналы без искусственных вступлений и реакций")
        va_config, va_error = validate_config(body.get("virtual_admin"), asset_type)
        if va_error:
            return _err(va_error, 400)

        # Never swap, drop or replace selected accounts silently: the roster is
        # part of the placement contract and can change while the form is open.
        if not isinstance(account_ids, list) or not account_ids or len(account_ids) > 2000:
            return _err("Выберите от 1 до 2000 аккаунтов для создания", 400)
        if any(type(x) not in (int, str) or not str(x).isascii() or not str(x).isdigit()
               or len(str(x)) > 19 or not 0 < int(x) < 2**63 for x in account_ids):
            return _err("Не удалось прочитать выбранные аккаунты", 400)
        acc_ids_int = sorted({int(x) for x in account_ids})
        from services.geo_mixed_channels import RosterUnavailable, resolve_geo_accounts

        # Генерируем цели тем же конвейером, что и бот (build_targets → рендер
        # плейсхолдеров per-city). Раньше mini-app путь цели НЕ создавал вообще —
        # план ставился в очередь, а исполнитель находил 0 целей.
        if username_exact and (seo_permute or seed_count or engage_count or asset_type not in ("channel", "group")):
            return _err("Точный @ доступен для каналов и групп без перестановки и продвижения", 400)
        from services.strict_username_format import UsernameFormatError

        bot_suffix = (body.get("bot_username_suffix") or "bot") if asset_type == "bot" else None
        if bot_suffix not in (None, "bot", "_bot"):
            return _err("Выберите окончание bot или _bot", 400)
        if mixed:
            from services.geo_mixed_channels import create_mixed_plan, resolve_mixed_slots

            try:
                slots = resolve_mixed_slots(body["existing_assignments"], geo_list, geo_source, per_city)
                saved = await create_mixed_plan(
                    pool, uid, slots, geo_list, name_pattern, username_pattern, acc_ids_int,
                    {"geo_source": geo_source, "per_city": per_city, "seo_permute": seo_permute,
                     "username_exact": username_exact, "description": description, "short_description": short_desc,
                     "first_post": first_post, "pin_first_post": pin_first_post,
                     "seed_count": seed_count, "engage_count": engage_count, "virtual_admin": va_config},
                    body.get("avatar_style") or None, ecosystem_id,
                )
            except RosterUnavailable as exc:
                return _err(str(exc), 409)
            except ValueError as exc:
                return _err(str(exc))
            except LookupError as exc:
                return _err(str(exc), 404)
            except Exception:
                log.exception("global_presence mixed plan failed uid=%d", uid)
                return _err("Не удалось сохранить смешанный план. Повторите попытку.", 503)
            if saved is None:
                return _err("Выбранный канал уже привязан или недоступен. Обновите список.", 409)
            return _json_resp({
                "ok": True, "asset_type": asset_type, "name_pattern": name_pattern,
                "username_pattern": username_pattern, "geo_source": geo_source, **saved,
            })
        try:
            account_geo = await resolve_geo_accounts(pool, uid, acc_ids_int)
        except RosterUnavailable as exc:
            return _err(str(exc), 409)
        except Exception:
            log.exception("global_presence roster check failed")
            return _err("Не удалось проверить аккаунты. Повторите попытку.", 503)

        use_ordered_names = seo_permute and bool(username_pattern)
        username_alternatives: dict[str, list[str]] = {}
        def render_targets():
            return build_targets(
                geo_list,
                "channel" if asset_type in ("package", "full_package") else asset_type,
                name_pattern, username_pattern or None, acc_ids_int,
                account_geo=account_geo,
                per_city=per_city,
                seo_permute=seo_permute,
                username_exact=username_exact,
                username_alternatives=username_alternatives if use_ordered_names else None,
                compact_bot_suffix=(bot_suffix == "bot"),
                description=description,
                short_description=short_desc,
                avatar_style=(body.get("avatar_style") or None),
            )
        try:
            if staged:
                async with geo_rollout_builds:
                    targets = await asyncio.to_thread(render_targets)
            else:
                targets = render_targets()
        except UsernameFormatError as exc:
            return _err(str(exc), 400)
        if not targets:
            return _err("Не удалось сгенерировать цели из гео", 400)
        if use_ordered_names and any(not t["planned_username"] for t in targets):
            return _err("Не для всех целей составлен @адрес. Проверьте шаблон.", 400)
        # Превью первых названий/username для ответа.
        preview = [
            {"name": t.get("planned_name"), "username": t.get("planned_username")}
            for t in targets[:5]
        ]

        from database.db import GlobalPresenceEcosystemUnavailable, find_or_create_global_presence_plan

        try:
            # status='pending' — иначе launch (требует pending/failed) отклонял бы 'draft'.
            #
            # Через общую дверь, а не своим INSERT: личность — СОДЕРЖИМОЕ
            # плана, а не его свежий id. Два нажатия «создать» (ответ не
            # вернулся, экран показал ошибку, владелец нажал снова) заводили
            # два плана с одними и теми же целями, и запуск каждого создавал
            # те же каналы заново.
            settings = {"geo_source": geo_source, "count": len(targets),
                               "per_city": per_city, "seo_permute": seo_permute,
                               **({"username_exact": True} if username_exact else {}),
                               **({"bot_username_suffix": bot_suffix} if bot_suffix else {}),
                               **({"username_ordered": True,
                                   "username_alternatives": username_alternatives} if use_ordered_names else {}),
                               "description": description,
                               "short_description": short_desc,
                               "first_post": first_post,
                               "pin_first_post": pin_first_post,
                               "seed_count": seed_count,
                               "engage_count": engage_count,
                               "virtual_admin": va_config}
            accounts = {"account_ids": acc_ids_int}
            if staged:
                waves = await save_rollout(pool, uid, name_pattern, username_pattern, settings,
                                           accounts, targets, ecosystem_id)
                plan_id = waves[0]["id"]
            else:
                waves = None
                plan_id, _plan_reused = await find_or_create_global_presence_plan(
                    pool, owner_id=uid, asset_type=asset_type, name_pattern=name_pattern,
                    username_pattern=username_pattern, geo_selection=settings, account_selection=accounts,
                    targets=targets, status="pending", ecosystem_id=ecosystem_id, scope_ecosystem=True,
                )
            return _json_resp({
                "ok": True, "plan_id": plan_id, "asset_type": asset_type,
                "name_pattern": name_pattern, "username_pattern": username_pattern,
                "targets": len(targets), "geo_source": geo_source, "preview": preview, "rollout": waves,
            })
        except ValueError as exc:
            return _err(str(exc), 409)
        except GlobalPresenceEcosystemUnavailable as exc:
            return _err(str(exc), 404)
        except Exception as exc:
            log.exception("global_presence_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def global_presence_repair_destination(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services.geo_destination import GeoDestinationBusy, repair_geo_destination

        try:
            plan_id = int(request.match_info["plan_id"])
            body = await request.json()
            raw = body["ecosystem_id"]
            if not 0 < plan_id < 2**31 or (raw is not None and (
                type(raw) not in (str, int) or not str(raw).isascii() or not str(raw).isdigit()
                or len(str(raw)) > 19 or not 0 < int(raw) < 2**63
            )):
                raise ValueError
        except (TypeError, ValueError, KeyError, web.HTTPException):
            return _err("Проверьте план и экосистему")
        try:
            await repair_geo_destination(pool, uid, plan_id, None if raw is None else int(raw))
            return _json_resp({"ok": True, "plan_id": plan_id})
        except LookupError as exc:
            return _err(str(exc), 404)
        except GeoDestinationBusy as exc:
            return _err(str(exc), 409)
        except Exception as exc:
            log.exception("geo_destination_repair uid=%d plan=%d", uid, plan_id)
            return _owner_reason.response(exc)

    async def global_presence_launch(request: web.Request) -> web.Response:
        """Launch a Global Presence plan — creates targets and queues operations."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
            # can_read_body в части клиентов/версий aiohttp — False при живом теле;
            # без чтения JSON подтверждение назначения и названий не доходило,
            # и честный запуск отвечал 409 «проверьте названия».
            try:
                body = await request.json()
            except Exception:
                body = {}
            if not isinstance(body, dict):
                body = {}
            confirmed = body.get("confirmed_destination")
            confirmed_titles = body.get("confirmed_title_review")
            if confirmed_titles is not None and (
                not isinstance(confirmed_titles, str) or not re.fullmatch(r"[0-9a-f]{64}", confirmed_titles)
            ):
                return _err("Откройте план и проверьте названия ещё раз")
            if confirmed is not None and (not isinstance(confirmed, str) or len(confirmed) > 19
                                          or confirmed and not (confirmed.isascii() and confirmed.isdigit())):
                return _err("Проверьте выбранную экосистему")
        except (KeyError, ValueError, AttributeError, web.HTTPException):
            return _err("Неверный идентификатор плана", 400)
        from services.geo_destination import GeoDestinationBusy, GeoDestinationUnavailable, geo_destination

        try:
            from services import operation_bus

            plan = await pool.fetchrow(
                "SELECT asset_type, status FROM global_presence_plans WHERE id=$1 AND owner_id=$2",
                plan_id, uid,
            )
            if not plan:
                return _err("План не найден", 404)
            receipt = await operation_bus.get_presence_creation_operation(pool, uid, plan_id)
            if receipt:
                op_id = receipt["id"]
            else:
                if plan["status"] not in ("pending", "failed"):
                    return _err("План уже запущен или завершён", 400)
                destination = await geo_destination(pool, uid, plan_id)
                if destination and destination["required"] and destination["active_id"] is None:
                    raise GeoDestinationUnavailable(
                        "Выбранная экосистема недоступна. Выберите новое назначение в карточке плана."
                    )
                remaining = await pool.fetchval(
                    "SELECT COUNT(*) FROM global_presence_targets WHERE plan_id=$1 AND status='pending'", plan_id,
                )
                if remaining:
                    review = await _duplicate_title_launch_review(pool, uid, plan_id)
                    if confirmed_titles != (review["revision"] if review else None):
                        return _json_resp({
                            "error": "Проверьте одинаковые названия в плане и подтвердите запуск.",
                            "code": "title_review_required", "title_review": review,
                        }, 409)
                    params = {"plan_id": plan_id, "asset_type": plan["asset_type"]}
                    if confirmed is not None:
                        params["confirmed_destination"] = confirmed
                    op_id = await operation_bus.submit(
                        pool, uid, f"global_presence_{plan['asset_type']}", params,
                        total_items=remaining, replay_presence_creation=True,
                    )
                else:
                    receipt = await operation_bus.get_presence_creation_operation(pool, uid, plan_id)
                    if not receipt:
                        return _err("Нет ожидающих целей для запуска", 409)
                    op_id = receipt["id"]
            # op_id оставлен для старых клиентов. Строка не округляется в JS.
            return _json_resp({"ok": True, "op_id": op_id, "operation_id": str(op_id), "plan_id": plan_id})
        except (GeoDestinationBusy, GeoDestinationUnavailable) as exc:
            return _err(str(exc), 409)
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("global_presence_launch uid=%d plan=%d", uid, plan_id)
            return _owner_reason.response(exc)

    async def global_presence_series(request: web.Request) -> web.Response:
        from services import geo_channel_series
        from services.geo_destination import GeoDestinationBusy

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # Разбор идентификатора — ДО общего try: его `except ... as exc`
        # отдаёт экрану текст исключения, и мусор в адресе показал бы владельцу
        # фразу Python вместо «неверный идентификатор».
        plan_id = validate_integer(request.match_info.get("plan_id"),
                                   min_val=1, max_val=2**31 - 1)
        if plan_id is None:
            return _err("Неверный идентификатор плана", 400)
        try:
            plan_id = int_field(request.match_info["plan_id"], "Идентификатор плана",
                                min_val=1, max_val=2**31 - 1)
            if request.method in ("GET", "HEAD"):
                return _json_resp(await geo_channel_series.review(pool, uid, plan_id))
            body = await request.json()
            if not isinstance(body, dict):
                return _err("Проверьте подтверждение", 400)
            if body.get("action") == "stop":
                return _json_resp(await geo_channel_series.stop(pool, uid, plan_id))
            revision = body.get("revision")
            if (body.get("action") != "start" or not isinstance(revision, str)
                    or not re.fullmatch(r"[a-f0-9]{64}", revision)):
                return _err("Сначала проверьте состав серии", 400)
            return _json_resp(await geo_channel_series.start(pool, uid, plan_id, revision))
        except (ValueError, web.HTTPException):
            return _err("Неверные параметры серии", 400)
        except LookupError as exc:
            return _err(str(exc), 404)
        except PermissionError as exc:
            return _err(str(exc), 403)
        except GeoDestinationBusy as exc:
            return _err(str(exc), 409)
        except Exception:
            log.exception("Geo series request failed owner=%d", uid)
            return _err("Серия временно недоступна. Повторите попытку.", 503)

    async def global_presence_restore_members(request: web.Request) -> web.Response:
        from services.geo_membership import GeoMembershipChanged, restore_membership

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
            body = await request.json()
        except (KeyError, ValueError, TypeError):
            return _err("Проверьте подтверждение связей", 400)
        revision = body.get("revision") if isinstance(body, dict) else None
        if not 0 < plan_id < 2**31 or not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
            return _err("Сначала проверьте связи в карточке плана", 400)
        try:
            return _json_resp(await restore_membership(pool, uid, plan_id, revision))
        except LookupError as exc:
            return _err(str(exc), 404)
        except GeoMembershipChanged as exc:
            return _err(str(exc), 412)
        except Exception:
            log.exception("geo ecosystem membership restore failed plan=%d uid=%d", plan_id, uid)
            return _err("Не удалось сохранить связи. Проверьте их в карточке плана.", 503)

    async def global_presence_va_retry(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            plan_id = int(request.match_info["plan_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор плана", 400)
        try:
            plan = await pool.fetchrow(
                "SELECT geo_selection FROM global_presence_plans WHERE id=$1 AND owner_id=$2",
                plan_id, uid,
            )
            if not plan:
                return _err("План не найден", 404)
            from services.geo_va_link import config_from_plan, retry_missing
            config = config_from_plan(plan["geo_selection"])
            if not config:
                return _err("В этом плане администратор не настроен", 400)
            result = await retry_missing(pool, uid, plan_id, config)
            return _json_resp({"ok": True, **result})
        except Exception as exc:
            log.exception("global_presence_va_retry uid=%d plan=%d", uid, plan_id)
            return _owner_reason.response(exc)

    # ── Стиль аватаров и его предпросмотр ─────────────────────────────────
    # `services/avatar_factory` рисует аватары для создаваемых каналов, групп
    # и ботов: пять стилей, у каждого свой набор фонов и рамок. В боте
    # (`bot/handlers/global_presence.py`) стиль выбирают из меню и смотрят
    # контактный лист из двенадцати примеров ДО запуска. Дверь мини-аппа
    # `avatar_style` принимала — а экран её никогда не отправлял: мини-апп
    # всегда создавал объекты стилем по умолчанию, и увидеть, что получится,
    # было негде. Однообразие аватаров — ровно то, ради чего этот модуль и
    # написан.

    async def presence_avatar_styles(request: web.Request) -> web.Response:
        """Стили аватаров с русскими подписями и размером пространства вариантов."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import avatar_factory as _af
        return _json_resp({
            "default": _af.DEFAULT_STYLE,
            # Подписи и число вариантов берём у движка: собери их экран сам —
            # на новом стиле бот и мини-апп сказали бы разное.
            "styles": [{
                "key": k,
                "label": spec.get("label") or k,
                "variants": _af.variant_space(k),
                "backgrounds": len(spec.get("backgrounds") or ()),
                "frames": len(spec.get("frames") or ()),
            } for k, spec in _af.AVATAR_STYLES.items()],
            # Без шрифтов аватары рисуются без надписей. Это не поломка, но
            # молчать нельзя: владелец увидит пустые плашки и решит, что сломано.
            "fonts_available": bool(_af.fonts_available()),
        })

    async def presence_avatar_preview(request: web.Request) -> web.Response:
        """Контактный лист примеров выбранного стиля — PNG внутри JSON.

        Картинкой в `<img src>` это отдать нельзя: двери мини-аппа требуют
        initData, а тег `img` его не пошлёт. Поэтому data-URI в JSON — тем же
        приёмом, что QR входа в аккаунт (`mini_app_accounts`).

        Двенадцать примеров, а не один: однообразие видно только на нескольких.
        Текст плашек — из `name_pattern` экрана, чтобы лист показывал ИМЕННО
        то, что получится, а не абстрактные буквы.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import avatar_factory as _af
        style = validate_string(request.query.get("style"), 32, required=False) or ""
        if style and style not in _af.AVATAR_STYLES:
            return _err("Неизвестный стиль аватара", 400)
        pattern = validate_string(request.query.get("text"), 64, required=False) or ""
        # Зерна выводим из владельца и стиля: один и тот же выбор даёт один и
        # тот же лист, и «пересчитать» не подсовывает другую картинку.
        base = (int(uid) * 1000003) % 10_000_000
        seeds = [base + i for i in range(12)]
        texts = [(pattern or "").replace("{n}", str(i + 1)).strip()[:24] or None
                 for i in range(12)]
        try:
            png = await asyncio.to_thread(
                _af.generate_preview_sheet, seeds, texts,
                style=style or _af.DEFAULT_STYLE)
        except Exception as exc:
            log.exception("presence_avatar_preview uid=%s style=%s", uid, style)
            return _owner_reason.response(exc, fallback="Не удалось нарисовать примеры")
        if not png:
            return _err("Примеры не нарисовались", 500)
        import base64
        b64 = base64.b64encode(png).decode()
        return _json_resp({"style": style or _af.DEFAULT_STYLE,
                           "png": f"data:image/png;base64,{b64}",
                           "count": len(seeds)})

    app.router.add_get("/api/miniapp/ghost", ghost_profiles)
    app.router.add_post("/api/miniapp/ghost", ghost_create)
    app.router.add_post("/api/miniapp/ghost/bulk", ghost_bulk_create)
    app.router.add_put("/api/miniapp/ghost/bulk_toggle", ghost_bulk_toggle)
    app.router.add_get("/api/miniapp/ghost/{profile_id}", ghost_detail)
    app.router.add_put("/api/miniapp/ghost/{profile_id}", ghost_update)
    app.router.add_put("/api/miniapp/ghost/{profile_id}/toggle", ghost_toggle)
    app.router.add_delete("/api/miniapp/ghost/{profile_id}", ghost_delete)
    app.router.add_get("/api/miniapp/presence/map", presence_map_overview)
    app.router.add_get("/api/miniapp/presence/avatar_styles", presence_avatar_styles)
    app.router.add_get("/api/miniapp/presence/avatar_preview", presence_avatar_preview)
    app.router.add_post("/api/miniapp/presence_pack", presence_pack_create)
    app.router.add_delete("/api/miniapp/presence_pack/{pack_id}", presence_pack_delete)
    app.router.add_get("/api/miniapp/presence_pack/{pack_id}", presence_pack_detail)
    app.router.add_put("/api/miniapp/presence_pack/{pack_id}/config", presence_pack_config)
    app.router.add_post("/api/miniapp/presence_pack/{pack_id}/seed", presence_pack_seed)
    app.router.add_post("/api/miniapp/presence_pack/{pack_id}/promote", presence_pack_promote)
    app.router.add_get("/api/miniapp/global_presence", global_presence_plans)
    from services import geo_existing_channels
    geo_existing_channels.setup_routes(app, pool)
    app.router.add_get("/api/miniapp/global_presence/{plan_id}", global_presence_plan_detail)
    app.router.add_put("/api/miniapp/global_presence/{plan_id}/ecosystem", global_presence_repair_destination)
    app.router.add_get("/api/miniapp/global_presence/{plan_id}/series", global_presence_series)
    app.router.add_post("/api/miniapp/global_presence/{plan_id}/series", global_presence_series)
    app.router.add_post("/api/miniapp/global_presence/{plan_id}/ecosystem/members", global_presence_restore_members)
    app.router.add_post("/api/miniapp/global_presence", global_presence_create)
    app.router.add_post("/api/miniapp/global_presence/{plan_id}/launch", global_presence_launch)
    app.router.add_post("/api/miniapp/global_presence/{plan_id}/virtual_admin/retry", global_presence_va_retry)
