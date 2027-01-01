"""Очередь операций владельца — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 13 маршрутов
`/api/miniapp/operation(s)/*` и 13 функций — список, статус, журнал, отмена,
пауза и снятие с паузы (поштучно и всем сразу), запуск сейчас, повтор
(поштучно и всем упавшим), выгрузка.

Это пульт управления массовыми действиями: через него владелец останавливает
то, что уже пошло по его аккаунтам. Здесь — только разбор запроса, скоуп
владельца и русские ошибки; состояния и переходы живут в
`services/operation_bus.py`, исполнение — в `services/op_worker.py`.
Поведение при переносе не менялось: тела обработчиков и строки регистрации
маршрутов перенесены дословно.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re

from aiohttp import web

from database.db import BROADCAST_STOP_SOURCE_RETENTION_SQL
from services.operation_retention import PENDING_OPERATION_RECEIPT_RETENTION_SQL

from services.op_owner_controls import request_pause, request_run_now, resume_one_transition
from services.op_publication_receipt import GEO_CHANNEL_OPERATIONS, publication_evidence
from services.operation_evidence import safe_diagnostic_text
from services import farm_standing_op
from services import outcome_codes as _outcomes
from services import op_errors as _op_errors

# Фоновые движки S1 в очереди, чьи чистые плановые прогоны список прячет.
QUIET_BACKGROUND_TYPES = ("resource_activity", "content_mesh")


async def _untouched_count(pool, op_id: int, op_type: str | None) -> int:
    """Сколько целей операции без единого итога в журнале (R3, «без итога»).

    Владелец уже проверен запросом журнала. Сбой подсчёта журнал не роняет:
    строки «без итога» в сводке просто не будет.
    """
    from services import operation_bus as obus

    meta = obus.retry_targets_meta(op_type or "")
    if not meta or not meta.get("untouched"):
        return 0
    try:
        raw = await pool.fetchval("SELECT params FROM operation_queue WHERE id=$1", op_id)
        params = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        if not isinstance(params, dict):
            return 0
        return len(await obus.collect_untouched_targets(pool, op_id, op_type, params))
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "untouched targets op=%s: %s", op_id, type(exc).__name__)
        return 0


# Journal statuses that read as success when a row carries no stored outcome
# code. Read through to_jsonb so an older journal without the outcome column
# keeps the list working; anything else keeps a farm run out of the fold.
_QUIET_JOURNAL_WHENS = " ".join(
    f"WHEN '{status}' THEN '{code}'"
    for status, code in sorted(_outcomes._STATUS_CODES.items())
    if code in ("ok", "already_member", "skipped_dedup") and status.isidentifier())


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты очереди операций на приложении мини-аппа."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        OPERATION_STATUSES, _csv_resp, _err, _get_uid,
        _json, _json_resp, _list_limit, _list_offset, _obus, _page_meta,
        _retry_sources, _safe_fetch, _safe_fetchrow, _safe_fetchval,
        bad_body_response, log, op_status,
    )
    from services.security import validate_integer

    async def restriction_cleanup(request: web.Request) -> web.Response:
        from services import channel_change_approval as approval
        from services import restriction_cleanup as cleanup
        from services.network_builder import project_pilot_enabled

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        if not project_pilot_enabled(uid):
            return _err("Недоступно", 403)
        op_id = validate_integer(request.match_info["op_id"], min_val=1)
        if op_id is None:
            return _err("Неверный идентификатор операции", 400)
        # Тело POST разбираем ДО общего `except … 500`: битое или пустое тело —
        # вина клиента (400 с bad_body_response), а не поломка сервера. Под
        # общим except его чтение маскировало бы 400 под 500 с неверным советом
        # повторить (сторож test_a_broken_body_is_not_our_fault).
        read_scope = {"receipt", "kind", "resource_id"}
        if request.method not in ("GET", "HEAD") and any(key in request.query for key in read_scope):
            return _err("Параметры фильтра доступны только для чтения", 400)
        data: dict = {}
        if request.method not in ("GET", "HEAD"):
            try:
                data = await request.json()
            except Exception as exc:
                bad = bad_body_response(request, exc)
                return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
            if not isinstance(data, dict):
                return _err("Неверные параметры очистки", 400)
        try:
            if request.method in ("GET", "HEAD"):
                receipts = request.query.getall("receipt", [])
                kinds = request.query.getall("kind", [])
                ids = request.query.getall("resource_id", [])
                if kinds or ids:
                    if receipts or len(kinds) != 1 or len(ids) != 1 or not re.fullmatch(r"-?[1-9][0-9]{0,18}", ids[0]):
                        return _err("Укажите один тип и идентификатор ресурса", 400)
                    report = await cleanup.findings(
                        pool, uid, op_id, include_history=True, target={"kind": kinds[0], "id": ids[0]},
                    )
                    report["findings"] = cleanup.public_items(report["findings"])
                    return _json_resp({"ok": True, **report})
                if receipts:
                    if len(receipts) != 1 or not re.fullmatch(r"[0-9a-f]{64}", receipts[0]):
                        return _err("Неверный идентификатор результата очистки", 400)
                    result = await cleanup.saved_result(pool, uid, op_id, receipts[0])
                    return _json_resp(result)
                report = await cleanup.findings(pool, uid, op_id, include_history=True)
                report["findings"] = cleanup.public_items(report["findings"])
                return _json_resp({"ok": True, **report})
            project = data.get("project_id")
            project_id = None
            if project is not None:
                project_id = validate_integer(str(project), min_val=1)
                if project_id is None:
                    return _err("Неверный проект", 400)
            args = (pool, uid, op_id, data.get("targets"), data.get("action"))
            token = data.get("token")
            if "preview" in data and type(data["preview"]) is not bool:
                return _err("Неверный режим очистки", 400)
            if data.get("preview") is True:
                if token is not None:
                    return _err("Предпросмотр не принимает подтверждение", 400)
                plan = await cleanup.plan(*args, project_id=project_id)
                try:
                    token = approval.issue_cleanup(uid, plan) if any(
                        item["outcome"] == "ready" for item in plan["items"]
                    ) else None
                except approval.ApprovalError:
                    log.error("Не настроено подтверждение очистки op_id=%s", op_id)
                    return _err("Сервис подтверждения временно недоступен", 500)
                return _json_resp({"ok": True, **plan, "items": cleanup.public_items(plan["items"]), "token": token})
            if not isinstance(token, str) or not token or len(token) > 1024:
                return _err("Сначала подтвердите предпросмотр очистки", 400)

            def verify_access():
                if not project_pilot_enabled(uid):
                    raise cleanup.CleanupError("Недоступно", 403)
                approval.read_cleanup(token, uid, allow_expired=True)

            def verify(current):
                if not project_pilot_enabled(uid):
                    raise cleanup.CleanupError("Недоступно", 403)
                approval.verify_cleanup(token, uid, current)

            confirmation_id = hashlib.sha256(token.encode()).hexdigest()
            try:
                approval.read_cleanup(token, uid)
            except approval.ApprovalExpired:
                verify_access()
                receipt = await cleanup.replay_confirmation(
                    *args, project_id=project_id, confirmation_id=confirmation_id,
                )
                if receipt is None:
                    raise
                verify_access()
                return _json_resp(receipt)
            result = await cleanup.apply(
                *args, project_id=project_id, verify=verify,
                confirmation_id=confirmation_id, verify_access=verify_access)
            return _json_resp(result)
        except cleanup.CleanupError as exc:
            return _err(str(exc), exc.status)
        except approval.ApprovalError as exc:
            return _err(str(exc), 409)
        except Exception as exc:
            log.exception("Ошибка очистки по результату проверки op_id=%s uid=%s", op_id, uid)
            return _owner_reason.response(exc)

    async def _project_scope(request, uid):
        if "project_id" not in request.query:
            return None, None
        project_id = validate_integer(request.query["project_id"], min_val=1)
        if project_id is None:
            return None, _err("Неверный проект", 400)
        exists = await pool.fetchval(
            "SELECT 1 FROM network_instances WHERE id=$1 AND owner_id=$2", project_id, uid)
        if not exists:
            return None, _err("Проект не найден", 404)
        return str(project_id), None

    def project_predicate(prefix):
        from services.network_builder import project_operation_keys

        return f" AND $2 IN ({project_operation_keys(prefix)})"

    async def warmup_sessions(request: web.Request) -> web.Response:
        """Сводка плановых ходов прогрева в чатах по сессиям за период (S1).

        Список операций их не отдаёт (там строка на ход), а экран показывает
        строку на сессию: ходов, удачных, ошибок, в работе, последняя причина
        пропуска или сбоя. Тап по строке — /api/miniapp/operations?session_id=N.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        _days_raw = (request.query.get("days") or "1").strip()
        if _days_raw not in ("1", "7", "30", "90"):
            return _err("Период — 1, 7, 30 или 90 дней", 400)
        days = int(_days_raw)
        limit = _list_limit(request, 20, 100)
        offset = _list_offset(request)
        # Служебные строки журнала — не ходы (operation_bus.REAL_TARGET_SQL).
        try:
            recs = await pool.fetch(
                f"""SELECT (oq.params->>'session_id')::bigint AS session_id,
                          COUNT(*)::int AS turns,
                          COUNT(*) FILTER (WHERE l.status = 'ok')::int AS ok,
                          COUNT(*) FILTER (WHERE l.status = 'error')::int AS errors,
                          COUNT(*) FILTER (WHERE oq.status IN ('pending','running'))::int AS active,
                          MAX(oq.created_at) AS last_at,
                          (array_agg(l.message ORDER BY oq.created_at DESC)
                             FILTER (WHERE l.status <> 'ok' AND COALESCE(l.message, '') <> ''))[1]
                             AS last_reason,
                          (array_agg(oq.label ORDER BY oq.created_at DESC))[1] AS label,
                          COUNT(*) OVER ()::int AS _total
                     FROM operation_queue oq
                     LEFT JOIN LATERAL (SELECT ol.status, ol.message FROM operation_log ol
                                         WHERE ol.op_id = oq.id{_obus.REAL_TARGET_SQL.replace('target', 'ol.target')}
                                         ORDER BY ol.id DESC LIMIT 1) l ON true
                    WHERE oq.owner_id = $1 AND oq.op_type = 'chat_warmup'
                      AND oq.params @> '{{"scheduled":true}}'::jsonb
                      AND oq.created_at >= now() - make_interval(days => $2::int)
                    GROUP BY 1
                    ORDER BY MAX(oq.created_at) DESC, 1
                    LIMIT $3 OFFSET $4""", uid, days, limit, offset)
        except Exception:
            log.exception("warmup_sessions uid=%s", uid)
            return _err("Сводка прогрева временно недоступна", 503)
        total = recs[0]["_total"] if recs else 0
        out = []
        for r in recs:
            d = dict(r)
            d.pop("_total", None)
            d["label"] = safe_diagnostic_text(d.get("label"))
            d["last_reason"] = safe_diagnostic_text(d.get("last_reason"))
            out.append(d)
        return _json_resp({"sessions": out, "days": days,
                           "page": _page_meta(offset, limit, len(out), total)})

    async def operations(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        project_id, scope_error = await _project_scope(request, uid)
        if scope_error is not None:
            return scope_error
        project_args = [uid, project_id] if project_id else [uid]
        project_sql = project_predicate("") if project_id else ""
        status_filter = request.query.get("status")
        # 'paused' обязан быть в списке: «Пауза» переводит pending → paused, и без
        # него фильтр по приостановленным молча отдавал ВСЮ очередь — человек
        # видел список и считал, что паузы не было. Неизвестный статус тоже не
        # глотаем: молча проигнорированный фильтр читается как сломанный фильтр.
        # Срез «в работе» — ровно то, что считает значок вкладки «Разделы»
        # (pending + running в services/mini_app_badges.py). Без него значок
        # «1» вёл бы либо в «Работают», либо в «Ожидают», то есть мог открыть
        # пустой список и выглядеть как поломка.
        if status_filter == "active":
            status_filter = ""
            active_only = True
        else:
            active_only = False
        if status_filter:
            if status_filter not in OPERATION_STATUSES:
                return _err(
                    "Неизвестный статус операции: " + status_filter, 400)
        # Фильтр по типу операции. Экран массовой публикации раньше просил общую
        # страницу очереди (30 строк) и отбирал mass_publish уже у себя: стоило
        # владельцу запустить тридцать инвайтов после последней публикации — и
        # экран уверенно писал «Нет операций публикации», хотя публикации были.
        # Молча проигнорированный фильтр читается как сломанный, поэтому мусор
        # отклоняем, а не глотаем.
        # Через запятую — для экранов, где один раздел объединяет несколько типов
        # (накрутка: просмотры, реакции, сторис, подписчики, запуски бота).
        _op_raw = (request.query.get("op_type") or "").strip()
        op_type_filter = [t for t in (x.strip() for x in _op_raw.split(",")) if t]
        if len(op_type_filter) > 16:
            return _err("Слишком много типов операций в фильтре", 400)
        for _t in op_type_filter:
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", _t):
                return _err("Неизвестный тип операции: " + _t[:40], 400)
        # Поиск по названию операции. У владельца с сотнями операций «тот самый
        # инвайт во вторник» искался перелистыванием: фильтры были только по
        # статусу и по типу, а типов у продукта больше тридцати. Ищем по label
        # (подпись, которую человек и видит в списке) и по op_type — по нему
        # находится вся семья операций, если подписи разные.
        _q = (request.query.get("q") or "").strip()[:64]
        # Срез «с упавшими целями». Статуса для него нет и быть не может:
        # операция со статусом 'done' могла не добрать половину целей
        # (partial-fail), и такие — самые дорогие, потому что выглядят
        # законченными. Точечный повтор по упавшим целям у них уже есть, но
        # найти их в очереди было нечем: фильтры были по статусу и по типу.
        _errors_only = (request.query.get("has_errors") or "").strip() in ("1", "true", "yes")
        # err_cnt — число упавших под-элементов (каналов) для показа кнопки
        # «повтор неудавшихся» даже у операций со статусом 'done' (partial-fail).
        # Служебные строки журнала (выдача админки, промоут-трюк, фолбэк
        # ссылкой) — не цели, и провалом операции они не являются: иначе кнопка
        # «повторить неудавшиеся» зажигалась бы там, где не упало ни одной
        # цели. Правда про них одна — operation_bus.REAL_TARGET_SQL.
        _err_sub = ("(SELECT COUNT(*) FROM operation_log ol "
                    "WHERE ol.op_id=oq.id AND ol.status='error'"
                    + _obus.REAL_TARGET_SQL + ") AS err_cnt")
        # Страница и честные счётчики. Раньше запрос был жёстко LIMIT 30 без
        # offset и без общего числа: истории дальше тридцати операций просто не
        # существовало, а плитки на экране («Всего», «Готово», «Ошибки»)
        # считались по этим тридцати строкам — у человека с двумя сотнями
        # операций экран уверенно показывал «Всего 30». Значения по умолчанию
        # прежние, так что старый вызов без параметров ведёт себя как раньше.
        try:
            limit = min(
                validate_integer(request.query.get("limit", "30"),
                                 min_val=1, max_val=200) or 30, 200)
        except (ValueError, TypeError):
            limit = 30
        try:
            offset = max(
                validate_integer(request.query.get("offset", "0"),
                                 min_val=0) or 0, 0)
        except (ValueError, TypeError):
            offset = 0
        # Период: «что было за неделю» — первый вопрос к истории, а листать
        # её до нужной даты было единственным способом. Только из списка, мусор
        # — отказ, а не молча «всё время».
        _days_raw = (request.query.get("days") or "").strip()
        days = None
        if _days_raw:
            if _days_raw not in ("1", "7", "30", "90"):
                return _err("Период — 1, 7, 30 или 90 дней", 400)
            days = int(_days_raw)
        # Список типов — вспомогательный каталог владельца. Для страницы,
        # счётчиков статусов и total общее наблюдение БД обязательно.
        types: list = []
        try:
            for r in await pool.fetch(
                    "SELECT op_type, COUNT(*) AS n FROM operation_queue "
                    f"WHERE owner_id=$1{project_sql} GROUP BY op_type ORDER BY 2 DESC, 1 LIMIT 60",
                    *project_args):
                types.append({"op_type": r["op_type"], "n": int(r["n"] or 0)})
        except Exception:
            log.debug("operations: список типов недоступен uid=%s", uid)
        # The grouping receipt is optional. Missing migration columns are not
        # evidence of an empty receipt and must never break the list snapshot.
        # Inspect the row only for an otherwise qualifying scheduled Farm run.
        farm_no_action_receipt = """CASE WHEN oq.op_type='farm_tend' AND oq.status='done'
              AND oq.done_items=0
              AND oq.params @> '{"scheduled":true}'::jsonb
              AND NOT (oq.params ?| ARRAY['template_id','scenario_id','workflow_id','run_id',
                                          'retry_of','retry_of_op','source_op_id'])
              AND oq.result @> '{"status":"done","ok":0,"posts":0,"bot_posts":0,"joins":0,
                                  "views":0,"chat":0,"backup":0,"checked":0,"post_fail":0,
                                  "lost":0,"notify_owner":false}'::jsonb
              -- Named skips are errors the owner must see, not a quiet run.
              AND COALESCE(oq.result->'tend_issues', '[]'::jsonb) = '[]'::jsonb
              AND CASE jsonb_typeof(oq.result->'tend_blockers')
                    WHEN 'object' THEN NOT EXISTS (
                        SELECT 1 FROM jsonb_each(oq.result->'tend_blockers') b
                         WHERE b.value <> '0'::jsonb)
                    ELSE oq.result->'tend_blockers' IS NULL END
            THEN (to_jsonb(oq) @> '{"journal_pruned":false,"dead_letter_receipt_due_at":null}'::jsonb
                  AND NOT EXISTS (SELECT 1 FROM operation_log l WHERE l.op_id=oq.id))
            ELSE FALSE END AS farm_no_action_receipt"""
        # A scheduled tend that did its work and found nothing to report also
        # folds: every journal row is a success, nothing was lost or left
        # unpublished, and the run did not ask to tell the owner. A missing
        # column or a pruned journal is not proof, so the row stays apart.
        farm_quiet_run = f"""(({farm_no_action_receipt.rsplit(' AS ', 1)[0]})
            OR CASE WHEN oq.op_type='farm_tend' AND oq.status='done'
              AND oq.params @> '{{"scheduled":true}}'::jsonb
              AND NOT (oq.params ?| ARRAY['template_id','scenario_id','workflow_id','run_id',
                                          'retry_of','retry_of_op','source_op_id'])
              AND oq.result @> '{{"status":"done","notify_owner":false}}'::jsonb
              AND COALESCE(oq.result->'post_fail', '0'::jsonb) = '0'::jsonb
              AND COALESCE(oq.result->'lost', '0'::jsonb) = '0'::jsonb
              AND COALESCE(oq.result->'tend_issues', '[]'::jsonb) = '[]'::jsonb
              AND CASE jsonb_typeof(oq.result->'tend_blockers')
                    WHEN 'object' THEN NOT EXISTS (
                        SELECT 1 FROM jsonb_each(oq.result->'tend_blockers') b
                         WHERE b.value <> '0'::jsonb)
                    ELSE oq.result->'tend_blockers' IS NULL END
            THEN (to_jsonb(oq) @> '{{"journal_pruned":false,"dead_letter_receipt_due_at":null}}'::jsonb
                  AND NOT EXISTS (SELECT 1 FROM operation_log l WHERE l.op_id=oq.id
                       AND COALESCE(to_jsonb(l)->>'outcome',
                                    CASE lower(btrim(coalesce(l.status, ''))) {_QUIET_JOURNAL_WHENS}
                                    ELSE 'other' END)
                           NOT IN ('ok', 'already_member', 'skipped_dedup')))
            ELSE FALSE END) AS farm_quiet_run"""
        _cols = f"""oq.id, oq.op_type, oq.status, oq.label, oq.total_items, oq.done_items,
                          {farm_no_action_receipt},
                          {farm_quiet_run},
                          {op_status.sql_lifecycle("oq.")} AS lifecycle,
                          {op_status.sql_error_reason("oq.")} AS error_msg,
                          oq.created_at, oq.started_at, oq.finished_at,
                          oq.scheduled_for,
                          (oq.result->>'project_publish_scope_refused' IS NOT NULL
                           OR oq.result->>'recurring_stop_reason' IS NOT NULL) AS project_review_required,
                          (oq.op_type = 'community_publish' AND
                           oq.result->'community_publication_unconfirmed'='true'::jsonb) AS publication_hold,
                          {_err_sub}"""
        _scope = "oq.owner_id=$1" + (project_predicate("oq.") if project_id else "")
        _args = project_args.copy()
        # Статус — ПЕРВЫМ после владельца: он остаётся $2 (сторож параметров).
        _status = ""
        _status_where = ""
        if active_only:
            # Литерал с `oq.` — тот же, что считает значок вкладки; храповик
            # «значок ведёт на те же строки» ищет эту форму в исходнике.
            _status = "status IN ('pending','running')"
            _status_where = "AND oq.status IN ('pending','running')"
        elif status_filter:
            _args.append(status_filter)
            _status = f"status=${len(_args)}"
            _status_where = f"AND oq.status=${len(_args)}"
        if days:
            _args.append(days)
            _scope += f" AND oq.created_at >= now() - make_interval(days => ${len(_args)})"
        if op_type_filter:
            _args.append(op_type_filter)
            _scope += f" AND oq.op_type = ANY(${len(_args)}::text[])"
        if _q:
            _args.append(f"%{_q}%")
            _scope += (f" AND (oq.label ILIKE ${len(_args)} "
                       f"OR oq.op_type ILIKE ${len(_args)})")
        # Плановые ходы прогрева в чатах (S1): операция на каждый ход, при
        # активной сессии — сотни в сутки. По умолчанию список их не отдаёт, а
        # сводку по сессиям отдаёт /api/miniapp/operations/warmup_sessions; построчно — по
        # warmup_turns=1 или фильтру по типу chat_warmup.
        _warmup_turns = ((request.query.get("warmup_turns") or "").strip() in ("1", "true", "yes")
                         or "chat_warmup" in op_type_filter
                         or bool((request.query.get("session_id") or "").strip()))
        if not _warmup_turns:
            _scope += (" AND NOT (oq.op_type='chat_warmup'"
                       " AND oq.params @> '{\"scheduled\":true}'::jsonb)")
        # Плановые дни активности и доставки сетки контента (S1): операция в
        # день на сессию и пачка доставок на сетку. Прошедшие чисто (готово,
        # в журнале ни одной строки не «ok») список по умолчанию не отдаёт —
        # они видны по фильтру своего типа; прогон со сбоем остаётся в списке.
        _quiet_types = [t for t in QUIET_BACKGROUND_TYPES if t not in op_type_filter]
        if _quiet_types:
            _args.append(_quiet_types)
            _scope += (f" AND NOT (oq.op_type = ANY(${len(_args)}::text[])"
                       " AND oq.status='done'"
                       " AND oq.params @> '{\"scheduled\":true}'::jsonb"
                       " AND NOT EXISTS (SELECT 1 FROM operation_log ql"
                       " WHERE ql.op_id=oq.id AND ql.status <> 'ok'))")
        # Ферма: одна строка на отлёжку, задание и заказ. Прошлые проходы,
        # накопленные до единой операции, видны по фильтру своего типа.
        _farm_types = [t for t in farm_standing_op.KEYS if t not in op_type_filter]
        if _farm_types:
            _args.append(_farm_types)
            _scope += farm_standing_op.hide_superseded_sql(f"${len(_args)}")
        # Тап по сводной строке сессии — ходы этой сессии.
        _sid_raw = (request.query.get("session_id") or "").strip()
        if _sid_raw:
            if not _sid_raw.isdigit() or len(_sid_raw) > 18:
                return _err("Неверный номер сессии прогрева", 400)
            _args.append(_sid_raw)
            _scope += (f" AND oq.op_type='chat_warmup'"
                       f" AND oq.params->>'session_id' = ${len(_args)}")
        _where = _scope + (f" {_status_where}" if _status_where else "")
        if _errors_only:
            _where += (" AND EXISTS (SELECT 1 FROM operation_log ol"
                       " WHERE ol.op_id=oq.id AND ol.status='error'"
                       + _obus.REAL_TARGET_SQL + ")")

        # Keep page columns typed; the LEFT JOIN produces one metadata row even
        # when the requested page is empty. The three signals share one snapshot.
        page_sql = f"""SELECT {_cols} FROM operation_queue oq WHERE {_where}
                      ORDER BY oq.created_at DESC, oq.id
                      LIMIT ${len(_args) + 1} OFFSET ${len(_args) + 2}"""
        scoped_total = f"(SELECT COUNT(*) FROM operation_queue oq WHERE {_where})"
        status_total = "SUM(n)" + (f" FILTER (WHERE {_status})" if _status else "")
        total_sql = scoped_total if _errors_only else f"COALESCE({status_total}, 0)::bigint"
        counts_sql = f"""SELECT jsonb_object_agg(COALESCE(status, 'None'), n)::text AS _counts,
                                {total_sql} AS _total
                         FROM (SELECT oq.status, COUNT(*) AS n
                               FROM operation_queue oq WHERE {_scope} GROUP BY status) states"""

        async def snapshot(meta_sql):
            return await pool.fetch(
                f"""SELECT page.*, operation_page_snapshot.*
                    FROM ({meta_sql}) operation_page_snapshot
                    LEFT JOIN LATERAL ({page_sql}) page ON true
                    ORDER BY page.created_at DESC, page.id""",
                *_args, limit, offset)

        try:
            frame = await snapshot(counts_sql)
        except Exception as exc:
            log.debug("operations: aggregate snapshot unavailable (%s)", type(exc).__name__)
            # Counter chips are optional. The fallback is still one snapshot
            # of the exact filtered total and page, not a partial success.
            try:
                frame = await snapshot(f"SELECT NULL::text AS _counts, {scoped_total} AS _total")
            except Exception as fallback_exc:
                log.warning("operations: page snapshot unavailable (%s)", type(fallback_exc).__name__)
                return _err("Список операций временно недоступен", 503)

        total = frame[0]["_total"]
        grouped_counts = json.loads(frame[0]["_counts"] or "{}")
        rows = []
        for record in frame:
            if record["id"] is not None:
                row = dict(record)
                del row["_total"], row["_counts"]
                for key in ("label", "error_msg", "summary"):
                    if key in row:
                        row[key] = safe_diagnostic_text(row[key])
                rows.append(row)
        # Поддержан ли точечный повтор по упавшим целям. Флаг нужен именно с
        # сервера: реестр поддерживаемых типов живёт в движке
        # (`operation_bus.retry_targets_meta`), и кнопка, которая у половины
        # типов отвечает «не поддержано», — тот же тупик, только с тапом.
        for r in rows:
            r["retry_targets_ok"] = _obus.supports_retry_failed(str(r["op_type"]))
        # Постоянная отлёжка: вместо «—» — что ферма сделала за сутки.
        # Подпись вспомогательна: её сбой не прячет список.
        tend = next((r for r in rows if r["op_type"] == "farm_tend"), None)
        if tend is not None:
            try:
                tend["farm_note"] = await farm_standing_op.day_note(pool, uid)
            except Exception as exc:
                log.warning("operations: farm day note unavailable (%s)", type(exc).__name__)
        return _json_resp({
            "operations": rows,
            "total": int(total or 0),
            "counts": grouped_counts,
            "types": types,
            "days": days,
            "op_type": (",".join(op_type_filter) if op_type_filter else None),
            "q": (_q or None),
            "has_errors": (True if _errors_only else None),
            "page": {"offset": offset, "limit": limit,
                     "has_more": (offset + len(rows or [])) < int(total or 0)},
        })

    _JOURNAL_COLS = (
        "breakdown.counts, latest.target AS event_target, latest.status AS event_status,"
        " latest.message, latest.age_s, latest.id AS event_id"
    )
    _JOURNAL_JOINS = (
        " CROSS JOIN LATERAL ("
        "  SELECT jsonb_object_agg(st, n) AS counts FROM ("
        "   SELECT st, COUNT(*) AS n FROM ("
        "    SELECT DISTINCT ON (ol.target) COALESCE(lower(ol.status), '') AS st"
        "    FROM operation_log ol WHERE ol.op_id=q.id"
        "    AND ol.target IS NOT NULL"
        "    AND lower(COALESCE(ol.status, '')) <> 'info'"
        + _obus.REAL_TARGET_SQL.replace("target", "ol.target") +
        "    ORDER BY ol.target, ol.created_at DESC, ol.id DESC"
        "   ) target_status GROUP BY st"
        "  ) states"
        " ) breakdown"
        # Keep a small PK window for the common live case. A hit
        # is already the latest for its operation; on a miss, fence
        # the existing op_id index scan instead of walking the global
        # PK through unrelated rows until one happens to match.
        " LEFT JOIN LATERAL ("
        "  SELECT COALESCE(("
        "   SELECT MAX(recent.id) FROM ("
        "    SELECT id, op_id FROM operation_log ORDER BY id DESC LIMIT 64"
        "   ) recent WHERE recent.op_id=q.id"
        "  ), ("
        "   SELECT MAX(own_log.id) FROM ("
        "    SELECT ol.id FROM operation_log ol WHERE ol.op_id=q.id OFFSET 0"
        "   ) own_log"
        "  )) AS latest_id"
        " ) latest_key ON true"
        " LEFT JOIN LATERAL ("
        "  SELECT ol.id, ol.target, ol.status, ol.message,"
        "   EXTRACT(EPOCH FROM (now() - ol.created_at))::int AS age_s"
        "  FROM operation_log ol WHERE ol.id=latest_key.latest_id AND ol.op_id=q.id LIMIT 1"
        " ) latest ON true"
    )

    def _apply_operation_journal(d, _journal, op_id):
        if d.get("journal_pruned"):
            # Retention marks the operation before deleting the log in batches.
            # Neither residual rows nor an empty log describe the full result.
            d["targets"] = None
            return
        if _journal is None:
            # An optional journal outage is not an empty target history.
            d["targets"] = None
            d["journal_unavailable"] = True
            return
        try:
            _counts = (_journal or {}).get("counts")
            if isinstance(_counts, str):
                _counts = _json.loads(_counts)
            d["targets"] = op_status.target_breakdown(
                _counts or {}, d.get("total_items"), d.get("status"), d.get("done_items"),
                lifecycle=d.get("lifecycle"))
        except Exception as _e:
            log.debug("operation_status targets op=%s: %s", op_id, _e)
            d["targets"] = None
        # Latest event still includes info: it may explain why work waits.
        try:
            _le = _journal if (_journal or {}).get("event_id") is not None else None
            if _le:
                d["last_event"] = {
                    "target": safe_diagnostic_text(str(_le.get("event_target", _le.get("target")) or ""), 64),
                    "status": str(_le.get("event_status", _le.get("status")) or "").lower(),
                    "message": (_op_errors.journal_text(str(_le["message"] or "")) or "")[:200],
                    "age_s": int(_le["age_s"] or 0),
                }
            from services import op_worker as _ow
            d["stall_min"] = int(_ow._OP_STALL_MIN)
        except Exception as _e:
            log.debug("operation_status last_event op=%s: %s", op_id, _e)

    def _operation_iso(d):
        for key in ("created_at", "started_at", "finished_at", "scheduled_for"):
            stamp = d.get(key)
            if stamp is not None and hasattr(stamp, "isoformat"):
                d[key] = stamp.isoformat()

    _OP_LIVE_FIELDS = ("id", "status", "lifecycle", "total_items", "done_items",
                       "created_at", "started_at", "finished_at", "scheduled_for")

    async def _operation_live_snapshot(op_id, uid):
        # No parameter/summary payload or independent account reads at every tick.
        # Queue state and its journal evidence are observed in one owner-scoped
        # PostgreSQL statement, even when the operation is being completed.
        try:
            row = await pool.fetchrow(
                "SELECT q.id, q.status, q.total_items, q.done_items, q.created_at,"
                " q.started_at, q.finished_at, q.scheduled_for, q.journal_pruned,"
                f" {op_status.sql_lifecycle('q.')} AS lifecycle, " + _JOURNAL_COLS
                + " FROM operation_queue q" + _JOURNAL_JOINS
                + " WHERE q.id=$1 AND q.owner_id=$2", op_id, uid)
        except Exception as exc:
            log.warning("operation_live_snapshot unavailable (%s)", type(exc).__name__)
            return _err("Статус операции временно недоступен. Попробуйте ещё раз.", 503)
        if row is None:
            return _err("Операция не найдена", 404)
        d = {key: row[key] for key in _OP_LIVE_FIELDS}
        d["journal_pruned"] = bool(row.get("journal_pruned"))
        d["operation_id"] = str(op_id)
        _operation_iso(d)
        _apply_operation_journal(d, row, op_id)
        resp = _json_resp(d)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def operation_status(request: web.Request) -> web.Response:
        """Статус одной операции (для инлайн-опроса результата после enqueue)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        op_id = validate_integer(request.match_info.get("op_id"), min_val=1)
        if op_id is None:
            return _err("Неверный идентификатор операции", 400)
        if request.query.get("view") == "live":
            return await _operation_live_snapshot(op_id, uid)
        # err_cnt — тот же счётчик упавших целей, что у списка: по нему экран
        # решает, предлагать ли «↺ Повторить» (opCanRetry). Без него карточка
        # операции, завершённой с ошибками, кнопки не показывала, а строка
        # той же операции в списке — показывала. Подзапрос — отдельной
        # переменной, основной запрос — одним литералом (храповик скоупа).
        _err_cnt = ("(SELECT COUNT(*) FROM operation_log ol "
                    "WHERE ol.op_id=q.id AND ol.status='error'"
                    + _obus.REAL_TARGET_SQL.replace("target", "ol.target") + ") AS err_cnt")
        _detail_cols = (
            "q.id, q.op_type, q.status, q.label, q.total_items, q.done_items, "
            f"{op_status.sql_lifecycle('q.')} AS lifecycle, "
            "q.params->'stopped_account_ids' AS stopped_account_ids, "
            f"{op_status.sql_error_reason('q.')} AS error_msg, "
            "q.created_at, q.started_at, q.finished_at, q.scheduled_for, q.journal_pruned, "
            "COALESCE(q.result->>'summary', q.result->>'reason') AS summary, "
            "q.result AS _result, q.params AS _params"
        )
        _owned = " WHERE q.id=$1 AND q.owner_id=$2"
        try:
            # The card's core state and target evidence must describe the same
            # instant. A worker may commit the stop while this read is on its way.
            row = await pool.fetchrow(
                "SELECT " + _detail_cols + ", " + _err_cnt + ", " + _JOURNAL_COLS
                + " FROM operation_queue q" + _JOURNAL_JOINS + _owned, op_id, uid)
        except Exception as exc:
            log.warning("operation_status: detail evidence read unavailable (%s)", type(exc).__name__)
            try:
                # Keep this read independent of operation_log, including the
                # retry count. NULL represents missing evidence, not zero.
                row = await pool.fetchrow(
                    "SELECT " + _detail_cols + ", NULL::bigint AS err_cnt"
                    + " FROM operation_queue q" + _owned, op_id, uid)
            except Exception as queue_exc:
                log.warning("operation_status: queue read unavailable (%s)", type(queue_exc).__name__)
                return _err("Статус операции временно недоступен. Попробуйте ещё раз.", 503)
        if not row:
            return _err("Операция не найдена", 404)
        d = dict(row)
        for key in ("label", "error_msg", "summary"):
            if key in d:
                d[key] = safe_diagnostic_text(d[key])
        # Internal evidence is never returned as raw fields; only the redacted
        # preview and the derived buckets go through the public response.
        journal_keys = ("counts", "event_target", "event_status", "message", "age_s", "event_id")
        pruned = bool(d.get("journal_pruned"))
        has_evidence = "counts" in d and not pruned
        if pruned:
            d["err_cnt"] = None
        fields = {key: d.pop(key, None) for key in journal_keys}
        _journal = fields if has_evidence else None
        d["operation_id"] = str(op_id)
        d["lifecycle_label"] = op_status.LIFECYCLE_LABELS.get(
            str(d.get("lifecycle") or ""), "")
        # jsonb приходит строкой (кодека json на пуле нет) — отдаём списком.
        d["stopped_account_ids"] = _obus.stopped_account_ids(
            d.get("stopped_account_ids"))
        if d.get("op_type") == "check_owned_restrictions" and op_status.is_productive(d.get("status")):
            from services.network_builder import project_pilot_enabled

            d["cleanup_available"] = project_pilot_enabled(uid)
        # Быстрые действия по ИТОГУ: раньше сводка советовала словами
        # («назначьте прокси», «проверьте права», «повторите позже»), а кнопки
        # рядом не было — совет уходил в пустоту.
        _res_raw = d.pop("_result", None)
        _prm_raw = d.pop("_params", None)
        _res = {}
        try:
            import json as _json_qa
            from services import op_quick_actions as _qa

            _res = (_res_raw if isinstance(_res_raw, dict)
                    else _json_qa.loads(_res_raw or "{}"))
            _prm = (_prm_raw if isinstance(_prm_raw, dict)
                    else _json_qa.loads(_prm_raw or "{}"))
            d["quick_actions"] = _qa.suggest(
                d.get("op_type"), d.get("status"), _res, op_id=op_id, params=_prm)
            if not has_evidence:
                d["quick_actions"] = [a for a in d["quick_actions"] if a["fn"] != "retryOp"]
            if (d.get("op_type") == "community_publish" and isinstance(_res, dict)
                    and _res.get("community_publication_unconfirmed") is True):
                d["publication_hold"] = True
                d["project_review_message"] = _obus.COMMUNITY_PUBLICATION_REVIEW_MESSAGE
                d["quick_actions"] = [a for a in d["quick_actions"] if a["fn"] != "retryOp"]
            if _qa.project_review_required(_res):
                d["project_review_required"] = True
                from services.network_builder import project_pilot_enabled

                project_id = validate_integer(str(_prm.get("project_id")), min_val=1)
                if not project_pilot_enabled(uid):
                    d["project_review_message"] = "Доступ к публикациям проекта сейчас закрыт."
                elif project_id and await pool.fetchval(
                    "SELECT 1 FROM network_instances WHERE id=$1 AND owner_id=$2", project_id, uid,
                ):
                    d["review_project_id"] = project_id
                    d["project_review_message"] = _obus.PROJECT_PUBLISH_REVIEW_MESSAGE
                else:
                    d["project_review_message"] = "Исходный проект недоступен."
        except Exception:
            log.debug("operation_status: быстрые действия недоступны op=%s", op_id)
            d["quick_actions"] = []
        # Отчёт операции, если она его собрала (полный разбор объекта — шесть
        # страниц). Экран печатает текст как ДАННЫЕ: страницы приходят уже
        # плоским текстом, теги Telegram снял исполнитель.
        _pages = _res.get("pages") if isinstance(_res, dict) else None
        if isinstance(_pages, list) and _pages:
            d["report"] = {
                "pages": [{"title": str(_pg.get("title") or "")[:80],
                           "text": str(_pg.get("text") or "")[:4000]}
                          for _pg in _pages[:12] if isinstance(_pg, dict)],
                "export": str(_res.get("export") or "")[:8000],
                "partial": bool(_res.get("partial")),
            }
        _dm_campaign = None
        _ref_row = None
        # С КАКИМИ настройками запускали: текст, цели, аккаунты, пауза.
        # Карточка этого не показывала вовсе — params до экрана не доходили, и
        # на вопрос «что я тогда запустил?» ответа не было.
        try:
            import json as _json_pv
            from services import op_params_view as _pv
            _p = _prm_raw if isinstance(_prm_raw, dict) else _json_pv.loads(_prm_raw or "{}")
            # Операция DM-кампании несёт только campaign_id: текст, аудитория,
            # лимиты и отправители — в строке кампании. Без неё карточка
            # писала «Параметров для показа нет».
            if d.get("op_type") == "dm_campaign":
                _dm_campaign = await _dm_campaign_for_op(uid, _p)
                _p_names = _dm_campaign_params(_dm_campaign)
            else:
                _p_names = _p
            # Операция, которая хранит только ссылку на свой объект (сессию
            # прогрева, сетку, кампанию ниши, план подарков): настройки — в
            # строке объекта. Таблица и колонки — из реестра, не из params.
            _ref = _pv.ref_lookup(d.get("op_type"), _p)
            if _ref:
                _ref_table, _ref_cols, _ref_id = _ref
                _ref_row = await _safe_fetchrow(
                    pool,
                    f"SELECT {', '.join(_ref_cols)} FROM {_ref_table} "
                    "WHERE id=$1 AND owner_id=$2", _ref_id, uid)
            # Резолвим id аккаунтов → имена: владелец видит «Иван (@ivan)», а не
            # «#123». Карту строит хендлер (у describe нет БД). Скоуп по owner_id.
            _acc_names: dict[int, str] = {}
            try:
                _ids: set[int] = set(_pv.ref_account_ids(d.get("op_type"), _ref_row))
                for _k in ("account_ids",):
                    _v = _p_names.get(_k)
                    if isinstance(_v, (list, tuple)):
                        for _x in _v:
                            try:
                                _ids.add(int(_x))
                            except (TypeError, ValueError):
                                pass
                for _k in ("acc_id", "account_id"):
                    try:
                        _ids.add(int(_p_names.get(_k)))
                    except (TypeError, ValueError):
                        pass
                _ids.discard(0)
                if _ids:
                    _rows = await _safe_fetch(pool,
                        "SELECT id, first_name, username, phone FROM tg_accounts "
                        "WHERE owner_id=$1 AND id = ANY($2::bigint[])",
                        uid, list(_ids))
                    for _r in (_rows or []):
                        _nm = (_r["first_name"] or "").strip() or (
                            ("@" + _r["username"]) if _r["username"] else "") or (
                            _r["phone"] or "") or f"#{_r['id']}"
                        _acc_names[int(_r["id"])] = _nm
            except Exception:
                _acc_names = {}
            if d.get("op_type") == "dm_campaign":
                from services.dm_engine import DM_DAILY_CAP_DEFAULT
                d["params_view"] = _pv.describe_dm_campaign(
                    _dm_campaign, _acc_names, DM_DAILY_CAP_DEFAULT)
            else:
                d["params_view"] = _pv.describe(d.get("op_type"), _p, _acc_names)
            if _ref_row:
                _seen = {r["label"] for r in d["params_view"]}
                d["params_view"] += [r for r in _pv.describe_ref(
                    d.get("op_type"), _ref_row, _acc_names) if r["label"] not in _seen]
            if d.get("op_type") == "strike":
                _count = _res.get("accounts_used") if isinstance(_res, dict) else None
                if type(_count) is int and _count >= 0:
                    d["params_view"].append({
                        "label": "Передано исполнителю",
                        "value": str(_count),
                    })
        except Exception:
            d["params_view"] = []
        # This is recorded claim-to-finish time, not active handler time.
        # Only a current running attempt may use the observation clock.
        # Cancellation's finished_at can mark the request, not the stop.
        from datetime import UTC, datetime

        _state = op_status.normalize(d.get("status"))
        _start, _end = d.get("started_at"), d.get("finished_at")
        _now = datetime.now(UTC)
        if _state == op_status.RUNNING and _end is None:
            _end = _now
        elif _state not in (op_status.DONE, op_status.PARTIAL, op_status.FAILED):
            _end = None
        if (isinstance(_start, datetime) and _start.utcoffset() is not None
                and isinstance(_end, datetime) and _end.utcoffset() is not None
                and _start <= _end <= _now):
            d["duration_s"] = int((_end - _start).total_seconds())
        _operation_iso(d)
        # Влияние операции на аккаунты: какие аккаунты словили FloodWait за эту
        # операцию (account_flood_log.operation_id). Замыкает петлю «операция → её
        # след на аккаунтах». Owner-scoped через join. Fail-soft.
        try:
            imp = await _safe_fetch(pool,
                """SELECT a.id, a.phone, a.first_name, a.acc_status,
                          COUNT(*) AS floods, MAX(f.actual_wait) AS max_wait
                   FROM account_flood_log f
                   JOIN tg_accounts a ON a.id = f.account_id
                   WHERE f.operation_id=$1 AND a.owner_id=$2
                   GROUP BY a.id, a.phone, a.first_name, a.acc_status
                   ORDER BY floods DESC LIMIT 20""", op_id, uid)
            d["accounts_impact"] = [dict(r) for r in (imp or [])]
        except Exception as _e:
            log.debug("operation_status impact op=%s: %s", op_id, _e)
            d["accounts_impact"] = []
        # Тот же флаг, что в списке: поддержан ли точечный повтор по упавшим
        # целям. Реестр типов — в движке, экран его не угадывает.
        d["retry_targets_ok"] = has_evidence and _obus.supports_retry_failed(str(d.get("op_type") or ""))
        _apply_operation_journal(d, _journal, op_id)
        if (not pruned and d.get("op_type") == "global_presence_channel"
                and d.get("lifecycle") == "stopped"):
            # The cancellation payload reports only the last run. Report
            # distinct outcomes in the owned journal without treating queue
            # position or unjournaled actions as confirmed results.
            states = (d.get("targets") or {}).get("states", [])
            observed = {state["key"]: state["n"] for state in states
                        if state["key"] in ("done", "failed", "needs_check")}
            if d.get("targets") is None:
                d["summary"] = "Отменено. Журнал временно недоступен, итог не подтверждён."
            elif not observed:
                d["summary"] = "Отменено. В журнале нет подтверждённых результатов."
            else:
                lines = ["Отменено."]
                for key, label in (
                    ("done", "Успешных целей по журналу"),
                    ("failed", "Ошибок по журналу"),
                    ("needs_check", "Целей требуют сверки"),
                ):
                    if key in observed:
                        lines.append(f"{label}: {observed[key]}.")
                d["summary"] = " ".join(lines)
        # Исполнители: явно выбранные аккаунты операции плюс те, кого она
        # задела флуд-паузой. Экран снимает их с операции поштучно
        # (stop_operation_accounts) — до этого ручка была, а двери к ней не
        # было ни на одном экране.
        try:
            # Отправителей DM-кампании выбирают в самой кампании, а не в
            # операции: их и показываем как выбранных. Так же — аккаунты,
            # выбранные в объекте операции (сессии прогрева, сетке).
            _ex_params = _prm_raw
            _ref_accs = _pv.ref_account_ids(d.get("op_type"), _ref_row) if _ref_row else set()
            if d.get("op_type") == "dm_campaign":
                _ex_params = _dm_campaign_params(_dm_campaign)
            elif _ref_accs:
                _ex_params = {**_row_params({"params": _prm_raw}),
                              "account_ids": sorted(_ref_accs)}
            d["executors"] = await _op_executors(
                uid, _ex_params, d.get("stopped_account_ids") or [],
                d.get("accounts_impact") or [], op_id if has_evidence else None)
        except Exception as _e:
            log.debug("operation_status executors op=%s: %s", op_id, _e)
            d["executors"] = []
        # Экран операции (ТЗ владельца): шапка, допуск исполнителей,
        # подтверждение остановки с целями и последствиями, история событий,
        # «Факты системы» отдельно от рекомендации, итог «Что получилось?».
        # Чистые функции services/op_screen.py — по уже собранному ответу.
        try:
            import json as _json_sc
            from services import op_screen as _osc
            _psc = (_prm_raw if isinstance(_prm_raw, dict)
                    else _json_sc.loads(_prm_raw or "{}"))
            from services.owner_time import owner_zone as _oz
            d["screen"] = _osc.extras(d, _psc if isinstance(_psc, dict) else {}, executor_result=_res,
                                      zone=await _oz(pool, uid),
                                      prev=await _prev_run(uid, op_id, d, _psc))
        except Exception as _e:
            log.debug("operation_status screen op=%s: %s", op_id, _e)
            d["screen"] = None
        return _json_resp(d)

    async def _prev_run(uid, op_id, d, params) -> dict | None:
        """Прошлый завершённый прогон той же работы — для «Сравнить с прошлым
        прогоном» (ТЗ 05). Предок по повтору или копии, а если его нет —
        последняя более ранняя операция того же типа и названия владельца.
        Ошибка чтения — без сравнения, экран операции от неё не падает."""
        from services import op_screen as _osc2
        if str(d.get("lifecycle") or "") not in _osc2.TERMINAL or not _osc2._dt(d.get("created_at")):
            return None
        params = params if isinstance(params, dict) else {}
        parent = 0
        for k in ("retry_of_op", "cloned_from_op", "retry_of", "source_op_id"):
            parent = validate_integer(str(params.get(k) or ""), min_val=1) or 0
            if parent:
                break
        _err = ("(SELECT COUNT(*) FROM operation_log ol WHERE ol.op_id=q.id AND ol.status='error'"
                + _obus.REAL_TARGET_SQL.replace("target", "ol.target") + ") AS err_cnt")
        try:
            row = await pool.fetchrow(
                "SELECT q.id, q.total_items, q.done_items, q.created_at, q.started_at, "
                "q.finished_at, " + _err + " FROM operation_queue q "
                "WHERE q.owner_id=$1 AND q.id<>$2 AND q.op_type=$3 AND q.finished_at IS NOT NULL "
                "AND q.created_at < $4 AND (q.id=$5 OR ($5=0 AND COALESCE(q.label,'')=$6)) "
                "ORDER BY q.created_at DESC LIMIT 1",
                uid, op_id, str(d.get("op_type") or ""), _osc2._dt(d.get("created_at")), parent,
                str(d.get("label") or ""))
        except Exception as _e:
            log.debug("operation_status prev run op=%s: %s", op_id, _e)
            return None
        return dict(row) if row else None

    async def _dm_campaign_for_op(uid, params) -> dict | None:
        """Строка DM-кампании операции (скоуп владельца) или None."""
        cid = validate_integer(str((params or {}).get("campaign_id")), min_val=1) \
            if isinstance(params, dict) else None
        if not cid:
            return None
        row = await _safe_fetchrow(
            pool,
            "SELECT id, name, text_template, target_type, total_targets, params "
            "FROM dm_campaigns WHERE id=$1 AND owner_id=$2", cid, uid)
        return dict(row) if row else None

    def _dm_campaign_params(campaign) -> dict:
        """params строки кампании словарём (jsonb приходит строкой)."""
        p = (campaign or {}).get("params") or {}
        if isinstance(p, str):
            try:
                p = _json.loads(p)
            except (TypeError, ValueError):
                p = {}
        return p if isinstance(p, dict) else {}

    async def _op_executors(uid, params_raw, stopped_ids, impact,
                            op_id: int | None = None) -> list[dict]:
        """Аккаунты операции для экрана: имя, состояние, снят ли, флуды и итог.

        Итог по аккаунту (сделано / ошибок / последняя причина) берётся из
        журнала целей, где исполнитель отметил, КТО обработал цель (колонка
        acc_id, schema_v396). Пишут её вступление и инвайт; у остальных
        операций итога нет, и экран его не рисует, а не показывает нули.
        """
        import json as _json_ex
        try:
            _p = (params_raw if isinstance(params_raw, dict)
                  else _json_ex.loads(params_raw or "{}"))
        except (TypeError, ValueError):
            _p = {}
        if not isinstance(_p, dict):
            _p = {}
        chosen: list[int] = []

        def _add(v):
            try:
                i = int(v)
            except (TypeError, ValueError):
                return
            if i > 0 and i not in chosen:
                chosen.append(i)

        for _x in (_p.get("account_ids") or []) if isinstance(
                _p.get("account_ids"), (list, tuple)) else []:
            _add(_x)
        for _k in ("acc_id", "account_id"):
            _add(_p.get(_k))
        floods = {int(a["id"]): a for a in impact if a.get("id") is not None}
        outcome: dict[int, dict] = {}
        if op_id:
            # Скоуп владельца — в самом запросе; служебные цели (промоут,
            # ссылка в ЛС) не считаются, как и везде в счётчиках целей.
            # One conclusive result per (executor, target). Keep the raw
            # history separately; a later retry/started event is not an outcome.
            # Use the journal id to break same-transaction timestamp ties.
            _rows = await _safe_fetch(pool,
                "WITH latest AS ("
                " SELECT DISTINCT ON (ol.acc_id, ol.target) ol.acc_id, ol.id,"
                "   lower(ol.status) IN ('ok','success','sent','done') AS succeeded"
                " FROM operation_log ol"
                " WHERE ol.op_id=$1 AND ol.acc_id IS NOT NULL"
                " AND lower(ol.status) IN ('ok','success','sent','done','error','fail','failed')"
                " AND EXISTS (SELECT 1 FROM operation_queue q WHERE q.id=$1 AND q.owner_id=$2)"
                + _obus.REAL_TARGET_SQL.replace("target", "ol.target") +
                " ORDER BY ol.acc_id, ol.target, ol.id DESC"
                "), totals AS ("
                " SELECT acc_id, COUNT(*) FILTER (WHERE succeeded) AS ok,"
                "   COUNT(*) FILTER (WHERE NOT succeeded) AS err,"
                "   MAX(id) FILTER (WHERE NOT succeeded) AS recent_error FROM latest GROUP BY acc_id"
                ") SELECT totals.acc_id, totals.ok, totals.err, err.message AS last_err"
                " FROM totals LEFT JOIN operation_log err ON err.id=totals.recent_error", op_id, uid)
            for _r in (_rows or []):
                outcome[int(_r["acc_id"])] = {
                    "ok": int(_r["ok"] or 0), "err": int(_r["err"] or 0),
                    "last_err": safe_diagnostic_text(_r["last_err"] or "", 200)}
        ids = list(chosen) + [i for i in floods if i not in chosen]
        ids += [i for i in outcome if i not in ids]
        if not ids:
            return []
        rows = await _safe_fetch(pool,
            "SELECT id, first_name, username, phone, acc_status "
            "FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[])",
            uid, ids[:500])
        by_id = {int(r["id"]): r for r in (rows or [])}
        stopped = {int(x) for x in stopped_ids if str(x).lstrip("-").isdigit()}
        out = []
        for i in ids[:500]:
            r = by_id.get(i)
            if r is None:
                continue
            name = ((r["first_name"] or "").strip()
                    or (("@" + r["username"]) if r["username"] else "")
                    or (r["phone"] or "") or f"#{i}")
            f = floods.get(i) or {}
            out.append({
                "id": i, "name": name, "acc_status": r["acc_status"] or "",
                "chosen": i in chosen, "stopped": i in stopped,
                "floods": int(f.get("floods") or 0),
                "max_wait": int(f.get("max_wait") or 0),
                "outcome": outcome.get(i),
            })
        # Кто подвёл операцию — наверх: больше ошибок, затем меньше сделано.
        if outcome:
            out.sort(key=lambda e: (-(e["outcome"] or {}).get("err", 0),
                                    (e["outcome"] or {}).get("ok", 0)))
        return out

    async def operation_log(request: web.Request) -> web.Response:
        """Read one owned journal page and its counters from the same snapshot."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        op_id = validate_integer(request.match_info.get("op_id"), min_val=1)
        if op_id is None:
            return _err("Неверный идентификатор операции", 400)
        limit = validate_integer(request.query.get("limit"), min_val=1, max_val=1000) or 200
        offset = validate_integer(request.query.get("offset"), max_val=1_000_000) or 0
        aliases = {"failed": "error", "fail": "error", "skip": "skipped"}
        known = ("ok", "error", "skipped", "started", "info", "retry", "timeout", "flood")
        raw_status = (request.query.get("status") or "").strip().lower()
        status = aliases.get(raw_status, raw_status)
        if status and status != "unknown" and status not in known:
            return _err("Неизвестный статус журнала", 400)
        acc_f = validate_integer(request.query.get("acc") or 0, max_val=2**63 - 1)
        if acc_f is None:
            return _err("Неверный идентификатор аккаунта", 400)
        needle = (request.query.get("q") or "").strip()[:64].lstrip("@").strip()
        # Код итога по цели (R3): ?outcome=not_found,flood_wait. Неизвестный
        # код — ошибка запроса, а не пустой список: опечатка в фильтре иначе
        # выглядела бы как «таких целей нет».
        outcome_f = _outcomes.parse_codes(request.query.get("outcome"))
        if outcome_f is None:
            return _err("Неизвестный код итога", 400)

        # Compose only fixed SQL fragments. Percent and underscore typed by
        # the owner are literal characters (for example in a @username).
        args = [op_id, uid]
        predicates = []
        if needle:
            like = re.sub(r"([\\%_])", r"\\\1", needle)
            args.append(f"%{like}%")
            predicates.append(f"(target ILIKE ${len(args)} OR message ILIKE ${len(args)})")
        if acc_f:
            args.append(acc_f)
            predicates.append(f"acc_id=${len(args)}")
        if outcome_f:
            args.append(list(outcome_f))
            predicates.append(f"{_outcomes.sql_outcome()} = ANY(${len(args)}::text[])")
        narrowed = "".join(f" AND {p}" for p in predicates)
        page_status = ""
        if status:
            args.append([*known, *aliases] if status == "unknown" else
                        [status, *(k for k, v in aliases.items() if v == status)])
            comparison = "<> ALL" if status == "unknown" else "= ANY"
            page_status = f"WHERE coalesce(lower(status),'') {comparison}(${len(args)}::text[])"
        args.extend([limit, offset])
        lim, off = f"${len(args) - 1}", f"${len(args)}"

        # Materialize narrow keys only for text search: scan the expensive
        # target/message match once, and fetch bodies for the bounded page.
        # Both the page and counts always see one committed snapshot.
        scope = "matched_once" if needle else "matching"
        try:
            entry = await pool.fetchrow(
                f"""WITH owned AS MATERIALIZED (
                        SELECT id, journal_pruned, op_type FROM operation_queue WHERE id=$1 AND owner_id=$2
                    ), matching AS NOT MATERIALIZED (
                        SELECT id, step_num, status,
                               {_outcomes.sql_outcome()} AS outcome FROM operation_log
                        WHERE op_id=(SELECT id FROM owned WHERE journal_pruned IS NOT TRUE){narrowed}
                          AND EXISTS(SELECT 1 FROM owned WHERE journal_pruned IS NOT TRUE)
                    ), matched_once AS MATERIALIZED (
                        SELECT * FROM matching
                    ), tally AS (
                        SELECT json_agg(grouped) AS counts FROM (
                            SELECT status, count(*) AS n FROM {scope} GROUP BY status
                        ) grouped
                    ), outcome_tally AS (
                        SELECT json_agg(grouped) AS counts FROM (
                            SELECT outcome, count(*) AS n FROM {scope}
                            WHERE outcome IS NOT NULL GROUP BY outcome
                        ) grouped
                    )
                    , page AS MATERIALIZED (
                        SELECT log.id,log.step_num,log.target,log.status,log.message,
                               log.created_at,log.acc_id,
                               {_outcomes.sql_outcome("log.")} AS outcome,
                               CASE WHEN btrim(log.target) ~ '^[0-9]{{1,10}}$'
                                    THEN btrim(log.target)::bigint END AS target_key
                        FROM (
                            SELECT id FROM {scope} {page_status}
                            ORDER BY step_num,id LIMIT {lim} OFFSET {off}
                        ) k JOIN operation_log log ON log.id=k.id
                        WHERE EXISTS(SELECT 1 FROM owned WHERE journal_pruned IS NOT TRUE)
                    ), keys AS (
                        SELECT acc_id AS id FROM page WHERE acc_id IS NOT NULL
                        UNION
                        SELECT target_key FROM page WHERE target_key BETWEEN 1 AND 2147483647
                    )
                    SELECT owned.journal_pruned, owned.op_type, tally.counts,
                        outcome_tally.counts AS outcome_counts,
                        (SELECT json_agg(page ORDER BY step_num,id) FROM page) AS logs,
                        (SELECT json_agg(a) FROM (
                            SELECT a.id,a.first_name,a.username,a.phone FROM tg_accounts a
                              JOIN keys k ON k.id=a.id WHERE a.owner_id=$2
                        ) a) AS labels
                    FROM owned CROSS JOIN tally CROSS JOIN outcome_tally""",
                *args,
            )
            if entry is None:
                return _err("Операция не найдена", 404)
            counts: dict[str, int] = {}
            for group in _json.loads(entry["counts"] or "[]"):
                raw = (group["status"] or "").lower()
                bucket = aliases.get(raw, raw)
                if bucket not in known:
                    bucket = "unknown"
                counts[bucket] = counts.get(bucket, 0) + group["n"]
            outcome_n = {g["outcome"]: g["n"]
                         for g in _json.loads(entry.get("outcome_counts") or "[]")}
            rows = _json.loads(entry["logs"] or "[]")
            targets = ((row["target"] or "").strip() for row in rows)
            target_ids = [validate_integer(t, min_val=1) if t.isdigit() else None for t in targets]
            accounts = _json.loads(entry["labels"] or "[]")
            labels = {a["id"]: (a["first_name"] or "").strip()
                      or (f"@{a['username']}" if a["username"] else a["phone"])
                      for a in accounts}
            # Python accepted unusual legacy forms (Unicode digits, leading
            # whitespace and long runs of zeros). Preserve those rare names
            # without a second lookup for ordinary IDs or already loaded names.
            fallback_ids = {tid for row, tid in zip(rows, target_ids)
                            if tid is not None and tid not in labels and row["target_key"] != tid}
            if fallback_ids:
                try:
                    extra = await pool.fetch(
                        "SELECT id, first_name, username, phone FROM tg_accounts "
                        "WHERE owner_id=$1 AND id=ANY($2::bigint[])", uid, list(fallback_ids))
                    labels.update({a["id"]: (a["first_name"] or "").strip()
                                   or (f"@{a['username']}" if a["username"] else a["phone"])
                                   for a in extra})
                except Exception as exc:
                    # Labels are optional. The already-read journal remains valid.
                    log.debug("operation_log legacy labels unavailable (%s)", type(exc).__name__)
        except Exception:
            log.exception("operation_log op=%s", op_id)
            return _err("Не удалось загрузить журнал. Повторите попытку.", 503)

        for row, target_id in zip(rows, target_ids):
            row.pop("id")
            row.pop("target_key")
            row["target"] = labels.get(target_id) or row["target"]
            service = _obus.SERVICE_TARGET_LABELS.get((row["target"] or "").strip())
            if service:
                # Строка о работе (флуд аккаунта, сверка), а не о человеке:
                # target остаётся служебным именем, подпись — отдельно.
                row["target_label"], row["service"] = service, True
            acc_id = row["acc_id"]
            row["acc_name"] = (labels.get(acc_id) or f"#{acc_id}") if acc_id is not None else None
            receipt = publication_evidence(entry.get("op_type"), row["status"], row["message"])
            if receipt:
                row["publication"] = receipt
            row["target"] = safe_diagnostic_text(row["target"])
            row["message"] = _op_errors.journal_text(row["message"])
            row["outcome_label"] = _outcomes.label(row.get("outcome"))
        total = sum(counts.values())
        shown_total = counts.get(status, 0) if status else total
        outcomes_out = [{"code": o.code, "label": o.label, "n": outcome_n[o.code],
                         "retryable": o.retryable}
                        for o in _outcomes.CATALOGUE if outcome_n.get(o.code)]
        if not (entry["journal_pruned"] or needle or acc_f or outcome_f):
            untouched_n = await _untouched_count(pool, op_id, entry.get("op_type"))
            # This optional count is read after the page snapshot. If pruning
            # began between the reads, an absent log is not an untouched target.
            if untouched_n and await _safe_fetchval(
                pool, "SELECT EXISTS(SELECT 1 FROM operation_queue "
                "WHERE id=$1 AND owner_id=$2 AND journal_pruned IS NOT TRUE)", op_id, uid,
            ):
                o = _outcomes.UNTOUCHED_OUTCOME
                outcomes_out.append({"code": o.code, "label": o.label, "n": untouched_n,
                                     "retryable": o.retryable})
        return _json_resp({
            "logs": rows,
            "total": total,
            "counts": counts,
            "status": status,
            "q": needle or None,
            "acc": acc_f or None,
            "outcome": list(outcome_f) or None,
            # Сводка по кодам итога в порядке справочника; коды без целей
            # не перечисляются. Последним — «без итога»: цели из списка
            # операции, до которых она не дошла (только без фильтров).
            "outcomes": outcomes_out,
            "journal_pruned": entry["journal_pruned"],
            "page": {"offset": offset, "limit": limit,
                     "has_more": offset + len(rows) < shown_total},
        })

    async def cancel_operation(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            op_id = int(request.match_info["op_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор операции", 400)
        try:
            # 'paused' обязателен: приостановленную операцию иначе нельзя было ни
            # отменить, ни снять поштучно — она навсегда висела в очереди, пока
            # пользователь не возобновит ВСЮ очередь целиком.
            # Набор состояний — дверной по умолчанию (любое нетерминальное):
            # запланированную и ждущую одобрения операцию отсюда тоже нельзя
            # было отменить, и она запускалась в своё время.
            row = await _obus.cancel(pool, op_id, uid)
            if not row:
                return _err("Операция не найдена или уже завершена", 404)
            return _json_resp({"ok": True})
        except Exception as e:
            log.warning("cancel_operation op=%d uid=%d: %s", op_id, uid, e)
            return _owner_reason.response(e, fallback="Не удалось отменить операцию")

    async def stop_operation_accounts(request: web.Request) -> web.Response:
        """Снять отдельные аккаунты с операции: {"account_ids": [..]}.

        Операция продолжается без них; идущий проход перезапускается без
        снятых аккаунтов (сделанное не повторяется). Сняты все выбранные —
        это отмена всей операции. Логика — operation_bus.stop_accounts.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            op_id = int(request.match_info["op_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор операции", 400)
        try:
            body = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        ids = body.get("account_ids") if isinstance(body, dict) else None
        if not isinstance(ids, list) or not ids or len(ids) > 500:
            return _err("Выберите аккаунты, которые снять с операции", 400)
        try:
            res = await _obus.stop_accounts(pool, op_id, uid, ids)
        except Exception as e:
            log.warning("stop_operation_accounts op=%d uid=%d: %s", op_id, uid, e)
            return _owner_reason.response(e, fallback="Не удалось снять аккаунты с операции")
        if not res.get("ok"):
            return _err(res.get("error") or "Не удалось снять аккаунты", 409)
        if res.get("unchanged"):
            return _json_resp({**res, "message": "Аккаунты уже сняты. Новый перезапуск не запрошен."})
        return _json_resp({**res, "message": (
            "Запрос на остановку сохранён: сняты все выбранные аккаунты. "
            "Подтверждённый итог проверяйте в карточке операции."
            if res.get("cancelled") else
            "Аккаунты сняты. Текущий проход останавливается и пойдёт дальше "
            "без них — уже сделанное не повторится."
            if res.get("restarting") else
            "Аккаунты сняты — операция пойдёт без них.")})

    async def pause_operation(request: web.Request) -> web.Response:
        """Приостановить ОДНУ операцию: pending → paused.

        Раньше пауза была только на всю очередь, а на экране деталей кнопка
        «⏸ Приостановить» звала cancel — операция уходила в 'cancelled'
        безвозвратно, хотя подпись обещала обратимое действие.

        Запущенную (running) паузим НА ХОДУ: ставится `pause_requested`, и
        исполнитель снимает текущий проход (см.
        op_worker._enforce_owner_stops). Сделанное не повторяется — цели
        отмечаются до действия, повторный проход идёт по журналу.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            op_id = int(request.match_info["op_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор операции", 400)
        try:
            row = await request_pause(pool, op_id, uid)
            if row is None:
                cur = await pool.fetchval(
                    "SELECT status FROM operation_queue WHERE id=$1 AND owner_id=$2",
                    op_id, uid)
                if cur is None:
                    return _err("Операция не найдена", 404)
                return _err(f"Операцию нельзя приостановить: она {op_status.label(cur)}", 409)
            if row["status"] == op_status.PAUSED:
                return _json_resp({"ok": True, "status": "paused"})
            return _json_resp({
                "ok": True, "status": "running", "pause_requested": True,
                "lifecycle": "pausing", "message": (
                    "Рассылка уже идёт. Текущий проход доиграет, и "
                    "дальше она встанет на паузу, а не начнётся заново."
                    if row["op_type"] in op_status.PAUSE_AT_PASS_END_OPS else
                    "Пауза запрошена. Останавливаем текущие действия — "
                    "операция встанет на паузу, когда исполнитель "
                    "остановится (обычно до минуты); до этого статус "
                    "«Приостанавливается»."),
            })
        except Exception as e:
            log.warning("pause_operation op=%d uid=%d: %s", op_id, uid, e)
            return _owner_reason.response(e, fallback="Не удалось приостановить операцию")

    async def resume_operation(request: web.Request) -> web.Response:
        """Возобновить ОДНУ операцию: paused → pending (воркер подхватит).

        ВРЕМЯ ЗАПУСКА НЕ ТРОГАЕМ. Раньше «возобновить» заодно снимало
        scheduled_for — как быстрый способ поторопить операцию, отложенную
        живой очередью. С тех пор для этого появилась отдельная кнопка
        «Запустить сейчас» (run_now_operation ниже), а побочный эффект у
        «возобновить» остался, и он ломал два сценария.

        1. Запланированное время владельца пропадало. Операция, заведённая на
           «завтра в 9:00», после паузы и возобновления уходила в работу
           НЕМЕДЛЕННО: пост в реальные каналы в три часа ночи, отменить уже
           нечего. Владелец при этом ничего такого не просил — он нажал
           «возобновить», а не «запустить сейчас».
        2. Отложенность, защищающая аккаунты, снималась в обход. Флуд-пауза и
           перенос при занятом флоте живут в том же scheduled_for, и пара
           «пауза → возобновить» отправляла аккаунт обратно в Telegram раньше
           срока, который Telegram сам и назначил.

        Возобновление возвращает операцию ровно в то состояние, из которого её
        приостановили. Поторопить её — явное отдельное действие. Массовое
        возобновление (resume_operations) вело себя так всегда; теперь обе
        кнопки значат одно и то же.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            op_id = int(request.match_info["op_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор операции", 400)
        try:
            resumed = await resume_one_transition(pool, op_id, uid)
            if resumed == "pending":
                return _json_resp({"ok": True, "status": "pending"})
            if resumed == "running":
                return _json_resp({
                    "ok": True, "status": "running", "pause_requested": False,
                    "message": "Пауза отменена — операция продолжит работу.",
                })
            cur = await _safe_fetchval(
                pool, "SELECT status FROM operation_queue "
                      "WHERE id=$1 AND owner_id=$2", op_id, uid)
            if cur is None:
                return _err("Операция не найдена", 404)
            return _err(f"Операция не на паузе: она {op_status.label(cur)}", 409)
        except Exception as e:
            log.warning("resume_operation op=%d uid=%d: %s", op_id, uid, e)
            return _owner_reason.response(e, fallback="Не удалось возобновить операцию")

    async def run_now_operation(request: web.Request) -> web.Response:
        """Снять будущее расписание, не пропуская защитное ожидание и согласование."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            op_id = int(request.match_info["op_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор операции", 400)
        try:
            row = await request_run_now(pool, op_id, uid)
            if not row:
                cur = await _safe_fetchval(
                    pool, "SELECT status FROM operation_queue "
                          "WHERE id=$1 AND owner_id=$2", op_id, uid)
                if cur is None:
                    return _err("Операция не найдена", 404)
                if cur == op_status.PENDING:
                    return _err("Время не изменено: ручной запуск для этой операции недоступен", 409)
                return _err(f"Операцию нельзя запустить сейчас: она {op_status.label(cur)}", 409)
            return _json_resp({"ok": True, "status": "pending"})
        except Exception as e:
            log.warning("run_now_operation op=%d uid=%d: %s", op_id, uid, e)
            return _owner_reason.response(e, fallback="Не удалось запустить операцию сейчас")

    async def clear_operations(request: web.Request) -> web.Response:
        """Очистить очередь: УДАЛИТЬ терминальные операции (done/failed/cancelled)
        владельца.

        Раньше кнопка «Очистить» на фронте слала cancel по каждой done-операции —
        а cancel_operation бьёт только по status IN ('pending','running'), т.е. для
        завершённых это no-op (404). Тост показывал число ВЫБРАННЫХ, а не реально
        удалённых → «Очищено 30», но список оставался полным. Здесь реальный DELETE
        (operation_log удаляется каскадом ON DELETE CASCADE), возвращаем факт.

        pending/running НЕ трогаем (активные операции). Скоуп по owner_id обязателен.

        ЧЕГО ЕЩЁ НЕ ТРОГАЕМ: завершённую операцию, на журнал которой опирается
        живой повтор. Журнал (operation_log) висит на строке очереди внешним
        ключом ON DELETE CASCADE, то есть удаление строки уносит и его. А повтор
        — это НОВАЯ операция, которая пропускает уже сделанное именно по журналу
        исходной (op_worker.journal_op_ids). Последовательность «повторить, а
        пока подчищу список» вполне естественная, и она стирала память о
        сделанном: повтор рассылки, вставшей на 203 адресатах из 380, уходил бы
        по всем 380 заново. Такая строка остаётся в списке до конца повтора.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            res = await pool.execute(
                "DELETE FROM operation_queue oq "
                # Все ТЕРМИНАЛЬНЫЕ (done/partial/failed/cancelled) — чтобы «Частично»
                # тоже чистилось. Раньше partial не входил, и частичные операции
                # нельзя было убрать из списка, только перезапустить (жалоба
                # владельца). Единый источник статусов — op_status.
                f"WHERE oq.owner_id=$1 AND oq.status IN {op_status.sql_terminal_list()} "
                "  AND NOT EXISTS (SELECT 1 FROM operation_queue r "
                "                   WHERE r.owner_id = oq.owner_id "
                f"                    AND r.status IN {op_status.sql_in_flight_list()} "
                "                     AND r.params->>'retry_of_op' = oq.id::text)"
                + BROADCAST_STOP_SOURCE_RETENTION_SQL + PENDING_OPERATION_RECEIPT_RETENTION_SQL, uid)
            tail = str(res).rsplit(" ", 1)[-1]
            deleted = int(tail) if tail.isdigit() else 0
            return _json_resp({"ok": True, "deleted": deleted})
        except Exception as e:
            log.warning("clear_operations uid=%d: %s", uid, e)
            return _owner_reason.response(e, fallback="Не удалось очистить")

    async def pause_operations(request: web.Request) -> web.Response:
        """Приостановить ОЧЕРЕДЬ: pending → paused.

        Честная пауза (раньше «Пауза» слала cancel по running → операции гибли в
        'cancelled', возобновить их «Старт» не мог). Воркер подхватывает только
        status='pending' (см. op_worker pickup) — значит paused не исполняется и не
        сбрасывается stale-логикой. Уже запущенные (running) доигрывают: паузить их
        нельзя без чекпоинта — пере-прогон дублировал бы действия и палил аккаунты.
        Скоуп по owner_id. Возвращаем реальное число приостановленных.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            # Queue state and its durable stop intent must commit together.
            async with pool.acquire() as conn, conn.transaction():
                res = await conn.execute(
                    "UPDATE operation_queue SET status='paused', acct_wait_since=NULL "
                    "WHERE owner_id=$1 AND status='pending'", uid)
                marker = await conn.execute(
                    "UPDATE operation_queue SET pause_requested=TRUE "
                    f"WHERE owner_id=$1 AND status IN {op_status.sql_in_flight_list()} "
                    "AND NOT pause_requested", uid)
                paused = int(res.rsplit(" ", 1)[-1])
                marked = int(marker.rsplit(" ", 1)[-1])
            return _json_resp({"ok": True, "paused": paused,
                               "pause_requested": marked})
        except Exception as e:
            log.warning("pause_operations uid=%d: %s", uid, e)
            return _owner_reason.response(e, fallback="Не удалось приостановить")

    async def resume_operations(request: web.Request) -> web.Response:
        """Возобновить приостановленные: paused → pending (воркер подхватит).

        Возвращает в очередь ИМЕННО приостановленные операции — паритет с «Пауза».
        Скоуп по owner_id, реальное число возобновлённых.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            async with pool.acquire() as conn, conn.transaction():
                res = await conn.execute(
                    "UPDATE operation_queue SET status='pending', acct_wait_since=NULL, "
                    "pause_requested=FALSE "
                    "WHERE owner_id=$1 AND status='paused'", uid)
                marker = await conn.execute(
                    "UPDATE operation_queue SET pause_requested=FALSE "
                    "WHERE owner_id=$1 AND pause_requested", uid)
                resumed = int(res.rsplit(" ", 1)[-1])
                unmarked = int(marker.rsplit(" ", 1)[-1])
            return _json_resp({"ok": True, "resumed": resumed,
                               "unmarked": unmarked})
        except Exception as e:
            log.warning("resume_operations uid=%d: %s", uid, e)
            return _owner_reason.response(e, fallback="Не удалось возобновить")

    async def operations_failures(request: web.Request) -> web.Response:
        """Что чаще всего срывается у ВЛАДЕЛЬЦА — группами «вид + причина».

        Журнал операций печатает причину поштучно, в карточке. Поэтому «одна и
        та же беда третий день подряд» и «три разные беды по разу» выглядели
        одинаково, и чинили то, что попалось на глаза последним. Движок
        группировки (`services/error_digest`) в продукте был, но его единственная
        дверь считала по всей платформе и жила в админке.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        days = validate_integer(request.query.get("days", 7), min_val=1, max_val=90)
        if days is None:
            return _err("Период — от 1 до 90 суток")
        limit = _list_limit(request, 15, 50)
        try:
            from services import error_digest

            d = await error_digest.owner_failures(pool, uid, days=days, limit=limit)
            # Итог называем ЗДЕСЬ, а не только в движке: обрезанный список
            # причин читается как «вот все мои беды», и невидимая третья
            # причина означает, что чинят не её.
            return _json_resp({
                "days": d["days"],
                "finished": d["finished"],
                "failed": d["failed"],
                "groups": d["groups"],
                "groups_total": d["groups_total"],
                "has_more": d["has_more"],
            })
        except Exception:
            log.exception("operations_failures uid=%d", uid)
            return _err("Не удалось собрать сводку сбоев", 500)

    async def retry_operation(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            op_id = int(request.match_info["op_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор операции", 400)
        try:
            # Подзапрос собирается ОТДЕЛЬНО, а основной запрос остаётся
            # одним литералом: храповик скоупа по владельцу читает SQL-литералы
            # функции и ищет в них колонку владения. Склейка через `+` разбивает
            # литерал, `owner_id` уезжает в кусок без SELECT, и ручка читается
            # как не скоупленная — хотя скоуп на месте. Первая версия этой
            # правки так и покраснела.
            _err_cnt = ("(SELECT COUNT(*) FROM operation_log ol "
                        " WHERE ol.op_id=operation_queue.id AND ol.status='error'"
                        + _obus.REAL_TARGET_SQL + ") AS err_cnt")
            row = await pool.fetchrow(
                f"SELECT op_type, params, label, status, total_items, done_items, "
                f"{op_status.sql_error_reason()} AS error_msg, "
                f"(result IS NOT NULL AND result <> 'null'::jsonb) AS stop_confirmed, "
                f"(dead_letter_receipt_due_at IS NOT NULL AND result IS NULL) AS receipt_pending, "
                f"(result->>'project_publish_scope_refused' IS NOT NULL "
                f" OR result->>'recurring_stop_reason' IS NOT NULL) AS review_required, "
                "(result->'community_publication_unconfirmed'='true'::jsonb) AS publication_hold, "
                f"{_err_cnt} "
                f"FROM operation_queue WHERE id=$1 AND owner_id=$2",
                op_id, uid)
            if not row:
                return _err("Не найдено", 404)
            # Общие запреты повтора (журнал убран, повтор уже идёт) — те же,
            # что у бота: `operation_bus.retry_blocker`.
            _blocked = await _obus.retry_blocker(pool, op_id, row)
            if _blocked:
                return _err(_blocked["reason"], 409)

            # Публикация: повторяем ТОЛЬКО упавшие каналы. Иначе успешные каналы
            # получили бы пост повторно (дубликаты). Работает и для
            # partial-success ('done' с ошибками) — паритет с ботом.
            #
            # Список упавших целей собирает operation_bus.collect_failed_targets,
            # а не запрос на месте. Тот запрос брал ВСЕ строки со status='error'
            # и не смотрел, не закрылась ли цель успехом позже: канал, упавший на
            # первой попытке и опубликованный на второй, попадал в «упавшие», и
            # повтор пытался опубликовать в него снова. Общий сборщик такие цели
            # исключает и строго разбирает формат target, отбрасывая мусор.
            if row["op_type"] in ("mass_publish", "quick_post"):
                failed_ids = [
                    int(x) for x in await _obus.collect_failed_targets(
                        pool, op_id, row["op_type"])
                ]
                if not failed_ids:
                    return _err("Нет неудавшихся каналов для повтора", 400)
                try:
                    base = row["params"] if isinstance(row["params"], dict) else _json.loads(row["params"] or "{}")
                except (TypeError, ValueError):
                    base = {}
                # Связь с исходной операцией: по ней исполнитель видит её журнал
                # и не делает второй раз то, что там уже помечено сделанным
                # (op_worker.journal_op_ids). Тот же сборщик снимает ключи
                # расписания — повтор круга автопостинга не должен заводить
                # вторую цепочку публикаций (operation_bus.params_for_retry).
                base = _obus.params_for_retry(op_id, base)
                base["channel_ids"] = failed_ids
                new_id = await _obus.submit(
                    pool, uid, row["op_type"], base,
                    total_items=len(failed_ids),
                    label=f"Повтор неудавшихся ({len(failed_ids)})")
                return _json_resp({"ok": True, "new_id": new_id, "channels": len(failed_ids)})

            # Прочие операции — повтор целиком. «Упавшая» для человека это не
            # статус в базе, а НЕДОВЕДЁННАЯ работа: инвайт останавливался на
            # 203 целях из 380 со статусом `done`, и повторить его было нечем.
            from services import operation_retry as _oretry

            _can, _why = _oretry.can_retry(
                row["status"], row["done_items"], row["total_items"], row["err_cnt"])
            if not _can:
                return _err(f"Повтор невозможен: {_why}", 409)
            try:
                _retry_params = (row["params"] if isinstance(row["params"], dict)
                                 else _json.loads(row["params"] or "{}"))
            except (TypeError, ValueError):
                _retry_params = {}
            # Связь с исходной операцией. Повтор — это НОВАЯ строка очереди с
            # новым id, а журнал уже сделанной работы лежит под СТАРЫМ id. Без
            # этой ссылки исполнитель начинал со свежим пустым журналом и честно
            # проходил весь список целей заново: рассылка, вставшая на 203
            # адресатах из 380, присылала этим 203 второе одинаковое сообщение,
            # пост уходил второй раз в каналы, которые его уже получили, а
            # создание каналов давало второй комплект. По ссылке исполнитель
            # видит журнал предка (op_worker.journal_op_ids) и доделывает
            # остаток, а не переделывает всё.
            # Тот же сборщик снимает ключи расписания: «Повторить» означает
            # «сделай эту работу ещё раз», а не «заведи второе расписание».
            _recurring = _obus.drops_recurrence(_retry_params)
            _retry_params = _obus.params_for_retry(op_id, _retry_params)
            # Метку «↻» ставит планировщик кругов; у разового повтора расписания
            # нет, и метка врала бы владельцу прямо в очереди.
            _retry_label = row["label"]
            if _recurring and isinstance(_retry_label, str) and _retry_label.endswith(" ↻"):
                _retry_label = _retry_label[:-2].rstrip()
            # Окно идемпотентности НЕ отключаем. Раньше отключали: повтор
            # считался «той же операцией с теми же params», и окно приняло бы
            # его за двойной тап. Обе половины этого рассуждения больше не
            # верны. Во-первых, дедуп ищет совпадение только среди ЖИВЫХ
            # операций ('pending'/'running'), а повторить можно лишь
            # недоведённую — то есть завершённую (operation_retry.can_retry
            # прямо отказывает операции в работе). Во-вторых, params повтора
            # несут ссылку retry_of_op, которой у исходной операции нет, так
            # что и по содержимому они уже различаются.
            #
            # Зато отключённое окно снимало защиту от двойного тапа именно там,
            # где по кнопке бьют чаще всего: владелец видит, что работа не
            # доведена, и жмёт «Повторить» дважды. Получались ДВЕ одинаковые
            # операции — двойная рассылка тем же адресатам, двойной пост в те же
            # каналы, двойной расход лимитов аккаунтов.
            # Размер повтора — ОСТАТОК работы, а не потолок предка. С
            # унаследованным потолком повтор, доделавший всё (177 целей из 380,
            # где 203 уже закрыты), по недобору прогресса объявлялся «частично
            # выполненным» — и его снова предлагали повторить: круг ложных
            # «недоведено» (operation_bus._retry_total_items).
            _retry_total = await _obus._retry_total_items(
                pool, op_id, row["total_items"])
            if int(row["total_items"] or 0) > 0 and _retry_total == 0:
                return _err("Повторять нечего: все цели уже закрыты", 409)
            try:
                new_id = await _obus.submit(
                    pool, uid, row["op_type"], _retry_params,
                    total_items=_retry_total, label=_retry_label)
            except ValueError:
                # Тип операции больше не поддерживается (переименован или убран из
                # реестра). Раньше копирование строки очереди воскрешало такую
                # операцию, и она навсегда зависала pending — воркер её не знает.
                return _err(
                    f"Тип операции «{row['op_type']}» больше не поддерживается — "
                    "повтор невозможен", 400)
            _resp = {"ok": True, "new_id": new_id}
            if _recurring:
                _resp["note"] = ("Повтор запущен один раз — расписание исходной "
                                 "операции не копируется.")
            return _json_resp(_resp)
        except (_obus.ProjectPublishReviewRequired,
                _obus.DeadLetterReceiptPending) as exc:
            # Текст НЕ берётся сырым: дверь `review_refusal_message` пропускает
            # только русские константы движка, а всё прочее сводит к общей
            # фразе. Прежняя редакция сводила к ней ВСЁ — и копия публикации
            # отвечала «откройте предпросмотр публикации проекта» там, где
            # изменился список каналов.
            log.warning("повтор отклонён: %s uid=%s", type(exc).__name__, uid)
            return _err(
                _obus.review_refusal_message(exc)
                if isinstance(exc, _obus.ProjectPublishReviewRequired)
                else _obus.DEAD_LETTER_RECEIPT_PENDING_MESSAGE, 409)
        except _obus.DeadLetterSourceBusy:
            # Текст отказа — КОНСТАНТА движка, а не текст исключения: сторож
            # русских отказов не может знать, что внутри всегда русская фраза,
            # и однажды вычисленным текстом окажется англоязычное сообщение
            # библиотеки. Плюс строка в журнал: отказ 5xx без следа — это
            # поломка, о которой не узнает никто.
            log.warning("повтор не подтверждён: источник занят uid=%s", uid)
            return _err(_obus.DEAD_LETTER_SOURCE_BUSY_MESSAGE, 503)
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("retry_operation op_id=%d uid=%d", op_id, uid)
            return _owner_reason.response(exc, fallback="Не удалось повторить")

    # Потолок массового повтора — один и для отбора, и для предпросмотра:
    # кнопка называется «перезапустить все», а за нажатие ставится не больше.
    _RETRY_BULK_CAP = 25

    async def _retry_failed_candidates(uid: int) -> list:
        """Недоведённые операции владельца за неделю — ОДНА дверь.

        Отбор и предпросмотр обязаны считать одно и то же: иначе
        подтверждение называет одно число, а операция делает другое.
        Исключение чтения наружу — вызывающий решает, чем отвечать.
        """
        from services import operation_retry as _oretry

        # Подзапрос отдельной строкой — см. комментарий в retry_operation:
        # склейка через `+` прячет owner_id от храповика скоупа.
        _err_cnt = ("(SELECT COUNT(*) FROM operation_log ol "
                    " WHERE ol.op_id=oq.id AND ol.status='error'"
                    + _obus.REAL_TARGET_SQL + ") AS err_cnt")
        rows = await pool.fetch(
            f"""SELECT oq.id, oq.op_type, oq.label, oq.status,
                      oq.done_items, oq.total_items,
                      {_err_cnt}
                 FROM operation_queue oq
                WHERE oq.owner_id=$1
                  -- 'cancelled' сюда НЕ входит: отменённое владелец гасил
                  -- сам, и массовый повтор запускал его снова (см.
                  -- operation_retry.pick_retryable). 'partial' — входит:
                  -- это и есть недоведённая работа, а раньше её не брали.
                  AND oq.status IN ('failed','partial','done')
                  -- Неподтверждённая публикация сообщества повтору не
                  -- подлежит: прежний исход неизвестен (условие канона,
                  -- перенесено сюда вместе с выносом отбора в общую дверь).
                  AND NOT (oq.op_type='community_publish' AND
                    oq.result->'community_publication_unconfirmed' IS NOT DISTINCT FROM 'true'::jsonb)
                  AND oq.created_at > now() - INTERVAL '7 days'
                  AND (oq.dead_letter_receipt_due_at IS NULL OR oq.result IS NOT NULL)
                  -- Операции, ждущие сверки после восстановления, повторять
                  -- нельзя: прежний исход неизвестен (правило рабочей ветки,
                  -- перенесено сюда вместе с выносом отбора в общую дверь).
                  AND NOT starts_with(COALESCE(oq.error_msg, ''), $2::text)
                  -- Уже перезапущенные из выборки исключаются, иначе каждое
                  -- нажатие брало ОДНИ И ТЕ ЖЕ двадцать пять новейших: дедуп
                  -- превращал их в ничто, остальные недоведённые не брались
                  -- никогда, и «нажмите ещё раз» было бы неправдой.
                  AND NOT EXISTS (
                        SELECT 1 FROM operation_queue r
                         WHERE r.owner_id=$1
                           AND r.params->>'retry_of_op' = oq.id::text)
                ORDER BY oq.created_at DESC, oq.id DESC
                LIMIT 300""", uid, op_status.RESTORE_REVIEW_MESSAGE)
        return _oretry.pick_retryable([dict(r) for r in (rows or [])])

    async def operations_retry_failed_preview(request: web.Request) -> web.Response:
        """Сколько операций возьмёт массовый повтор — ТЕМ ЖЕ отбором.

        Кнопка называлась «Перезапустить все недоведённые операции за неделю»,
        а ставит за нажатие не больше `_RETRY_BULK_CAP`: владелец соглашался
        на «все», получал двадцать пять и узнавал об остатке из ответа. Теперь
        число и потолок видны ДО тапа, и считает их та же дверь, что и сам
        повтор, — разойтись они не могут.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            candidates = await _retry_failed_candidates(uid)
        except Exception:
            log.warning("bulk retry preview: could not read candidates", exc_info=True)
            return _err("Не удалось прочитать список операций", 503)
        return _json_resp({
            "ok": True,
            "candidates": len(candidates),
            "cap": _RETRY_BULK_CAP,
            "left": max(0, len(candidates) - _RETRY_BULK_CAP),
        })

    async def operations_retry_failed(request: web.Request) -> web.Response:
        """Перезапустить все недоведённые операции разом.

        Раньше повтор был только поштучным и только для `failed`. Операция,
        закрывшаяся `done` без достижения цели (инвайт: 203 из 380), не
        перезапускалась вообще, а разбирать очередь по одной руками — не работа.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            candidates = await _retry_failed_candidates(uid)
            if not candidates:
                if await _obus.has_pending_dead_letter_receipt(pool, uid, 7 * 24):
                    return _err(_obus.DEAD_LETTER_RECEIPT_PENDING_MESSAGE, 409)
                if await _obus.has_restore_review_hold(pool, uid, 7 * 24):
                    return _err(op_status.RESTORE_REVIEW_MESSAGE, 409)
                return _json_resp({"ok": True, "retried": 0,
                                   "note": "Недоведённых операций за неделю нет"})
        except Exception:
            log.warning("bulk retry: could not read candidates", exc_info=True)
            return _err("Не удалось прочитать список операций. Повтор не запущен.", 503)
        import json as _json2

        retried, skipped = [], []
        dropped_schedules = 0
        review_required = 0
        receipts_pending = sources_busy = 0
        chosen = candidates[:_RETRY_BULK_CAP]  # потолок: не заваливаем очередь одним нажатием
        # Параметры всех выбранных операций — ОДНИМ запросом. Раньше здесь был
        # отдельный запрос на каждую: до 25 обращений к базе подряд, и владелец
        # ждал их все, прежде чем увидеть результат нажатия.
        try:
            _srcs = await _retry_sources(pool, uid, [int(c["id"]) for c in chosen])
        except Exception:
            log.warning("bulk retry: could not read sources", exc_info=True)
            return _err("Не удалось прочитать список операций. Повтор не запущен.", 503)
        for c in chosen:
            src = _srcs.get(int(c["id"]))
            if not src:
                continue
            try:
                prm = (src["params"] if isinstance(src["params"], dict)
                       else _json2.loads(src["params"] or "{}"))
            except (TypeError, ValueError):
                prm = {}
            # Общий сборщик params повтора: ставит ссылку на журнал предка (иначе
            # массовый повтор переделывал ВСЮ уже сделанную работу — до 25
            # операций за нажатие) и снимает ключи расписания. Без этого одно
            # нажатие размножало автопостинг в 25 параллельных цепочек: у круга
            # с часовым интервалом за неделю набирается больше сотни записей в
            # очереди, и каждая тащила свой `repeat_interval_min`.
            _had_schedule = _obus.drops_recurrence(prm)
            prm = _obus.params_for_retry(int(c["id"]), prm)
            _lbl = str(src["label"] or src["op_type"])
            if _lbl.endswith(" ↻"):
                _lbl = _lbl[:-2].rstrip()
            try:
                # Окно идемпотентности не отключаем — см. разбор в
                # retry_operation выше. Здесь цена двойного тапа выше всего:
                # кнопка перезапускает до 25 операций за нажатие, то есть два
                # тапа давали 50. Каждая операция дедупится по своей ссылке
                # retry_of_op, поэтому разные операции друг с другом не
                # сливаются, а повторное нажатие сливается само с собой.
                new_id = await _obus.submit(
                    pool, uid, src["op_type"], prm,
                    total_items=src["total_items"] or 0,
                    label=f"Повтор: {_lbl}")
                retried.append({"from": int(c["id"]), "new_id": new_id,
                                "reason": c["reason"]})
                # Считаем только реально поставленные: иначе цифра в ответе
                # обещала бы владельцу запуски, которых не было.
                if _had_schedule:
                    dropped_schedules += 1
            except _obus.DeadLetterReceiptPending as exc:
                receipts_pending += 1
                skipped.append({"id": int(c["id"]), "why": str(exc)})
            except _obus.DeadLetterSourceBusy as exc:
                sources_busy += 1
                skipped.append({"id": int(c["id"]), "why": str(exc)})
            except _obus.ProjectPublishReviewRequired as exc:
                review_required += 1
                skipped.append({"id": int(c["id"]), "why": str(exc)})
            except PermissionError as exc:
                skipped.append({"id": int(c["id"]), "why": str(exc)[:80]})
            except ValueError:
                skipped.append({"id": int(c["id"]),
                                "why": f"тип «{src['op_type']}» больше не поддерживается"})
        # Если по тарифу отказано ВО ВСЁМ — это отказ, а не «успех с пропусками»:
        # честный 403 с причиной, иначе платное ограничение выглядело бы как
        # молчаливое ничегонеделание. Частичный успех остаётся успехом.
        if not retried and sources_busy:
            log.warning("retry_all: источники повторов заняты")
            return _err("Не удалось подтвердить источник повтора. Повтор не запущен; попробуйте позже.", 503)
        if not retried and receipts_pending:
            return _err(_obus.DEAD_LETTER_RECEIPT_PENDING_MESSAGE, 409)
        if not retried and review_required:
            return _err(_obus.PROJECT_PUBLISH_REVIEW_MESSAGE, 409)
        if not retried and skipped:
            return _err("Повтор отклонён тарифом: " + (skipped[0]["why"] or "требуется подписка"), 403)
        # Кнопка называется «перезапустить все», а за нажатие ставится не
        # больше двадцати пяти: иначе одно нажатие заваливает очередь. Молчать
        # об остатке нельзя — владелец читает «Перезапущено 25» как «всё», и
        # недоведённые операции так и остаются недоведёнными.
        left = max(0, len(candidates) - len(chosen))
        return _json_resp({
            "ok": True, "retried": len(retried), "skipped": len(skipped),
            "candidates": len(candidates), "left": left, "items": retried[:25],
            "note": (f"Перезапущено {len(retried)}"
                     + (f", пропущено {len(skipped)}" if skipped else "")
                     + (f". Ждут сохранения итога: {receipts_pending}" if receipts_pending else "")
                     + (f". Источник временно недоступен: {sources_busy}" if sources_busy else "")
                     + (f". Нужен новый предпросмотр публикаций: {review_required}" if review_required else "")
                     + (f". Разовым запуском, без копирования расписания: "
                        f"{dropped_schedules}" if dropped_schedules else "")
                     + (f". Осталось недоведённых: {left} — нажмите ещё раз"
                        if left else "")),
        })

    async def operation_log_export(request: web.Request) -> web.Response:
        """Журнал одной операции в CSV: все цели или только неудачные.

        Ради журнала на него и смотрят: кого не пригласили, куда не ушёл пост,
        и почему. Список из окошка на экране не скопировать и не передать
        дальше — а по нему потом работают (повтор другим аккаунтом, чистка
        мёртвых целей). `?status=error` — только неудачные.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        op_id = validate_integer(request.match_info.get("op_id"), min_val=1)
        if op_id is None:
            return _err("Неверный идентификатор операции", 400)
        only_errors = (request.query.get("status") or "").strip().lower() in (
            "error", "failed", "fail")
        # A pruned journal is unavailable even while its batch deletion leaves
        # residual rows. Read ownership, marker and rows in the same snapshot.
        outcome_f = _outcomes.parse_codes(request.query.get("outcome"))
        cap = 50000
        try:
            exported = await pool.fetch(
                "SELECT owned.op_type, owned.journal_pruned, page.* "
                "FROM (SELECT id, op_type, journal_pruned FROM operation_queue "
                "WHERE id=$1 AND owner_id=$2) owned "
                "LEFT JOIN LATERAL ("
                "SELECT id AS entry_id, step_num, target, status, message, created_at, "
                f"{_outcomes.sql_outcome()} AS outcome "
                "FROM operation_log WHERE op_id=owned.id AND owned.journal_pruned IS NOT TRUE"
                + (" AND lower(status) IN ('error','failed','fail')" if only_errors else "")
                + (f" AND {_outcomes.sql_outcome()} = ANY($4::text[])" if outcome_f else "")
                + " ORDER BY step_num,id LIMIT $3) page ON true "
                "ORDER BY page.step_num,page.entry_id", op_id, uid, cap + 1 if outcome_f is not None else 0,
                *([list(outcome_f)] if outcome_f else []))
        except Exception as exc:
            log.exception("operation_log_export op=%s", op_id)
            return _owner_reason.response(exc)
        if not exported:
            return _err("Операция не найдена", 404)
        if outcome_f is None:
            return _err("Неизвестный код итога", 400)
        owns = exported[0]
        if owns["journal_pruned"]:
            return _err("Срок хранения журнала истёк. CSV недоступен.", 410)
        rows = [row for row in exported if row["entry_id"] is not None]
        # Слова итогов — из того же словаря, которым подписан журнал действий
        # на экране (services/infra_hub.RESULT_RU). Свой набор здесь говорил
        # то же самое ровно до первой правки одного из двух: выгрузка CSV и
        # экран начали бы называть один и тот же итог по-разному, а владелец
        # сверяет их глазами. Короткие формы и «запрос подготовлен» в общем
        # словаре не живут — они только здесь.
        from services.infra_hub import RESULT_RU as _result_ru

        st_ru = {**_result_ru, "fail": _result_ru["failed"],
                 "skip": _result_ru["skipped"], "started": "Запрос подготовлен"}
        header = ["Шаг", "Цель", "Статус", "Причина / сообщение", "Время", "Итог", "Код итога"]
        geo = owns.get("op_type") in GEO_CHANNEL_OPERATIONS
        if geo:
            header += ["ID созданного ресурса", "ID цели плана", "Публичный адрес"]
        data = []
        for row in rows[:cap]:
            status, message = row["status"] or "", row["message"] or ""
            receipt = publication_evidence(owns.get("op_type"), status, message)
            status_label = st_ru.get(status.lower(), status)
            if receipt:
                status_label = ("Создание записано" if receipt["channel_id"] else "Запись без чека создания")
            cells = [row["step_num"], safe_diagnostic_text(row["target"]), status_label,
                     safe_diagnostic_text(message), str(row["created_at"] or ""),
                     _outcomes.label(row.get("outcome")), row.get("outcome") or ""]
            if geo:
                cells += [receipt[key] or "" for key in ("channel_id", "target_id", "label")] if receipt else ["", "", ""]
            data.append(cells)
        if len(rows) > cap:
            data.append(["", "", "", f"Журнал длиннее {cap} строк — в файл вошли первые {cap}.", "",
                         "", ""] + (["", "", ""] if geo else []))
        name = f"operation_{op_id}_{'errors' if only_errors else 'log'}.csv"
        return _csv_resp(name, header, data)

    async def operation_report_pdf(request: web.Request) -> web.Response:
        """Отчёт по одной операции документом PDF (замысел, пункт 7).

        Итог наверху, счётчики целей — те же, что на карточке операции, затем
        неудачи и пропуски с причинами и список выполненного. Журнал целиком
        остаётся в CSV; PDF — чтобы отчёт можно было переслать и распечатать.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        op_id = validate_integer(request.match_info.get("op_id"), min_val=1)
        if op_id is None:
            return _err("Неверный идентификатор операции", 400)
        from services import operation_report_pdf as _pdf
        from services.operation_bus import OP_REGISTRY as _reg
        cap = 20000
        try:
            op = await pool.fetchrow(
                "SELECT id, op_type, label, status, result, pause_requested, total_items, done_items, "
                "created_at, started_at, finished_at, journal_pruned FROM operation_queue "
                "WHERE id=$1 AND owner_id=$2", op_id, uid)
            if not op:
                return _err("Операция не найдена", 404)
            events = [] if op["journal_pruned"] else await pool.fetch(
                "SELECT DISTINCT ON (target) target, status, message, created_at FROM operation_log "
                "WHERE op_id=$1 AND target IS NOT NULL AND lower(status) <> 'info' "
                "ORDER BY target, id DESC LIMIT $2", op_id, cap)
        except Exception as exc:
            log.exception("operation_report_pdf op=%s", op_id)
            return _owner_reason.response(exc)
        latest: dict[str, int] = {}
        for e in events:
            key = (e["status"] or "").lower()
            latest[key] = latest.get(key, 0) + 1
        lifecycle = op_status.lifecycle_state(op)
        breakdown = op_status.target_breakdown(latest, op["total_items"], op["status"],
                                               op["done_items"] or 0, lifecycle=lifecycle)
        to_state = op_status._LOG_TO_TARGET
        rows = [{"target": safe_diagnostic_text(e["target"]),
                 "state": to_state.get((e["status"] or "").lower(), "other"),
                 "message": _op_errors.journal_text(e["message"] or "")} for e in events]
        title = (op["label"] or (_reg.get(op["op_type"]) or {}).get("description") or op["op_type"])
        card = {
            "id": op["id"], "title": title, "status_label": op_status.lifecycle_label(op),
            "created_at": op["created_at"], "started_at": op["started_at"],
            "finished_at": op["finished_at"],
            "finished": lifecycle not in ("running", "pausing", "paused", "waiting", "stopping"),
            "note": ("Срок хранения журнала истёк: список целей не сохранился, "
                     "счётчики взяты из очереди." if op["journal_pruned"] else ""),
        }
        try:
            # Рисование страниц — работа процессора: не держим ею цикл событий.
            import asyncio as _asyncio
            body = await _asyncio.get_running_loop().run_in_executor(
                None, _pdf.build, card, breakdown, rows)
        except _pdf.FontMissing:
            log.error("operation_report_pdf: нет шрифта с кириллицей в образе")
            return _err("PDF сейчас недоступен. Журнал можно выгрузить в CSV.", 503)
        return web.Response(
            body=body, content_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="operation_{op_id}_report.pdf"'})

    async def operation_export(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        project_id, scope_error = await _project_scope(request, uid)
        if scope_error is not None:
            return scope_error
        args = [uid, project_id] if project_id else [uid]
        where = "owner_id=$1" + (project_predicate("") if project_id else "")
        is_json = request.query.get("format") == "json"
        target_counts = request.query.get("target_counts") == "1"
        if target_counts and not project_id:
            return _err("Подсчёт целей доступен только для выбранного проекта", 400)
        try:
            cap = 50_000
            count_column = (
                f", (SELECT COUNT(*) FROM operation_queue WHERE {where}) AS export_total"
                if is_json else ""
            )
            # Keep the existing export work and JSON field for historical
            # error events; a pruned journal has no verified count. Latest target
            # outcomes are opt-in and additionally
            # bounded before any sort, in the same snapshot.
            target_ctes = target_columns = target_joins = ""
            if target_counts:
                target_ctes = f""",
                    small_scope AS MATERIALIZED (
                        SELECT id, journal_pruned FROM selected LIMIT 101
                    ), scope_budget AS MATERIALIZED (
                        SELECT count(*) <= 100 AS allowed FROM small_scope
                    ), receipt_prefix AS MATERIALIZED (
                        SELECT ol.* FROM (
                            SELECT id FROM small_scope
                            WHERE journal_pruned IS NOT TRUE AND (SELECT allowed FROM scope_budget)
                        ) active_scope CROSS JOIN LATERAL (
                            SELECT op_id, target, status, created_at, id
                            FROM operation_log WHERE op_id=active_scope.id LIMIT 2001
                        ) ol LIMIT 2001
                    ), receipt_budget AS MATERIALIZED (
                        SELECT count(*) <= 2000 AS allowed FROM receipt_prefix
                    ), latest_targets AS (
                        SELECT DISTINCT ON (ol.op_id,ol.target) ol.op_id, lower(btrim(ol.status)) AS state
                        FROM receipt_prefix ol
                        WHERE (SELECT allowed FROM receipt_budget)
                          AND btrim(ol.target) <> '' AND lower(btrim(COALESCE(ol.status,''))) <> 'info'
                          {_obus.REAL_TARGET_SQL.replace("target", "ol.target")}
                        ORDER BY ol.op_id, ol.target, ol.created_at DESC, ol.id DESC
                    ), target_totals AS (
                        SELECT op_id,
                               count(*) FILTER (WHERE state IN ('error','failed','fail','timeout')) AS failed
                        FROM latest_targets GROUP BY op_id
                    )"""
                target_columns = """
                    , CASE WHEN scope_budget.allowed AND receipt_budget.allowed
                           AND NOT oq.targets_unverified THEN tt.failed END AS failed_targets
                    , CASE WHEN NOT scope_budget.allowed THEN 'operation_limit'
                           WHEN NOT receipt_budget.allowed THEN 'receipt_limit'
                           WHEN oq.targets_unverified OR tt.op_id IS NULL THEN 'unverified'
                           ELSE 'observed' END AS failed_targets_state"""
                target_joins = """
                    CROSS JOIN scope_budget CROSS JOIN receipt_budget
                    LEFT JOIN target_totals tt ON tt.op_id=oq.id"""
            target_policy = (
                ", (journal_pruned IS TRUE OR COALESCE(result->'journal_unavailable'='true'::jsonb,FALSE))"
                " AS targets_unverified" if target_counts else ""
            )
            rows = await pool.fetch(
                f"""WITH selected AS MATERIALIZED (
                        SELECT id, op_type, label, status, total_items, done_items,
                               COALESCE(retry_count, 0) AS retry_count, created_at, finished_at,
                               COALESCE(journal_pruned, FALSE) AS journal_pruned{target_policy}
                        FROM operation_queue WHERE {where}
                        ORDER BY created_at DESC, id DESC LIMIT ${len(args) + 1}
                    ), failures AS (
                        SELECT ol.op_id, COUNT(*) AS n
                        FROM selected JOIN operation_log ol ON ol.op_id=selected.id
                        WHERE selected.journal_pruned IS NOT TRUE AND ol.status='error' {_obus.REAL_TARGET_SQL}
                        GROUP BY ol.op_id
                    ){target_ctes}
                    SELECT oq.id, oq.op_type, oq.label, oq.status, oq.total_items, oq.done_items,
                           oq.retry_count, oq.created_at, oq.finished_at, oq.journal_pruned,
                           CASE WHEN oq.journal_pruned IS NOT TRUE THEN COALESCE(f.n, 0) END
                               AS err_cnt{count_column}{target_columns}
                    FROM selected oq LEFT JOIN failures f ON f.op_id=oq.id {target_joins}
                    ORDER BY oq.created_at DESC, oq.id DESC""",
                *args, cap if is_json else cap + 1,
            )
            if is_json:
                total = int(rows[0]["export_total"]) if rows else 0
                return _json_resp({
                    "operations": [{k: safe_diagnostic_text(v) if k == "label" else v
                                    for k, v in r.items() if k != "export_total"} for r in rows],
                    "total": total,
                    "truncated": total > len(rows),
                })
            header = ["ID", "Тип", "Метка", "Статус", "Всего", "Сделано", "Ошибок в журнале (записей)",
                      "Создано", "Завершено", "Повторов запуска"]
            data = [[
                r["id"], _obus.OP_REGISTRY.get(r["op_type"], {}).get("description") or r["op_type"],
                safe_diagnostic_text(r["label"]), op_status.label(r["status"]),
                r["total_items"] or 0, r["done_items"] or 0, r["err_cnt"],
                str(r["created_at"] or ""), str(r["finished_at"] or ""), r["retry_count"],
            ] for r in rows[:cap]]
            if target_counts:
                header += ["Ошибочных целей по журналу", "Подсчёт целей"]
                labels = {
                    "operation_limit": "Лимит операций",
                    "receipt_limit": "Лимит строк журнала",
                    "unverified": "Не подтверждено",
                    "observed": "По последним записям",
                }
                for cells, row in zip(data, rows):
                    cells.extend((row["failed_targets"], labels[row["failed_targets_state"]]))
            if len(rows) > cap:
                data.append(["", "", f"Выгрузка неполная: показаны последние {cap:,} операций.".replace(",", " ")]
                            + [""] * (len(header) - 3))
            return _csv_resp("operations.csv", header, data)
        except Exception as exc:
            log.exception("operation_export")
            return _owner_reason.response(exc)

    async def prelaunch_intelligence(request: web.Request) -> web.Response:
        """Прогноз перед запуском: риск, время, вероятность успеха, кем запускать.

        РАЗРЫВ. `services/intelligence_engine.get_pre_launch_intelligence` —
        единая оценка перед запуском: риск 0–100 с причинами и блокерами,
        прогноз (минуты, доля успеха, сколько целей дойдёт), давление на
        инфраструктуру и список аккаунтов, которыми ЛУЧШЕ запускать, с
        причиной отказа по каждому непригодному. Её зовут пять мест — и все
        пять в боте (`mass_ops`, `dm_campaigns`, `global_presence`,
        `mass_publish`, `strike`).

        Мини-апп запускал те же операции, называя в подтверждении масштаб и
        темп, но не риск и не прогноз: «сколько это займёт» и «сколько целей
        дойдёт» владелец узнавал только по факту.

        Движок fail-soft: при сбое он отдаёт go_decision=True с текстом
        «Оценка недоступна». Мы это не прячем — экран обязан отличать
        «проверено, можно» от «проверить не вышло».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        op_type = (request.query.get("op_type") or "").strip()[:64]
        if op_type not in _obus.OP_REGISTRY:
            # Реестр операций — один на продукт. Спрашивать прогноз о том, чего
            # исполнитель не умеет, бессмысленно, а молча отдать «всё хорошо»
            # про незнакомый тип — вредно.
            return _err("Неизвестный тип операции", 400)
        # Три аргумента, не четыре: `validate_integer` отдаёт None вне границ,
        # и значение по умолчанию ставим сами.
        items = validate_integer(request.query.get("items"), 1, 1_000_000) or 1
        try:
            from services import intelligence_engine as _ie
            intel = await _ie.get_pre_launch_intelligence(pool, uid, op_type, items)
        except Exception as exc:
            log.exception("prelaunch uid=%s op=%s", uid, op_type)
            return _owner_reason.response(exc)
        risk = intel.risk
        pred = intel.prediction
        return _json_resp({
            "op_type": op_type,
            # Название типа операции — из реестра, одного на продукт.
            "op_label": _obus.OP_REGISTRY[op_type].get("description") or op_type,
            "items": items,
            "go": bool(intel.go_decision),
            "go_reason": intel.go_reason or "",
            "warning": intel.warning_text or "",
            "risk": {
                "level": risk.level,
                "emoji": risk.level_emoji,
                "score": int(risk.score or 0),
                "safe": bool(risk.safe_to_proceed),
                # Причины, блокеры и советы — РУССКИЕ строки движка. Целиком,
                # без обрезки: обрезанный список блокеров — это обещание
                # «больше ничего не мешает», которого никто не давал.
                "reasons": list(risk.reasons or ()),
                "blockers": list(risk.blockers or ()),
                "recommendations": list(risk.recommendations or ()),
            },
            "prediction": {
                "minutes": int(pred.estimated_minutes or 0),
                "minutes_min": int(pred.estimated_minutes_min or 0),
                "minutes_max": int(pred.estimated_minutes_max or 0),
                "success_pct": int(round(float(pred.success_probability or 0) * 100)),
                "expected_ok": int(pred.expected_success_items or 0),
                "expected_failed": int(pred.expected_failed_items or 0),
                "confidence": pred.confidence or "low",
                "text": pred.format(),
            },
            "pressure": {
                "score": int(intel.pressure_score or 0),
                "label": intel.pressure_label or "",
                "emoji": intel.pressure_emoji or "",
            },
            "accounts": {
                "recommended": len(intel.recommended_accounts or ()),
                "total": len(intel.all_accounts or ()),
                # Почему аккаунт НЕ рекомендован — главное здесь: без этого
                # «годных 3 из 40» снова не объясняет, что лечить.
                "skipped": [
                    {"id": a.account_id, "label": a.label(),
                     "reason": a.skip_reason or ""}
                    for a in (intel.all_accounts or ())
                    if not a.recommended and a.skip_reason
                ][:50],
            },
            "proxies": {
                "recommended": len(intel.recommended_proxies or ()),
                "total": len(intel.all_proxies or ()),
            },
        })

    async def operations_health(request: web.Request) -> web.Response:
        """Сводка сбоев операций владельца за 1 или 7 дней (services/operation_health)."""
        from services import operation_health as health
        from services.op_worker import _EXECUTOR_DEAD_S, stuck_after_s

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        days = validate_integer(request.query.get("days") or "1", min_val=1, max_val=7)
        if days not in health.PERIOD_DAYS:
            return _err("Период — 1 или 7 дней", 400)
        counts = await _safe_fetch(pool, health.COUNTS_SQL, uid, days)
        in_flight = await _safe_fetch(pool, health.IN_FLIGHT_SQL, uid, int(_EXECUTOR_DEAD_S))
        no_outcome = await _safe_fetch(pool, health.NO_OUTCOME_SQL, uid, days)
        errors = await _safe_fetch(pool, health.TOP_ERRORS_SQL, uid, days)
        for e in errors:
            e["error"] = safe_diagnostic_text(e.get("error")) or ""

        def label(op_type: str) -> str:
            return (_obus.OP_REGISTRY.get(op_type) or {}).get("description") or op_type

        report = health.summarize(counts, health.stuck_ids(in_flight, stuck_after_s),
                                  no_outcome, errors, label)
        report["reasons"] = health.target_reasons(
            await _safe_fetch(pool, health.TARGET_REASONS_SQL, uid, days), label)
        bg = await _safe_fetch(pool, health.BACKGROUND_SQL, uid, days)
        for b in bg:
            b["error"] = safe_diagnostic_text(b.get("error")) or ""
        report["background"] = health.background(bg)
        report["days"] = days
        return _json_resp(report)

    app.router.add_get("/api/miniapp/operations", operations)
    app.router.add_get("/api/miniapp/operations/health", operations_health)
    app.router.add_get("/api/miniapp/operations/warmup_sessions", warmup_sessions)
    app.router.add_get("/api/miniapp/prelaunch", prelaunch_intelligence)
    app.router.add_get("/api/miniapp/operation/{op_id}", operation_status)
    app.router.add_get("/api/miniapp/operation/{op_id}/log", operation_log)
    app.router.add_get("/api/miniapp/operation/{op_id}/log.csv", operation_log_export)
    app.router.add_get("/api/miniapp/operation/{op_id}/report.pdf", operation_report_pdf)
    app.router.add_post("/api/miniapp/operation/{op_id}/cancel", cancel_operation)
    app.router.add_post("/api/miniapp/operation/{op_id}/pause", pause_operation)
    app.router.add_post("/api/miniapp/operation/{op_id}/resume", resume_operation)
    app.router.add_post("/api/miniapp/operation/{op_id}/run_now", run_now_operation)
    app.router.add_post("/api/miniapp/operation/{op_id}/stop_accounts",
                        stop_operation_accounts)
    async def _clone_source(request):
        """(uid, op_id, row) или готовый отказ — общая калитка двух ручек копии."""
        uid = _get_uid(request)
        if not uid:
            return None, _err("Unauthorized", 401)
        try:
            op_id = int(request.match_info["op_id"])
        except (KeyError, ValueError):
            return None, _err("Неверный идентификатор операции", 400)
        row = await pool.fetchrow(
            f"SELECT op_type, params, label, status, total_items, "
            f"{op_status.sql_error_reason()} AS error_msg, "
            "(result IS NOT NULL AND result <> 'null'::jsonb) AS stop_confirmed, "
            "(dead_letter_receipt_due_at IS NOT NULL AND result IS NULL) AS receipt_pending, "
            "(result->>'project_publish_scope_refused' IS NOT NULL "
            " OR result->>'recurring_stop_reason' IS NOT NULL) AS review_required, "
            "(result->'community_publication_unconfirmed'='true'::jsonb) AS publication_hold "
            "FROM operation_queue WHERE id=$1 AND owner_id=$2", op_id, uid)
        if not row:
            return None, _err("Не найдено", 404)
        stop = _obus.retry_stop_blocker(row)
        if stop:
            return None, _err(stop, 409)
        if row["op_type"] == "deploy_network" and "topology_digest" in _row_params(row):
            return None, _err("Сверьте результат и заново откройте план развёртывания проекта", 409)
        if row["op_type"] == "community_publish" and dict(row).get("publication_hold") is True:
            return None, _err(_obus.COMMUNITY_PUBLICATION_REVIEW_MESSAGE, 409)
        if dict(row).get("review_required"):
            return None, _err(_obus.PROJECT_PUBLISH_REVIEW_MESSAGE, 409)
        return (uid, op_id, row), None

    async def _live_copy(op_id: int, uid: int) -> int | None:
        """Идёт ли уже копия или повтор этой работы — тогда вторая копия ждёт.

        Та же причина, что у повтора (operation_bus.retry_blocker): вторая
        операция пошла бы ПАРАЛЛЕЛЬНО первой по тем же целям — два поста в
        канал подряд, два одинаковых сообщения человеку. Типичный путь —
        повторное нажатие «Запустить копию»: исходная операция от копии не
        меняется, и кнопка остаётся на месте. Семья — повторы (retry_of_op)
        плюс копии (cloned_from_op) этой операции.
        """
        family = await _obus.retry_family_ids(pool, op_id)
        return await pool.fetchval(
            "SELECT id FROM operation_queue "
            " WHERE owner_id = $1 AND id <> $2 AND status = ANY($3::text[]) "
            "   AND (id = ANY($4::bigint[]) OR params->>'cloned_from_op' = $5) "
            " ORDER BY id DESC LIMIT 1",
            uid, op_id, sorted(op_status.IN_FLIGHT), family, str(op_id))

    def _row_params(row) -> dict:
        try:
            p = row["params"] if isinstance(row["params"], dict) else _json.loads(row["params"] or "{}")
        except (TypeError, ValueError):
            p = {}
        return p if isinstance(p, dict) else {}

    async def operation_editable(request: web.Request) -> web.Response:
        """Что можно поправить перед «Повторить с правками».

        Копия — новый ПОЛНЫЙ прогон той же операции по тем же целям: в отличие
        от «Повторить», она не доделывает остаток, а делает всё заново. Поэтому
        вместе с полями отдаётся, по каким целям она пойдёт, — экран называет
        это до запуска.
        """
        try:
            src, refused = await _clone_source(request)
            if refused is not None:
                return refused
            uid, op_id, row = src
            from services import op_params_view as _opv
            params = _row_params(row)
            if row["op_type"] in _obus.CATALOG_PUBLICATION_TYPES and op_status.is_terminal(row["status"]):
                try:
                    await _obus.check_catalog_publish_derivation(
                        pool, uid, row["op_type"], params, op_id, copying=True,
                    )
                except _obus.ProjectPublishReviewRequired as exc:
                    return _err(str(exc), 409)
            fields = _opv.editable(row["op_type"], params)
            editable_keys = {f["key"] for f in fields}
            context = [v for v in _opv.describe(row["op_type"], params)
                       if v["label"] not in {f["label"] for f in fields}]
            can, why = True, ""
            if not op_status.is_terminal(row["status"]):
                can, why = False, "Операция ещё идёт — копию можно запустить, когда она закончится"
            else:
                live = await _live_copy(op_id, uid)
                if live:
                    can, why = False, (f"Копия или повтор этой операции уже идёт (#{int(live)}) — "
                                       "дождитесь итога, иначе вторая прошла бы те же цели параллельно")
            return _json_resp({"op_id": op_id, "op_type": row["op_type"],
                               "fields": fields, "context": context,
                               "editable_keys": sorted(editable_keys),
                               "total_items": int(row["total_items"] or 0),
                               "retarget": (_opv.retarget_field(params) or (None, None))[1],
                               "can_clone": can, "why": why})
        except Exception as exc:
            log.exception("operation_editable")
            return _owner_reason.response(exc)

    async def clone_operation(request: web.Request) -> web.Response:
        """«Повторить с правками»: та же операция заново, с поправленными полями.

        Ставится общей дверью шины (operation_bus.submit): тариф, окно двойного
        тапа, предохранитель Ban Weather и реестр типов работают как у любого
        запуска. Отметки прошлого прогона и расписание не копируются
        (op_params_view.CLONE_DROP).
        """
        try:
            data = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            return bad if bad is not None else _err("Не удалось разобрать запрос", 400)
        try:
            src, refused = await _clone_source(request)
            if refused is not None:
                return refused
            uid, op_id, row = src
            if not op_status.is_terminal(row["status"]):
                return _err("Операция ещё идёт — копию можно запустить, когда она закончится", 409)
            live = await _live_copy(op_id, uid)
            if live:
                return _err(f"Копия или повтор этой операции уже идёт (#{int(live)}) — "
                            "дождитесь итога, иначе вторая прошла бы те же цели параллельно", 409)
            from services import op_params_view as _opv
            try:
                params = _opv.clone_params(row["op_type"], _row_params(row),
                                           (data or {}).get("changes"))
            except ValueError as exc:
                return _err(str(exc), 400)
            total = int(row["total_items"] or 0)
            # Другие цели: мини-апп шлёт общий выбор (channel_select /
            # account_select), middleware services/mini_app_targets.py уже
            # превратил его в список id владельца. Копия идёт по нему.
            new_targets = [k for k, _ in _opv.RETARGET_FIELDS if k in (data or {})]
            if new_targets:
                rt = _opv.retarget_field(params)
                if rt is None or new_targets != [rt[0]]:
                    return _err("У этой операции цели задаются по-другому — на другие цели её не повторить", 400)
                old_ids = params[rt[0]]
                # Копия идёт мимо экрана запуска, а у экранов свои потолки
                # (каналов в плане, аккаунтов в волне). Шире исходной операции
                # копия не растёт сверх RETARGET_GROWTH_FLOOR: больше — с экрана.
                if len(data[rt[0]]) > max(len(old_ids), _opv.RETARGET_GROWTH_FLOOR):
                    return _err(f"Целей {len(data[rt[0]])} — больше, чем шло в этой операции "
                                f"({len(old_ids)}). Запустите с экрана действия: там свои ограничения", 400)
                params[rt[0]] = data[rt[0]]
                # Число целей пересчитываем, только если список и был целями
                # (у части операций account_ids — исполнители, а не цели).
                if total == len(old_ids):
                    total = len(data[rt[0]])
            # Ссылка на источник — чтобы вторая копия видела, что первая ещё идёт.
            # Журнал она НЕ связывает (это не retry_of_op): копия — полный прогон.
            params["cloned_from_op"] = op_id
            label = (row["label"] or "").strip()
            label = (label[:80] + " · " if label else "") + f"копия #{op_id}"
            try:
                new_id = await _obus.submit(pool, uid, row["op_type"], params,
                                            total_items=total, label=label)
            except (_obus.ProjectPublishReviewRequired,
                    _obus.DeadLetterReceiptPending) as exc:
                log.warning("повтор отклонён: %s uid=%s", type(exc).__name__, uid)
                return _err(
                    _obus.review_refusal_message(exc)
                    if isinstance(exc, _obus.ProjectPublishReviewRequired)
                    else _obus.DEAD_LETTER_RECEIPT_PENDING_MESSAGE, 409)
            except _obus.DeadLetterSourceBusy:
                log.warning("повтор не подтверждён: источник занят uid=%s", uid)
                return _err(_obus.DEAD_LETTER_SOURCE_BUSY_MESSAGE, 503)
            except PermissionError as exc:
                # Отказ по тарифу или предохранителю — не сбой: честный 403.
                return _err(str(exc) or "Требуется подписка", 403)
            except ValueError:
                return _err(f"Тип операции «{row['op_type']}» больше не поддерживается — "
                            "копию запустить нельзя", 400)
            return _json_resp({"ok": True, "new_id": new_id})
        except Exception as exc:
            log.exception("clone_operation")
            return _owner_reason.response(exc)

    async def retry_operation_targets(request: web.Request) -> web.Response:
        """Повтор ТОЛЬКО по упавшим целям операции.

        РАЗРЫВ. В мини-аппе кнопка «↺ Повтор» одна, и она ставит операцию
        ЗАНОВО целиком (`params_for_retry`). У бота рядом с ней есть вторая,
        точечная (`operation_bus.submit_retry_failed`), и её докстринг прямо
        называет цену разницы: перезапуск целиком тратит лимиты аккаунтов и
        повторно обрабатывает УСПЕШНЫЕ цели, то есть даёт дубли постов и
        повторные вступления. Повторное вступление и второй пост в ту же
        группу — это спам-сигнатура, то есть риск бана аккаунта.

        То есть на главной поверхности продукта владельцу был доступен
        дорогой повтор, а дешёвый и безопасный — только в боте. Движок, его
        проверки (`retry_blocker`), его реестр поддерживаемых типов
        (`retry_targets_meta`) и его отказы текстом существовали всё это
        время — не было двери.

        Причина отказа отдаётся как есть: «повторять нечего» и «для этого
        типа точечный повтор не поддержан» — разные ответы, и подменять их
        общим «не получилось» значит отправить человека гадать.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            op_id = int(request.match_info["op_id"])
            if not 0 < op_id < 2**63:
                raise ValueError
        except (KeyError, ValueError):
            return _err("Неверный идентификатор операции", 400)
        # Необязательное тело {"outcomes": ["flood_wait", "error"]} (R3): в
        # повтор идут только цели с этими кодами итога. Без тела — все
        # цели с ошибкой, как раньше.
        outcomes: tuple[str, ...] = ()
        if request.can_read_body:
            try:
                body = await request.json()
            except (ValueError, UnicodeDecodeError):
                return _err("Неверный JSON", 400)
            raw = body.get("outcomes") if isinstance(body, dict) else None
            if raw is not None and not isinstance(raw, list):
                return _err("Итоги для повтора переданы не списком", 400)
            parsed = _outcomes.parse_retry_codes(raw)
            if parsed is None or len(parsed) > len(_outcomes.CODES) + 1:
                return _err("Неизвестный код итога", 400)
            outcomes = parsed
        try:
            # Скоуп держит сам движок: submit_retry_failed сверяет owner_id
            # исходной операции и отвечает «Операция не найдена» на чужую.
            res = await _obus.submit_retry_failed(
                pool, uid, op_id, outcomes or None, reuse_live=True)
        except Exception as exc:
            log.exception("retry_operation_targets op_id=%d uid=%d", op_id, uid)
            return _owner_reason.response(exc)
        if not res.get("ok"):
            reason = str(res.get("reason") or "Повторять нечего")
            # 404 только для «не найдена»: остальное — осознанный отказ по
            # делу, и для экрана это разные случаи.
            status = 503 if res.get("code") == 503 else (404 if "не найдена" in reason.lower() else 409)
            return _err(reason, status)
        out = {"ok": True, "op_id": res.get("op_id"),
               "count": int(res.get("count") or 0), "outcomes": list(outcomes)}
        if res.get("duplicate"):
            out["duplicate"] = True
        return _json_resp(out)

    app.router.add_get("/api/miniapp/operation/{op_id}/editable", operation_editable)
    app.router.add_post("/api/miniapp/operation/{op_id}/clone", clone_operation)
    app.router.add_post("/api/miniapp/operation/{op_id}/retry", retry_operation)
    app.router.add_post("/api/miniapp/operation/{op_id}/retry_targets", retry_operation_targets)
    app.router.add_post("/api/miniapp/operations/clear", clear_operations)
    app.router.add_post("/api/miniapp/operations/pause", pause_operations)
    app.router.add_post("/api/miniapp/operations/resume", resume_operations)
    app.router.add_post("/api/miniapp/operations/retry_failed", operations_retry_failed)
    app.router.add_get("/api/miniapp/operations/retry_failed/preview",
                       operations_retry_failed_preview)
    # Литеральный путь — ДО шаблонного /operations/{op_id}/cleanup ниже.
    app.router.add_get("/api/miniapp/operations/failures", operations_failures)
    app.router.add_get("/api/miniapp/operations/export", operation_export)
    app.router.add_get("/api/miniapp/operations/{op_id}/cleanup", restriction_cleanup)
    app.router.add_post("/api/miniapp/operations/{op_id}/cleanup", restriction_cleanup)
