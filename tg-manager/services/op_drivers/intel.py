"""Исполнители семейства «разведка»: сбор аудитории, проверка регистрации и номеров, разбор сущностей, OSINT, разведка рекламы, сканы подарков и проверка контента на нарушения.

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import random

import asyncpg

from services import outcome_codes as _outcomes


async def _exec_compliance_scan(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Resource Compliance Scan: read-only проверка списка ресурсов на запрещённую
    тематику (CSAM/террор) через content_safety. Собирает доказательное досье —
    НЕ постит, НЕ жалуется, НЕ сносит (адресное действие оператор делает вручную,
    в т.ч. через strike_engine). Round-robin по аккаунтам, паузы между ресурсами.
    params: {resources: [ref...], per_resource_limit, acc_count}
    """
    from services import content_watch

    resources = [str(c).strip() for c in (params.get("resources") or []) if str(c).strip()]
    per_limit = max(1, min(int(params.get("per_resource_limit") or 50), 200))
    acc_count = max(1, min(int(params.get("acc_count") or 2), 10))
    if not resources:
        return {"status": "failed", "summary": "⚠️ Не указаны ресурсы для проверки"}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, action_type="parse", respect_cooldown=True)
    if not accounts:
        return {"status": "failed", "summary": "⚠️ Нет доступных аккаунтов"}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}
    accounts = accounts[:acc_count]

    resources = resources[:100]  # потолок против гигантских прогонов
    total = len(resources)
    await _w._safe_execute(pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

    flagged, clean_count, err_count = 0, 0, 0
    flagged_lines: list[str] = []
    for idx, ref in enumerate(resources, 1):
        if await _w._is_cancelled(pool, op_id):
            break
        acc = accounts[idx % len(accounts)]
        try:
            dossier = await content_watch.scan_resource(
                acc["session_str"], dict(acc), ref, limit=per_limit, low_risk=True)
            if not dossier.get("ok"):
                err_count += 1
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)", op_id, idx, ref,
                    (_jm := (dossier.get("error") or "")[:200]), _outcomes.classify_message(_jm),
                    log_ctx=f" op={op_id}", where="compliance_scan")
            elif dossier.get("verdict") == "prohibited":
                flagged += 1
                cats = ", ".join(dossier.get("categories") or [])
                first_hit = (dossier.get("hits") or [{}])[0]
                evidence = f"{first_hit.get('category_label','')}: «{first_hit.get('excerpt','')}»"
                flagged_lines.append(f"🚫 {dossier.get('resource', ref)} — {cats}")
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'flagged',$4,$5)", op_id, idx,
                    dossier.get("resource", ref), (f"[{cats}] {evidence}")[:200],
                    _outcomes.OK,
                    log_ctx=f" op={op_id}", where="compliance_scan")
            else:
                clean_count += 1
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'ok',$4,$5)", op_id, idx,
                    dossier.get("resource", ref),
                    f"чисто ({dossier.get('scanned',0)} текстов)", _outcomes.OK,
                    log_ctx=f" op={op_id}", where="compliance_scan")
        except Exception as exc:
            err_count += 1
            _w.log.warning("compliance_scan op=%d ref=%s: %s", op_id, ref, exc)
        await _w._safe_execute(pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            await asyncio.sleep(random.uniform(3, 8))  # мягкая пауза между read-only проверками

    head = (f"🛡️ Проверка на запрещёнку\n🚫 Найдено нарушений: {flagged}/{total}"
            f"\n✅ Чисто: {clean_count}" + (f"\n⚠️ Ошибок: {err_count}" if err_count else ""))
    if flagged_lines:
        head += "\n\n" + "\n".join(flagged_lines[:20])
        head += "\n\nℹ️ Досье в журнале операции. Жалобу подавайте адресно (раздел «Массовые жалобы»)."
    # Успешная единица здесь — ПРОВЕРЕННАЯ цель, и найденное нарушение тоже
    # проверка: досье собрано, работа сделана. Без `ok` скан, наткнувшийся на
    # пару недоступных целей, закрывался полным провалом вместе со всеми
    # собранными досье и вдобавок шёл в предохранитель как сбой.
    return {"status": "done", "ok": flagged + clean_count,
            "flagged": flagged, "clean": clean_count,
            "failed": err_count, "summary": head}


def parse_journal_row(result: dict, kind: str) -> "tuple[str, str]":
    """Строка журнала разбора: (статус, текст) по итогу разбора источника.

    Цель разбора — один источник, поэтому и строка одна: что нашли и сколько
    новых. Обрыв с частью базы — 'partial' (на экране «проверить»), остановка
    без результата — 'skip', пустой открытый источник — успех с нулём.
    """
    found = int(result.get("total_found", 0) or 0)
    saved = int(result.get("total_saved", 0) or 0)
    note = str(result.get("note") or "").strip()
    line = f"{kind}: найдено {found}, новых {saved}" if found else f"{kind}: найдено 0"
    status = result.get("status", "done")
    if status == "error":
        return "error", (result.get("error") or "причина неизвестна")
    if status == "cancelled":
        return ("partial", f"остановлен: {line}") if found else ("skip", "остановлен до результата")
    if result.get("partial"):
        return "partial", f"оборван: {line}" + (f". {note}" if note else "")
    if not found:
        return "ok", "источник открыт, людей не нашлось"
    return "ok", line


async def _journal_parse(pool, op_id: int, source_ref: str, result: dict, kind: str) -> None:
    """Одна строка журнала на источник разбора (вкладки «Цели» и «Исполнители»)."""
    status, message = parse_journal_row(result, kind)
    acc_id = result.get("account_id")
    if status == "error":
        await _w._journal_error(pool, op_id, 1, source_ref, message,
                                where="parse_audience", acc_id=acc_id)
    elif status == "ok":
        await _w._journal_done(pool, op_id, 1, source_ref, message, acc_id=acc_id)
    else:
        await _w._journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
            "VALUES($1,1,$2,$3,$4,$5,$6)",
            int(op_id), source_ref, status, message,
            (int(acc_id) if acc_id else None),
            # Остановил владелец — «выключено»; обрыв — по тексту причины
            # (FloodWait и т.п.), иначе «исход неизвестен».
            (_outcomes.DISABLED if status == "skip"
             else (_outcomes.classify_message(message) or _outcomes.OUTCOME_UNKNOWN)),
            log_ctx=f"[parse_journal op={op_id}]", where="parse_audience",
        )


async def _exec_parse_audience(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Парсинг аудитории канала/группы — единственный исполнитель разбора.

    params: {source_ref, parse_type, limit, days_back}

    Сюда ведут и мини-апп, и бот: у разбора одна дверь с тарифом, отменой,
    историей операции и передачей базы в инвайт/рассылку. Итог честный:
    пустой источник — «выполнено, 0», обрыв без результата — провал с
    причиной, обрыв с частью базы — частичный итог с причиной.
    """
    import html as _html

    from services import parser as _parser

    source_ref = (params.get("source_ref") or "").strip()
    parse_type = params.get("parse_type", "members")
    try:
        limit = int(params.get("limit") or 500)
    except (TypeError, ValueError):
        limit = 500
    try:
        days_back = max(1, min(365, int(params.get("days_back") or 30)))
    except (TypeError, ValueError):
        days_back = 30

    if not source_ref:
        return {"status": "failed", "summary": "⚠️ Не указан источник для разбора"}

    if limit < 1 or limit > 50000:
        limit = 500

    src = _html.escape(source_ref)
    kind = _parser.PARSE_TYPE_LABELS.get(parse_type, _parser.PARSE_TYPE_LABELS["members"])

    async def _progress(current: int, total: int) -> None:
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
            int(current), op_id, log_ctx=f"[parse_progress op={op_id}]")

    async def _stop() -> bool:
        return await _w._is_cancelled(pool, op_id)

    kw = {"limit": limit, "progress_cb": _progress, "should_stop": _stop}
    try:
        if parse_type == "active":
            result = await _parser.parse_active_users(
                pool, owner_id, source_ref, days_back=days_back, **kw)
        elif parse_type == "comments":
            result = await _parser.parse_commenters(
                pool, owner_id, source_ref, days_back=days_back, **kw)
        else:
            result = await _parser.parse_members(pool, owner_id, source_ref, **kw)
    except Exception as exc:
        _w.log.exception("_exec_parse_audience op=%d source=%s", op_id, source_ref)
        await _w._journal_error(pool, op_id, 1, source_ref,
                                _parser.explain_parse_error(exc), where="parse_audience")
        return {"status": "failed",
                "summary": f"⚠️ Разбор {src} не удался: "
                           f"{_html.escape(_parser.explain_parse_error(exc))}"}

    total_found = int(result.get("total_found", 0) or 0)
    total_saved = int(result.get("total_saved", 0) or 0)
    status = result.get("status", "done")
    note = result.get("note") or ""
    note_line = f"\n{_html.escape(note)}" if note else ""
    await _journal_parse(pool, op_id, source_ref, result, kind)

    if status == "error":
        return {
            "status": "failed",
            "summary": f"⚠️ Разбор {src} не удался: "
                       f"{_html.escape(result.get('error') or 'причина неизвестна')}",
            "reason": result.get("error") or "",
        }

    # Цель операции — то, что источник реально отдал, а не потолок из формы:
    # 300 человек в группе при лимите 500 — это полный, а не частичный разбор.
    await _w._safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1, done_items=$1 WHERE id=$2",
        total_found, op_id, log_ctx=f"[parse_done op={op_id}]")
    found_line = (f"найдено {total_found}, из них новых {total_saved}"
                  if total_found else "найдено 0")
    out = {
        "total_found": total_found,
        "total_saved": total_saved,
        # База этого запуска — все найденные (повторно найденные тоже
        # переходят в неё), поэтому передаём её целиком.
        "handoff": {"parse_run_id": result.get("run_id")},
    }
    if status == "cancelled":
        out.update(status="cancelled",
                   summary=f"🚫 Разбор {kind} {src} остановлен: {found_line}.{note_line}")
        return out
    if result.get("partial"):
        # ok>0 при status=failed → classify_final даёт «частично»: работа была,
        # но не доведена, и причина уходит владельцу.
        out.update(status="failed", ok=total_found, reason=note,
                   summary=f"⚠️ Разбор {kind} {src} оборван: {found_line}.{note_line}")
        return out
    if total_found == 0:
        out.update(status="done", ok=0,
                   summary=f"∅ Разбор {kind} {src}: источник открыт, но людей в "
                           f"нём не нашлось.{note_line}")
        return out
    out.update(status="done", ok=total_found,
               summary=f"👥 Разбор {kind} {src}: {found_line}.{note_line}")
    return out


async def _exec_reg_check(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Проверка даты регистрации пользователя / создания канала / группы.
    params: {target: "@username или ссылка"}
    """
    from services import registration_checker as _rc

    target = (params.get("target") or "").strip()
    if not target:
        return {"status": "failed", "summary": "⚠️ target не указан"}

    try:
        info = await _rc.get_entity_full_info(pool, owner_id, target)
        if not info:
            await _w._journal_error(pool, op_id, 1, target,
                                    "нет данных: нет свободных аккаунтов или объект не найден",
                                    where="reg_check")
            return {"status": "failed", "summary": f"⚠️ Не удалось получить данные для {target} (нет аккаунтов или объект не найден)"}

        await _rc.cache_result(pool, owner_id, info, info.get("name") or info.get("title"), info.get("username"))

        entity_type = info.get("entity_type", "unknown")
        name = info.get("name") or info.get("title") or target
        reg_date = info.get("exact_date") or info.get("date")
        method = info.get("method", "id_interpolation")

        date_str = reg_date.strftime("%d.%m.%Y") if reg_date else "неизвестно"
        follow_note = ""
        followed = None
        if params.get("follow") is True:
            # Наблюдение, поставленное с экрана «Наблюдение» или командой
            # /follow по незнакомому @username: номер объекта стал известен
            # только сейчас, поэтому слежение ставит сама проверка.
            from services import mini_app_entity_follows as _follows
            try:
                followed = await _follows.follow_known(
                    pool, owner_id, int(info["entity_id"]), entity_type,
                    params.get("follow_label"))
                follow_note = ("\n📌 Поставлено под наблюдение: сообщим при смене имени или юзернейма"
                               if followed else "\n👀 Уже было под наблюдением")
            except _follows.FollowRefused as exc:
                follow_note = f"\n⚠️ Под наблюдение не поставлено: {exc}"
        await _w._journal_done(pool, op_id, 1, target,
                               f"{entity_type}: дата регистрации {date_str}")
        return {
            "status": "done",
            "entity_type": entity_type,
            "name": name,
            "reg_date": reg_date.isoformat() if reg_date else None,
            "method": method,
            **({"followed": followed} if params.get("follow") is True else {}),
            "summary": (f"📅 {name} ({entity_type}): дата регистрации {date_str} [метод: {method}]"
                        + follow_note),
        }
    except Exception as exc:
        _w.log.exception("_exec_reg_check op=%d target=%s", op_id, target)
        await _w._journal_error(pool, op_id, 1, target,
                                f"проверка не прошла: {str(exc)[:200] or type(exc).__name__}",
                                where="reg_check")
        return {"status": "failed", "summary": f"⚠️ Ошибка проверки: {exc}"}


async def _exec_entity_analysis(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Полный разбор объекта Telegram: шесть страниц отчёта для мини-аппа.

    РАЗРЫВ, который это закрывает. `services/entity_analyzer.py` — полтора
    тысячи строк разбора канала и пользователя (обзор, статистика, контент,
    сеть, SEO, администраторы), и единственной дверью к нему был БОТ
    (`bot/handlers/reg_checker.py`). В мини-аппе из всего модуля была доступна
    одна дата регистрации (`reg_check`), то есть владелец, работающий с
    телефона в мини-аппе, остальных пяти страниц не видел вовсе.

    params: {target: "@username, ссылка или числовой id"}

    Почему текст страниц приводится к ПЛОСКОМУ виду. Форматтеры писались для
    Telegram и отдают его HTML (`<b>`, `<code>`, `<a href>`), а внутри —
    название канала и имена администраторов, то есть текст из Telegram. Такой
    текст — ДАННЫЕ, и вставлять его в разметку мини-аппа как HTML нельзя;
    экран печатает его через `esc()`. Поэтому теги снимаются здесь, на
    сервере, одним помощником, а не каждым экраном по-своему.
    """
    from services import entity_analyzer as _ea

    target_raw = str(params.get("target") or "").strip()
    if not target_raw:
        return {"status": "failed", "summary": "⚠️ Не указан объект для разбора"}
    # Числовой id приходит с экрана строкой, а разбор различает их: по строке
    # он ищет @имя, по числу — считает дату по интерполяции id.
    target: object = target_raw
    cleaned = target_raw.lstrip("-")
    if cleaned.isdigit():
        try:
            target = int(target_raw)
        except (TypeError, ValueError):
            target = target_raw

    try:
        data = await _ea.analyze_telegram_object(pool, owner_id, target)
    except Exception as exc:
        _w.log.exception("_exec_entity_analysis op=%d target=%s", op_id, target_raw)
        await _w._journal_error(pool, op_id, 1, target_raw,
                                f"разбор не удался: {str(exc)[:200] or type(exc).__name__}",
                                where="entity_analysis")
        return {"status": "failed",
                "summary": f"⚠️ Не удалось разобрать объект: {exc}"}

    if not isinstance(data, dict) or not data.get("entity_id"):
        # Разбор без свободного доверенного аккаунта отдаёт `_partial` без id:
        # честно говорим, чего не хватает, вместо пустого отчёта.
        await _w._journal_error(pool, op_id, 1, target_raw,
                                "разбор не удался: нет свободного доверенного аккаунта "
                                "или объект не публичный", where="entity_analysis")
        return {"status": "failed", "summary": (
            "⚠️ Разбор не удался: нужен свободный доверенный аккаунт, а объект "
            "должен быть публичным. Проверьте флот и адрес объекта.")}

    # Сборка страниц — отдельной функцией, и не для красоты: сторож глухих
    # исполнителей (tests/test_stop_reaches_every_executor_loop.py) читает
    # ЛЮБОЙ цикл в теле исполнителя как цикл по целям и требует внутри него
    # проверку отмены. Здесь цикл был по шести форматтерам в памяти, то есть
    # находка ложная, — но прятать её записью в реестр исключений хуже, чем
    # убрать цикл из исполнителя вовсе.
    # Часы в отчёте — по поясу владельца операции, как в боте.
    from services import owner_time as _ot
    _tok = _ot.set_zone(await _ot.owner_zone(pool, owner_id))
    try:
        pages = _w._entity_report_pages(_ea, data)
    finally:
        _ot.reset_zone(_tok)

    try:
        export = _w._plain_text(_ea.format_export(data))[:8000]
    except Exception:
        _w.log_exc_swallow(_w.log, "выгрузка отчёта не собралась")
        export = ""

    # Название — тоже текст из Telegram, и оно уезжает в `summary`, который
    # карточка операции печатает своим помощником разметки. Поэтому теги
    # снимаются и здесь, а не только со страниц.
    name = _w._plain_text(data.get("title") or data.get("name") or target_raw)[:120]
    etype = data.get("entity_type") or "объект"
    partial = bool(data.get("_partial"))
    head = "📋 Разбор" + (" (частичный)" if partial else "")
    await _w._journal_done(pool, op_id, 1, target_raw,
                           f"{etype}: {name} — страниц отчёта {len(pages)}"
                           + (", частичный" if partial else ""))
    return {
        "status": "done",
        "entity_id": data.get("entity_id"),
        "entity_type": etype,
        "name": name,
        "partial": partial,
        "pages": pages,
        "export": export,
        "summary": f"{head}: {name} ({etype}) — {len(pages)} страниц отчёта",
    }


def _entity_report_pages(_ea, data: dict) -> list[dict]:
    """Шесть страниц отчёта о объекте: заголовок и плоский текст.

    Одна сломанная страница не обязана ронять отчёт: остальные пять владелец
    прочитает, а про эту скажем прямо.
    """
    pages: list[dict] = []
    for idx, title in sorted(_ea.PAGE_TITLES.items()):
        fmt = _ea.PAGE_FORMATTERS.get(idx)
        if not fmt:
            continue
        try:
            text = _w._plain_text(fmt(data))
        except Exception:
            _w.log_exc_swallow(_w.log, f"страница отчёта {idx} не собралась")
            text = "Эта часть отчёта не собралась."
        pages.append({"title": title, "text": text[:4000]})
    return pages


def _plain_text(text: str) -> str:
    """Telegram-HTML → плоский текст: экран печатает его как данные.

    Порядок важен: сначала снимаем теги, потом разворачиваем сущности. В
    обратном порядке `&lt;b&gt;` превратилось бы в `<b>` и было бы снято как
    настоящий тег, то есть текст, который Telegram показывал бы буквально,
    молча исчез бы из отчёта.
    """
    import re as _re

    out = _re.sub(r"<[^>]+>", "", str(text or ""))
    for ent, ch in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'),
                    ("&#39;", "'"), ("&amp;", "&")):
        out = out.replace(ent, ch)
    return out.strip()


async def _exec_ad_intel_scan(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Сканирование канала на рекламные посты.
    params: {channel: "username"}
    """
    from services import ad_intelligence as _ai

    _given = str(params.get("channel") or "").strip()
    channel = _ai.channel_username_from(_given)
    if not channel:
        return {"status": "failed", "summary": (
            "⚠️ Укажите публичный канал: @имя или ссылку t.me/имя"
            if _given else "⚠️ Канал не указан")}

    # Одна дверь: сырой `ORDER BY last_used` брал аккаунт, не спрашивая ни о
    # кулдауне, ни о статусе, ни о живости прокси — скан уходил забаненным или
    # обесточенным аккаунтом и падал. select_account_rotated идёт через
    # select_all_active (статусы, кулдаун, мёртвый прокси) и при этом сохраняет
    # смысл прежней сортировки — размазать нагрузку, а не долбить один аккаунт.
    try:
        from services import resource_selector as _rsel
        # action_type оставлен "default" СОЗНАТЕЛЬНО: у порога доверия внутри
        # стоит COALESCE(trust_score, 0), поэтому любой положительный порог
        # выкинул бы аккаунты с ещё не измеренным доверием (NULL) — на свежем
        # флоте операция стала бы «нет аккаунтов». Миграция добавляет только
        # защиту, а не новый способ отказать.
        acc = await _rsel.select_account_rotated(pool, owner_id, action_type="default")
        account_id = int(acc["id"]) if acc else 0
    except Exception as e:
        _w.log.warning('resolve account_id failed: %s', e)
        account_id = 0

    if not account_id:
        return {"status": "failed", "summary": "⚠️ Нет активных аккаунтов для сканирования"}

    # Захват под живую сессию. Сессию поднимает не этот код, а
    # ad_intelligence.scan_channel_ads — по account_id, внутри себя. Косвенность
    # ничего не меняет: две сессии на одном auth-key дают AUTH_KEY_DUPLICATED.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    if not await _w._claim_available_accounts(op_id, [{"id": account_id}], owner_id):
        return {"status": "requeue",
                "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}

    try:
        result = await _ai.scan_channel_ads(pool, channel, account_id, owner_id)
        if result.get("status") == "error":
            _err = str(result.get('error') or 'Сканирование не удалось')
            await _w._journal_error(pool, op_id, 1, f"@{channel}", _err,
                                    where="ad_intel_scan", acc_id=account_id)
            return {"status": "failed", "summary": f"⚠️ {_err}"}

        ad_posts = result.get("ad_posts_found", 0)
        new_posts = result.get("new_ad_posts", 0)
        advs = result.get("advertisers_found", 0)
        flags = result.get("fraud_flags") or []
        summary = (f"📡 Разведка рекламы @{channel}: рекламных постов {ad_posts}"
                   f" (новых {new_posts}), рекламодателей {advs}, "
                   f"качество {float(result.get('quality_score') or 0):.0f}/100")
        if flags:
            summary += f". ⚠️ {flags[0]}"
        await _w._journal_done(
            pool, op_id, 1, f"@{channel}",
            f"рекламных постов {ad_posts} (новых {new_posts}), рекламодателей {advs}",
            acc_id=account_id)
        return {
            "status": "done",
            "channel": channel,
            "ad_posts_found": ad_posts,
            "new_ad_posts": new_posts,
            "summary": summary,
        }
    except Exception as exc:
        _w.log.exception("_exec_ad_intel_scan op=%d channel=%s", op_id, channel)
        _err = _ai.channel_open_error(channel, exc)
        await _w._journal_error(pool, op_id, 1, f"@{channel}", str(_err),
                                where="ad_intel_scan", acc_id=account_id)
        return {"status": "failed", "summary": f"⚠️ {_err}"}


def _phone_target(phone) -> str:
    """Номер в том виде, в котором он лежит в `operation_log.target`.

    Одна дверь на запись и на чтение: разойдись они, возобновление считало бы
    закрытые номера неизвестными и проверяло бы их второй раз. Голые цифры
    журнал пытается опознать как id аккаунта владельца, поэтому «+».
    """
    p = str(phone or "").strip()
    return ("+" + p) if p.isdigit() else p


async def _exec_phone_check(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Проверка номеров телефонов через Telegram ImportContacts.
    params: {phones: list[str]}
    """
    from services import phone_checker_engine as _pce

    phones = params.get("phones") or []
    if not phones:
        return {"status": "failed", "summary": "⚠️ Список номеров пуст"}

    # Одна дверь. ImportContacts — одна из самых баноопасных операций Telegram,
    # а прежний сырой выбор брал аккаунт в кулдауне после флуда, в спамблоке или
    # на мёртвом прокси: проверка либо падала, либо загоняла аккаунт глубже.
    # action_type="default" — см. пояснение про COALESCE(trust_score, 0) в
    # _exec_ad_intel_scan: порог доверия выкинул бы аккаунты с NULL-доверием.
    try:
        from services import resource_selector as _rsel
        acc_row = await _rsel.select_account_rotated(pool, owner_id, action_type="default")
    except Exception as exc:
        return {"status": "failed", "summary": f"⚠️ Ошибка получения аккаунта: {exc}"}

    if not acc_row:
        return {"status": "failed", "summary": "⚠️ Нет активных аккаунтов для проверки"}

    # Захват под живую сессию: без него операция подключала бы аккаунт,
    # который в этот момент ведёт другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    _claimed = await _w._claim_available_accounts(op_id, [acc_row], owner_id)
    if not _claimed:
        return {"status": "requeue",
                "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    acc_row = _claimed[0]

    acc = dict(acc_row)
    # Повтор операции (авто после FloodWait или ручной) запускает исполнителя
    # заново со всем списком. Для ImportContacts это не «лишняя работа», а
    # вторая самая баноопасная серия запросов тем же аккаунтом по номерам, про
    # которые ответ уже получен. Закрытые вопросы берём общей дверью:
    # `settled_targets` отбирает 'ok' (есть в Telegram) и 'skip' (нет) — и
    # фейлится ЗАКРЫТО, то есть сбой чтения уводит операцию на обычный повтор,
    # а не выдаёт «ничего не проверено».
    _closed = await _w.settled_targets(pool, op_id)
    _all = list(phones)
    phones = [p for p in _all if _w._phone_target(p) not in _closed]
    already = len(_all) - len(phones)
    if already:
        await _w._safe_execute(
            pool,
            "UPDATE operation_queue SET done_items=LEAST($2, total_items) "
            "WHERE id=$1", op_id, already)
    if not phones:
        return {"status": "done", "total": len(_all), "registered": 0,
                "not_registered": 0, "errors": 0,
                "summary": (f"📱 Все {len(_all)} номеров уже проверены в прошлый "
                            "прогон · поимённый список — в логе операции")}
    total = len(phones)
    registered = 0
    not_registered = 0
    errors = 0

    # Process in batches of 25 (Telegram limit)
    batch_size = 25
    _JQ = ("INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
           "VALUES($1,$2,$3,$4,$5,$6)")
    for i in range(0, total, batch_size):
        if await _w._is_cancelled(pool, op_id):
            break
        batch = phones[i:i + batch_size]
        # Поимённый результат, а не только счётчик. Смысл проверки — УЗНАТЬ
        # НОМЕРА, а операция отдавала «✅ 120 зарегистрированы» и ничего
        # больше: какие именно сто двадцать — владелец не мог выяснить нигде.
        # В боте список есть (там чекер зовут напрямую и отдают CSV), а через
        # операцию доезжало одно число, то есть мини-апп терял сам ответ.
        # Пишем в тот же журнал, который читают «Журнал действий» и карточка
        # операции, одной пачкой на партию (построчно — двадцать пять обходов
        # базы на каждую партию).
        rows: list[tuple] = []
        try:
            results = await _pce.check_phones_batch(acc["session_str"], acc, batch)
            for r in results:
                _ph = _w._phone_target(r.get("phone"))
                if r.get("registered") is True:
                    registered += 1
                    _who = " · ".join(x for x in (
                        ("@" + str(r["username"])) if r.get("username") else "",
                        str(r.get("first_name") or ""),
                        "Premium" if r.get("premium") else "",
                    ) if x)
                    rows.append((
                        op_id, registered + not_registered + errors, _ph, "ok",
                        ("Есть в Telegram" + (" — " + _who if _who else ""))[:500]))
                elif r.get("registered") is False:
                    not_registered += 1
                    # 'skipped', а не 'error': «номера нет в Telegram» — это
                    # ОТВЕТ проверки, а не её сбой, и отбор по исходу в журнале
                    # не должен считать такие строки неудачами.
                    # 'skip', а не 'error' и не своё слово: это тот же
                    # исход, который читает общая дверь возобновления
                    # (`settled_targets` отбирает 'ok' и 'skip').
                    rows.append((
                        op_id, registered + not_registered + errors, _ph,
                        "skip", "В Telegram не найден"))
                else:
                    errors += 1
                    rows.append((
                        op_id, registered + not_registered + errors, _ph,
                        "error", "Telegram не ответил по этому номеру"))
        except Exception as exc:
            _w.log.warning("_exec_phone_check batch error: %s", exc)
            errors += len(batch)
            # Партия не состоялась — но номера в ней есть, и без строк журнала
            # они выглядели бы как непроверенные без всякой причины. Текст
            # владельцу — только русский: `exc` уходит в лог выше.
            for _ph in batch:
                rows.append((
                    op_id, registered + not_registered + errors,
                    _w._phone_target(_ph),
                    "error", "Партию не удалось проверить — повторите позже"))
        if rows:
            await _w._journal_writemany(
                pool, _JQ, [(*r, _outcomes.infer(r[3], r[4])) for r in rows],
                log_ctx=f" op={op_id}", where="phone_check")

        # Прогресс считается НОМЕРАМИ, а не партиями. total_items — это число
        # номеров (`phone_check_submit`: total_items=len(phones)), а здесь
        # прибавлялась единица за партию из двадцати пяти: двести номеров
        # доходили до «8 из 200», и завершённая операция показывала 4 %.
        await _w._safe_execute(
            pool,
            "UPDATE operation_queue SET done_items=LEAST(done_items+$2, total_items) "
            "WHERE id=$1", op_id, len(batch)
        )
        if i + batch_size < total:
            await asyncio.sleep(3)  # Anti-flood

    return {
        "status": "done",
        "total": total,
        "registered": registered,
        "not_registered": not_registered,
        "errors": errors,
        "already": already,
        "summary": (f"📱 Проверено {total} номеров: ✅ {registered} зарегистрированы, "
                    f"❌ {not_registered} нет"
                    + (f", ⚠️ {errors} ошибок" if errors else "")
                    + (f" · ещё {already} были проверены раньше" if already else "")
                    + " · поимённый список — в логе операции"),
    }


async def _exec_osint_search(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Поиск аккаунтов по нику или почте на ~600 сайтах (модуль blackbird).
    params: {kind: 'username'|'email', query: str}

    Наружу ничего не пишет: читает публичные страницы сайтов с сервера,
    аккаунты Telegram не берёт. Найденные профили — строки журнала операции
    (target = ссылка на профиль), итог — в summary уведомления.
    """
    from services import osint_search as _osint

    try:
        kind, query = _osint.parse_query(str(params.get("query") or ""))
    except ValueError as exc:
        return {"status": "failed", "summary": f"⚠️ {exc}"}
    if params.get("kind") in ("username", "email") and params["kind"] != kind:
        return {"status": "failed", "summary": "⚠️ Вид поиска не совпадает с запросом"}

    async def _stop() -> bool:
        return await _w._is_cancelled(pool, op_id)

    try:
        data = await _osint.run_search(kind, query, should_stop=_stop)
    except _osint.SearchUnavailable as exc:
        return {"status": "failed", "summary": f"⚠️ {exc}"}
    except _osint.SearchFailed as exc:
        return {"status": "failed", "summary": f"⚠️ {exc}"}
    if data is None:
        return {"status": "cancelled", "summary": "🛑 Поиск остановлен"}

    found = _osint.found_accounts(data)
    # Журнал целиком переписывается при повторе: поиск — чтение, и прошлый
    # прогон того же запроса не должен оставлять дублей строк.
    await _w._safe_execute(pool, "DELETE FROM operation_log WHERE op_id=$1", op_id)
    if found:
        await _w._journal_writemany(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
            "VALUES($1,$2,$3,'ok',$4,'ok')",
            [(op_id, i, str(a.get("url"))[:1000], _osint.log_message(a)[:300])
             for i, a in enumerate(found, 1)],
            log_ctx=f"[osint_search op={op_id}]",
        )
    await _w._safe_execute(
        pool, "UPDATE operation_queue SET done_items=1 WHERE id=$1", op_id)
    return {
        "status": "done",
        "kind": kind,
        "query": query,
        "found": len(found),
        "summary": _osint.summary_text(kind, query, data),
    }


async def _exec_gift_scan(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Сканирование подарков во всех аккаунтах владельца.
    params: {}
    """
    from services import gift_inventory as _gi

    # Одна дверь: скан подарков поднимает сессию КАЖДОГО аккаунта, поэтому
    # забаненные и сидящие на мёртвом прокси давали гарантированную ошибку на
    # каждом — и портили счётчик исхода. action_type="default" — порог доверия
    # выкинул бы аккаунты с NULL-доверием (см. _exec_ad_intel_scan).
    try:
        from services import resource_selector as _rsel
        accounts = await _rsel.select_all_active(pool, owner_id, action_type="default",
                                              op_class="read")
    except Exception as exc:
        return {"status": "failed", "summary": f"⚠️ Ошибка получения аккаунтов: {exc}"}

    if not accounts:
        return {"status": "done", "summary": "📦 Нет активных аккаунтов для сканирования"}

    # Захват под живые сессии. Сессию каждого аккаунта поднимает
    # GiftInventoryService.scan_account_gifts по account_id — косвенно, но это
    # такая же живая сессия: без захвата аккаунт мог одновременно вести другую
    # операцию или прогрев (AUTH_KEY_DUPLICATED).
    # Освобождение — централизованно в finally _run_op_task по op_id.
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

    total_accounts = len(accounts)
    await _w._safe_execute(
            pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total_accounts, op_id)

    all_gifts: list[dict] = []
    accounts_ok = 0

    for idx, row in enumerate(accounts):
        if await _w._is_cancelled(pool, op_id):
            break
        account_id = row["id"]
        try:
            gifts = await _gi.GiftInventoryService.scan_account_gifts(pool, account_id, owner_id)
            all_gifts.extend(gifts)
            accounts_ok += 1
            await _w._journal_account_outcome(
                pool, op_id, 1, dict(row), ok=True,
                message=f"подарков найдено: {len(gifts)}")
        except Exception as exc:
            _w.log.warning("_exec_gift_scan account=%d: %s", account_id, exc)
            await _w._journal_account_outcome(
                pool, op_id, 1, dict(row), ok=False,
                message=f"скан подарков не удался: {str(exc)[:200]}")

        await _w._safe_execute(
                pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx + 1 < total_accounts:
            await asyncio.sleep(2)

    saved = 0
    if all_gifts:
        try:
            saved = await _gi.GiftInventoryService.sync_inventory_to_db(pool, owner_id, all_gifts)
        except Exception as exc:
            _w.log.warning("_exec_gift_scan sync error: %s", exc)

    failed_accounts = total_accounts - accounts_ok
    return {
        "status": "done" if accounts_ok else "failed",
        "ok": accounts_ok,
        "failed": failed_accounts,
        "accounts_scanned": accounts_ok,
        "gifts_found": len(all_gifts),
        "gifts_saved": saved,
        "summary": f"🎁 Сканирование подарков: {accounts_ok}/{total_accounts} аккаунтов, найдено {len(all_gifts)} подарков",
    }


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
