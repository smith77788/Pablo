"""Контент: сетка, нарратив, самопродвижение, клоны — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 30 маршрутов — контент-сетка
(`/content_mesh/*`: правила, цели, включение, удаление), нарративный движок,
самопродвижение, спинтакс, ДНК
аудитории и семантическая память.

Вместе с ручками уехали `_own_mesh` (скоуп владельца для правила сетки) и
`_self_promo_audience` — других потребителей у них нет. `_spintax_pack` и
`_dna_to_dict` остались на месте: они модульные и чистые, их импортируем.

Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.

«Клон и адаптация» (`/clone_adapt/*`) переехал в `services/mini_app_clone_adapt.py`.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты контентных экранов на приложении мини-аппа."""
    from services import operation_bus as _obus
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _dna_to_dict, _err, _get_uid, _json_resp, _list_limit,
        _list_offset, _page_meta, _safe_count, _safe_fetch, _safe_fetchrow,
        _spintax_pack, int_field, log,
    )
    from services.security import validate_integer, validate_string
    from services.mini_app_find import like_or_all

    # Отбор получателей самопиара. Условие слово в слово повторяет
    # op_worker._exec_self_promo_blast: число в подтверждении обязано совпадать
    # с тем, скольким людям сообщение реально уйдёт, иначе подтверждение врёт.
    # Расхождение стережёт tests/test_self_promo_names_the_scale.py.
    _SELF_PROMO_AUDIENCE_WHERE = (
        "FROM bot_users bu JOIN managed_bots mb ON mb.bot_id = bu.bot_id "
        "WHERE mb.added_by = $1 AND bu.is_active = TRUE AND mb.is_active = TRUE "
        "AND mb.token IS NOT NULL"
    )
    # Тот же потолок, что в LIMIT исполнителя: за один запуск больше не уйдёт.
    _SELF_PROMO_CAP = 1000

    async def content_mesh_toggle(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mesh_id = int(request.match_info["mesh_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор задачи сети", 400)
        try:
            mesh = await pool.fetchrow(
                "SELECT enabled FROM content_meshes WHERE id=$1 AND owner_id=$2", mesh_id, uid
            )
            if not mesh:
                return _err("Не найдено", 404)
            new_state = not mesh["enabled"]
            await pool.execute(
                "UPDATE content_meshes SET enabled=$1, updated_at=NOW() WHERE id=$2 AND owner_id=$3", new_state, mesh_id, uid
            )
            return _json_resp({"enabled": new_state})
        except Exception as exc:
            log.exception("content_mesh_toggle uid=%d mesh=%d", uid, mesh_id)
            return _owner_reason.response(exc)

    async def content_mesh_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        name = str(data.get("name", "")).strip()
        source_channel = str(data.get("source_channel", "")).strip() or None
        source_account_id = data.get("source_account_id")
        # int(data.get(...)) на пустом поле кидает ValueError НАРУЖУ: ответом
        # уходит не русская причина, а 500. int_field говорит, чего не хватает.
        try:
            delay_minutes = int_field(data.get("delay_minutes"),
                                      "Задержка между постами (минуты)", default=30)
        except ValueError as exc:
            return _err(str(exc), 400)
        append_text = str(data.get("append_text", "")).strip() or None
        if not name:
            return _err("Укажите название связки", 400)
        if delay_minutes < 1:
            delay_minutes = 1
        try:
            mid = await pool.fetchval(
                """INSERT INTO content_meshes
                   (owner_id, name, source_channel, source_account_id, delay_minutes, append_text)
                   VALUES ($1, $2, $3, $4, $5, $6) RETURNING id""",
                uid, name, source_channel,
                int(source_account_id) if source_account_id else None,
                delay_minutes, append_text,
            )
            return _json_resp({"id": mid, "ok": True})
        except Exception as exc:
            log.exception("content_mesh_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def _own_mesh(uid: int, mesh_id: int):
        return await _safe_fetchrow(pool,
            "SELECT * FROM content_meshes WHERE id=$1 AND owner_id=$2", mesh_id, uid)

    async def content_mesh_detail(request: web.Request) -> web.Response:
        """Сеть целиком: настройки, цели и очередь репостов.

        mesh_queue с самого начала хранит, что ушло, что ждёт и что упало с
        текстом ошибки. Экран показывал из этого одно число «В очереди», и
        почему репост не дошёл, узнать было негде.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mesh_id = int(request.match_info["mesh_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор сети", 400)
        mesh = await _own_mesh(uid, mesh_id)
        if not mesh:
            return _err("Сеть не найдена", 404)
        try:
            targets = await _safe_fetch(pool,
                "SELECT id, target_channel, enabled, added_at FROM mesh_targets "
                "WHERE mesh_id=$1 ORDER BY id", mesh_id)
            counts = await _safe_fetch(pool,
                "SELECT status, COUNT(*) AS cnt FROM mesh_queue WHERE mesh_id=$1 "
                "GROUP BY status", mesh_id)
            # Чипы над списком считают ВСЮ очередь («с ошибкой 48»), а список
            # приезжал последними тридцатью записями по времени — те сорок
            # восемь ошибок могли не попасть в него ни одной. Отсюда срез по
            # состоянию (чип стал нажимаемым) и настоящий итог среза.
            status = (request.query.get("status") or "").strip().lower()
            if status not in ("pending", "sent", "error"):
                status = ""
            limit = _list_limit(request, 30, 200)
            recent = await _safe_fetch(pool,
                """SELECT q.id, q.source_msg_id, q.status, q.scheduled_at, q.sent_at,
                          q.error_msg, t.target_channel
                     FROM mesh_queue q
                     LEFT JOIN mesh_targets t ON t.id = q.target_id
                    WHERE q.mesh_id=$1 AND ($3::text IS NULL OR q.status=$3)
                 ORDER BY COALESCE(q.sent_at, q.scheduled_at) DESC LIMIT $2""",
                mesh_id, limit, status or None)
            recent_total = await _safe_count(pool,
                "SELECT COUNT(*) FROM mesh_queue WHERE mesh_id=$1 "
                "AND ($2::text IS NULL OR status=$2)", mesh_id, status or None)
            m = dict(mesh)
            for key in ("created_at", "updated_at"):
                if m.get(key):
                    m[key] = m[key].isoformat()
            return _json_resp({
                "mesh": m,
                "targets": [dict(t) for t in (targets or [])],
                "queue": {r["status"]: int(r["cnt"]) for r in (counts or [])},
                "recent_total": int(recent_total or 0),
                "status": status,
                "limit": limit,
                "recent": [{
                    "id": r["id"], "source_msg_id": r["source_msg_id"],
                    "status": r["status"], "target_channel": r["target_channel"],
                    "error_msg": r["error_msg"],
                    "scheduled_at": r["scheduled_at"].isoformat() if r["scheduled_at"] else None,
                    "sent_at": r["sent_at"].isoformat() if r["sent_at"] else None,
                } for r in (recent or [])],
            })
        except Exception as exc:
            log.exception("content_mesh_detail uid=%d mesh=%d", uid, mesh_id)
            return _owner_reason.response(exc)

    async def content_mesh_update(request: web.Request) -> web.Response:
        """Поменять настройки сети. Раньше их нельзя было поправить вообще."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mesh_id = int(request.match_info["mesh_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор сети", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        name = validate_string(body.get("name"), max_len=120)
        if not name:
            return _err("Название сети обязательно", 400)
        delay = validate_integer(body.get("delay_minutes", 30), min_val=1, max_val=1440)
        if delay is None:
            return _err("Задержка репоста — от 1 до 1440 минут", 400)
        append_text = validate_string(body.get("append_text") or "", max_len=512,
                                      required=False) or None
        if not await _own_mesh(uid, mesh_id):
            return _err("Сеть не найдена", 404)
        try:
            await pool.execute(
                "UPDATE content_meshes SET name=$3, delay_minutes=$4, append_text=$5, "
                "updated_at=now() WHERE id=$1 AND owner_id=$2",
                mesh_id, uid, name, delay, append_text)
            return _json_resp({"ok": True, "name": name, "delay_minutes": delay})
        except Exception as exc:
            log.exception("content_mesh_update uid=%d mesh=%d", uid, mesh_id)
            return _owner_reason.response(exc)

    async def content_mesh_delete(request: web.Request) -> web.Response:
        """Удалить сеть. Её можно было только выключить — список копился."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mesh_id = int(request.match_info["mesh_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор сети", 400)
        try:
            gone = await _safe_fetchrow(pool,
                "DELETE FROM content_meshes WHERE id=$1 AND owner_id=$2 RETURNING id",
                mesh_id, uid)
            if not gone:
                return _err("Сеть не найдена", 404)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("content_mesh_delete uid=%d mesh=%d", uid, mesh_id)
            return _owner_reason.response(exc)

    async def content_mesh_target_toggle(request: web.Request) -> web.Response:
        """Приостановить одну цель, не трогая всю сеть."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            target_id = int(request.match_info["target_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор цели", 400)
        try:
            # Скоуп через владельца сети: по голому id цели можно было бы
            # выключить чужую.
            row = await _safe_fetchrow(pool,
                """SELECT mt.id, mt.enabled FROM mesh_targets mt
                     JOIN content_meshes cm ON cm.id = mt.mesh_id
                    WHERE mt.id=$1 AND cm.owner_id=$2""", target_id, uid)
            if not row:
                return _err("Цель не найдена", 404)
            new_val = not row["enabled"]
            await pool.execute("UPDATE mesh_targets SET enabled=$2 WHERE id=$1",
                               target_id, new_val)
            return _json_resp({"ok": True, "enabled": new_val})
        except Exception as exc:
            log.exception("content_mesh_target_toggle uid=%d target=%d", uid, target_id)
            return _owner_reason.response(exc)

    async def content_mesh_targets_list(request: web.Request) -> web.Response:
        """Список целевых каналов меша. Без целей меш ничего не репостит (runner
        читает mesh_targets) — в mini-app их раньше нельзя было задать вообще."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mesh_id = int(request.match_info["mesh_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор задачи сети", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM content_meshes WHERE id=$1 AND owner_id=$2", mesh_id, uid)
        if not owns:
            return _err("Меш не найден", 404)
        rows = await _safe_fetch(pool,
            "SELECT id, target_channel, enabled, added_at FROM mesh_targets WHERE mesh_id=$1 ORDER BY id", mesh_id)
        return _json_resp({"targets": [dict(r) for r in rows]})

    async def content_mesh_target_add(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mesh_id = int(request.match_info["mesh_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM content_meshes WHERE id=$1 AND owner_id=$2", mesh_id, uid)
        if not owns:
            return _err("Меш не найден", 404)
        target = (body.get("target_channel") or "").strip()
        if not target:
            return _err("Укажите канал-цель (@username или -100…)", 400)
        if len(target) > 128:
            return _err("Слишком длинный идентификатор", 400)
        cnt = await _safe_count(pool, "SELECT COUNT(*) FROM mesh_targets WHERE mesh_id=$1", mesh_id)
        if cnt >= 200:
            return _err("Достигнут лимит целей (200)", 400)
        try:
            # Идемпотентно: повтор включает существующую цель, а не плодит дубли.
            existing = await pool.fetchrow(
                "SELECT id FROM mesh_targets WHERE mesh_id=$1 AND target_channel=$2", mesh_id, target)
            if existing:
                await pool.execute("UPDATE mesh_targets SET enabled=TRUE WHERE id=$1", existing["id"])
                return _json_resp({"ok": True, "id": existing["id"], "reactivated": True})
            row = await pool.fetchrow(
                "INSERT INTO mesh_targets(mesh_id, target_channel) VALUES($1,$2) RETURNING id",
                mesh_id, target)
            return _json_resp({"ok": True, "id": row["id"]})
        except Exception as exc:
            log.exception("content_mesh_target_add mesh=%d uid=%d", mesh_id, uid)
            return _owner_reason.response(exc, fallback="Не удалось добавить цель")

    async def content_mesh_target_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            target_id = int(request.match_info["target_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор цели", 400)
        # Владение через JOIN на content_meshes.
        row = await _safe_fetchrow(pool,
            """SELECT mt.id FROM mesh_targets mt
               JOIN content_meshes cm ON cm.id=mt.mesh_id
               WHERE mt.id=$1 AND cm.owner_id=$2""", target_id, uid)
        if not row:
            return _err("Цель не найдена", 404)
        try:
            await pool.execute("DELETE FROM mesh_targets WHERE id=$1", target_id)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("content_mesh_target_delete target=%d uid=%d", target_id, uid)
            return _owner_reason.response(exc, fallback="Не удалось удалить цель")

    async def narrative_campaigns_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await pool.fetch(
                "SELECT id, topic, campaign_type, spread_hours, posts_total, posts_published, status, created_at "
                "FROM narrative_campaigns WHERE owner_id=$1 "
                "ORDER BY created_at DESC, id DESC LIMIT $2 OFFSET $3",
                uid, _list_limit(request, 30, 1000), _list_offset(request),
            )
            total = await _safe_count(pool,
                "SELECT COUNT(*) FROM narrative_campaigns WHERE owner_id=$1", uid)
            # Было — голый массив; плитка «N кампаний» считала показанное, а не всё.
            return _json_resp({"items": [dict(r) for r in rows], "total": total})
        except Exception as exc:
            log.exception("narrative_campaigns_list uid=%d", uid)
            return _owner_reason.response(exc)

    async def narrative_campaign_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            cid = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            campaign = await pool.fetchrow(
                "SELECT * FROM narrative_campaigns WHERE id=$1 AND owner_id=$2", cid, uid
            )
            if not campaign:
                return _err("Не найдено", 404)
            # Страницами: у кампании на три месяца постов больше пятидесяти,
            # и те, что дальше, не показывались и не считались — отменить или
            # поправить такой пост было нельзя.
            limit = _list_limit(request, 50, 200)
            offset = _list_offset(request)
            total = await _safe_count(
                pool, "SELECT COUNT(*) FROM narrative_posts WHERE campaign_id=$1", cid)
            posts = await pool.fetch(
                "SELECT channel_username, angle, status, scheduled_at, published_at "
                "FROM narrative_posts WHERE campaign_id=$1 "
                "ORDER BY scheduled_at, id LIMIT $2 OFFSET $3",
                cid, limit, offset,
            )
            return _json_resp({
                "campaign": dict(campaign),
                "posts": [dict(p) for p in posts],
                "page": _page_meta(offset, limit, len(posts), total),
            })
        except Exception as exc:
            log.exception("narrative_campaign_detail uid=%d cid=%d", uid, cid)
            return _owner_reason.response(exc)

    async def narrative_campaign_pause(request: web.Request) -> web.Response:
        """Пауза нарратив-кампании (движок умел, но UI/роут не выводили)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            cid = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            from services import narrative_engine
            ok = await narrative_engine.pause_campaign(pool, cid, uid)
            if not ok:
                return _err("Кампанию нельзя приостановить (не найдена/не активна)", 404)
            return _json_resp({"ok": True, "status": "paused"})
        except Exception as exc:
            log.exception("narrative_campaign_pause uid=%d cid=%d", uid, cid)
            return _owner_reason.response(exc)

    async def narrative_campaign_cancel(request: web.Request) -> web.Response:
        """Отменить кампанию и снять с очереди все неотправленные посты.

        Отмена была ТОЛЬКО в боте (`bot/handlers/narrative_hub.py`). В
        приложении кампанию можно было создать, приостановить и возобновить —
        но не завершить: единственным способом остановить её навсегда
        оставалась вечная пауза. Владелец работает в мини-аппе, значит
        умение, доступное лишь в боте, для него почти не существует.

        Действие НЕОБРАТИМО (статус 'cancelled' обратно не поднимается), и
        подтверждение берёт экран: ручка — последняя дверь, а не первая.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            cid = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            from services import narrative_engine
            ok = await narrative_engine.cancel_campaign(pool, cid, uid)
            if not ok:
                return _err("Кампанию нельзя отменить (не найдена или уже "
                            "завершена)", 404)
            return _json_resp({"ok": True, "status": "cancelled"})
        except Exception as exc:
            log.exception("narrative_campaign_cancel uid=%d cid=%d", uid, cid)
            return _owner_reason.response(exc, fallback="Не удалось остановить кампанию")

    async def narrative_campaign_resume(request: web.Request) -> web.Response:
        """Возобновить приостановленную нарратив-кампанию."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            cid = int(request.match_info["campaign_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор кампании", 400)
        try:
            from services import narrative_engine
            ok = await narrative_engine.resume_campaign(pool, cid, uid)
            if not ok:
                return _err("Кампанию нельзя возобновить (не найдена/не на паузе)", 404)
            return _json_resp({"ok": True, "status": "active"})
        except Exception as exc:
            log.exception("narrative_campaign_resume uid=%d cid=%d", uid, cid)
            return _owner_reason.response(exc)

    async def narrative_campaign_create(request: web.Request) -> web.Response:
        """Создаёт и сразу запускает кампанию (как мастер в боте) — а не пустой
        черновик: без выбранных каналов посты некому публиковать, и раньше
        кампания, созданная тут, навсегда оставалась 'draft' с 0 постов."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        topic = str(data.get("topic", "")).strip()
        core_message = str(data.get("core_message", "")).strip()
        campaign_type = data.get("campaign_type", "trend")
        try:
            spread_hours = int_field(data.get("spread_hours"),
                                     "Разброс по часам", default=4)
        except ValueError as exc:
            return _err(str(exc), 400)
        if not topic or not core_message:
            return _err("Укажите тему и главное сообщение", 400)
        from services.security import selection_ids
        channel_ids, _sel_err = selection_ids(data, "channel_ids", what="канал")
        if channel_ids is None:
            return _err(_sel_err if _sel_err and "Неверный" in _sel_err
                        else "Выберите хотя бы один канал", 400)
        if campaign_type not in ("trend", "launch", "awareness", "counter"):
            campaign_type = "trend"
        if spread_hours < 1:
            spread_hours = 1
        try:
            req_ids = [int(x) for x in channel_ids if str(x).lstrip("-").isdigit()]
        except (TypeError, ValueError):
            req_ids = []
        rows = await _safe_fetch(pool,
            "SELECT channel_id, acc_id, username, title FROM managed_channels "
            "WHERE owner_id=$1 AND channel_id = ANY($2::bigint[])", uid, req_ids)
        if not rows:
            return _err("Каналы не найдены", 404)

        from services.ai_providers import configured_providers
        from services import narrative_engine
        providers = configured_providers()
        ai_provider = providers[0] if providers else None
        if ai_provider is None:
            return _err("AI-провайдер не настроен — добавьте API-ключ в Настройках", 400)

        channel_usernames = [r["username"] or str(r["channel_id"]) for r in rows]
        channel_meta = [{"channel_id": r["channel_id"], "acc_id": r["acc_id"]} for r in rows]
        try:
            cid = await narrative_engine.create_campaign(
                pool=pool,
                owner_id=uid,
                topic=topic,
                core_message=core_message,
                channel_usernames=channel_usernames,
                channel_meta=channel_meta,
                spread_hours=spread_hours,
                campaign_type=campaign_type,
                ai_provider=ai_provider,
            )
            return _json_resp({"id": cid, "ok": True})
        except Exception as exc:
            log.exception("narrative_campaign_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def spintax_generate(request: web.Request) -> web.Response:
        """Обычный текст → spintax-шаблоны (через LLM) + пример раскрытия."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        script = str(data.get("script", "")).strip()
        if not script:
            return _err("Пришлите текст сценария", 400)
        if len(script) > 4000:
            return _err("Слишком длинный текст (лимит 4000 символов)", 400)

        from services import spintax_ai, spintax_service

        try:
            templates = await spintax_service.generate_spins(
                script,
                complete=spintax_ai.complete,
                count=spintax_service.DEFAULT_SPIN_COUNT,
            )
        except spintax_service.SpintaxServiceError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("spintax_generate uid=%d", uid)
            return _owner_reason.response(exc, fallback="Внутренняя ошибка генерации")
        return _json_resp({"variants": _spintax_pack(templates)})

    async def spintax_expand(request: web.Request) -> web.Response:
        """Быстрая перегенерация: раскрыть готовые шаблоны заново, без LLM."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        templates = data.get("templates") or []
        single = str(data.get("template", "")).strip()
        if single:
            templates = [single]
        templates = [str(t).strip() for t in templates if str(t).strip()]
        if not templates:
            return _err("Нет шаблонов для раскрытия", 400)

        from services import spintax_service

        for tpl in templates:
            if not spintax_service.is_valid_template(tpl):
                return _err("Некорректный spintax-шаблон", 400)
        # expand = «Ещё генерация» → показываем случайную комбинацию
        return _json_resp({"variants": _spintax_pack(templates, random_sample=True)})

    async def self_promo_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await pool.fetch(
                "SELECT id, style, title, content, cta_text, cta_url, add_referral, is_active, use_count, "
                "CASE WHEN owner_id=$1 THEN true ELSE false END AS is_mine "
                "FROM self_promo_templates WHERE owner_id=$1 OR owner_id IS NULL ORDER BY id",
                uid,
            )
            return _json_resp([dict(r) for r in rows])
        except Exception as exc:
            log.exception("self_promo_list uid=%d", uid)
            return _owner_reason.response(exc)

    async def self_promo_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        style = data.get("style", "direct")
        title = str(data.get("title", "")).strip()
        content = str(data.get("content", "")).strip()
        cta_text = str(data.get("cta_text", "")).strip() or None
        cta_url = str(data.get("cta_url", "")).strip() or None
        # Умолчание TRUE — как в схеме (`DEFAULT TRUE`) и как пишет бот.
        # Прежний `False` означал, что шаблон из мини-аппа записывался с
        # выключенным флагом, которого экран даже не спрашивал.
        add_referral = bool(data.get("add_referral", True))
        if not title or not content:
            return _err("Укажите заголовок и текст", 400)
        if style not in ("direct", "native"):
            style = "direct"
        if len(content) > 4096:
            return _err("Текст слишком длинный: максимум 4096 символов", 400)
        try:
            tid = await pool.fetchval(
                """INSERT INTO self_promo_templates
                   (owner_id, style, title, content, cta_text, cta_url, add_referral)
                   VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id""",
                uid, style, title, content, cta_text, cta_url, add_referral,
            )
            return _json_resp({"id": tid, "ok": True})
        except Exception as exc:
            log.exception("self_promo_create uid=%d", uid)
            return _owner_reason.response(exc)

    async def self_promo_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tpl_id = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            result = await pool.execute(
                "DELETE FROM self_promo_templates WHERE id=$1 AND owner_id=$2", tpl_id, uid
            )
            if result == "DELETE 0":
                return _err("Шаблон не найден или нельзя удалить системный шаблон", 404)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("self_promo_delete uid=%d tpl=%d", uid, tpl_id)
            return _owner_reason.response(exc)

    async def self_promo_toggle(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tpl_id = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            tpl = await pool.fetchrow(
                "SELECT is_active, owner_id FROM self_promo_templates WHERE id=$1 AND (owner_id=$2 OR owner_id IS NULL)",
                tpl_id, uid,
            )
            if not tpl:
                return _err("Не найдено", 404)
            # Системные (общие) шаблоны нельзя переключать обычному пользователю —
            # это влияло бы на всех. Меняем только свои.
            if tpl["owner_id"] is None:
                return _err("Системный шаблон нельзя переключать", 403)
            new_state = not tpl["is_active"]
            await pool.execute(
                "UPDATE self_promo_templates SET is_active=$1 WHERE id=$2 AND owner_id=$3",
                new_state, tpl_id, uid,
            )
            return _json_resp({"active": new_state})
        except Exception as exc:
            log.exception("self_promo_toggle uid=%d tpl=%d", uid, tpl_id)
            return _owner_reason.response(exc)

    async def _self_promo_audience(uid: int) -> dict:
        row = await _safe_fetchrow(pool,
            "SELECT COUNT(*) AS people, COUNT(DISTINCT bu.bot_id) AS bots "
            + _SELF_PROMO_AUDIENCE_WHERE, uid)
        people = int(row["people"] or 0) if row else 0
        return {
            "people": people,
            "bots": int(row["bots"] or 0) if row else 0,
            "cap": _SELF_PROMO_CAP,
            "will_send": min(people, _SELF_PROMO_CAP),
        }

    async def self_promo_audience(request: web.Request) -> web.Response:
        """Скольким людям уйдёт самопиар — чтобы спросить до отправки.

        Рассылка в личные сообщения необратима и банооопасна, а подтверждение
        спрашивало «запустить рассылку?» не называя ни одного числа. Размер
        аудитории исполнитель считает сам, но уже ПОСЛЕ запуска.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp(await _self_promo_audience(uid))
        except Exception as exc:
            log.exception("self_promo_audience uid=%d", uid)
            return _owner_reason.response(exc)

    async def self_promo_launch(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tpl_id = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            tpl = await pool.fetchrow(
                "SELECT id, title FROM self_promo_templates "
                "WHERE id=$1 AND is_active AND (owner_id=$2 OR owner_id IS NULL)",
                tpl_id, uid,
            )
            if not tpl:
                return _err("Шаблон не найден или неактивен", 404)
            # total_items=1 означало, что в очереди операция до самого старта
            # показывала «1 из 1» независимо от того, уходит она троим или
            # тысяче: исполнитель поправляет число, только когда до неё дойдут
            # руки воркера. Ставим настоящий размер сразу.
            aud = await _self_promo_audience(uid)
            op_id = await _obus.submit(
                pool, uid, "self_promo_blast", {"template_id": tpl_id},
                total_items=max(1, int(aud["will_send"])),
                label=f"Самопиар: {tpl['title'] or tpl_id}")
            return _json_resp({"ok": True, "op_id": op_id,
                               "recipients": aud["will_send"]})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("self_promo_launch uid=%d tpl=%d", uid, tpl_id)
            return _owner_reason.response(exc)

    async def semantic_memory_overview(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 300, 500)
        offset = _list_offset(request)
        # Поиск по парку ботов: список отсортирован по числу фактов, то есть
        # нужный бот у владельца с парком в сотню оказывается где угодно, а
        # искать его было нечем. Ищем по тому, что видно в строке: имя и @ник.
        q = validate_string(request.query.get("q"), max_len=64) or ""
        try:
            # Счётчики — подзапросами, а не двумя LEFT JOIN подряд: соединение
            # переписки и фактов давало произведение строк, и «Фактов» на
            # экране было умножено на число сообщений бота.
            rows = await pool.fetch(
                """
                SELECT mb.bot_id, mb.username, mb.first_name,
                       COALESCE((SELECT COUNT(DISTINCT bum.user_id)
                                   FROM bot_user_memory bum
                                  WHERE bum.bot_id = mb.bot_id), 0) AS conv_users,
                       COALESCE((SELECT COUNT(*) FROM bot_user_facts buf
                                  WHERE buf.bot_id = mb.bot_id), 0) AS fact_count,
                       (SELECT MAX(bum2.created_at) FROM bot_user_memory bum2
                         WHERE bum2.bot_id = mb.bot_id) AS last_at,
                       COALESCE(ms.enabled, TRUE) AS enabled,
                       COALESCE(ms.auto_extract_facts, TRUE) AS auto_extract_facts,
                       COALESCE(ms.max_history_days, 90) AS max_history_days
                FROM managed_bots mb
                LEFT JOIN memory_settings ms ON ms.bot_id = mb.bot_id
                WHERE mb.added_by = $1 AND mb.deleted_at IS NULL
                  AND ($4 = '' OR mb.first_name ILIKE $4 ESCAPE '\\'
                               OR mb.username ILIKE $4 ESCAPE '\\')
                ORDER BY fact_count DESC, conv_users DESC, mb.bot_id
                LIMIT $2 OFFSET $3
                """,
                uid, limit, offset, like_or_all(q),
            )
            out = []
            for r in rows:
                d = dict(r)
                d["last_at"] = d["last_at"].isoformat() if d.get("last_at") else None
                out.append(d)
            # Итог — ПОД ТЕМ ЖЕ условием, что и список: иначе «найдено 2»
            # стояло бы над двумя строками рядом со «всего 140».
            total = await _safe_count(
                pool,
                "SELECT COUNT(*) FROM managed_bots "
                "WHERE added_by=$1 AND deleted_at IS NULL "
                "AND ($2 = '' OR first_name ILIKE $2 ESCAPE '\\' "
                "             OR username ILIKE $2 ESCAPE '\\')", uid, like_or_all(q))
            total = max(int(total or 0), offset + len(out))
            # Раньше ручка отдавала голый МАССИВ и обрезала его на 300 без
            # слова об остальных: у владельца с большим парком ботов память
            # части ботов на экране не существовала, а узнать об этом было
            # нечем — у массива нет места для итога. Конверт добавлен вместе с
            # экраном (общий контракт меняется в одном коммите с потребителем).
            return _json_resp({"bots": out, "total": total, "q": q,
                               "page": _page_meta(offset, limit, len(out), total)})
        except Exception as exc:
            log.exception("semantic_memory_overview uid=%d", uid)
            return _owner_reason.response(exc)

    async def semantic_memory_bot(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            owner = await pool.fetchval("SELECT added_by FROM managed_bots WHERE bot_id=$1", bot_id)
            if owner != uid:
                return _err("Это не ваш ресурс", 403)
            # Имя собеседника, а не его номер. Экран показывал «User 783215441»:
            # смысл семантической памяти в том, что это факты О ЧЕЛОВЕКЕ, а по
            # номеру человека не узнать ни владельцу, ни кому-либо ещё.
            # Поиск: по имени, @username или по тексту факта («кто из Казани»,
            # «кто хотел доставку»). Пустая строка — без фильтра. Итог считается
            # тем же фильтром, иначе «Показать ещё» обещало бы чужие строки.
            q = (request.query.get("q") or "").strip()[:100]
            like = "%" + q.replace("\\", "").replace("%", "").replace("_", "") + "%"
            facts = await pool.fetch(
                "SELECT f.user_id, f.fact_key, f.fact_value, f.confidence, f.updated_at, "
                "       bu.first_name, bu.last_name, bu.username "
                "FROM bot_user_facts f "
                "LEFT JOIN bot_users bu ON bu.bot_id = f.bot_id AND bu.user_id = f.user_id "
                "WHERE f.bot_id=$1 AND ($4 = '' OR f.user_id IN ("
                "  SELECT f2.user_id FROM bot_user_facts f2 "
                "  LEFT JOIN bot_users b2 ON b2.bot_id = f2.bot_id AND b2.user_id = f2.user_id "
                "  WHERE f2.bot_id=$1 AND (f2.fact_value ILIKE $5 OR b2.first_name ILIKE $5 "
                "    OR b2.last_name ILIKE $5 OR b2.username ILIKE $5))) "
                "ORDER BY f.updated_at DESC, f.user_id, f.fact_key, f.id "
                "LIMIT $2 OFFSET $3",
                bot_id, _list_limit(request, 100, 2000), _list_offset(request), q, like,
            )
            total = await _safe_count(pool,
                "SELECT COUNT(*) FROM bot_user_facts f WHERE f.bot_id=$1 AND ($2 = '' "
                "OR f.user_id IN (SELECT f2.user_id FROM bot_user_facts f2 "
                "  LEFT JOIN bot_users b2 ON b2.bot_id = f2.bot_id AND b2.user_id = f2.user_id "
                "  WHERE f2.bot_id=$1 AND (f2.fact_value ILIKE $3 OR b2.first_name ILIKE $3 "
                "    OR b2.last_name ILIKE $3 OR b2.username ILIKE $3)))",
                bot_id, q, like)
            # Было — голый массив; сотня фактов выдавалась за всю память бота.
            return _json_resp({"items": [
                {
                    "user_id": r["user_id"],
                    "fact_key": r["fact_key"],
                    "fact_value": r["fact_value"],
                    "by_owner": float(r["confidence"] or 0) >= 1.0,
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
                    "name": " ".join(x for x in (r["first_name"], r["last_name"]) if x).strip(),
                    "username": r["username"] or "",
                }
                for r in facts
            ], "total": total})

        except Exception as exc:
            log.exception("semantic_memory_bot uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)

    async def semantic_memory_forget(request: web.Request) -> web.Response:
        """Забыть всё, что бот запомнил об одном собеседнике.

        В продукте это умеет только Telegram-бот (semantic_memory_hub). А это
        не удобство, а обязанность: бот хранит имя, город, боли и цели живого
        человека, и владелец должен уметь это стереть, не уходя из приложения.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
            user_id = int(request.match_info["user_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        try:
            owner = await pool.fetchval(
                "SELECT added_by FROM managed_bots WHERE bot_id=$1", bot_id)
            if owner != uid:
                return _err("Это не ваш ресурс", 403)
            from services import semantic_memory as _sm
            msgs, facts = await _sm.clear_user_memory(pool, bot_id, user_id)
            return _json_resp({"ok": True, "messages": msgs, "facts": facts})
        except Exception as exc:
            log.exception("semantic_memory_forget uid=%d bot=%d user=%d",
                          uid, bot_id, user_id)
            return _owner_reason.response(exc)

    async def _own_memory_bot(request: web.Request, uid: int):
        """bot_id из пути, если бот принадлежит владельцу; иначе — ответ-ошибка."""
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return None, _err("Неверный идентификатор бота", 400)
        owner = await pool.fetchval(
            "SELECT added_by FROM managed_bots WHERE bot_id=$1", bot_id)
        if owner != uid:
            return None, _err("Это не ваш ресурс", 403)
        return bot_id, None

    async def semantic_memory_person(request: web.Request) -> web.Response:
        """Карточка собеседника: всё, что бот о нём знает, и переписка.

        Раньше владелец видел только строки фактов: откуда они взялись, понять
        было нельзя — переписку показывал лишь Telegram-бот.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            user_id = int(request.match_info["user_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            owner = await pool.fetchval(
                "SELECT added_by FROM managed_bots WHERE bot_id=$1", bot_id)
            if owner != uid:
                return _err("Это не ваш ресурс", 403)
            from services import semantic_memory as _sm
            person = await pool.fetchrow(
                "SELECT first_name, last_name, username FROM bot_users "
                "WHERE bot_id=$1 AND user_id=$2", bot_id, user_id)
            facts = await _sm.get_user_facts(pool, bot_id, user_id)
            history = await _sm.get_user_history(
                pool, bot_id, user_id, limit=_list_limit(request, 50, 300))
            n_msgs = await _safe_count(pool,
                "SELECT COUNT(*) FROM bot_user_memory WHERE bot_id=$1 AND user_id=$2",
                bot_id, user_id)
            name = " ".join(x for x in ((person or {}).get("first_name"),
                                        (person or {}).get("last_name")) if x).strip()
            return _json_resp({
                "user_id": user_id,
                "name": name,
                "username": (person or {}).get("username") or "",
                "facts": [{
                    "fact_key": f["fact_key"], "fact_value": f["fact_value"],
                    "by_owner": float(f["confidence"] or 0) >= 1.0,
                    "updated_at": f["updated_at"].isoformat() if f["updated_at"] else None,
                } for f in facts],
                "messages_total": n_msgs,
                "history": [{
                    "role": h["role"], "text": h["text"],
                    "created_at": h["created_at"].isoformat() if h["created_at"] else None,
                } for h in history],
            })
        except Exception as exc:
            log.exception("semantic_memory_person uid=%d", uid)
            return _owner_reason.response(exc)

    async def semantic_memory_fact_set(request: web.Request) -> web.Response:
        """Владелец пишет или правит факт о человеке (ИИ его потом не затрёт)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            user_id = int(request.match_info["user_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        key = str((body or {}).get("key") or "").strip().lower()
        value = str((body or {}).get("value") or "").strip()
        from services import semantic_memory as _sm
        if key not in _sm.FACT_KEYS:
            return _err("Неизвестное поле памяти", 400)
        if not value:
            return _err("Заполните значение", 400)
        if len(value) > 2000:
            return _err("Слишком длинно: не больше 2000 знаков", 400)
        try:
            bot_id, err = await _own_memory_bot(request, uid)
            if err:
                return err
            await _sm.set_fact(pool, bot_id, user_id, key, value)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("semantic_memory_fact_set uid=%d", uid)
            return _owner_reason.response(exc)

    async def semantic_memory_fact_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            user_id = int(request.match_info["user_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        key = (request.match_info.get("key") or "").strip().lower()
        try:
            bot_id, err = await _own_memory_bot(request, uid)
            if err:
                return err
            from services import semantic_memory as _sm
            deleted = await _sm.delete_fact(pool, bot_id, user_id, key)
            return _json_resp({"ok": True, "deleted": deleted})
        except Exception as exc:
            log.exception("semantic_memory_fact_delete uid=%d", uid)
            return _owner_reason.response(exc)

    async def semantic_memory_settings(request: web.Request) -> web.Response:
        """Настройки памяти бота из приложения: раньше они были только в
        Telegram-боте, а в мини-аппе модуль не говорил даже, включена ли память."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        body = body if isinstance(body, dict) else {}
        days = body.get("max_history_days")
        if days is not None:
            try:
                days = int(days)
            except (TypeError, ValueError):
                return _err("Срок хранения — число дней", 400)
            if not 1 <= days <= 3650:
                return _err("Срок хранения — от 1 до 3650 дней", 400)
        enabled = body.get("enabled")
        extract = body.get("auto_extract_facts")
        try:
            bot_id, err = await _own_memory_bot(request, uid)
            if err:
                return err
            from services import semantic_memory as _sm
            await _sm.upsert_settings(
                pool, bot_id,
                enabled=bool(enabled) if enabled is not None else None,
                max_history_days=days,
                auto_extract_facts=bool(extract) if extract is not None else None)
            return _json_resp({"ok": True, **(await _sm.get_settings(pool, bot_id))})
        except Exception as exc:
            log.exception("semantic_memory_settings uid=%d", uid)
            return _owner_reason.response(exc)

    async def audience_dna_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await pool.fetch(
                """
                SELECT ad.id, ad.bot_id, mb.username, mb.first_name,
                       ad.avg_engagement_rate, ad.churn_risk_pct,
                       ad.total_users_analyzed, ad.peak_hours, ad.peak_days,
                       ad.best_content_types, ad.top_topics, ad.computed_at
                FROM audience_dna ad
                LEFT JOIN managed_bots mb ON mb.bot_id = ad.bot_id
                WHERE ad.owner_id = $1
                ORDER BY ad.computed_at DESC
                """,
                uid,
            )
            from services import audience_dna as dna_svc, owner_time
            zone = await owner_time.owner_zone(pool, uid)
            out = []
            for r in rows:
                d = dict(r)
                d["peak_local"] = dna_svc.local_hours(d.get("peak_hours"), zone)
                out.append(d)
            return _json_resp(out)
        except Exception as exc:
            log.exception("audience_dna_list uid=%d", uid)
            return _owner_reason.response(exc)

    async def audience_dna_profile(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            from database import db as _db
            from services import audience_dna as dna_svc, owner_time

            bot_row = await _db.get_bot(pool, bot_id, uid)
            if not bot_row:
                return _err("Не найдено", 404)

            dna = await dna_svc.get_dna(pool, bot_id)
            if not dna:
                return _json_resp({"computed": False})

            data = _dna_to_dict(dna)
            data["computed"] = True
            zone = await owner_time.owner_zone(pool, uid)
            data["peak_local"] = dna_svc.local_hours(dna.peak_hours, zone)
            data["recommendations"] = dna_svc.generate_recommendations(dna, zone=zone)
            return _json_resp(data)
        except Exception as exc:
            log.exception("audience_dna_profile uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)

    async def audience_dna_compute(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            from database import db as _db
            from services import audience_dna as dna_svc, owner_time

            bot_row = await _db.get_bot(pool, bot_id, uid)
            if not bot_row:
                return _err("Не найдено", 404)

            dna = await dna_svc.compute_dna(pool, bot_id, uid)
            data = _dna_to_dict(dna)
            data["computed"] = True
            zone = await owner_time.owner_zone(pool, uid)
            data["peak_local"] = dna_svc.local_hours(dna.peak_hours, zone)
            data["recommendations"] = dna_svc.generate_recommendations(dna, zone=zone)
            return _json_resp(data)
        except Exception as exc:
            log.exception("audience_dna_compute uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)

    async def audience_dna_history(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        try:
            from database import db as _db
            from services import audience_dna as dna_svc

            bot_row = await _db.get_bot(pool, bot_id, uid)
            if not bot_row:
                return _err("Не найдено", 404)

            history = await dna_svc.get_dna_history(pool, bot_id, limit=10)
            return _json_resp([_dna_to_dict(snap) for snap in history])
        except Exception as exc:
            log.exception("audience_dna_history uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc)

    app.router.add_post("/api/miniapp/content_mesh", content_mesh_create)
    app.router.add_get("/api/miniapp/content_mesh/{mesh_id}/targets", content_mesh_targets_list)
    app.router.add_post("/api/miniapp/content_mesh/{mesh_id}/target", content_mesh_target_add)
    app.router.add_delete("/api/miniapp/content_mesh/target/{target_id}", content_mesh_target_delete)
    app.router.add_put("/api/miniapp/content_mesh/{mesh_id}/toggle", content_mesh_toggle)
    app.router.add_get("/api/miniapp/content_mesh/{mesh_id}", content_mesh_detail)
    app.router.add_put("/api/miniapp/content_mesh/{mesh_id}", content_mesh_update)
    app.router.add_delete("/api/miniapp/content_mesh/{mesh_id}", content_mesh_delete)
    app.router.add_put("/api/miniapp/content_mesh/target/{target_id}/toggle", content_mesh_target_toggle)
    app.router.add_get("/api/miniapp/narrative", narrative_campaigns_list)
    app.router.add_post("/api/miniapp/narrative", narrative_campaign_create)
    app.router.add_get("/api/miniapp/narrative/{campaign_id}", narrative_campaign_detail)
    app.router.add_post("/api/miniapp/narrative/{campaign_id}/pause", narrative_campaign_pause)
    app.router.add_post("/api/miniapp/narrative/{campaign_id}/resume", narrative_campaign_resume)
    app.router.add_post("/api/miniapp/narrative/{campaign_id}/cancel", narrative_campaign_cancel)
    app.router.add_post("/api/miniapp/spintax/generate", spintax_generate)
    app.router.add_post("/api/miniapp/spintax/expand", spintax_expand)
    app.router.add_get("/api/miniapp/self_promo", self_promo_list)
    app.router.add_get("/api/miniapp/self_promo/audience", self_promo_audience)
    app.router.add_post("/api/miniapp/self_promo/template", self_promo_create)
    app.router.add_delete("/api/miniapp/self_promo/{tpl_id}", self_promo_delete)
    app.router.add_put("/api/miniapp/self_promo/{tpl_id}/toggle", self_promo_toggle)
    app.router.add_post("/api/miniapp/self_promo/{tpl_id}/launch", self_promo_launch)
    app.router.add_get("/api/miniapp/semantic_memory", semantic_memory_overview)
    app.router.add_get("/api/miniapp/semantic_memory/{bot_id}", semantic_memory_bot)
    app.router.add_get("/api/miniapp/audience_dna", audience_dna_list)
    app.router.add_get("/api/miniapp/audience_dna/{bot_id}/profile", audience_dna_profile)
    app.router.add_post("/api/miniapp/audience_dna/{bot_id}/compute", audience_dna_compute)
    app.router.add_get("/api/miniapp/audience_dna/{bot_id}/history", audience_dna_history)
    app.router.add_delete("/api/miniapp/semantic_memory/{bot_id}/user/{user_id}",
                          semantic_memory_forget)
    app.router.add_get("/api/miniapp/semantic_memory/{bot_id}/user/{user_id}",
                       semantic_memory_person)
    app.router.add_put("/api/miniapp/semantic_memory/{bot_id}/user/{user_id}/fact",
                       semantic_memory_fact_set)
    app.router.add_delete(
        "/api/miniapp/semantic_memory/{bot_id}/user/{user_id}/fact/{key}",
        semantic_memory_fact_delete)
    app.router.add_put("/api/miniapp/semantic_memory/{bot_id}/settings",
                       semantic_memory_settings)
