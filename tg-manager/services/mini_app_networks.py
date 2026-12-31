"""Сети и экосистемы каналов — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 26 маршрутов — обзор сети, экосистемы
(список, карточка, создание, удаление, автопоиск участников, снятие
участника, пересечение аудиторий), сети каналов (список, карточка, план
развёртывания, развёртывание, узлы и связи), шаблоны и экземпляры сетей,
сводка по сети и кросспостинг.

`_eco_member_names` уехал вместе с ними: других потребителей у него нет.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

import json as _json

import asyncpg
from aiohttp import web


# Типы слепка ДНК и подписи полей — по-русски и на сервере: экран, печатающий
# `ecosystem_type`, владелец читать не должен (он не понимает английского).
_DNA_TYPE_RU = {
    "custom": "Свой слепок",
    "regional": "Региональная сеть",
    "publishing": "Издательская сеть",
    "visibility": "Сеть присутствия",
}
_DNA_FIELD_RU = {
    "ecosystem_type": "Тип экосистемы",
    "region": "Регион",
    "description": "Описание",
    "name": "Название",
    "meta": "Настройки",
}


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты сетей и экосистем на приложении мини-аппа."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
        _page_meta, _safe_count, _safe_fetch, _safe_fetchrow, bad_body_response,
        log,
    )
    from services.security import tg_id, validate_integer, validate_string

    # Где искать имя объекта каждого рода. Экосистема хранит только тип и id, и
    # экран показывал «account #17» — номер строки в базе, по которому владелец
    # не узнает ни аккаунт, ни канал.
    _ECO_NAME_SQL = {
        "account": "SELECT id AS k, COALESCE(NULLIF(first_name,''), phone, '') AS n "
                   "FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[])",
        "bot": "SELECT bot_id AS k, COALESCE(NULLIF(username,''), NULLIF(first_name,''), '') AS n "
               "FROM managed_bots WHERE added_by=$1 AND bot_id = ANY($2::bigint[])",
        "channel": "SELECT channel_id AS k, COALESCE(NULLIF(title,''), NULLIF(username,''), '') AS n "
                   "FROM managed_channels WHERE owner_id=$1 AND channel_id = ANY($2::bigint[])",
    }
    _ECO_NAME_SQL["group"] = _ECO_NAME_SQL["channel"]

    async def network_overview(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bots = await pool.fetch(
                """SELECT bot_id, username, first_name, is_active, bot_role, cluster, swarm_enabled, swarm_weight
                   FROM managed_bots
                   WHERE added_by=$1 AND deleted_at IS NULL
                   ORDER BY cluster, bot_role, bot_id""",
                uid,
            )
        except Exception as exc:
            log.exception("network_overview uid=%d", uid)
            return _owner_reason.response(exc)
        # Group by cluster
        clusters: dict = {}
        for r in bots:
            cl = r["cluster"] or "default"
            if cl not in clusters:
                clusters[cl] = []
            clusters[cl].append({
                "bot_id": r["bot_id"],
                "name": r["username"] or r["first_name"] or str(r["bot_id"]),
                "is_active": bool(r["is_active"]),
                "role": r["bot_role"] or "general",
                "swarm": bool(r["swarm_enabled"]),
                "weight": float(r["swarm_weight"] or 1.0),
            })
        return _json_resp({
            "clusters": [
                {"name": name, "bots": bot_list}
                for name, bot_list in clusters.items()
            ],
            "total_bots": len(bots),
        })

    async def ecosystems_list(request: web.Request) -> web.Response:
        """Экосистемы владельца, страницами и с общим числом.

        Было `LIMIT 30` голым массивом, с сортировкой по времени правки: всё,
        к чему давно не прикасались, уходило за потолок и для экрана не
        существовало.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 30, 300)
        offset = _list_offset(request)
        try:
            if request.query.get("geo_choices") == "1":
                query = (request.query.get("q") or "").strip()
                if len(query) > 100 or "\0" in query:
                    return _err("Введите не более 100 символов", 400)
                # Only fields needed to choose a destination. Membership is
                # neither grouped nor read; the normal overview is unchanged.
                # PostgreSQL in C locale only folds ASCII. Preserve RU/UA
                # matching on such installations without requiring ICU.
                upper = "АБВГҐДЕЁЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯЎ"
                rows = await pool.fetch(
                    """
                    SELECT id::text AS id_text, name, region
                    FROM ecosystems
                    CROSS JOIN LATERAL (
                        SELECT lower(translate(name,$5,$6)) AS folded_name,
                               lower(translate(COALESCE(region,''),$5,$6)) AS folded_region
                    ) AS choice
                    WHERE owner_id=$1 AND status='active'
                      AND ($2='' OR strpos(folded_name,$2)>0
                           OR strpos(folded_region,$2)>0 OR id::text=$2)
                    ORDER BY (id::text=$2) DESC, (folded_name=$2) DESC NULLS LAST,
                             updated_at DESC NULLS LAST, id DESC
                    LIMIT $3 OFFSET $4
                    """,
                    uid, query.lower(), limit+1, offset, upper, upper.lower(),
                )
                page = _page_meta(offset, limit, min(len(rows), limit))
                page["has_more"] = len(rows) > limit
                return _json_resp({"ecosystems": [dict(r) for r in rows[:limit]], "page": page})
            total = await _safe_count(
                pool, "SELECT COUNT(*) FROM ecosystems WHERE owner_id=$1", uid)
            rows = await pool.fetch(
                """
                SELECT e.id, e.id::text AS id_text, e.name, e.ecosystem_type, e.status, e.health_score,
                       e.risk_level, e.region, e.created_at, e.updated_at,
                       COUNT(em.id) AS member_count
                FROM ecosystems e
                LEFT JOIN ecosystem_members em ON em.ecosystem_id = e.id
                WHERE e.owner_id=$1
                GROUP BY e.id, e.name, e.ecosystem_type, e.status, e.health_score,
                         e.risk_level, e.region, e.created_at, e.updated_at
                ORDER BY e.updated_at DESC NULLS LAST, e.id DESC
                LIMIT $2 OFFSET $3
                """,
                uid, limit, offset,
            )
            return _json_resp({
                "ecosystems": [dict(r) for r in rows],
                "page": _page_meta(offset, limit, len(rows), total),
            })
        except Exception as exc:
            log.exception("ecosystems_list uid=%d", uid)
            return _owner_reason.response(exc)

    async def _eco_member_names(uid: int, members: list) -> None:
        """Дописать каждому участнику человеческое имя (поле name).

        Выборки — по владельцу: чужой объект имени не получит. Fail-open: без
        имени строка остаётся с типом и номером, экран не падает."""
        by_type: dict[str, list[int]] = {}
        for m in members:
            t = str(m.get("object_type") or "").strip().lower()
            try:
                by_type.setdefault(t, []).append(int(m.get("object_id") or 0))
            except (TypeError, ValueError):
                continue
        found: dict[tuple[str, int], str] = {}
        for t, ids in by_type.items():
            sql = _ECO_NAME_SQL.get(t)
            if not sql or not ids:
                continue
            for r in await _safe_fetch(pool, sql, uid, ids):
                found[(t, int(r["k"]))] = str(r["n"] or "")
        for m in members:
            t = str(m.get("object_type") or "").strip().lower()
            try:
                oid = int(m.get("object_id") or 0)
            except (TypeError, ValueError):
                oid = 0
            m["name"] = found.get((t, oid), "")

    async def ecosystem_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        try:
            eco = await pool.fetchrow(
                "SELECT * FROM ecosystems WHERE id=$1 AND owner_id=$2", eco_id, uid
            )
            if not eco:
                return _err("Не найдено", 404)
            # Страницы нужны не ради красоты: убрать участника можно только с
            # той строки, что на экране. Пока список обрывался пятьюдесятью,
            # участника за пятидесятым нельзя было ни увидеть, ни убрать —
            # экран честно писал «показано 50 из 70», и это был тупик.
            _lim = _list_limit(request, 50, 200)
            _off = _list_offset(request)
            rows = await pool.fetch(
                "SELECT object_type, object_id, role, added_at "
                "FROM ecosystem_members WHERE ecosystem_id=$1 "
                "ORDER BY added_at DESC, id LIMIT $2 OFFSET $3",
                eco_id, _lim, _off,
            )
            members = [dict(m) for m in rows]
            await _eco_member_names(uid, members)
            members_total = await _safe_count(
                pool, "SELECT COUNT(*) FROM ecosystem_members WHERE ecosystem_id=$1", eco_id)
            events_error = ""
            try:
                events = await pool.fetch(
                    "SELECT event_type, severity, title, occurred_at "
                    "FROM ecosystem_events WHERE ecosystem_id=$1 ORDER BY occurred_at DESC LIMIT 20",
                    eco_id,
                )
            except Exception as exc:
                # Пустой список читался как «событий не было».
                events = []
                events_error = _owner_reason.classify(exc).message
            # Авто-управление — opt-in флаг в meta.auto_manage, который читает
            # фоновый цикл `ecosystem_brain.run_auto_management` (раз в 6 часов
            # добавляет новые каналы владельца и убирает мёртвые). Отдельным
            # полем, а не внутри `meta`: asyncpg отдаёт jsonb СТРОКОЙ, и экран
            # читал бы его как текст.
            from services import ecosystem_brain as _eb

            auto_manage = await _eb.is_auto_manage_enabled(pool, eco_id, uid)
            return _json_resp({
                "eco": dict(eco),
                "auto_manage": bool(auto_manage),
                "members": members,
                "members_total": int(members_total or len(members)),
                "events": [dict(ev) for ev in events],
                "events_error": events_error,
                **_page_meta(_off, _lim, len(members), members_total),
            })
        except Exception as exc:
            log.exception("ecosystem_detail uid=%d eco=%d", uid, eco_id)
            return _owner_reason.response(exc)

    async def ecosystem_auto_manage(request: web.Request) -> web.Response:
        """Включить/выключить авто-управление экосистемой — только из бота было.

        Флаг читает фоновый цикл `ecosystem_brain.run_auto_management`: раз в
        шесть часов он добавляет в экосистему недавно заведённые каналы
        владельца и убирает те, что перестали публиковать. Переключатель жил
        ТОЛЬКО кнопкой в боте, то есть владелец, ведущий экосистемы из
        приложения, не мог ни включить это, ни узнать, включено ли.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        eco_id = validate_integer(request.match_info.get("eco_id"), min_val=1)
        if eco_id is None:
            return _err("Неверный идентификатор экосистемы", 400)
        try:
            data = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        # Булево читается СТРОГО: отсутствующее поле — это не «выключить».
        # `bool(data.get("enabled"))` молча гасил авто-управление на запросе,
        # в котором поля не было вовсе.
        enabled = data.get("enabled") if isinstance(data, dict) else None
        if not isinstance(enabled, bool):
            return _err("Укажите, включить или выключить", 400)
        from services import ecosystem_brain as _eb

        # Скоуп держит сам UPDATE движка (WHERE id=$1 AND owner_id=$2);
        # «не нашлось» = чужая или удалённая экосистема.
        try:
            ok = await _eb.set_auto_manage(pool, eco_id, uid, enabled)
        except Exception:
            log.exception("ecosystem_auto_manage uid=%d eco=%s", uid, eco_id)
            return _err("Не удалось переключить авто-управление", 500)
        if not ok:
            return _err("Экосистема не найдена", 404)
        return _json_resp({"ok": True, "auto_manage": enabled})

    # Подписи видов дрейфа — НА СЕРВЕРЕ: в боте такой же список лежит в
    # обработчике, и экран мини-аппа, собери он подписи у себя, разошёлся бы с
    # ботом на первом же новом виде. Неизвестный вид получает общую подпись, а
    # не свой машинный ключ: «config_deviation» человеку не говорит ничего.
    _DRIFT_RU = {
        "resource_gap": "🔴 Нехватка ресурса",
        "config_deviation": "🟠 Отклонение настроек",
        "template_mismatch": "🟡 Несоответствие шаблону",
        "sync_loss": "🔴 Потеря синхронизации",
    }

    async def ecosystem_drift(request: web.Request) -> web.Response:
        """Отклонения внутри экосистемы: чего не хватает и что с этим делать.

        Весь `ecosystem_brain` (здоровье, давление, риск, дрейф) был доступен
        ТОЛЬКО в Telegram-боте, и там же обрезан: обработчик печатал пять
        отклонений из сколько угодно. В мини-аппе карточка экосистемы
        показывала состав и события — то есть владелец видел, что в экосистеме
        есть, и не видел, что в ней не так. Таблица `ecosystem_drift_log`,
        которую движок пишет на каждом разборе, не читалась нигде.

        Разбор идёт по кнопке, а не при открытии карточки: это с десяток
        запросов, а карточка открывается часто.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        eco = await _safe_fetchrow(
            pool, "SELECT id, name FROM ecosystems WHERE id=$1 AND owner_id=$2",
            eco_id, uid)
        if not eco:
            return _err("Экосистема не найдена", 404)
        from services import ecosystem_brain as _eb
        try:
            drifts = await _eb.detect_drift(pool, eco_id, uid)
        except Exception as exc:
            log.exception("ecosystem_drift uid=%d eco=%d", uid, eco_id)
            return _owner_reason.response(exc, fallback="Не удалось разобрать экосистему")
        items = [{
            "drift_type": d.drift_type,
            "label": _DRIFT_RU.get(d.drift_type, "⚠️ Отклонение"),
            "object_type": d.object_type,
            "object_id": d.object_id,
            "description": d.description,
            "suggested_fix": d.suggested_fix,
            "auto_fixable": bool(d.auto_fixable),
        } for d in drifts]
        # История разборов: то, что движок писал в журнал и никто не читал.
        # Она отвечает на вопрос, который по одному разбору не решить, — это
        # новое отклонение или оно висит неделю.
        seen = await _safe_fetch(pool,
            """SELECT drift_type, description, suggested_fix, resolved,
                      MIN(detected_at) AS first_seen, MAX(detected_at) AS last_seen,
                      COUNT(*) AS times
                 FROM ecosystem_drift_log
                WHERE ecosystem_id=$1 AND owner_id=$2
             GROUP BY drift_type, description, suggested_fix, resolved
             ORDER BY MAX(detected_at) DESC
                LIMIT $3""", eco_id, uid, 30) or []
        return _json_resp({
            "eco_id": eco_id,
            "name": eco["name"],
            "items": items,
            "total": len(items),
            "history": [{**dict(r), "label": _DRIFT_RU.get(r["drift_type"],
                                                           "⚠️ Отклонение")}
                        for r in seen],
        })

    async def ecosystem_member_drop(request: web.Request) -> web.Response:
        """Убрать объект из экосистемы: {object_type, object_id}.

        Экран показывал состав только на чтение: добавить можно было
        авто-наполнением, а убрать лишнее — ничем."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        otype = validate_string(body.get("object_type"), max_len=32) or ""
        otype = otype.strip().lower()
        if otype not in ("account", "bot", "channel", "group"):
            return _err("Неизвестный тип объекта", 400)
        try:
            oid = validate_integer(body.get("object_id"), min_val=1, max_val=2 ** 63 - 1)
        except (TypeError, ValueError):
            return _err("Неверный идентификатор объекта", 400)
        own = await _safe_fetchrow(
            pool, "SELECT id FROM ecosystems WHERE id=$1 AND owner_id=$2", eco_id, uid)
        if not own:
            return _err("Не найдено", 404)
        from services import ecosystem_brain
        await ecosystem_brain.remove_member(pool, eco_id, uid, otype, int(oid))
        return _json_resp({"ok": True})

    async def ecosystem_auto_discover(request: web.Request) -> web.Response:
        """Авто-наполнение экосистемы объектами (аккаунты/каналы/боты по region/пулам).
        Возможность ecosystem_brain.auto_discover_members раньше не была выведена в UI."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM ecosystems WHERE id=$1 AND owner_id=$2", eco_id, uid)
        if not owns:
            return _err("Экосистема не найдена", 404)
        try:
            from services import ecosystem_brain
            added = await ecosystem_brain.auto_discover_members(pool, eco_id, uid)
            total = sum(int(v) for v in (added or {}).values())
            return _json_resp({"ok": True, "added": added or {}, "total": total})
        except Exception as exc:
            log.exception("ecosystem_auto_discover uid=%d eco=%d", uid, eco_id)
            return _owner_reason.response(exc)

    _MEMBER_TYPE_RU = {"account": "аккаунт", "proxy": "прокси", "channel": "канал",
                       "group": "группа", "bot": "бот"}

    async def ecosystem_resync(request: web.Request) -> web.Response:
        """Пересчитать метрики экосистемы и сверить её состав с реальностью.

        Оба умения были написаны и подключены к ОДНОМУ входу — экрану
        экосистем в боте (`bot/handlers/ecosystems.py`). В мини-аппе карточка
        экосистемы ПОКАЗЫВАЛА health/pressure/risk из строки `ecosystems`, но
        пересчитать их было нечем: числа старели ровно до того дня, когда
        владелец зайдёт в бота, и карточка уверенно показывала здоровье
        экосистемы, половина аккаунтов которой уже забанена.

        `mode`:
          * `scores`  — пересчёт и запись health/pressure/risk (ничего не удаляет);
          * `members` — сверка состава: пропавшие объекты выпадают из
            экосистемы, проблемные попадают в список `stale` с причиной.

        Сверка состава удаляет только СВЯЗЬ с экосистемой и только у объектов,
        которых в базе больше нет; сами объекты не трогаются, поэтому отката не
        требуется — объект возвращается в экосистему добавлением. Тип, выборка
        которого не удалась, движок пропускает целиком (fail-open): «база
        молчит» не должно означать «участников больше нет».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        mode = str((body or {}).get("mode") or "scores").strip()
        if mode not in ("scores", "members"):
            return _err("Неизвестный режим пересчёта", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM ecosystems WHERE id=$1 AND owner_id=$2", eco_id, uid)
        if not owns:
            return _err("Экосистема не найдена", 404)
        from services import ecosystem_brain
        try:
            if mode == "scores":
                res = await ecosystem_brain.sync_ecosystem_scores(pool, eco_id, uid)
            else:
                res = await ecosystem_brain.sync_ecosystem_members(pool, eco_id, uid)
        except Exception as exc:
            log.exception("ecosystem_resync uid=%d eco=%d mode=%s", uid, eco_id, mode)
            return _owner_reason.response(exc, fallback="Пересчёт не удался — попробуйте позже")
        if mode == "scores":
            health = res.get("health")
            risk = res.get("risk_level") or "—"
            return _json_resp({
                "ok": True, "mode": mode, **res,
                "message": (f"🔄 Метрики пересчитаны: здоровье "
                            f"{round(float(health or 0) * 100)}%, риск {risk}")})
        # Подписи типов — по-русски и НА СЕРВЕРЕ: экран печатал бы 'account'
        # и 'proxy', а это то же, что показать владельцу имя столбца.
        stale = [
            {"type": m.get("type") or "",
             "type_ru": _MEMBER_TYPE_RU.get(m.get("type") or "", m.get("type") or "объект"),
             "label": str(m.get("label") or "")[:120],
             "issue": str(m.get("issue") or "")[:160]}
            for m in (res.get("stale") or [])
        ]
        ok_n, removed = int(res.get("ok") or 0), int(res.get("removed") or 0)
        parts = [f"в строю {ok_n}"]
        if stale:
            parts.append(f"с проблемами {len(stale)}")
        if removed:
            parts.append(f"выпало {removed}")
        return _json_resp({
            "ok": True, "mode": mode, "ok_count": ok_n,
            "removed": removed, "stale": stale,
            "message": "🧹 Состав сверён: " + ", ".join(parts)})

    async def ecosystem_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        name = (body.get("name") or "").strip()
        description = (body.get("description") or "").strip()
        ecosystem_type = (body.get("ecosystem_type") or "custom").strip()
        region = (body.get("region") or "").strip()
        if not name:
            return _err("Нужно название")
        try:
            row = await pool.fetchrow(
                """INSERT INTO ecosystems(owner_id, name, description, ecosystem_type, region)
                   VALUES($1,$2,$3,$4,$5) RETURNING id""",
                uid, name, description or None, ecosystem_type, region or None,
            )
            return _json_resp({"ok": True, "id": row["id"]})
        except Exception as exc:
            log.exception("ecosystem_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def ecosystem_update(request: web.Request) -> web.Response:
        """Переименовать экосистему и сменить описание.

        Править экосистему было нельзя вовсе: опечатка в названии или
        устаревшее описание лечились только удалением — а удаление снимает
        участников и доступы, то есть ради названия приходилось собирать
        экосистему заново.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос")
        name = (body.get("name") or "").strip()
        if not name:
            return _err("Нужно название")
        if len(name) > 200:
            return _err("Название длиннее 200 символов")
        description = (body.get("description") or "").strip()
        try:
            done = await pool.fetchval(
                """UPDATE ecosystems SET name=$3, description=$4
                    WHERE id=$1 AND owner_id=$2 RETURNING id""",
                eco_id, uid, name, description or None,
            )
            if not done:
                return _err("Экосистема не найдена", 404)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("ecosystem_update uid=%d eco=%d", uid, eco_id)
            return _owner_reason.response(exc)

    async def ecosystem_archive(request: web.Request) -> web.Response:
        """Убрать экосистему в архив или вернуть её из архива.

        В мини-аппе у экосистемы была ровно одна дверь на выход — крестик,
        который УДАЛЯЕТ её вместе со связями, безвозвратно. Обратимое «в
        архив» умел только бот. Владелец, которому сеть просто больше не
        нужна сегодня, вынужден был стирать её насовсем: это против замысла
        10 docs/INTENT.md (упрощать обращение, а не функциональность, и
        ничего не удалять без нужды).

        Статус пишется и ПЕРЕЧИТЫВАЕТСЯ: экран не скажет «в архиве», пока
        база этого не подтвердит.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
            if not 0 < eco_id < 2**63:
                raise ValueError
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        archived = bool(body.get("archived", True))
        want = "archived" if archived else "active"
        try:
            from database.db import record_manual_action

            async with pool.acquire() as conn:
                async with conn.transaction():
                    # Возврат из архива — общим кодом подсистемы: его же
                    # обещает текст подтверждения в боте.
                    changed = await conn.fetchval(
                        "UPDATE ecosystems SET status=$1, updated_at=NOW() "
                        "WHERE id=$2 AND owner_id=$3 RETURNING id",
                        want, eco_id, uid,
                    )
                    if changed is None:
                        return _err("Экосистема не найдена", 404)
                    await record_manual_action(
                        conn, uid,
                        "ecosystem_archive" if archived else "ecosystem_restore",
                        target=str(eco_id), require_audit=True)
            fresh = await pool.fetchval(
                "SELECT status FROM ecosystems WHERE id=$1 AND owner_id=$2",
                eco_id, uid)
            if str(fresh or "") != want:
                return _err("База не подтвердила новое состояние экосистемы", 503)
            return _json_resp({
                "ok": True, "status": want,
                "message": ("Экосистема в архиве. Её активы остались на месте — "
                            "вернуть сеть можно в любой момент.")
                           if archived else "Экосистема снова активна.",
            })
        except Exception as exc:
            log.exception("ecosystem_archive uid=%d eco=%d", uid, eco_id)
            return _owner_reason.response(exc)

    async def ecosystem_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
            if not 0 < eco_id < 2**63:
                raise ValueError
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        from services.geo_destination import GeoDestinationBusy, unlink_deleted_geo_destination

        try:
            # Removing the ecosystem also removes its live links/membership.
            # Only an actual owner-scoped deletion gets a success audit entry.
            from database.db import record_manual_action

            async with pool.acquire() as conn:
                async with conn.transaction():
                    deleted = await conn.fetchval(
                        "DELETE FROM ecosystems WHERE id=$1 AND owner_id=$2 RETURNING id",
                        eco_id, uid,
                    )
                    if deleted is None:
                        return _err("Экосистема не найдена", 404)
                    await unlink_deleted_geo_destination(conn, uid, eco_id)
                    await record_manual_action(
                        conn, uid, "ecosystem_delete", target=str(eco_id), require_audit=True)
            return _json_resp({"ok": True})
        except GeoDestinationBusy as exc:
            return _err(str(exc), 409)
        except Exception as exc:
            log.exception("ecosystem_delete uid=%d eco=%d", uid, eco_id)
            return _owner_reason.response(exc)

    async def ecosystem_overlaps(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services import ecosystem_brain as _eb
            eco_id = request.match_info.get("eco_id")
            if eco_id:
                # Проверка владения: eco_id из пути нельзя доверять — иначе
                # любой юзер прочитает каналы и overlap чужой экосистемы.
                owns = await pool.fetchval(
                    "SELECT 1 FROM ecosystems WHERE id=$1 AND owner_id=$2",
                    int(eco_id),
                    uid,
                )
                if not owns:
                    return _err("Не найдено", 404)
                # Реальное членство каналов — ecosystem_members (object_type='channel').
                # Прежде читалось из ecosystem_channels — мёртвой таблицы, куда никто
                # не пишет → ch_ids всегда пуст → overlap всегда {} (фича 4A мертва).
                ch_rows = await pool.fetch(
                    "SELECT object_id AS channel_id FROM ecosystem_members "
                    "WHERE ecosystem_id=$1 AND object_type='channel'", int(eco_id)
                )
                ch_ids = [r["channel_id"] for r in ch_rows]
                if ch_ids:
                    overlaps = await _eb.analyze_audience_overlap(pool, ch_ids)
                    # Пары приходят номерами каналов. Номер владельцу ничего не
                    # говорит — подставляем названия (выборка по владельцу,
                    # чужой канал имени не получит).
                    names = {}
                    for r in await _safe_fetch(
                            pool,
                            "SELECT channel_id, COALESCE(NULLIF(title,''), "
                            "       NULLIF('@' || username,'@'), '') AS n "
                            "FROM managed_channels "
                            "WHERE owner_id=$1 AND channel_id = ANY($2::bigint[])",
                            uid, ch_ids):
                        names[int(r["channel_id"])] = str(r["n"] or "")
                    for pr in overlaps.get("pairs") or []:
                        a, b = int(pr["channel_a"]), int(pr["channel_b"])
                        pr["name_a"] = names.get(a) or f"Канал #{a}"
                        pr["name_b"] = names.get(b) or f"Канал #{b}"
                    overlaps["channels"] = len(ch_ids)
                    return _json_resp(overlaps)
                # Каналов в экосистеме нет — считать пересечения не на чем.
                return _json_resp({"pairs": [], "channels": len(ch_ids),
                                   "total_subscribers": 0, "unique_subscribers": 0})
            return _json_resp({"pairs": [], "channels": 0,
                               "total_subscribers": 0, "unique_subscribers": 0})
        except Exception as exc:
            log.exception("ecosystem_overlaps")
            return _owner_reason.response(exc)

    async def network_project_overview(request: web.Request) -> web.Response:
        from services import network_builder as nb

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        if not nb.project_pilot_enabled(uid):
            return _json_resp({"enabled": False})
        # Лимит — через общий помощник (храповик честности видит только его):
        # ответ и так несёт total, так что молчаливого обрыва нет.
        limit = _list_limit(request, 5, 20)
        try:
            projects = await nb.project_overview(pool, uid, limit=limit)
        except (asyncpg.PostgresError, TimeoutError) as exc:
            log.exception("network_project_overview uid=%s", uid)
            return _owner_reason.response(exc, fallback="Не удалось загрузить проекты")
        total = projects[0]["total"] if projects else 0
        for project in projects:
            project.pop("total")
        return _json_resp({"enabled": True, "projects": projects, "total": total, "issue_days": 7})

    async def networks_list(request: web.Request) -> web.Response:
        """Network Builder — список сеток владельца (форма экрана s-network-builder)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            # A database error must not be presented as an empty project catalog.
            rows = await pool.fetch(
                """SELECT ni.id, ni.name, COALESCE(ni.status,'active') AS status,
                     COALESCE(ni.description,'') AS description,
                     (SELECT COUNT(*) FROM network_nodes n WHERE n.instance_id=ni.id) AS node_count,
                     (SELECT COUNT(*) FROM network_edges e WHERE e.instance_id=ni.id) AS edge_count
                   FROM network_instances ni WHERE ni.owner_id=$1 ORDER BY ni.created_at DESC, ni.id DESC""",
                uid)
            return _json_resp({"networks": [dict(r) for r in (rows or [])],
                               "resource_menu": True})
        except Exception as exc:
            log.exception("networks_list uid=%s", uid)
            return _owner_reason.response(exc)

    async def network_create_plural(request: web.Request) -> web.Response:
        """Создать сетку. body: {name, template?, description?}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        if not isinstance(body, dict):
            return _err("Не удалось разобрать запрос", 400)
        name = validate_string(body.get("name"), max_len=100)
        if not name:
            return _err("Укажите название сети", 400)
        from services import network_builder as _nb
        template = (validate_string(body.get("template"), max_len=40,
                                    required=False) or "").strip().lower()
        topology = _nb.topology_template(template)
        if template and topology is None:
            return _err("Неизвестный шаблон сети", 400)
        description = validate_string(body.get("description"), max_len=1000,
                                      required=False) or ""
        insert = ("INSERT INTO network_instances(owner_id, name, status, description) "
                  "VALUES($1,$2,'active',$3) RETURNING id")
        try:
            if topology is None:
                nid = await pool.fetchval(insert, uid, name, description)
                data = {"nodes": 0, "edges": 0}
            else:
                async with pool.acquire() as conn:
                    async with conn.transaction():
                        nid = await conn.fetchval(insert, uid, name, description)
                        data = await _nb.apply_template(conn, nid, topology)
        except Exception as exc:
            log.exception("network_create uid=%s template=%s", uid, template)
            return _owner_reason.response(exc, fallback="Не удалось создать сеть. Повторите позже.")
        return _json_resp({"ok": True, "id": nid, **data})

    async def network_detail_plural(request: web.Request) -> web.Response:
        """Детали сети: узлы/рёбра в форме, которую рисует граф (from_id/to_id/labels)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        nid = validate_integer(request.match_info.get("net_id"), min_val=1, max_val=2**31-1)
        if nid is None:
            return _err("Неверный идентификатор", 400)
        from services import network_builder as nb

        try:
            data = await nb.project_detail(pool, uid, nid)
        except Exception:
            log.exception("network_detail uid=%s id=%s", uid, nid)
            return _err("Не удалось загрузить сеть. Повторите позже.", 503)
        if data is None:
            return _err("Сеть не найдена", 404)
        response = _json_resp({**data, "project_pilot": nb.project_pilot_enabled(uid)})
        response.headers["Cache-Control"] = "private, no-store"
        return response

    async def network_reconcile_candidates(request: web.Request) -> web.Response:
        from services import network_builder as nb

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        project = validate_integer(request.match_info["net_id"], min_val=1)
        node = validate_integer(request.query.get("node_id"), min_val=1)
        if not project or not node:
            return _err("Укажите узел схемы", 400)
        search = str(request.query.get("q") or "").strip()[:100]
        result = await nb.network_creation_candidates(pool, uid, project, node, search)
        if result is None:
            return _err("Узел не ожидает сверки", 404)
        response = _json_resp(result)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    async def network_reconcile_creation(request: web.Request) -> web.Response:
        from services import network_builder as nb

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except (ValueError, web.HTTPBadRequest):
            body = None
        if not isinstance(body, dict):
            return _err("Укажите узел схемы и ID ресурса", 400)
        project = validate_integer(request.match_info["net_id"], min_val=1)
        node = validate_integer(body.get("node_id"), min_val=1)
        resource = validate_integer(str(body.get("resource_id")), min_val=1, max_val=2**63-1)
        if not project or not node or not resource:
            return _err("Укажите узел схемы и точный ID ресурса", 400)
        try:
            result = await nb.reconcile_network_creation(pool, uid, project, node, resource)
        except (asyncpg.LockNotAvailableError, asyncpg.DeadlockDetectedError):
            return _err("Схема сейчас изменяется. Повторите позже.", 409)
        return _json_resp(result) if result["ok"] else _err(result["error"], result["status"])

    async def network_deploy_plan(request: web.Request) -> web.Response:
        return await _network_deployment(request, preview=True)

    async def network_deploy(request: web.Request) -> web.Response:
        return await _network_deployment(request, preview=False)

    async def network_deploy_receipt(request: web.Request) -> web.Response:
        """Recover the exact accepted operation, without the ability to launch."""
        from services import channel_change_approval as approval, network_builder as nb, op_status

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        if not nb.project_pilot_enabled(uid):
            return _err("Доступ к пилоту отозван", 403)
        nid = validate_integer(request.match_info["net_id"], min_val=1)
        try:
            body = await request.json()
        except (ValueError, web.HTTPBadRequest):
            return _err("Неверные параметры проверки запуска", 400)
        if nid is None or not isinstance(body, dict):
            return _err("Неверные параметры проверки запуска", 400)
        account_id = None
        if set(body) == {"digest"}:
            # Same owner's read-only receipt after Mini App is reopened. The
            # client never stores the signed approval that can submit a job.
            digest = body["digest"]
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                return _err("Неверный номер квитанции", 400)
        else:
            account_id = validate_integer(str(body.get("account_id")), min_val=1)
            token = body.get("approval")
            if account_id is None or not isinstance(token, str) or not token or len(token) > 1024:
                return _err("Нужно подтверждение запуска", 400)
            try:
                # Topology may have changed because the operation already ran.
                digest = approval.verify_deployment(token, uid, {"instance_id": nid, "account_id": account_id})
            except approval.ApprovalError as exc:
                return _err(str(exc), 409)
        try:
            receipt = await pool.fetchrow(
                """SELECT q.id, q.status
                   FROM network_instances n JOIN operation_queue q ON q.owner_id=n.owner_id
                   WHERE n.id=$2 AND n.owner_id=$1 AND q.op_type='deploy_network'
                     AND q.created_at >= now() - interval '1 hour'
                     AND q.params->>'instance_id'=$3 AND ($4::text IS NULL OR q.params->>'account_id'=$4)
                     AND q.params->>'approval_digest'=$5
                   ORDER BY q.created_at DESC LIMIT 1""",
                uid, nid, str(nid), str(account_id) if account_id is not None else None, digest,
            )
        except Exception as exc:
            log.exception("network_deploy_receipt uid=%s project=%s", uid, nid)
            return _owner_reason.response(exc)
        if not receipt:
            # The original POST could still be running. A miss is not rejection.
            return _err("Пока не удалось подтвердить запуск", 404)
        return _json_resp({"operation_id": str(receipt["id"]), "in_flight": receipt["status"] in op_status.IN_FLIGHT})

    async def _network_deployment(request: web.Request, *, preview: bool) -> web.Response:
        from services import channel_change_approval as approval, network_builder as nb, operation_bus

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        nid = validate_integer(request.match_info["net_id"], min_val=1)
        if nid is None:
            return _err("Неверный идентификатор", 400)
        detail = await nb.get_instance_detail(pool, uid, nid)
        if not detail:
            return _err("Сеть не найдена", 404)
        nodes = [{"id": n["id"], "type": n["node_type"], "label": n["label"],
                  "object_id": n["ref_id"], "status": n.get("status")} for n in detail["nodes"]]
        edges = [{"from_id": e["source_node_id"], "to_id": e["target_node_id"],
                  "type": e["edge_type"]} for e in detail["edges"]]
        plan = nb.plan_deployment(nodes, edges)
        pilot = nb.project_pilot_enabled(uid)
        not_ready = "Сетка не готова: откройте предпросмотр и проверьте отмеченные узлы и связи"
        if not preview and not pilot and not plan["ready"]:
            return _err(not_ready, 400)
        params = {"instance_id": nid}
        if pilot:
            if preview:
                raw_account, token = request.query.get("account_id"), None
            else:
                try:
                    body = await request.json()
                except (ValueError, web.HTTPBadRequest):
                    return _err("Неверные параметры развёртывания", 400)
                if not isinstance(body, dict):
                    return _err("Неверные параметры развёртывания", 400)
                raw_account, token = body.get("account_id"), body.get("approval")
            plan["requires_account"] = True
            if preview and raw_account is None:
                return _json_resp(plan)
            account_id = validate_integer(str(raw_account), min_val=1)
            if account_id is None:
                return _err("Выберите аккаунт для развёртывания", 400)
            executor = await nb.deployment_account(pool, uid, account_id)
            if not executor:
                return _err("Аккаунт не найден или отключён", 404)
            params.update(account_id=account_id, topology_digest=nb.deployment_topology_digest(detail))
            if preview:
                if plan["ready"]:
                    try:
                        plan["approval"] = approval.issue_deployment(uid, params)
                    except approval.ApprovalError:
                        log.error("Не настроено подтверждение развёртывания uid=%s project=%s", uid, nid)
                        return _err("Сервис подтверждения временно недоступен", 500)
                return _json_resp({**plan, "executor": dict(executor)})
            if not isinstance(token, str) or not token or len(token) > 1024:
                return _err("Подтвердите предпросмотр развёртывания", 400)
            try:
                params["approval_digest"] = approval.verify_deployment(token, uid, params)
            except approval.ApprovalError as exc:
                return _err(str(exc), 409)
            if not plan["ready"]:
                # Потерянный HTTP-ответ о постановке не меняет уже принятую
                # операцию. Повтор подтверждения может только найти её, не
                # запускать заново и не обходить блокировку сверки.
                prior = await pool.fetchval(
                    """SELECT id FROM operation_queue WHERE owner_id=$1
                          AND op_type='deploy_network' AND params->>'instance_id'=$2
                          AND params->>'approval_digest'=$3 ORDER BY id DESC LIMIT 1""",
                    uid, str(nid), params["approval_digest"],
                )
                if prior:
                    return _json_resp({"ok": True, "op_id": prior, "operation_id": str(prior), "replay": True})
                return _err(not_ready, 400)
        elif preview:
            return _json_resp(plan)
        else:
            # Согласие пилота теряет силу после отзыва доступа к нему.
            # Тело читаем всегда: can_read_body=False при живом теле пропускал
            # этот отказ и уводил в очередь с отозванным доступом.
            try:
                body = await request.json()
            except Exception:
                body = None
            if isinstance(body, dict) and ("approval" in body or "account_id" in body):
                return _err("Доступ к пилоту отозван", 403)
        try:
            op_id = await operation_bus.submit(
                pool, uid, "deploy_network", params,
                total_items=len(plan["steps"]),
                label=f"Развернуть связку #{nid}: +{plan['create']} объектов")
            return _json_resp({"ok": True, "op_id": op_id, "operation_id": str(op_id),
                               "create": plan["create"], "wire": plan["wire"]})
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("network_deploy uid=%s", uid)
            return _owner_reason.response(exc)

    async def crosspost_links_list(request: web.Request) -> web.Response:
        """Правила кросспостинга владельца (связки 2c)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 100, 500)
        offset = _list_offset(request)
        rows = await _safe_fetch(pool,
            "SELECT id, source_channel_id, target_channel_id, enabled, "
            "forwarded_total, last_run_at FROM crosspost_links "
            "WHERE owner_id=$1 ORDER BY created_at DESC, id DESC "
            "LIMIT $2 OFFSET $3", uid, limit, offset)
        total = await _safe_count(
            pool, "SELECT COUNT(*) FROM crosspost_links WHERE owner_id=$1", uid)
        out = [dict(r) for r in (rows or [])]
        # Подмешать названия каналов, если есть в managed_channels.
        titles = {}
        trows = await _safe_fetch(pool,
            "SELECT channel_id, title, username FROM managed_channels WHERE owner_id=$1", uid)
        for t in (trows or []):
            titles[int(t["channel_id"])] = t["title"] or (("@" + t["username"]) if t["username"] else str(t["channel_id"]))
        for d in out:
            d["source_title"] = titles.get(int(d["source_channel_id"]), str(d["source_channel_id"]))
            d["target_title"] = titles.get(int(d["target_channel_id"]), str(d["target_channel_id"]))
        return _json_resp({"links": out, "total": total,
                           "page": _page_meta(offset, limit, len(out), total)})

    async def crosspost_run(request: web.Request) -> web.Response:
        """Прогнать кросспостинг: op crosspost_run через шину (под губернатором)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        n = await _safe_count(pool,
            "SELECT COUNT(*) FROM crosspost_links WHERE owner_id=$1 AND enabled", uid)
        if not n:
            return _err("Нет активных правил кросспостинга", 400)
        p = {}
        if str(body.get("link_id") or "").isdigit():
            p["link_id"] = int(body["link_id"])
        # Масштаб — по тому, что реально пройдёт: иначе «1 из 12» или «50 из 80».
        _total = 1 if "link_id" in p else min(int(n), 50)
        try:
            from services import operation_bus
            op_id = await operation_bus.submit(pool, uid, "crosspost_run", p,
                                               total_items=_total, label="Кросспостинг: прогон")
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("crosspost_run uid=%s", uid)
            return _owner_reason.response(exc)

    async def network_catalog(request: web.Request) -> web.Response:
        from services import network_builder as nb

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        if not nb.project_pilot_enabled(uid):
            return _err("Недоступно", 403)
        nid = validate_integer(request.match_info["net_id"], min_val=1)
        kind = request.query.get("type", "")
        search = (request.query.get("q") or "").strip()
        if nid is None or kind not in nb.PROJECT_RESOURCES or len(search) > 100:
            return _err("Неверные параметры каталога", 400)
        offset = _list_offset(request)
        limit = _list_limit(request, 30, 50)
        unlinked = request.query.get("unlinked") == "1"
        try:
            result = await nb.project_catalog(pool, uid, nid, kind, search, offset, limit, unlinked)
        except Exception:
            log.exception("network_catalog owner=%s project=%s", uid, nid)
            return _err("Каталог временно недоступен", 503)
        if result is None:
            return _err("Сеть не найдена", 404)
        items, total = result
        page = _page_meta(offset, limit, len(items), total)
        return _json_resp({"items": items, "has_more": page["has_more"], "page": page})

    async def network_add_node(request: web.Request) -> web.Response:
        from services import network_builder as nb

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        nid = validate_integer(request.match_info["net_id"], min_val=1)
        if nid is None or not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        typ = body.get("type")
        label = body.get("label", "")
        raw = body.get("object_id")
        if typ == "chat":
            typ = "group"
        if not isinstance(typ, str) or typ not in nb.PROJECT_RESOURCES:
            return _err("Неизвестный тип ресурса", 400)
        if not isinstance(label, str) or len(label) > 200:
            return _err("Метка должна содержать до 200 символов", 400)
        ref = None
        if raw is not None and raw != "":
            if type(raw) not in (int, str) or (ref := tg_id(raw, positive=typ in ("bot", "account"))) is None:
                return _err("Неверный ID объекта", 400)
        res = await nb.add_project_node(pool, nid, typ, label.strip(), ref_id=ref, owner_id=uid)
        return _json_resp(res) if res["ok"] else _err(res["error"], res["status"])

    async def network_delete_node(request: web.Request) -> web.Response:
        from services import network_builder as nb

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        node_id = validate_integer(request.match_info["node_id"], min_val=1)
        if node_id is None:
            return _err("Неверный идентификатор", 400)
        try:
            res = await nb.detach_node(pool, uid, node_id)
        except (asyncpg.LockNotAvailableError, asyncpg.DeadlockDetectedError):
            return _err("Проект сейчас изменяется. Повторите позже.", 409)
        return _json_resp(res) if res["ok"] else _err(res["error"], res["status"])

    async def network_add_edge(request: web.Request) -> web.Response:
        from services import network_builder as nb

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        nid = validate_integer(request.match_info["net_id"], min_val=1)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        frm = validate_integer(str(body.get("from_id")), min_val=1)
        to = validate_integer(str(body.get("to_id")), min_val=1)
        typ = body.get("type", "forward")
        if not nid or not frm or not to or frm == to or typ not in ("forward", "crosspost", "mention", "referral", "admin", "attach", "link"):
            return _err("Укажите два разных узла и тип связи", 400)
        res = await nb.add_project_edge(pool, nid, frm, to, typ, owner_id=uid)
        return _json_resp(res) if res["ok"] else _err(res["error"], res["status"])

    async def network_delete_edge(request: web.Request) -> web.Response:
        from services import network_builder as nb

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        edge_id = validate_integer(request.match_info["edge_id"], min_val=1)
        if edge_id is None:
            return _err("Неверный идентификатор", 400)
        deleted = await nb.delete_project_edge(pool, uid, edge_id)
        return _json_resp({"ok": True}) if deleted else _err("Связь не найдена", 404)

    async def network_templates(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services.network_builder import get_templates
            templates = await get_templates(pool, uid)
            return _json_resp({'templates': templates})
        except Exception as exc:
            log.exception("network_templates")
            return _owner_reason.response(exc)

    async def network_template_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            data = await request.json()
            from services.network_builder import create_template
            result = await create_template(pool, uid, data.get('name', ''),
                                           data.get('description', ''),
                                           data.get('template_type', 'channel_group'),
                                           data.get('nodes'), data.get('edges'))
            return _json_resp(result)
        except Exception as exc:
            # Пустое или битое тело — ошибка запроса, а не поломка сервера:
            # совет «повторите» на мусоре неверен, а трассировка в журнале
            # прячет настоящие пятисотки.
            _bad = bad_body_response(request, exc)
            if _bad is not None:
                return _bad
            log.exception("network_template_create")
            return _owner_reason.response(exc)

    async def network_template_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        # Опечатка в адресе — 400, а не «поломка сервера» под общим except.
        try:
            template_id = int(request.match_info['template_id'])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            from services.network_builder import delete_template
            result = await delete_template(pool, uid, template_id)
            return _json_resp(result)
        except Exception as exc:
            log.exception("network_template_delete")
            return _owner_reason.response(exc)

    async def network_instances(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services.network_builder import get_instances
            instances = await get_instances(pool, uid)
            return _json_resp({'instances': instances})
        except Exception as exc:
            log.exception("network_instances")
            return _owner_reason.response(exc)

    async def network_instance_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            data = await request.json()
            from services.network_builder import create_instance
            result = await create_instance(pool, uid, data.get('template_id', 0),
                                           data.get('name', ''))
            return _json_resp(result)
        except Exception as exc:
            # Пустое или битое тело — ошибка запроса, а не поломка сервера:
            # совет «повторите» на мусоре неверен, а трассировка в журнале
            # прячет настоящие пятисотки.
            _bad = bad_body_response(request, exc)
            if _bad is not None:
                return _bad
            log.exception("network_instance_create")
            return _owner_reason.response(exc)

    async def network_instance_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            instance_id = int(request.match_info['instance_id'])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор проекта", 400)
        try:
            from services.network_builder import get_instance_detail
            detail = await get_instance_detail(pool, uid, instance_id)
            if not detail:
                return _err("Не найдено", 404)
            return _json_resp(detail)
        except Exception as exc:
            log.exception("network_instance_detail")
            return _owner_reason.response(exc)

    async def network_stats(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services.network_builder import get_network_stats
            stats = await get_network_stats(pool, uid)
            return _json_resp(stats)
        except Exception as exc:
            log.exception("network_stats")
            return _owner_reason.response(exc)


    # ── ДНК экосистемы: снять слепок, применить, клонировать ────────────────
    # Эти три умения существовали ТОЛЬКО в боте (bot/handlers/ecosystems.py),
    # а движок (`ecosystem_brain`) один и тот же. В мини-аппе экосистему можно
    # было создать, переименовать, наполнить и удалить — но не снять с удачной
    # слепок и не раскатать его на остальные, то есть ровно то, ради чего ДНК
    # и заведена. Владелец не понимает английского и работает в мини-аппе;
    # умение, доступное только в боте, для него почти не существует.

    async def ecosystem_dna_list(request: web.Request) -> web.Response:
        """Слепки ДНК владельца (и публичные) — страницей с честным итогом."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 50, 300)
        offset = _list_offset(request)
        rows = await _safe_fetch(
            pool,
            """SELECT id, name, dna_type, is_public, created_at, owner_id
                 FROM ecosystem_dna
                WHERE owner_id=$1 OR is_public=TRUE
                ORDER BY created_at DESC, id DESC
                LIMIT $2 OFFSET $3""", uid, limit, offset)
        total = await _safe_count(
            pool,
            "SELECT COUNT(*) FROM ecosystem_dna WHERE owner_id=$1 OR is_public=TRUE",
            uid)
        out = []
        for r in (rows or []):
            d = dict(r)
            d["mine"] = (int(d.pop("owner_id") or 0) == int(uid))
            d["type_ru"] = _DNA_TYPE_RU.get(str(d.get("dna_type") or ""), "Свой слепок")
            out.append(d)
        return _json_resp({"items": out, "total": total,
                           "page": _page_meta(offset, limit, len(out), total)})

    async def ecosystem_dna_capture(request: web.Request) -> web.Response:
        """Снять слепок с экосистемы: {name, dna_type}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        try:
            body = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        name = (validate_string(body.get("name"), max_len=64) or "").strip()
        if not name:
            return _err("Назовите слепок — по имени его потом и выбирают", 400)
        dna_type = (validate_string(body.get("dna_type"), max_len=32) or "custom").strip()
        if dna_type not in _DNA_TYPE_RU:
            return _err("Неизвестный тип слепка", 400)
        from services import ecosystem_brain
        try:
            dna_id = await ecosystem_brain.capture_dna_from_ecosystem(
                pool, eco_id, uid, name, dna_type)
        except ValueError:
            # Движок так сообщает «не ваша или нет такой»: это 404, а не 500.
            return _err("Экосистема не найдена", 404)
        except Exception as exc:
            log.exception("ecosystem_dna_capture uid=%s eco=%s", uid, eco_id)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "dna_id": int(dna_id),
                           "message": f"Слепок «{name}» снят"})

    async def ecosystem_dna_apply(request: web.Request) -> web.Response:
        """Применить слепок к экосистеме: {dna_id}. Отвечает, что изменилось."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        try:
            body = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        try:
            dna_id = validate_integer(body.get("dna_id"), min_val=1, max_val=2 ** 31 - 1)
        except (TypeError, ValueError):
            dna_id = None
        if not dna_id:
            return _err("Выберите слепок", 400)
        own = await _safe_fetchrow(
            pool, "SELECT id FROM ecosystems WHERE id=$1 AND owner_id=$2", eco_id, uid)
        if not own:
            return _err("Экосистема не найдена", 404)
        from services import ecosystem_brain
        try:
            changes = await ecosystem_brain.apply_dna_to_ecosystem(
                pool, int(dna_id), eco_id, uid)
        except ValueError:
            return _err("Слепок не найден", 404)
        except Exception as exc:
            log.exception("ecosystem_dna_apply uid=%s eco=%s dna=%s", uid, eco_id, dna_id)
            return _owner_reason.response(exc)
        # Подписи полей — по-русски и НА СЕРВЕРЕ: экран печатал бы имена
        # столбцов (ecosystem_type, region), как это уже было с историей правок.
        # `dna_id` движок возвращает служебно — это не изменённое поле, и в
        # списке «что изменилось» он выглядел бы как поле с английским именем.
        # Поле без русской подписи тоже не печатаем именем столбца: владелец
        # не читает английского, так уже было с историей правок контакта.
        changed = [{"field": k, "label": _DNA_FIELD_RU.get(k) or "Настройки",
                    "value": str(v)}
                   for k, v in (changes or {}).items() if k != "dna_id"]
        return _json_resp({
            "ok": True, "changed": changed, "changed_count": len(changed),
            "message": ("Слепок применён: " + ", ".join(c["label"] for c in changed)
                        if changed else
                        "Слепок применён, но менять было нечего — "
                        "настройки уже совпадали")})

    async def ecosystem_clone(request: web.Request) -> web.Response:
        """Клонировать экосистему вместе с составом: {name}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            eco_id = int(request.match_info["eco_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор экосистемы", 400)
        try:
            body = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        name = (validate_string(body.get("name"), max_len=64) or "").strip()
        if not name:
            return _err("Назовите копию", 400)
        from services import ecosystem_brain
        try:
            new_id = await ecosystem_brain.clone_ecosystem(pool, eco_id, uid, name)
        except ValueError:
            return _err("Экосистема не найдена", 404)
        except Exception as exc:
            log.exception("ecosystem_clone uid=%s eco=%s", uid, eco_id)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "eco_id": int(new_id),
                           "message": f"Копия «{name}» создана"})

    async def ecosystem_dna_delete(request: web.Request) -> web.Response:
        """Удалить свой слепок. Публичный чужой не удаляется — он не ваш."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            dna_id = int(request.match_info["dna_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор слепка", 400)
        own = await _safe_fetchrow(
            pool, "SELECT id FROM ecosystem_dna WHERE id=$1 AND owner_id=$2", dna_id, uid)
        if not own:
            return _err("Слепок не найден", 404)
        from services import ecosystem_brain
        await ecosystem_brain.delete_dna(pool, dna_id, uid)
        return _json_resp({"ok": True})


    app.router.add_get("/api/miniapp/network", network_overview)
    # ── Заглушка оповещений по экосистемам ──────────────────────────────────
    #
    # Ecosystem Copilot сам находит деградацию, перегрузку и нехватку ресурсов
    # и пишет владельцу в Telegram. Отложить этот поток можно было ТОЛЬКО
    # кнопкой в боте: в мини-аппе, где экосистемы и живут, выключателя не было.
    # Владелец, разбирающий экосистему на экране, получал её же оповещения в
    # то же время и глушить их уходил в другое приложение.

    _ECO_SNOOZE_HOURS = (1.0, 8.0, 24.0, 72.0)

    async def ecosystem_snooze_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import ecosystem_copilot as _ec
        try:
            exp = await _ec.snooze_until(pool, uid)
        except Exception as exc:
            log.exception("ecosystem_snooze_get uid=%s", uid)
            return _owner_reason.response(exc, fallback="Не удалось прочитать настройку оповещений")
        import datetime as _dt
        return _json_resp({
            "snoozed": bool(exp),
            "until": (_dt.datetime.fromtimestamp(
                exp, _dt.timezone.utc).isoformat() if exp else None),
            "options": [{"hours": h, "label": _snooze_label(h)}
                        for h in _ECO_SNOOZE_HOURS],
        })

    def _snooze_label(h: float) -> str:
        n = int(h)
        if n % 24 == 0 and n >= 24:
            d = n // 24
            return f"{d} " + ("день" if d == 1 else "дня" if d < 5 else "дней")
        return f"{n} " + ("час" if n == 1 else "часа" if n < 5 else "часов")

    async def ecosystem_snooze_set(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        raw = (body or {}).get("hours")
        try:
            hours = float(raw)
        except (TypeError, ValueError):
            return _err("Укажите, на сколько отложить", 400)
        # Ноль — это «присылать снова», а не «отложить на ноль часов»: без
        # отдельной ветки снятие заглушки выглядело бы как её установка.
        from services import ecosystem_copilot as _ec
        try:
            if hours <= 0:
                await _ec.clear_snooze_db(pool, uid)
                return _json_resp({"ok": True, "snoozed": False,
                                   "message": "Оповещения по экосистемам снова приходят"})
            if hours not in _ECO_SNOOZE_HOURS:
                return _err("Такого срока нет", 400)
            await _ec.snooze_ecosystem_alerts_db(pool, uid, hours)
        except Exception as exc:
            log.exception("ecosystem_snooze_set uid=%s", uid)
            return _owner_reason.response(exc, fallback="Не удалось изменить настройку оповещений")
        return _json_resp({
            "ok": True, "snoozed": True,
            "message": f"Оповещения по экосистемам отложены на {_snooze_label(hours)}",
        })

    # Регистрация ДО `/ecosystem/{eco_id}`: иначе слово «alerts_snooze»
    # уехало бы в неё как идентификатор экосистемы и экран получил бы
    # «Неверный идентификатор» вместо настройки.
    app.router.add_get("/api/miniapp/ecosystem/alerts_snooze", ecosystem_snooze_get)
    app.router.add_post("/api/miniapp/ecosystem/alerts_snooze", ecosystem_snooze_set)
    app.router.add_get("/api/miniapp/ecosystems", ecosystems_list)
    app.router.add_get("/api/miniapp/ecosystem/{eco_id}", ecosystem_detail)
    app.router.add_post("/api/miniapp/ecosystem/{eco_id}/auto_discover", ecosystem_auto_discover)
    app.router.add_post("/api/miniapp/ecosystem/{eco_id}/resync", ecosystem_resync)
    app.router.add_post("/api/miniapp/ecosystem/{eco_id}/auto_manage", ecosystem_auto_manage)
    app.router.add_post("/api/miniapp/ecosystem/{eco_id}/member/drop", ecosystem_member_drop)
    app.router.add_get("/api/miniapp/ecosystem/{eco_id}/drift", ecosystem_drift)
    app.router.add_post("/api/miniapp/ecosystem", ecosystem_create)
    app.router.add_post("/api/miniapp/ecosystem/{eco_id}/archive", ecosystem_archive)
    app.router.add_delete("/api/miniapp/ecosystem/{eco_id}", ecosystem_delete)
    app.router.add_put("/api/miniapp/ecosystem/{eco_id}", ecosystem_update)
    app.router.add_get("/api/miniapp/ecosystem_dna", ecosystem_dna_list)
    app.router.add_delete("/api/miniapp/ecosystem_dna/{dna_id}", ecosystem_dna_delete)
    app.router.add_post("/api/miniapp/ecosystem/{eco_id}/dna/capture", ecosystem_dna_capture)
    app.router.add_post("/api/miniapp/ecosystem/{eco_id}/dna/apply", ecosystem_dna_apply)
    app.router.add_post("/api/miniapp/ecosystem/{eco_id}/clone", ecosystem_clone)
    app.router.add_get("/api/miniapp/networks", networks_list)
    app.router.add_post("/api/miniapp/networks", network_create_plural)
    app.router.add_delete("/api/miniapp/networks/nodes/{node_id}", network_delete_node)
    app.router.add_delete("/api/miniapp/networks/edges/{edge_id}", network_delete_edge)
    app.router.add_get("/api/miniapp/networks/project_overview", network_project_overview)
    app.router.add_get("/api/miniapp/networks/{net_id}", network_detail_plural)
    app.router.add_get("/api/miniapp/networks/{net_id}/catalog", network_catalog)
    app.router.add_get("/api/miniapp/networks/{net_id}/deploy_plan", network_deploy_plan)
    app.router.add_post("/api/miniapp/networks/{net_id}/deploy", network_deploy)
    app.router.add_post("/api/miniapp/networks/{net_id}/deploy_receipt", network_deploy_receipt)
    app.router.add_get("/api/miniapp/networks/{net_id}/reconcile_creation", network_reconcile_candidates)
    app.router.add_post("/api/miniapp/networks/{net_id}/reconcile_creation", network_reconcile_creation)
    app.router.add_get("/api/miniapp/crosspost/links", crosspost_links_list)
    app.router.add_post("/api/miniapp/crosspost/run", crosspost_run)
    app.router.add_post("/api/miniapp/networks/{net_id}/nodes", network_add_node)
    app.router.add_post("/api/miniapp/networks/{net_id}/edges", network_add_edge)
    app.router.add_get("/api/miniapp/ecosystem/{eco_id}/overlaps", ecosystem_overlaps)
    app.router.add_get("/api/miniapp/network/templates", network_templates)
    app.router.add_post("/api/miniapp/network/template", network_template_create)
    app.router.add_delete("/api/miniapp/network/template/{template_id}", network_template_delete)
    app.router.add_get("/api/miniapp/network/instances", network_instances)
    app.router.add_post("/api/miniapp/network/instance", network_instance_create)
    app.router.add_get("/api/miniapp/network/instance/{instance_id}", network_instance_detail)
    app.router.add_get("/api/miniapp/network/stats", network_stats)
