"""Исполнители семейства «боты»: фабрика ботов, профиль и правка, гео-бан, подключение и сканирование своих ботов (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import aiohttp
import asyncio
import asyncpg
import json
import random

from services import outcome_codes as _outcomes


async def _exec_bulk_bot_edit(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Выполнить массовое редактирование ботов через Bot API."""
    field = params.get("field", "")
    value = params.get("value", "")

    from database.db import fetch_bots as _fetch_bots_op
    bots_rows = await _fetch_bots_op(
        pool,
        "SELECT id, bot_id, username, token FROM managed_bots "
        "WHERE added_by=$1 AND is_active=TRUE ORDER BY id",
        owner_id,
    )
    if not bots_rows:
        return {"status": "failed", "summary": "⚠️ Правка ботов: нет активных ботов"}

    ok_count = 0
    fail_count = 0
    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2", len(bots_rows), op_id
    )

    field_to_method = {
        "name": "setMyName",
        "desc": "setMyDescription",
        "short_desc": "setMyShortDescription",
        "commands": "setMyCommands",
    }
    method = field_to_method.get(field)
    if not method:
        # Отказ ДО работы, и он обязан называться словом из op_status: «skipped»
        # для classify_final — незнакомое слово, которое оно молча игнорирует и
        # при пустых счётчиках выдаёт done, то есть владелец видел отказ как
        # выполненную операцию. Предохранитель этот отказ не считает сбоем сам:
        # признак конфигурационного отказа — пустые ok/failed.
        return {"status": "failed",
                "summary": f"⚠️ Неизвестное поле для правки ботов: {field}"}

    # Parse commands for field=commands: "/cmd - description" format
    commands_payload: list | None = None
    if field == "commands":
        commands_payload = []
        for line in (value or "").strip().splitlines():
            line = line.strip()
            if " - " in line:
                cmd_part, desc_part = line.split(" - ", 1)
                cmd = cmd_part.strip().lstrip("/")
                if cmd:
                    commands_payload.append(
                        {"command": cmd, "description": desc_part.strip()[:256]}
                    )

    async with aiohttp.ClientSession() as sess:
        for b in bots_rows:
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "failed": fail_count,
                    "summary": f"Отменено. Обновлено: {ok_count}, ошибок: {fail_count}",
                }
            try:
                if field == "commands":
                    resp = await sess.post(
                        f"https://api.telegram.org/bot{b['token']}/{method}",
                        json={"commands": commands_payload or []},
                        timeout=aiohttp.ClientTimeout(total=10),
                    )
                else:
                    param_key = (
                        "name"
                        if field == "name"
                        else "description"
                        if field == "desc"
                        else "short_description"
                    )
                    resp = await sess.post(
                        f"https://api.telegram.org/bot{b['token']}/{method}",
                        json={param_key: value},
                        timeout=aiohttp.ClientTimeout(total=10),
                    )
                data_resp = await resp.json()
                if data_resp.get("ok"):
                    ok_count += 1
                    # Цель — @username бота (а не номер строки базы), сообщение —
                    # что именно поставлено: владелец открывает строку лога и
                    # видит, какой бот и как изменён.
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                        "VALUES($1,$2,$3,'ok',$4,$5)",
                        op_id,
                        ok_count + fail_count,
                        _w._bp_bot_label(b),
                        _w._bbe_change(field, value, commands_payload), _outcomes.OK,
                        log_ctx=f" op={op_id}", where="bulk_bot_edit",
                    )
                else:
                    fail_count += 1
                    _why = str(data_resp.get("description") or "Telegram отклонил изменение")
                    _w.log.warning(
                        "op_worker bulk_bot_edit: bot=%s field=%s api_error=%s",
                        b.get("id"), field, _why,
                    )
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                        "VALUES($1,$2,$3,'error',$4,$5)",
                        op_id, ok_count + fail_count, _w._bp_bot_label(b),
                        (_jm := f"{_w._bbe_change(field, value, commands_payload)} — не вышло: {_why}"[:500]), _outcomes.classify_message(_jm),
                        log_ctx=f" op={op_id}", where="bulk_bot_edit",
                    )
            except Exception as e:
                fail_count += 1
                _w.log.warning(
                    "op_worker bulk_bot_edit: bot=%s field=%s error=%s",
                    b.get("id"),
                    field,
                    e,
                )
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, ok_count + fail_count, _w._bp_bot_label(b),
                    (_jm := f"{_w._bbe_change(field, value, commands_payload)} — не вышло: "
                    "нет ответа от Telegram"), _outcomes.classify_message(_jm),
                    log_ctx=f" op={op_id}", where="bulk_bot_edit",
                )
            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )
            await asyncio.sleep(1)

    return {
        "status": "done",
        "ok": ok_count,
        "failed": fail_count,
        "summary": f"Обновлено: {ok_count} ботов, ошибок: {fail_count}",
    }


_BBE_FIELD_LABEL = {"name": "имя", "desc": "описание",
                    "short_desc": "краткое описание", "commands": "команды"}


def _bbe_change(field: str, value: str, commands: "list | None" = None) -> str:
    """Что «Правка ботов» ставит боту — строкой для журнала операции."""
    lbl = _w._BBE_FIELD_LABEL.get(field, field)
    if field == "commands":
        cmds = ", ".join("/" + c["command"] for c in (commands or []))
        return f"{lbl}: {cmds or 'пусто'}"
    return f"{lbl}: → «{_w._bp_short(value)}»"


_BP_FIELD_LABEL = {"name": "имя", "description": "описание",
                   "short_description": "краткое описание", "greeting": "приветствие"}


def _bp_bot_label(row) -> str:
    """Как бот называется в журнале операции: @username, иначе «бот <id>».

    Раньше в журнал шёл внутренний номер строки (`managed_bots.id`), и владелец
    видел в логе «3», «4» — по такой строке не понять, какой бот изменён.
    Имя из профиля (first_name) не годится: у двух ботов оно бывает одинаковым,
    а по этой подписи повтор операции пропускает уже сделанных.
    """
    try:
        uname = (row.get("username") or "").strip().lstrip("@")
    except AttributeError:
        uname = ""
    if uname:
        return f"@{uname}"
    try:
        bid = row["bot_id"]
    except (KeyError, TypeError, IndexError):
        bid = None
    return f"бот {bid}" if bid else f"бот #{row['id']}"


def _bp_short(v, n: int = 70) -> str:
    v = " ".join(str(v or "").split())
    return (v[:n] + "…") if len(v) > n else (v or "пусто")


def _bp_diff(before: dict, after: dict) -> str:
    """«описание: «было» → «стало»» по каждому изменённому полю — для журнала.

    Владелец открывает строку лога и видит, ЧТО именно поменялось. «Было»
    берётся из снимка, который исполнитель снимает для отката ДО изменения;
    если снять не удалось, пишем только новое значение.
    """
    parts = []
    for key, new in after.items():
        if not new:
            continue
        lbl = _w._BP_FIELD_LABEL.get(key, key)
        if key in before:
            parts.append(f"{lbl}: «{_w._bp_short(before.get(key))}» → «{_w._bp_short(new)}»")
        else:
            parts.append(f"{lbl}: → «{_w._bp_short(new)}»")
    return "; ".join(parts)


_BP_METHOD_LABEL = {
    "setMyName": "Имя",
    "setMyDescription": "Описание",
    "setMyShortDescription": "Короткое описание",
}


# Частые ответы Telegram на setMy* — по-русски. Остальное показываем как есть:
# сырой текст Telegram лучше, чем голое «Ошибка», по которому ничего не понять.
_BP_KNOWN_ERRORS = (
    ("too long", "текст длиннее, чем разрешает Telegram"),
    ("not modified", "значение уже такое же"),
    ("bot was blocked", "бот заблокирован"),
    ("not found", "бот не найден в Telegram"),
    ("forbidden", "Telegram запретил действие"),
)


def _bp_reason(field: str, data: dict | None = None, exc: BaseException | None = None) -> str:
    """Причина провала одного поля профиля — человекочитаемо и КОНКРЕТНО.

    Жалоба владельца: в журнале «🟠 Ошибка; 🟠 Ошибка» и пустая карточка — не
    понять ни какое поле не применилось, ни почему. Теперь строка называет
    поле и причину: «Описание: 🟡 Нет связи с Telegram (TimeoutError)»."""
    from services import bot_health
    if exc is not None:
        detail = (str(exc) or "").strip() or type(exc).__name__
        if detail != type(exc).__name__:
            detail = f"{type(exc).__name__}: {detail}"
        kind = bot_health.classify_error(detail)
        if kind == bot_health.OTHER:
            # Исключение без ответа Telegram — почти всегда сеть/таймаут.
            kind = bot_health.NETWORK
        return f"{field}: {bot_health._LABEL[kind]} ({detail[:160]})"
    data = data or {}
    desc = str(data.get("description") or "").strip()
    code = data.get("error_code")
    kind = bot_health.classify_error(desc, code)
    label = bot_health._LABEL.get(kind, bot_health._LABEL[bot_health.OTHER])
    if kind == bot_health.FLOOD:
        from services.bot_api import retry_after_of
        ra = retry_after_of(data)
        return f"{field}: {label}" + (f" — ещё {ra} с" if ra else "")
    if kind == bot_health.UNAUTHORIZED:
        return f"{field}: {label}"
    low = desc.lower()
    ru = next((t for k, t in _w._BP_KNOWN_ERRORS if k in low), "")
    raw = desc or (f"код {code}" if code else "Telegram не объяснил причину")
    if code and desc:
        raw = f"{code}: {desc}"
    return f"{field}: {label} — " + (f"{ru} ({raw[:160]})" if ru else raw[:200])


async def _exec_bulk_bot_profile(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массово изменить ПРОФИЛЬ выбранных (или всех) ботов за один проход:
    имя, описание, короткое описание (через Bot API) и приветствие на /start
    (локальное правило auto_replies).

    params: {bot_ids?: [bot_id...], name?, description?, short_description?,
    greeting?, all?}. Пустое/отсутствующее поле — НЕ трогаем. Все активные
    боты владельца — ТОЛЬКО при явном `all: true`; без выбора и без отметки
    операция отказывается (раньше пустой bot_ids значил «все», и правка одного
    бота уходила на весь парк).

    Идемпотентно: setMy*-методы и замена приветствия приводят к тому же
    состоянию при повторе. Уже успешно обработанных ботов пропускаем по
    operation_log (completed_targets), чтобы повтор операции не бил по тем же
    ботам новым запросом и не ловил лишний FloodWait.

    Разные поля бота требуют разных прав/состояний, поэтому успех считается
    по-ботно: бот засчитан «ok» только если ВСЕ запрошенные поля применились;
    иначе — 'error' с русской причиной (отозванный токен, флуд и т.п.), и повтор
    по нему попробует снова (уже применённые поля перезапишутся тем же значением).
    """
    from services import bot_api, bot_health
    from database.db import fetch_bots as _fetch_bots_op

    name = (params.get("name") or "").strip()
    description = (params.get("description") or "").strip()
    short_description = (params.get("short_description") or "").strip()
    greeting = (params.get("greeting") or "").strip()
    # Язык профиля (вкладка «Языки бота» переносит профиль языка на другие
    # боты). '' — профиль по умолчанию, как было всегда. Код проверяется: в
    # Telegram уходят только две латинские буквы, иначе операция отказывается,
    # а не правит профиль по умолчанию вместо языка.
    language_code = str(params.get("language_code") or "").strip().lower()
    if language_code and not (len(language_code) == 2 and language_code.isascii()
                              and language_code.isalpha()):
        return {"status": "failed",
                "summary": f"⚠️ Неверный код языка «{language_code[:10]}» — профиль не меняли"}
    if language_code and greeting:
        # Приветствие — локальное правило без языка; с языком его не смешиваем.
        greeting = ""
    _lc_kw = {"language_code": language_code} if language_code else {}

    # Поля для Bot API: (метод, имя-параметра, значение). Приветствие — отдельно,
    # это не вызов Telegram, а локальное правило.
    api_fields: list[tuple[str, str, str]] = []
    if name:
        api_fields.append(("setMyName", "name", name))
    if description:
        api_fields.append(("setMyDescription", "description", description))
    if short_description:
        api_fields.append(("setMyShortDescription", "short_description", short_description))
    if not api_fields and not greeting:
        return {"status": "failed",
                "summary": "⚠️ Не задано ни одно поле профиля (имя/описание/приветствие)"}

    # Цели: выбранные боты (bot_id — публичный id, как в UI) либо все активные.
    raw_ids = params.get("bot_ids") or []
    bot_ids: list[int] = []
    for x in raw_ids:
        try:
            bot_ids.append(int(x))
        except (TypeError, ValueError):
            continue
    if not bot_ids and params.get("all") is not True:
        return {"status": "failed",
                "summary": "⚠️ Не выбран ни один бот — профиль не меняли. "
                           "Выберите ботов (или «все боты») и запустите заново"}
    if bot_ids:
        bots_rows = await _fetch_bots_op(
            pool,
            "SELECT id, bot_id, token, username FROM managed_bots "
            "WHERE added_by=$1 AND is_active=TRUE AND bot_id = ANY($2::bigint[]) ORDER BY id",
            owner_id, bot_ids,
        )
    else:
        bots_rows = await _fetch_bots_op(
            pool,
            "SELECT id, bot_id, token, username FROM managed_bots "
            "WHERE added_by=$1 AND is_active=TRUE ORDER BY id",
            owner_id,
        )
    if not bots_rows:
        return {"status": "failed", "summary": "⚠️ Нет подходящих ботов для изменения"}

    await _w._safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
        len(bots_rows), op_id,
    )
    # Что уже сделано прошлым прогоном — не трогаем повторно.
    already = await _w.completed_targets(pool, op_id)

    ok_count = 0
    fail_count = 0
    # Боты, сделанные прошлыми прогонами (рестарт воркера, повтор). Раньше они
    # двигали прогресс, но в итог не попадали: операция писала «87/87 (100%)»
    # и «обновлено 14, ошибок 7» — 66 ботов будто исчезали.
    prev_ok = 0
    async with aiohttp.ClientSession() as sess:
        for step, b in enumerate(bots_rows, start=1):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled", "ok": prev_ok + ok_count, "failed": fail_count,
                    "summary": f"Отменено. Обновлено: {prev_ok + ok_count}, "
                               f"ошибок: {fail_count}",
                }
            # Подпись бота в журнале — его @username (см. _bp_bot_label). Старый
            # номер строки тоже считается сделанным: операция, начатая до этой
            # правки, при повторе не тронет уже изменённых ботов второй раз.
            target = _w._bp_bot_label(b)
            if target in already or str(b["id"]) in already:
                prev_ok += 1
                await _w._mark_progress(pool, op_id, step)
                continue

            # Снимок «как было» для отката — ДО изменения. Читаем текущие значения
            # ТОЛЬКО изменяемых полей; если снять не удалось, меняем всё равно
            # (этот бот просто не попадёт в откат), но это логируем.
            _before: dict = {}
            try:
                # Профиль языка снимается ключами «name:de» — тот же формат, что
                # у «Клона и адаптации»: общий откат (clone_adapt_engine.
                # restore_calls) вернёт профиль ТОГО ЖЕ языка, а не по умолчанию.
                _sfx = f":{language_code}" if language_code else ""
                if name:
                    _before["name" + _sfx] = await bot_api.get_my_name(
                        sess, b["token"], language_code)
                if description:
                    _before["description" + _sfx] = await bot_api.get_my_description(
                        sess, b["token"], language_code)
                if short_description:
                    _before["short_description" + _sfx] = (
                        await bot_api.get_my_short_description(
                            sess, b["token"], language_code))
                if greeting:
                    _before["greeting"] = await pool.fetchval(
                        "SELECT response_text FROM auto_replies WHERE bot_id=$1 "
                        "AND trigger_type='start' ORDER BY id LIMIT 1", b["bot_id"]) or ""
                await pool.execute(
                    "INSERT INTO bulk_edit_snapshots(owner_id, op_id, entity_type, target_id, before) "
                    "VALUES($1,$2,'bot',$3,$4::jsonb)",
                    owner_id, op_id, b["bot_id"], json.dumps(_before, ensure_ascii=False))
            except Exception as _se:  # noqa: BLE001 — снимок best-effort, апдейт важнее
                _w.log.warning("bulk_bot_profile: снимок для отката не снят bot=%s: %s",
                            b.get("bot_id"), _se)

            reasons: list[str] = []
            for method, pkey, val in api_fields:
                _field = _w._BP_METHOD_LABEL.get(method, method)
                try:
                    data = await bot_api._call(sess, b["token"], method, **{pkey: val}, **_lc_kw)
                    # Короткий флуд Telegram (setMy* лимитирован сильнее
                    # прочих методов) — отсыпаем и пробуем поле ещё раз, а не
                    # записываем бота в ошибки, которые потом добивать вручную.
                    if not data.get("ok") and bot_health.classify_error(
                            data.get("description", ""),
                            data.get("error_code")) == bot_health.FLOOD:
                        _ra = bot_api.retry_after_of(data) or 5
                        if _ra <= 30:
                            await asyncio.sleep(_ra + 1)
                            data = await bot_api._call(
                                sess, b["token"], method, **{pkey: val}, **_lc_kw)
                except Exception as e:  # noqa: BLE001 — любая ошибка = провал поля, не всей операции
                    reasons.append(_w._bp_reason(_field, exc=e))
                    _w.log.warning("bulk_bot_profile: bot=%s %s error=%r", b.get("bot_id"), method, e)
                    continue
                if not data.get("ok"):
                    reasons.append(_w._bp_reason(_field, data))
                    _w.log.warning("bulk_bot_profile: bot=%s %s tg=%s %s", b.get("bot_id"),
                                method, data.get("error_code"), data.get("description"))

            if greeting:
                try:
                    async with pool.acquire() as conn:
                        async with conn.transaction():
                            await conn.execute(
                                "DELETE FROM auto_replies WHERE bot_id=$1 AND trigger_type='start'",
                                b["bot_id"])
                            await conn.execute(
                                "INSERT INTO auto_replies(bot_id, trigger_type, response_text, is_active) "
                                "VALUES($1,'start',$2,TRUE)", b["bot_id"], greeting)
                except Exception as e:  # noqa: BLE001
                    reasons.append(f"Приветствие: не сохранено ({type(e).__name__})")
                    _w.log.warning("bulk_bot_profile: bot=%s greeting error=%s", b.get("bot_id"), e)

            if not reasons:
                ok_count += 1
                # Через дверь журнала (не raw execute): потеря отметки «ok»
                # заставила бы повтор изменить этого бота второй раз.
                await _w._journal_done(
                    pool, op_id, step, target,
                    _w._bp_diff({k.partition(":")[0]: v for k, v in _before.items()},
                             {"name": name, "description": description,
                                       "short_description": short_description,
                                       "greeting": greeting})[:900])
            else:
                fail_count += 1
                # Ошибка прошлого прогона по этому же боту устарела: в журнале
                # остаётся только последняя попытка, иначе один бот висит в
                # логе дважды («@bot · Ошибка» ×2) и счётчик ошибок врёт.
                await _w._safe_execute(
                    pool,
                    "DELETE FROM operation_log WHERE op_id=$1 AND target=$2 "
                    "AND status='error'", op_id, target,
                    log_ctx=f" bot_profile op={op_id}")
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, step, target, (_jm := "\n".join(reasons)[:900]), _outcomes.classify_message(_jm),
                    log_ctx=f" bot_profile op={op_id}")
            # Абсолютная позиция, а не +1: после возврата в очередь прогресс
            # не «перескакивает» и не уходит за total.
            await _w._mark_progress(pool, op_id, step)
            # Небольшая пауза бережёт от флуд-лимита Bot API; виток цикла сам
            # перечитывает отмену, поэтому обычного sleep здесь достаточно.
            await asyncio.sleep(1)

    _changed = ", ".join(
        lbl for lbl, on in (("имя", bool(name)), ("описание", bool(description)),
                            ("короткое описание", bool(short_description)),
                            ("приветствие", bool(greeting))) if on)
    if language_code:
        from services.bot_localization import lang_label as _bl_label
        _changed = f"{_changed}; язык: {_bl_label(language_code)}"
    total_ok = prev_ok + ok_count
    _prev = f" (из них {prev_ok} — в прошлых прогонах)" if prev_ok else ""
    if fail_count:
        summary = (f"Профиль ботов ({_changed}): обновлено {total_ok} из {len(bots_rows)}"
                   f"{_prev}, не удалось: {fail_count} — причины в журнале, "
                   f"«Повтор» доделает только их")
    else:
        summary = (f"Профиль ботов обновлён ({_changed}): {total_ok} из "
                   f"{len(bots_rows)}{_prev}")
    return {
        "status": "done", "ok": total_ok, "failed": fail_count,
        "summary": summary,
    }


async def _exec_bulk_bot_profile_rollback(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Откатить массовое изменение профиля ботов: вернуть прежние имя/описание/
    короткое описание/приветствие из снимка bulk_edit_snapshots, снятого
    операцией применения source_op_id.

    Идемпотентно: откатываются только ещё не откаченные снимки (reverted_at IS
    NULL); успешный откат проставляет reverted_at. Повтор в пределах прогона
    пропускает уже сделанное по operation_log (completed_targets)."""
    from services import bot_api, bot_health
    from database.db import fetch_bots as _fetch_bots_op

    try:
        source_op_id = int(params.get("source_op_id") or 0)
    except (TypeError, ValueError):
        source_op_id = 0
    if not source_op_id:
        return {"status": "failed", "summary": "⚠️ Откат: не указана операция применения"}

    snaps = await _w._safe_fetch(
        pool,
        "SELECT id, target_id, before FROM bulk_edit_snapshots "
        "WHERE owner_id=$1 AND op_id=$2 AND entity_type='bot' AND reverted_at IS NULL "
        "ORDER BY id", owner_id, source_op_id)
    if not snaps:
        return {"status": "failed",
                "summary": "⚠️ Нечего откатывать: снимок не найден или уже откачен"}

    target_ids = [int(s["target_id"]) for s in snaps]
    rows = await _fetch_bots_op(
        pool,
        "SELECT bot_id, token, username FROM managed_bots WHERE added_by=$1 AND bot_id = ANY($2::bigint[]) AND is_active AND deleted_at IS NULL",
        owner_id, target_ids)
    tok_by_bot = {int(r["bot_id"]): r["token"] for r in rows}
    label_by_bot = {int(r["bot_id"]): _w._bp_bot_label(r) for r in rows}

    await _w._safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", len(snaps), op_id)
    already = await _w.completed_targets(pool, op_id)

    from services.clone_adapt_engine import restore_calls as _ca_restore_calls
    from services.clone_adapt_engine import restored_label as _ca_restored_label
    ok_count = 0
    fail_count = 0
    async with aiohttp.ClientSession() as sess:
        for s in snaps:
            if await _w._is_cancelled(pool, op_id):
                return {"status": "cancelled", "ok": ok_count, "failed": fail_count,
                        "summary": f"Отменено. Возвращено: {ok_count}, ошибок: {fail_count}"}
            target = str(s["id"])
            if target in already:
                await _w._safe_execute(
                    pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue

            before = s["before"]
            if isinstance(before, str):
                try:
                    before = json.loads(before)
                except (ValueError, TypeError):
                    before = {}
            before = before if isinstance(before, dict) else {}
            bid = int(s["target_id"])
            token = tok_by_bot.get(bid)

            reasons: list[str] = []
            if token is None:
                reasons.append("бот недоступен для отката")
            else:
                # Имя/описания/команды/кнопка меню/права — общий список вызовов
                # из движка клона: снимки «Клона и адаптации» лежат в той же
                # таблице и откатываются этой же операцией (в том числе
                # переводы на другие языки — ключи вида «name:en»).
                for _lbl, method, _params in _ca_restore_calls(before):
                    try:
                        data = await bot_api._call(sess, token, method, **_params)
                    except Exception as e:  # noqa: BLE001
                        reasons.append(f"{_lbl}: {bot_health._LABEL[bot_health.OTHER]}")
                        _w.log.warning("rollback profile: bot=%s %s error=%s", bid, method, e)
                        continue
                    if not data.get("ok"):
                        _kind = bot_health.classify_error(
                            data.get("description", ""), data.get("error_code"))
                        reasons.append(f"{_lbl}: " + bot_health._LABEL.get(
                            _kind, bot_health._LABEL[bot_health.OTHER]))
                if "greeting" in before:
                    try:
                        async with pool.acquire() as conn:
                            async with conn.transaction():
                                await conn.execute(
                                    "DELETE FROM auto_replies WHERE bot_id=$1 AND trigger_type='start'", bid)
                                if (before.get("greeting") or "").strip():
                                    await conn.execute(
                                        "INSERT INTO auto_replies(bot_id, trigger_type, response_text, is_active) "
                                        "VALUES($1,'start',$2,TRUE)", bid, before["greeting"])
                    except Exception as e:  # noqa: BLE001
                        reasons.append("приветствие не возвращено")
                        _w.log.warning("rollback profile: bot=%s greeting error=%s", bid, e)

            if not reasons:
                ok_count += 1
                await pool.execute(
                    "UPDATE bulk_edit_snapshots SET reverted_at=now() WHERE id=$1", s["id"])
                # Через дверь журнала: потеря «ok» заставила бы повтор откатить
                # этого бота второй раз (хотя reverted_at уже защищает — журнал
                # держим единообразно, как требует храповик). Цель — номер
                # снимка (по нему пропуск при повторе), а ЧТО вернули и какому
                # боту — в сообщении: в логе владелец видит бота, не номер.
                _restored = "; ".join(
                    f"{_w._BP_FIELD_LABEL.get(k, k)}: «{_w._bp_short(v)}»"
                    if k in _w._BP_FIELD_LABEL else _ca_restored_label(k, v)
                    for k, v in before.items())
                await _w._journal_done(
                    pool, op_id, ok_count + fail_count, target,
                    (f"{label_by_bot.get(bid, f'бот {bid}')} · вернули: {_restored}")[:900])
            else:
                fail_count += 1
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, ok_count + fail_count, target,
                    (_jm := (f"{label_by_bot.get(bid, f'бот {bid}')} · " + "; ".join(reasons))[:300]), _outcomes.classify_message(_jm),
                    log_ctx=f" profile_rollback op={op_id}")
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            await asyncio.sleep(1)

    return {"status": "done", "ok": ok_count, "failed": fail_count,
            "summary": f"Откат профиля: возвращено {ok_count}, ошибок: {fail_count}"}


async def _exec_bot_factory_multi(
    pool: asyncpg.Pool,
    bot: _w.Bot,
    op_id: int,
    owner_id: int,
    params: dict,
    account_ids: list[int],
) -> dict:
    """Массовое создание ботов — несколько аккаунтов, round-robin с fallback."""
    from services import account_manager
    from services.username_engine import unique_bot_username

    bot_count = max(1, min(int(params.get("bot_count", 1)), 10))
    bot_name = (params.get("bot_name") or "Bot").strip()
    base_username = (params.get("base_username") or "").strip().lstrip("@")
    ordered_names = params.get("ordered_name_plan")
    profile = params.get("profile")
    configured = ordered_names is not None or bool(profile)
    if ordered_names is not None:
        from services.factory_ordered_plan import is_valid_factory_name_plan
        if (not is_valid_factory_name_plan(ordered_names, len(account_ids) * bot_count)
                or any(not row["username"] or not row["username"].endswith("bot") for row in ordered_names)):
            return {"status": "failed", "reason": "План @ ботов не подтверждён"}
    profile_warnings = 0

    # Одна дверь: выбранные аккаунты через флуд-осознанный select_all_active
    # (фильтр cooldown/мёртвых статусов + полный транспорт с cf_relay_url).
    from services import resource_selector as _rsel
    rows = await _rsel.select_all_active(
        pool, owner_id, include_ids=account_ids, min_trust_score=0.0)
    active_accounts = [dict(r) for r in rows]
    if ordered_names is not None and len(active_accounts) != len(account_ids):
        return {"status": "failed", "reason": "Флот изменился, план имён не изменён"}
    if not active_accounts:
        return {"status": "failed", "summary": "⚠️ Нет активных аккаунтов для Bot Factory"}

    # Отказной захват вместо безусловной пометки: занятую сессию в работу не берём.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in active_accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "summary": "⚠️ Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(active_accounts) - len(claimed_ids)
    if ordered_names is not None and _busy:
        await _w.release_accounts(claimed_ids)
        return {"status": "requeue", "reason": "Аккаунт занят, план имён не изменён"}
    active_accounts = [a for a in active_accounts if int(a["id"]) in set(claimed_ids)]
    total = len(active_accounts) * bot_count
    await _w._safe_execute(
            pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

    created_count = 0
    # Созданные боты без записанной отметки: повтор создаст их второй
    # раз и сожжёт ещё одно место из двадцати у BotFather
    # (см. _MAX_UNMARKED_PER_PASS).
    unmarked = 0
    failed_count = 0
    created_tokens: list[str] = []
    # Потолок «ботов на аккаунт» = bot_count (владелец задаёт ровно его). Раньше
    # bot_count шёл ТОЛЬКО в total как множитель, а при создании не применялся:
    # исполнитель лил всех ботов на первый живой аккаунт (владелец задал 2 —
    # на один аккаунт создалось 5). Считаем созданных на каждый аккаунт и в
    # выбор берём тех, кто ещё под потолком, — это и потолок, и равномерность.
    from collections import defaultdict as _defaultdict
    made_by_acc: dict[int, int] = _defaultdict(int)
    # Обычные ошибки диалога по аккаунту в этом прогоне: аккаунт с ошибкой
    # остаётся «наименее загруженным» и без счётчика выбирался бы снова и
    # снова, собирая на себя все шаги.
    fail_by_acc: dict[int, int] = _defaultdict(int)
    # Почему аккаунт выбыл из ротации — для честного итога.
    lost_reason: dict[int, str] = {}
    # Выбывшие по длинному лимиту BotFather — их квоту можно добрать после паузы.
    flood_wait_by_acc: dict[int, int] = {}
    created_this_run = 0

    # SEO-массив для ботов: имя из ключей (перестановка), @username вращением
    # ключей с суффиксом bot. Иначе — прежняя нумерация unique_bot_username.
    from services import name_variator as _nv
    _bf_seo = params.get("name_mode") == "keywords" and ordered_names is None
    _bf_titles = _nv.generate_titles(bot_name, total, seed=op_id) if _bf_seo else None
    _bf_ugen = (_nv.username_candidates(base_username, seed=op_id, require_suffix="bot")
                if (_bf_seo and base_username) else None)

    # Идемпотентность повтора — та же, что у одиночной фабрики, и по той же
    # причине: второй проход создаёт второй комплект ботов, выжигая предел
    # BotFather (20 на аккаунт) работой, которая уже сделана. Здесь цена выше:
    # шагов accounts × bot_count, то есть до сотни лишних ботов.
    #
    # Ключ — номер шага (см. completed_steps): имена в режиме ключевых слов
    # генерируются, сверять по ним ненадёжно. Оговорка: если между прогонами
    # флот изменился, total меняется вместе с ним и нумерация сдвигается —
    # пропуск тогда закроет не тот шаг. Это принятый в продукте компромисс,
    # ровно так же устроено массовое создание каналов; даже со сдвигом это
    # лучше, чем гарантированный второй комплект.
    try:
        # Чтения журнала — внутри try: оба строгие и на сбое поднимают
        # исключение, а аккаунты уже захвачены, и без finally остались бы
        # «занятыми» до перезапуска процесса.
        _done_steps = await _w.completed_steps(pool, op_id)
        if _done_steps:
            _w.log.info("bot_factory_multi op=%d: повтор — %d ботов уже созданы, пропускаем",
                     op_id, len(_done_steps))
            # Потолок «ботов на аккаунт» переживает повтор: считаем, кто сколько
            # уже создал в прошлых прогонах этой работы.
            for _aid, _n in (await _w._bot_factory_made_by_acc(pool, op_id)).items():
                made_by_acc[int(_aid)] += int(_n)

        for global_i in range(total):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": created_count,
                    "failed": failed_count,
                    "summary": f"Отменено. Создано: {created_count}, ошибок: {failed_count}",
                }
            if not active_accounts:
                break

            if _bf_ugen is not None:
                username = next(_bf_ugen, None) or (unique_bot_username(base_username, global_i)
                                                    if base_username else f"bot{random.randint(10000,99999)}bot")
            else:
                username = unique_bot_username(base_username, global_i) if base_username else f"bot{random.randint(10000, 99999)}bot"
            if _bf_seo and _bf_titles:
                display_name = _bf_titles[global_i]
            else:
                display_name = f"{bot_name} {global_i + 1}" if total > 1 else bot_name

            if ordered_names is not None:
                row = ordered_names[global_i]
                display_name, username = row["title"], row["username"]
                naming = {"username_alternatives": row["alternatives"]}
            else:
                naming = {}

            # Пропуск ПОСЛЕ вычисления имени: генератор @юзернеймов вращается
            # на каждом шаге, и пропуск до него сдвинул бы имена остальных ботов.
            _step = global_i + 1
            if _step in _done_steps:
                created_count += 1
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue

            await _w.session_simulator.typing_delay(display_name)
            # Выбор аккаунта на шаг: РАВНОМЕРНО и с ПОТОЛКОМ bot_count. На каждый
            # шаг берём аккаунт с НАИМЕНЬШИМ числом уже созданных (при равенстве —
            # по порядку списка), что даёт честный round-robin; достигший потолка
            # в выбор не попадает. Аккаунт, выбывший по бану/флуду, убираем из
            # ротации ЭТОЙ операции — в т.ч. при суточном лимите BotFather, который
            # за время операции не снимется (раньше флудящий аккаунт оставался
            # первым в ротации, и каждый следующий бот снова бил по нему).
            result = None
            candidate = None
            tried: set[int] = set()
            while True:
                elig = [a for a in active_accounts
                        if made_by_acc[int(a["id"])] < bot_count
                        and int(a["id"]) not in tried]
                if not elig:
                    break
                elig.sort(key=lambda a: (made_by_acc[int(a["id"])],
                                         fail_by_acc[int(a["id"])]))
                cand = elig[0]
                tried.add(int(cand["id"]))
                result = await account_manager.create_bot_via_botfather(
                    cand["session_str"],
                    bot_display_name=display_name,
                    bot_username=username,
                    _acc=cand, **naming,
                )
                if result.get("banned") or account_manager.is_dead_session_error(result.get("error")):
                    await pool.execute(
                        "UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", cand["id"]
                    )
                    active_accounts = [a for a in active_accounts if a["id"] != cand["id"]]
                    lost_reason[int(cand["id"])] = "бан/мёртвая сессия"
                    continue
                if result.get("bot_limit"):
                    # На аккаунте уже 20 ботов — предел Telegram, дальше он не
                    # создаст ни одного. Без признака он оставался бы «наименее
                    # загруженным» и собирал бы на себя все шаги.
                    active_accounts = [a for a in active_accounts if a["id"] != cand["id"]]
                    lost_reason[int(cand["id"])] = "предел 20 ботов"
                    continue
                if result.get("peer_flood") or result.get("flood_wait"):
                    # Помечаем флуд на аккаунте (срок берём как при инвайте) и
                    # УБИРАЕМ его из ротации операции: суточный лимит BotFather за
                    # время операции не снимется, а держать его первым — зависание.
                    if result.get("peer_flood"):
                        try:
                            from services.flood_engine import record_peer_flood
                            await record_peer_flood(
                                pool, int(cand["id"]), "create_bot", op_id)
                        except Exception:
                            _w.log_exc_swallow(
                                _w.log, "bot_factory: запись PeerFlood не сработала")
                    else:
                        await _w._note_flood_penalty(
                            pool, int(cand["id"]),
                            result.get("flood_wait") or 0, "create_bot", op_id)
                    active_accounts = [a for a in active_accounts if a["id"] != cand["id"]]
                    if result.get("flood_wait"):
                        flood_wait_by_acc[int(cand["id"])] = int(result["flood_wait"])
                        lost_reason[int(cand["id"])] = "лимит BotFather"
                    else:
                        lost_reason[int(cand["id"])] = "PeerFlood"
                    if configured:
                        wait = int(result.get("flood_wait") or 0)
                        if wait and await _w._bot_factory_may_defer(pool, op_id):
                            return {"status": "requeue", "defer_s": wait + 60,
                                    "reason": "BotFather ограничил аккаунт; план сохранён"}
                        return {"status": "partial" if created_count else "failed", "ok": created_count,
                                "failed": 1 if not created_count else 0,
                                "summary": ("BotFather ограничил аккаунт; создано: "
                                            f"{created_count}, остальные цели не взяты"
                                            if created_count else
                                            "BotFather ограничил аккаунт; новый диалог не открыт"),
                                "reason": "BotFather ограничил аккаунт; новый диалог не открыт"}
                    continue
                # Успех или обычная ошибка — аккаунт выбран на этот шаг.
                candidate = cand
                break

            if candidate is None:
                # Ни одного аккаунта под потолком не осталось (все достигли
                # bot_count или выбыли по бану/флуду) — разместить ботов больше
                # негде. Честно останавливаемся: оставшиеся шаги не наши.
                break

            if result.get("token"):
                # Бот создан — слот BotFather этого аккаунта потрачен, засчитываем
                # в потолок ДАЖЕ если getMe ниже не ответит (бот уже существует).
                made_by_acc[int(candidate["id"])] += 1
                fail_by_acc[int(candidate["id"])] = 0
                created_this_run += 1
                token = result["token"]
                actual_uname = result.get("username", username)
                created_tokens.append(token)
                bot_id = 0
                try:
                    import aiohttp as _aiohttp
                    async with _aiohttp.ClientSession() as _sess:
                        async with _sess.get(
                            f"https://api.telegram.org/bot{token}/getMe",
                            timeout=_aiohttp.ClientTimeout(total=10),
                        ) as _resp:
                            data = await _resp.json()
                            if data.get("ok"):
                                bot_id = data["result"]["id"]
                                actual_uname = data["result"].get("username", actual_uname)
                except Exception as e:
                    # Хвост токена — это кусок секрета. В лог только id бота.
                    _w.log.warning("bot_factory_multi getMe failed for %s: %s",
                                _w.mask_bot_token(token), _w.redact_secrets(str(e)))
                if not bot_id:
                    failed_count += 1
                    # Статус 'ok', хотя шаг засчитан в ошибки, и это не описка.
                    # BotFather бота УЖЕ создал — просто getMe не ответил, и
                    # токен не попал в managed_bots. Для владельца это неудача,
                    # для идемпотентности — закрытый шаг: повторить его значит
                    # создать ВТОРОГО бота и сжечь ещё одно место из двадцати.
                    # Сам токен не потерян, он уходит в created_tokens.
                    if not await _w._journal_done(
                        pool,
                        op_id,
                        _step,
                        display_name,
                        "бот создан, но getMe не ответил — токен не сохранён в списке ботов"
                        f" · {_w._BF_ACC_MARK}{int(candidate['id'])}",
                    ):
                        unmarked += 1
                        _w.log.error(
                            "_exec_bot_factory_multi op=%d: отметка о боте без "
                            "getMe не записалась — повтор создаст второго "
                            "(потерь в проходе: %d)", op_id, unmarked)
                    await _w._safe_execute(
                        pool,
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                    )
                    if global_i < total - 1:
                        await asyncio.sleep(1)
                    continue
                stored = False
                try:
                    from services.token_vault import encrypt_token as _enc_tok_mf
                    tag = await pool.execute(
                        """INSERT INTO managed_bots(added_by, token, bot_id, username, first_name, is_active, acc_id)
                           VALUES($1,$2,$3,$4,$5,TRUE,$6)
                           ON CONFLICT(bot_id) DO UPDATE SET token=$2, username=$4, is_active=TRUE, acc_id=$6
                           WHERE managed_bots.added_by=EXCLUDED.added_by""",
                        owner_id, _enc_tok_mf(token), bot_id, actual_uname, display_name,
                        candidate.get("id"),
                    )
                    stored = str(tag).endswith(" 1")
                except Exception:
                    _w.log.warning("_exec_bot_factory_multi: managed_bots upsert failed bot_id=%s", bot_id)
                created_count += 1
                # Построчный журнал: раньше эта операция не писала НИ ОДНОЙ
                # строки — владелец видел только «Создано: N» и не мог узнать,
                # какие именно боты завелись и на чём споткнулись остальные.
                # На него же опирается пропуск при возобновлении.
                marked = await _w._journal_done(
                    pool,
                    op_id,
                    _step,
                    display_name,
                    f"@{actual_uname} · {_w._BF_ACC_MARK}{int(candidate['id'])}",
                )
                if marked and profile:
                    profile_warnings += await _w._factory_profile_receipt(
                        pool, owner_id, op_id, _step, bot_id, token, profile, stored)
                if not marked:
                    unmarked += 1
                    _w.log.error(
                        "_exec_bot_factory_multi op=%d: отметка о созданном боте "
                        "@%s не записалась — повтор создаст второго и сожжёт "
                        "ещё одно место из двадцати (потерь в проходе: %d)",
                        op_id, actual_uname, unmarked)
                    if unmarked >= _w._MAX_UNMARKED_PER_PASS:
                        _w.log.error(
                            "_exec_bot_factory_multi op=%d: журнал целей не "
                            "пишет — пакет останавливаем на шаге %d",
                            op_id, _step)
                        break
            else:
                failed_count += 1
                # Обычная ошибка диалога. «Не нашлось свободного @username» —
                # не вина аккаунта; остальное (неожиданный ответ, нет токена,
                # сбой связи) копится, и после _BF_ACC_MAX_ERRORS аккаунт
                # выходит из ротации, чтобы не собирать на себя все шаги.
                _err_txt = str(result.get("error") or "")
                if "свободный username" not in _err_txt:
                    _cid = int(candidate["id"])
                    fail_by_acc[_cid] += 1
                    if fail_by_acc[_cid] >= _w._BF_ACC_MAX_ERRORS:
                        active_accounts = [a for a in active_accounts if int(a["id"]) != _cid]
                        lost_reason[_cid] = "ошибки диалога с BotFather"
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, _step, display_name,
                    (_jm := str(result.get("error") or "не удалось создать бота")[:200]), _outcomes.classify_message(_jm),
                )

            await _w._safe_execute(
                pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )

            if global_i < total - 1:
                chaos = _w.session_simulator.chaos_factor()
                tod = _w.session_simulator.time_of_day_factor()
                pause = (random.uniform(120, 240) if global_i % 3 == 2 else random.uniform(45, 90)) * chaos * tod
                await _w.cancellable_pause(pool, op_id, pause, "bot_factory_multi")
    finally:
        await _w.release_accounts(claimed_ids)

    # Квоту аккаунтов, выбывших по ДЛИННОМУ лимиту BotFather, можно добрать
    # после паузы: лимит назван точно, и он истекает. Тогда операция не
    # закрывается недоделанной, а откладывается до конца самой короткой паузы
    # (сделанные шаги пропустит журнал, потолок — счётчик по журналу).
    _pending = {a: w for a, w in flood_wait_by_acc.items()
                if made_by_acc[a] < bot_count}
    if created_count < total and _pending and await _w._bot_factory_may_defer(pool, op_id):
        _wait = min(_pending.values())
        return {
            "status": "requeue",
            "defer_s": _wait + 60,
            "reason": (f"BotFather ограничил создание ботов на {len(_pending)} акк. — "
                       f"ближайший освободится через {_w._bf_human_wait(_wait)}. "
                       f"Создано: {created_count} из {total}; остальные — после паузы."),
        }

    if created_count >= total:
        _status = "done"
    elif created_count > 0:
        _status = "partial"
    else:
        _status = "failed"
    _summary = f"Создано ботов: {created_count} из {total}, ошибок: {failed_count}"
    if lost_reason:
        _by: dict[str, int] = {}
        for _r in lost_reason.values():
            _by[_r] = _by.get(_r, 0) + 1
        _summary += ", аккаунтов выбыло: " + ", ".join(
            f"{_r} — {_n}" for _r, _n in sorted(_by.items(), key=lambda kv: -kv[1]))
    if _busy:
        _summary += f", пропущено занятых аккаунтов: {_busy}"
    if unmarked:
        _summary += (f". Без отметки {unmarked} — повтор может создать их "
                     f"второй раз")
    return {
        "status": _status,
        "ok": created_count,
        "failed": failed_count,
        "created_tokens": created_tokens[:10],
        "unmarked": unmarked,
        "profile_warnings": profile_warnings,
        "summary": _summary + (f". Предупреждения оформления: {profile_warnings}" if profile_warnings else ""),
    }


async def _exec_bot_factory(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Создать ботов через @BotFather FSM с умными задержками.

    Params (single-account):
      acc_id         — int, id аккаунта в tg_accounts
      count          — int, количество ботов (1-10)
      name_template  — str, шаблон имени: "My Bot" → "My Bot 1", "My Bot 2"...
      uname_template — str, шаблон username: "mybot" → "mybot1_bot", "mybot2_bot"...

    Params (multi-account round-robin):
      account_ids    — list[int], несколько аккаунтов
      bot_count      — int, ботов на аккаунт
      bot_name       — str, отображаемое имя
      base_username  — str, базовый username
    """
    from services import account_manager

    account_ids = [int(i) for i in (params.get("account_ids") or [])]
    if account_ids:
        return await _w._exec_bot_factory_multi(pool, bot, op_id, owner_id, params, account_ids)

    count = max(1, min(int(params.get("count", 1)), 10))
    name_tpl = (params.get("name_template") or "Bot").strip()
    uname_tpl = (params.get("uname_template") or "").strip().lstrip("@")
    acc_id = params.get("acc_id", 0)
    ordered_names = params.get("ordered_name_plan")
    profile = params.get("profile")
    configured = ordered_names is not None or bool(profile)
    if ordered_names is not None:
        from services.factory_ordered_plan import is_valid_factory_name_plan
        if (not is_valid_factory_name_plan(ordered_names, count)
                or any(not row["username"] or not row["username"].endswith("bot") for row in ordered_names)):
            return {"status": "failed", "reason": "План @ ботов не подтверждён"}
    profile_warnings = 0

    if acc_id:
        candidates = await _w.resource_selector.select_all_active(
            pool, owner_id, include_ids=[int(acc_id)], respect_cooldown=False
        )
        acc_row = candidates[0] if candidates else None
        acc = dict(acc_row) if acc_row else None
    else:
        acc = await _w.resource_selector.select_account(pool, owner_id, "bot_factory")

    if not acc:
        return {"status": "failed", "summary": "⚠️ Нет активных аккаунтов для Bot Factory"}

    # Отказной захват: операция работает живой сессией аккаунта. Без захвата он
    # мог параллельно вести другую операцию → две сессии на одном auth-key.
    if not await _w.try_claim_account(int(acc["id"])):
        return {"status": "requeue",
                "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    _claimed_acc = int(acc["id"])

    try:

        created_count = 0
        # Созданные боты без записанной отметки: повтор создаст их второй
        # раз и сожжёт ещё одно место из двадцати у BotFather
        # (см. _MAX_UNMARKED_PER_PASS).
        unmarked = 0
        failed_count = 0
        created_tokens: list[str] = []
        _stop_note = ""   # почему остаток не создан (предел/лимит BotFather)

        # SEO-массив для ботов: имя из ключей (перестановка), @username вращением
        # ключей с обязательным суффиксом bot. Иначе — прежнее «Имя 1, Имя 2».
        from services import name_variator as _nv
        _bf_seo = params.get("name_mode") == "keywords" and ordered_names is None
        _bf_titles = _nv.generate_titles(name_tpl, count, seed=op_id) if _bf_seo else None
        _bf_ugen = (_nv.username_candidates(uname_tpl, seed=op_id, require_suffix="bot")
                    if (_bf_seo and uname_tpl) else None)

        # Идемпотентность повтора. Повтор запускает исполнителя заново с
        # done_items=0 — после сетевого сбоя (_maybe_requeue), после сброса
        # зависшей операции сторожем, после перезапуска контейнера. Для фабрики
        # ботов второй проход создаёт ВТОРОЙ комплект ботов: у BotFather жёсткий
        # предел 20 ботов на аккаунт, и он выгорает на работе, которая уже
        # сделана, а лишние боты остаются в Telegram навсегда — удалять их
        # придётся руками.
        #
        # Ключ — номер шага, а не имя: в режиме ключевых слов имена генерируются,
        # и сверять по ним ненадёжно. Номер устойчив по построению — цикл всегда
        # идёт range(count) в том же порядке. Так же сделано в массовом создании
        # каналов, см. completed_steps.
        _done_steps = await _w.completed_steps(pool, op_id)
        if _done_steps:
            _w.log.info("bot_factory op=%d: повтор — %d ботов уже созданы, пропускаем",
                     op_id, len(_done_steps))

        for i in range(count):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": created_count,
                    "failed": failed_count,
                    "summary": f"Отменено. Создано: {created_count}, ошибок: {failed_count}",
                }

            num = i + 1
            if _bf_seo and _bf_titles:
                display_name = _bf_titles[i]
            else:
                display_name = f"{name_tpl} {num}" if count > 1 else name_tpl
            if _bf_ugen is not None:
                username_base = next(_bf_ugen, None) or (
                    f"{uname_tpl}{num}bot" if uname_tpl else f"bot{random.randint(10000,99999)}bot")
            else:
                username_base = f"{uname_tpl}{num}" if uname_tpl else f"bot{random.randint(10000, 99999)}"
                if not username_base.endswith("bot"):
                    username_base = username_base + "bot"

            if ordered_names is not None:
                row = ordered_names[i]
                display_name, username_base = row["title"], row["username"]
                naming = {"username_alternatives": row["alternatives"]}
            else:
                naming = {}

            if num in _done_steps:
                # Имя уже вычислено выше намеренно: генератор @юзернеймов
                # вращается на каждом шаге, и пропуск до него сдвинул бы имена
                # оставшихся ботов. Считаем шаг успехом — работа сделана, и
                # счётчик не должен проседать из-за того, что сделал её
                # прошлый прогон.
                created_count += 1
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue

            await _w.session_simulator.typing_delay(display_name)

            result = await account_manager.create_bot_via_botfather(
                acc["session_str"],
                bot_display_name=display_name,
                bot_username=username_base,
                _acc=acc, **naming,
            )

            if result.get("bot_limit"):
                # Предел Telegram: 20 ботов на аккаунт. Остальные шаги этого
                # аккаунта не пройдут точно — засчитываем их сразу, а не шлём
                # /newbot ещё count-i раз (каждый — лишний след у BotFather).
                _left = count - i
                failed_count += _left
                _stop_note = "\n⛔ " + str(result.get("error") or "")[:200]
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, num, display_name, (_jm := str(result.get("error") or "")[:200]), _outcomes.classify_message(_jm),
                )
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+$2 WHERE id=$1",
                    op_id, _left)
                break

            if result.get("token"):
                token = result["token"]
                actual_uname = result.get("username", username_base)
                created_tokens.append(token)

                # Validate token and get bot_id
                bot_id = 0
                try:
                    import aiohttp as _aiohttp
                    async with _aiohttp.ClientSession() as _sess:
                        async with _sess.get(
                            f"https://api.telegram.org/bot{token}/getMe",
                            timeout=_aiohttp.ClientTimeout(total=10),
                        ) as _resp:
                            data = await _resp.json()
                            if data.get("ok"):
                                bot_id = data["result"]["id"]
                                actual_uname = data["result"].get("username", actual_uname)
                except Exception:
                    _w.log_exc_swallow(_w.log, "_exec_bot_factory: getMe failed for token ***")

                # Save to managed_bots without replacing another owner's record.
                stored = False
                try:
                    from services.token_vault import encrypt_token as _enc_tok_f
                    tag = await pool.execute(
                        """INSERT INTO managed_bots(added_by, token, bot_id, username, first_name, is_active, acc_id)
                           VALUES($1,$2,$3,$4,$5,TRUE,$6)
                           ON CONFLICT(bot_id) DO UPDATE SET token=$2, username=$4, is_active=TRUE, acc_id=$6
                           WHERE managed_bots.added_by=EXCLUDED.added_by""",
                        owner_id,
                        _enc_tok_f(token),
                        bot_id or 0,
                        actual_uname,
                        display_name,
                        acc.get("id"),
                    ) if bot_id else None
                    stored = str(tag).endswith(" 1")
                except Exception:
                    _w.log.warning("_exec_bot_factory: managed_bots upsert failed")

                _marked = await _w._journal_done(
                    pool,
                    op_id,
                    num,
                    display_name,
                    f"@{actual_uname}")
                if _marked and profile:
                    profile_warnings += await _w._factory_profile_receipt(
                        pool, owner_id, op_id, num, bot_id, token, profile, stored)
                created_count += 1
                if not _marked:
                    unmarked += 1
                    _w.log.error(
                        "_exec_bot_factory op=%d: отметка о созданном боте @%s "
                        "не записалась — повтор создаст второго и сожжёт ещё "
                        "одно место из двадцати (потерь в проходе: %d)",
                        op_id, actual_uname, unmarked)
                    if unmarked >= _w._MAX_UNMARKED_PER_PASS:
                        _w.log.error(
                            "_exec_bot_factory op=%d: журнал целей не пишет — "
                            "пакет останавливаем на %d-м боте", op_id, num)
                        break
                _w.log.info(
                    "_exec_bot_factory op=%d: created @%s (bot_id=%s)",
                    op_id, actual_uname, bot_id,
                )
            else:
                err_msg = result.get("error", "unknown error")[:200]
                flood_wait = result.get("flood_wait")
                if flood_wait:
                    wait_secs = int(flood_wait)
                    # Та же причина, что выше: пауза переживает прогон.
                    await _w._note_flood_penalty(
                        pool, int(acc["id"]), wait_secs, "create_bot", op_id)
                    if wait_secs > 600 or configured:
                        # Длинный лимит BotFather (бывает суточным). Раньше шаг
                        # засчитывался ошибкой, и цикл шёл дальше — то есть
                        # слал /newbot тому же аккаунту на КАЖДОМ оставшемся
                        # шаге, продлевая ему штраф. Аккаунт у этого пути один:
                        # откладываем операцию до конца паузы (сделанные шаги
                        # пропустит журнал), а если ждать уже некуда — честно
                        # закрываем остаток.
                        if await _w._bot_factory_may_defer(pool, op_id):
                            return {
                                "status": "requeue",
                                "defer_s": wait_secs + 60,
                                "reason": (f"BotFather ограничил создание ботов на аккаунте "
                                           f"на {_w._bf_human_wait(wait_secs)}. Создано: "
                                           f"{created_count} из {count}; остальные — после паузы."),
                            }
                        _left = count - i
                        failed_count += _left
                        _stop_note = (f"\n⏳ BotFather ограничил аккаунт ещё на "
                                      f"{_w._bf_human_wait(wait_secs)} — остальные боты не созданы")
                        await _w._journal_write(
                            pool,
                            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                            "VALUES($1,$2,$3,'error',$4,$5)",
                            op_id, num, display_name, err_msg, _outcomes.classify_message(err_msg),
                        )
                        await _w._safe_execute(
                            pool,
                            "UPDATE operation_queue SET done_items=done_items+$2 WHERE id=$1",
                            op_id, _left)
                        break
                    if wait_secs <= 600:
                        _w.log.info(
                            "_exec_bot_factory: FloodWait %ds, sleeping...", wait_secs + 15
                        )
                        await asyncio.sleep(wait_secs + 15)
                        # Retry once after flood wait
                        result2 = await account_manager.create_bot_via_botfather(
                            acc["session_str"],
                            bot_display_name=display_name,
                            bot_username=username_base,
                            _acc=acc,
                        )
                        if result2.get("token"):
                            token = result2["token"]
                            actual_uname = result2.get("username", username_base)
                            created_tokens.append(token)
                            try:
                                from services.token_vault import encrypt_token as _enc_tok_fr
                                _retry_bot_id = int(token.split(":")[0]) if ":" in token else 0
                                _enc_retry_tok = _enc_tok_fr(token)
                                await pool.execute(
                                    """INSERT INTO managed_bots(added_by, token, bot_id, username, first_name, is_active, acc_id)
                                       VALUES($1,$2,$3,$4,$5,TRUE,$6)
                                       ON CONFLICT(bot_id) DO UPDATE SET token=$2, username=$4, is_active=TRUE, acc_id=$6
                           WHERE managed_bots.added_by=EXCLUDED.added_by""",
                                    owner_id, _enc_retry_tok, _retry_bot_id, actual_uname, display_name,
                                    acc.get("id"),
                                )
                            except Exception as e:
                                _w.log_exc_swallow(_w.log, f"bot_factory retry managed_bots upsert failed: {e}")
                            created_count += 1
                            if not await _w._journal_done(
                                pool,
                                op_id,
                                num,
                                display_name,
                                f"@{actual_uname} (retry ok)",
                            ):
                                unmarked += 1
                                _w.log.error(
                                    "_exec_bot_factory op=%d: отметка о боте "
                                    "@%s (со второй попытки) не записалась — "
                                    "повтор создаст второго (потерь: %d)",
                                    op_id, actual_uname, unmarked)
                            await _w._safe_execute(
                                    pool,
                                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                            )
                            await _w._pause_watching_for_cancel(
                                pool, op_id, random.uniform(30, 60),
                                "bot_factory_retry")
                            continue

                failed_count += 1
                await _w._journal_write(
                        pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id,
                    num,
                    display_name,
                    err_msg, _outcomes.classify_message(err_msg),
                )
                _w.log.warning(
                    "_exec_bot_factory op=%d: failed to create '%s': %s",
                    op_id, display_name, err_msg,
                )

            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )

            if i < count - 1:
                # Anti-flood: BotFather rate-limits bot creation aggressively
                chaos = _w.session_simulator.chaos_factor()
                tod = _w.session_simulator.time_of_day_factor()
                if i % 3 == 2:
                    # Longer pause every 3 bots
                    pause = random.uniform(120, 240) * chaos * tod
                else:
                    pause = random.uniform(45, 90) * chaos * tod
                await _w.cancellable_pause(pool, op_id, pause, "bot_factory")

        return {
            "status": "done",
            "ok": created_count,
            "failed": failed_count,
            "created_tokens": created_tokens[:10],
            "unmarked": unmarked,
            "profile_warnings": profile_warnings,
            "summary": (f"Создано ботов: {created_count} из {count}, ошибок: {failed_count}"
                        + _stop_note
                        + (f". Предупреждения оформления: {profile_warnings}" if profile_warnings else "")
                        + (f". Без отметки {unmarked} — повтор может создать "
                           f"их второй раз" if unmarked else "")),
        }
    finally:
        await _w.release_accounts([_claimed_acc])


async def _exec_check_bot_geoban(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Гео-доступность НАШИХ каналов, чатов и ботов: где открываются, где нет.

    Read-only. Telegram отдаёт флаг `restricted`/`restriction_reason` сущности
    ОТНОСИТЕЛЬНО страны смотрящего аккаунта (его прокси/IP). Поэтому один ресурс
    из РФ может быть ограничен, а из DE — доступен: это и есть гео-бан. Отличить
    его от ОБЩЕГО бана можно только пробой с аккаунтов РАЗНЫХ стран — проверяем
    каждый ресурс с одного здорового аккаунта на каждую различимую страну
    (geo_country прокси), затем `entity_restriction_check.classify_geoban` сводит
    пробы в вердикт, а `build_geo_report` — в пострановый отчёт.

    Проверяются только ПУБЛИЧНЫЕ ресурсы (с @username): приватный канал
    наблюдатель из другой страны не откроет, и это было бы не «заблокирован»,
    а «нечем проверить». Тип операции остался `check_bot_geoban` — под ним уже
    стоят рекуррентные круги авто-мониторинга. Находки гео-бана пишем в
    restriction_events (общий пульс), темп — бережный и отменяемый.
    """
    from services import account_manager
    from services import entity_restriction_check as _erc
    from services import shadowban_monitor as _sbm

    _GEO_MAX = 6  # потолок различимых стран на бота: n_ботов × стран резолвов к Telegram

    only_bots = [int(x) for x in (params.get("bot_ids") or [])]
    only_channels = [int(x) for x in (params.get("channel_ids") or [])]
    # Выбор подмножества: прислали только ботов — каналы не трогаем, и наоборот.
    # Ничего не прислали — проверяем всё публичное.
    want_bots = bool(only_bots) or not only_channels
    want_channels = bool(only_channels) or not only_bots

    resources: list = []
    if want_channels:
        _ch_where = "WHERE owner_id=$1 AND username IS NOT NULL AND username <> ''"
        _ch_args: list = [owner_id]
        if only_channels:
            _ch_where += " AND channel_id = ANY($2::bigint[])"
            _ch_args.append(only_channels)
        # Один канал может вести несколько аккаунтов — строк в managed_channels
        # тогда несколько, а ресурс один.
        ch_rows = await _w._safe_fetch(
            pool,
            "SELECT DISTINCT ON (channel_id) channel_id, username, title, type "
            f"FROM managed_channels {_ch_where} ORDER BY channel_id",
            *_ch_args)
        for r in ch_rows or []:
            _uname = (r.get("username") or "").strip().lstrip("@")
            if not _uname:
                continue
            _type = (r.get("type") or "").lower()
            resources.append({
                "kind": ("group" if _type in ("megagroup", "supergroup", "group", "chat")
                         else "channel"),
                "id": int(r["channel_id"]), "username": _uname,
                "title": r.get("title"), "bot_id": None})
    if want_bots:
        _bot_where = "WHERE added_by=$1 AND username IS NOT NULL AND username <> ''"
        _bot_args: list = [owner_id]
        if only_bots:
            _bot_where += " AND bot_id = ANY($2::bigint[])"
            _bot_args.append(only_bots)
        bot_rows = await _w._safe_fetch(
            pool, f"SELECT bot_id, username, first_name FROM managed_bots {_bot_where}",
            *_bot_args)
        for r in bot_rows or []:
            _uname = (r.get("username") or "").strip().lstrip("@")
            if not _uname:
                continue
            resources.append({"kind": "bot", "id": int(r["bot_id"]), "username": _uname,
                              "title": r.get("first_name"), "bot_id": int(r["bot_id"])})
    if not resources:
        return {"status": "failed",
                "summary": "⚠️ Нет публичных каналов, чатов или ботов (с @username) "
                           "для проверки гео-доступности."}

    # Предохранитель и выбор наблюдателей — общие с проверкой ограничений
    # (services/observer_guard).
    from services import observer_guard as _og
    _hit = await _og.tripped(pool, params)
    if _hit:
        await _og.stop_schedule(pool, op_id, params)
        return {"status": "failed", "stop_reason": "observers_restricted",
                "summary": _og.trip_summary(_hit, "Гео-доступность")}
    acc_rows = await _w._safe_fetch(
        pool,
        f"""SELECT a.id, a.session_str, a.first_name, a.phone, a.username,
                  a.device_model, a.system_version, a.app_version,
                  a.lang_code, a.system_lang_code,
                  a.proxy_id, p.proxy_url, p.geo_country
           FROM tg_accounts a
           LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
           WHERE a.owner_id=$1 AND a.is_active=TRUE AND {_og.observer_where("a")}""",
        owner_id)
    observers = [dict(r) for r in (acc_rows or []) if (r.get("session_str") or "").strip()]
    if not observers:
        return {"status": "failed",
                "summary": "⚠️ Нет активного аккаунта без ограничений для проверки."}

    observers = await _w._claim_available_accounts(op_id, observers, owner_id)
    if not observers:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}
    try:
        _quar = await _w._infra_mem.quarantined_accounts(pool, [a["id"] for a in observers])
    except Exception:
        _quar = set()
    healthy = [a for a in observers if int(a["id"]) not in _quar]
    if not healthy:
        return {"status": "requeue",
                "summary": "⏳ Свободные аккаунты сейчас в карантине — попробуйте позже"}

    # Одна страна = один наблюдатель (первый здоровый с известным geo). Без geo
    # прокси страну не знаем — такие аккаунты для гео-пробы бесполезны.
    # Порядок постоянный (по id, ведущие каналы — в конце): одни и те же
    # наблюдатели от прогона к прогону, а не случайный аккаунт страны.
    healthy = _og.stable_pick(healthy, len(healthy),
                              avoid_ids=await _og.admin_account_ids(pool, owner_id))
    geo_acc: dict = {}
    for a in healthy:
        geo = (str(a.get("geo_country") or "")).strip().upper()
        if not geo or geo in geo_acc:
            continue
        geo_acc[geo] = a
        if len(geo_acc) >= _GEO_MAX:
            break
    distinct_geos = len(geo_acc)

    n = len(resources)
    await _w._safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1, done_items=0 WHERE id=$2", n, op_id)

    # Меньше двух стран — гео-бан от общего не отличить. Не гоняем пробы впустую:
    # честно говорим, что нужно, и это НЕ ошибка операции.
    if distinct_geos < 2:
        have = (", ".join(sorted(geo_acc)) or "ни одной")
        return {
            "status": "done", "checked": 0, "counts": {}, "findings": [],
            "summary": ("Проверка гео-доступности требует аккаунтов с прокси минимум в "
                        f"2 разных странах — сейчас различима {distinct_geos} "
                        f"(страны: {have}).\n\nПодключите аккаунты с прокси ещё "
                        "хотя бы одной страны и повторите: тогда видно, где ресурс "
                        "ограничен, а где доступен."),
        }

    _clients: dict = {}
    _dead: set = set()

    async def _client_for(acc: dict):
        aid = int(acc["id"])
        if aid in _clients:
            return _clients[aid]
        if aid in _dead:
            return None
        try:
            c = await account_manager.connect_client(
                acc.get("session_str") or "", device=acc, action_type="op",
                retry_auth_dup=True)
            _clients[aid] = c
            return c
        except Exception as e:
            _w.log.warning("check_bot_geoban op=%d: наблюдатель acc=%s не подключился: %s",
                        op_id, aid, e)
            _dead.add(aid)
            return None

    counts: dict = {}
    findings: list = []
    report_rows: list = []
    try:
        for idx, b in enumerate(resources):
            if await _w._is_cancelled(pool, op_id):
                return {"status": "cancelled",
                        "summary": f"Отменено. Проверено: {idx}/{n}\n"
                                   + _erc.build_geoban_summary(counts, n, checked=idx)}
            per_geo: list = []
            for geo, acc in geo_acc.items():
                client = await _client_for(acc)
                if client is None:
                    continue
                try:
                    # access_hash не передаём: он привязан к аккаунту, а смотреть
                    # нужно глазами страны — по публичному @username.
                    r = await _erc.resolve_flags(
                        client, kind=b["kind"], entity_id=b["id"],
                        username=b["username"], do_bot_ping=False)
                    sig = r.get("signals") or {}
                    per_geo.append({
                        "geo": geo,
                        "probe_error": sig.get("probe_error"),
                        "restricted": sig.get("restricted"),
                        "restriction_reasons": sig.get("restriction_reasons"),
                        "resolved": sig.get("resolved"),
                        "has_username": sig.get("has_username", True),
                    })
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    per_geo.append({"geo": geo, "probe_error": str(e)[:160],
                                    "has_username": True})
                # Разносим резолвы к Telegram, пауза отменяемая и объявлена сторожу.
                await _w.cancellable_pause(pool, op_id, random.uniform(1.5, 3.0), "geoban geo probe")

            verdict = _erc.classify_geoban(per_geo)
            status = verdict["status"]
            counts[status] = counts.get(status, 0) + 1
            _title = b.get("title") or f"@{b['username']}"
            report_rows.append({"kind": b["kind"], "title": b.get("title"),
                                "username": b["username"], "verdict": verdict})
            await _w._journal_write(
                pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                "VALUES($1,$2,$3,$4,$5,$6)",
                op_id, idx + 1,
                _erc.resource_label(b["kind"], b.get("title"), b["username"])[:64],
                "error" if status in (_erc.GEO_BANNED, _erc.GEO_GLOBAL) else "ok",
                (_jm := f"{verdict['label']} — {verdict['reason_ru']}"[:200]), _outcomes.infer("error" if status in (_erc.GEO_BANNED, _erc.GEO_GLOBAL) else "ok", _jm))

            if status == _erc.GEO_BANNED:
                findings.append({"kind": b["kind"], "id": b["id"],
                                 "bot_id": b["bot_id"], "title": _title,
                                 "username": b["username"],
                                 "blocked_geos": verdict["blocked_geos"],
                                 "clean_geos": verdict["clean_geos"],
                                 "blocked_reasons": verdict.get("blocked_reasons") or {}})
                _details = {"kind": b["kind"], "username": b.get("username"),
                            "title": _title, "blocked_geos": verdict["blocked_geos"],
                            "clean_geos": verdict["clean_geos"],
                            "reason": verdict["reason_ru"]}
                if b["kind"] == "bot":
                    _details["bot_id"] = b["bot_id"]
                else:
                    _details["channel_id"] = b["id"]
                try:
                    await _sbm._record_event(
                        pool, owner_id, f"{b['kind']}_geoban", "critical",
                        _details, bot_id=b["bot_id"])
                except Exception as e:
                    _w.log.debug("check_bot_geoban: record_event failed: %s", e)

            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            if idx + 1 < n:
                await _w.cancellable_pause(pool, op_id, random.uniform(2.0, 4.0), "geoban next resource")
    finally:
        for c in _clients.values():
            try:
                await c.disconnect()
            except Exception:
                pass
        _used = list(_clients.keys())
        await _og.mark_for_recheck(pool, _used)
        _og.remember_run(params, _used)

    summary = _erc.build_geoban_summary(counts, n)
    summary += f"\n\nℹ️ Проверено стран: {distinct_geos} ({', '.join(sorted(geo_acc))})."
    _report = _erc.build_geo_report(report_rows, sorted(geo_acc))
    if _report:
        summary += "\n\n" + _report
    return {"status": "done", "checked": n, "counts": counts,
            "geos": sorted(geo_acc),
            "report": [{"kind": r["kind"], "title": r.get("title"),
                        "username": r["username"],
                        "status": r["verdict"]["status"],
                        "per_geo": r["verdict"].get("per_geo") or {},
                        "blocked_reasons": r["verdict"].get("blocked_reasons") or {}}
                       for r in report_rows][:200],
            "findings": findings[:50], "summary": summary}


async def _journal_bot_target(pool, op_id: int, step: int, username: str, status: str,
                              message: str, acc_id=None) -> None:
    """Строка журнала по боту (@имя) — вкладки «Цели» и «Исполнители».

    В текст строки токен не попадает никогда: сюда передаются только готовые
    пояснения без значения токена.
    """
    outcome = _outcomes.OK if status == "ok" else _outcomes.classify_message(message)
    await _w._journal_write(
        pool,
        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
        "VALUES($1,$2,$3,$4,$5,$6,$7)",
        int(op_id), int(step), "@" + str(username).lstrip("@"), status, str(message)[:300],
        (int(acc_id) if acc_id else None), outcome,
        log_ctx=f"[bot_journal op={op_id}]", where="bots")


async def _exec_connect_discovered_bots(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Подключить найденных на флоте ботов пакетом: токен от BotFather → база.

    Без этого скан был тупиком: найденного бота видно, а подключить нечем —
    токена у него нет. Токен выдаёт сам BotFather по кнопке «API Token», и
    забираем мы его сессией того аккаунта, которому бот принадлежит.

    Токены нигде не логируются; в базу уходят через db.add_bot (шифрование
    token_vault). Уважаем лимит тарифа на число ботов.
    """
    from services import account_manager, bot_api
    from database import db as _db
    from bot.utils.subscription import get_bot_limit, get_effective_bot_count

    only = [str(u).lstrip("@").lower() for u in (params.get("usernames") or [])]
    try:
        cap = max(1, min(50, int(params.get("limit") or 20)))
    except (TypeError, ValueError):
        cap = 20

    rows = await _w._safe_fetch(pool,
        """SELECT d.username, d.acc_id FROM discovered_bots d
            WHERE d.owner_id=$1 AND d.linked_bot_id IS NULL AND d.acc_id IS NOT NULL
            ORDER BY d.username""", owner_id)
    pending = [dict(r) for r in (rows or [])]
    if only:
        pending = [p for p in pending if str(p["username"]).lower() in set(only)]
    if not pending:
        return {"status": "done", "connected": 0,
                "summary": "🤖 Нечего подключать: все найденные боты уже подключены "
                           "или список пуст — запустите скан флота."}

    # Тарифный потолок: не пытаемся подключать больше, чем разрешено планом.
    try:
        _lim = await get_bot_limit(pool, owner_id)
        _have = await get_effective_bot_count(pool, owner_id)
        room = max(0, int(_lim) - int(_have))
    except Exception:
        room = cap
    if room <= 0:
        return {"status": "failed",
                "summary": "⚠️ Достигнут лимит ботов по тарифу — подключение невозможно"}
    pending = pending[:min(cap, room)]

    # Группируем по аккаунту-владельцу: один диалог с BotFather на аккаунт.
    by_acc: dict = {}
    for p in pending:
        by_acc.setdefault(int(p["acc_id"]), []).append(p["username"])

    acc_rows = await _w._safe_fetch(pool,
        """SELECT a.id, a.session_str, a.first_name, a.phone, a.username,
                  a.device_model, a.system_version, a.app_version, a.lang_code,
                  a.system_lang_code, a.cf_relay_url, a.proxy_id,
                  p.proxy_url, p.geo_country
             FROM tg_accounts a
             LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
            WHERE a.owner_id=$1 AND a.id = ANY($2::bigint[])""",
        owner_id, list(by_acc.keys()))
    accounts = {int(r["id"]): dict(r) for r in (acc_rows or []) if r["session_str"]}
    if not accounts:
        return {"status": "failed", "summary": "⚠️ Нет живых сессий аккаунтов-владельцев"}

    claimed = await _w.try_claim_accounts(list(accounts.keys()))
    if not claimed:
        return {"status": "requeue", "summary": "⚠️ Аккаунты заняты другой операцией"}

    connected = 0
    failed: list[str] = []
    try:
        await _w._safe_execute(pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
                            len(pending), op_id)
        import aiohttp as _aio

        done_n = 0
        async with _aio.ClientSession() as _http:
            for acc_id in list(claimed):
                acc = accounts.get(int(acc_id))
                if not acc:
                    continue
                names = by_acc.get(int(acc_id)) or []
                if await _w._is_cancelled(pool, op_id):
                    break
                try:
                    res = await asyncio.wait_for(
                        account_manager.fetch_bot_tokens_via_botfather(
                            acc["session_str"], names, _acc=acc, limit=len(names)),
                        timeout=60 + 25 * len(names))
                except Exception as e:
                    failed.append(f"аккаунт #{acc_id}: {str(e)[:70]}")
                    for _n in names:
                        done_n += 1
                        await _journal_bot_target(
                            pool, op_id, done_n, _n, "error",
                            f"BotFather не ответил аккаунту: {str(e)[:120]}", acc_id=acc_id)
                    continue
                for uname, token in (res.get("tokens") or {}).items():
                    done_n += 1
                    try:
                        info = await bot_api.get_me(_http, token)
                        if not info or not info.get("id"):
                            failed.append(f"@{uname}: токен не принят Telegram")
                            await _journal_bot_target(pool, op_id, done_n, uname, "error",
                                                      "токен не принят Telegram", acc_id=acc_id)
                            continue
                        added = await _db.add_bot(
                            pool, token=token, bot_id=int(info["id"]),
                            username=info.get("username", "") or uname,
                            first_name=info.get("first_name", "") or "",
                            added_by=owner_id)
                        if added == "taken":
                            failed.append(f"@{uname}: бот уже подключён другим владельцем")
                            await _journal_bot_target(pool, op_id, done_n, uname, "error",
                                                      "бот уже подключён другим владельцем",
                                                      acc_id=acc_id)
                            continue
                        connected += 1
                        await _journal_bot_target(pool, op_id, done_n, uname, "ok",
                                                  "подключён", acc_id=acc_id)
                        await _w._safe_execute(
                            pool,
                            "UPDATE discovered_bots SET linked_bot_id=$3 "
                            "WHERE owner_id=$1 AND lower(username)=lower($2)",
                            owner_id, uname, int(info["id"]))
                    except Exception:
                        # Токен в текст ошибки не попадает намеренно.
                        failed.append(f"@{uname}: не удалось подключить")
                        await _journal_bot_target(pool, op_id, done_n, uname, "error",
                                                  "не удалось подключить", acc_id=acc_id)
                for uname, why in (res.get("errors") or {}).items():
                    if uname != "_":
                        failed.append(f"@{uname}: {why}")
                        done_n += 1
                        await _journal_bot_target(pool, op_id, done_n, uname, "error",
                                                  f"токен не получен: {str(why)[:200]}",
                                                  acc_id=acc_id)
                await _w._safe_execute(pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
                                    done_n, op_id)
                await asyncio.sleep(random.uniform(3.0, 6.0))
    finally:
        await _w.release_accounts(list(claimed))

    summary = f"🤖 Подключено ботов: {connected} из {len(pending)}"
    if failed:
        summary += "\nНе удалось:\n" + "\n".join(f"• {x}" for x in failed[:15])
    return {"status": "done", "connected": connected, "summary": summary}


async def _exec_enable_bot_settings_b2b(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    from services import bot_b2b_settings_job
    return await bot_b2b_settings_job.run(
        pool, op_id, owner_id, params, attempt=_w._current_dispatch_attempt.get(),
    )


async def _exec_enable_bot_to_bot(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массово включить режим bot-to-bot у управляемых ботов через @BotFather.

    Включить режим может ТОЛЬКО аккаунт-владелец бота (managed_bots.acc_id) —
    API для этого нет. Поэтому группируем ботов по владельцу и прогоняем диалог
    BotFather от каждой сессии. Боты без acc_id включить нечем (нет сессии) —
    честно выводим их в остаток.

    Разбор меню BotFather локале-зависим и на живой сессии не проверен: первый
    прогон — канарейкой на 1–2 ботах (params limit). Пункт не найден → не врём,
    а помечаем «проверьте вручную».
    """
    from services import bot_b2b  # noqa: F401

    only_disabled = params.get("only_disabled", True)
    limit = int(params.get("limit") or 50)
    rows = await _w._safe_fetch(pool,
        "SELECT bot_id, username, acc_id, COALESCE(b2b_enabled, FALSE) AS b2b_enabled "
        "FROM managed_bots WHERE added_by=$1 AND is_active=TRUE", owner_id)
    bots = [dict(r) for r in (rows or [])]
    if not bots:
        return {"status": "failed", "summary": "⚠️ Нет управляемых ботов"}

    by_acc = bot_b2b.plan_targets(bots, only_disabled=only_disabled, limit=limit)
    no_owner = by_acc.pop(None, [])          # боты без аккаунта-владельца
    if not by_acc:
        if no_owner:
            return {"status": "failed",
                    "summary": f"⚠️ {len(no_owner)} ботов без аккаунта-владельца — "
                    "их режим включается только вручную в @BotFather"}
        return {"status": "done", "summary": "✅ Все боты уже в режиме bot-to-bot"}

    uname_to_bot = {(b.get("username") or "").lstrip("@"): b["bot_id"] for b in bots}
    enabled_n = already_n = 0
    err_lines: list[str] = []
    _planned = sum(len(v) for v in by_acc.values())
    await _w._safe_execute(pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
                        _planned, op_id)

    for acc_id, unames in by_acc.items():
        if await _w._is_cancelled(pool, op_id):
            break
        acc = await _w._db_get_account_for_telethon(pool, int(acc_id), owner_id)
        if not acc or not acc.get("session_str"):
            err_lines.append(f"⚠️ Аккаунт {acc_id}: нет сессии ({len(unames)} ботов)")
            continue
        if not await _w.try_claim_account(int(acc_id)):
            err_lines.append(f"⏳ Аккаунт {acc_id} занят — {len(unames)} ботов пропущены")
            continue
        try:
            res = await asyncio.wait_for(
                bot_b2b.enable_b2b_via_botfather(acc["session_str"], unames,
                                                 _acc=dict(acc), limit=len(unames)),
                timeout=60 + 20 * len(unames))
        except Exception as e:
            err_lines.append(f"⚠️ Аккаунт {acc_id}: {str(e)[:100]}")
            continue
        finally:
            await _w.release_accounts([int(acc_id)])

        done = list(res.get("enabled") or []) + list(res.get("already") or [])
        enabled_n += len(res.get("enabled") or [])
        already_n += len(res.get("already") or [])
        for u in done:
            bid = uname_to_bot.get(u)
            if bid is not None:
                await _w._safe_execute(pool,
                    "UPDATE managed_bots SET b2b_enabled=TRUE, b2b_checked_at=now() "
                    "WHERE bot_id=$1 AND added_by=$2", bid, owner_id)
        for u, why in (res.get("errors") or {}).items():
            err_lines.append(f"• @{u}: {why}" if u != "_" else f"• {why}")
        await _w._safe_execute(pool,
            "UPDATE operation_queue SET done_items=done_items+$1 WHERE id=$2",
            len(unames), op_id)

    parts = [f"🕸 Включено bot-to-bot: {enabled_n}"]
    if already_n:
        parts.append(f"уже были: {already_n}")
    if no_owner:
        parts.append(f"без аккаунта-владельца (вручную): {len(no_owner)}")
    summary = " · ".join(parts)
    if err_lines:
        summary += "\n" + "\n".join(err_lines[:15])
    # Исход честный, а не всегда «done». Ошибки уходили только в текст сводки, и
    # операция, не включившая НИ ОДНОГО бота, числилась выполненной: ни на одном
    # экране владельца это не было видно числом. Боты без аккаунта-владельца —
    # тоже недоведённая работа: их режим включается только вручную.
    _left = bool(err_lines) or bool(no_owner)
    if not _left:
        status = "done"
    elif enabled_n or already_n:
        status = "partial"
    else:
        status = "failed"
    # Счётчики факта обязательны, а не декоративны: исход решает
    # op_status.classify_final, и решает ПО СЧЁТЧИКАМ — слово исполнителя для
    # него намерение. «partial» с пустыми ok/failed превращается в «done», то
    # есть честный частичный исход терялся бы молча.
    _ok_n = enabled_n + already_n
    _failed_n = max(0, _planned - _ok_n) + len(no_owner)
    return {"status": status, "enabled": enabled_n, "already": already_n,
            "ok": _ok_n, "failed": _failed_n, "summary": summary}


async def _exec_scan_owned_bots(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Найти ботов, которыми владеют аккаунты флота (@BotFather /mybots).

    Разрыв: скан ресурсов находил каналы и чаты, но ботов — никогда (бот не
    Channel и в обходе диалогов не виден). На живом флоте это «164 канала/чата,
    32 аккаунта и 0 ботов», а подключить бота можно было только вручную по
    токену. Здесь — быстрая инвентаризация: что есть и на каком аккаунте.
    Токены не добываются: это отдельный диалог с BotFather на каждого бота.
    """
    from services import account_manager

    account_ids = [int(x) for x in (params.get("account_ids") or [])]
    _COLS = """SELECT a.id, a.session_str, a.first_name, a.phone, a.username,
                      a.device_model, a.system_version, a.app_version,
                      a.lang_code, a.system_lang_code, a.cf_relay_url,
                      a.proxy_id, p.proxy_url, p.geo_country
                 FROM tg_accounts a
                 LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE"""
    if account_ids:
        rows = await _w._safe_fetch(pool, _COLS + " WHERE a.owner_id=$1 AND a.id = ANY($2::bigint[])",
                                 owner_id, account_ids)
    else:
        rows = await _w._safe_fetch(pool, _COLS + " WHERE a.owner_id=$1 AND a.is_active=TRUE",
                                 owner_id)
    accounts = [dict(r) for r in (rows or []) if r["session_str"]]
    if not accounts:
        return {"status": "failed", "summary": "⚠️ Нет аккаунтов с сессией для скана"}

    claimed = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed:
        return {"status": "requeue",
                "summary": "⚠️ Все аккаунты заняты другой операцией — попробуйте позже"}
    accounts = [a for a in accounts if int(a["id"]) in set(claimed)]

    found_total = 0
    new_total = 0
    dead = 0
    lines: list[str] = []
    try:
        await _w._safe_execute(pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2",
                            len(accounts), op_id)
        for idx, acc in enumerate(accounts):
            if await _w._is_cancelled(pool, op_id):
                break
            label = acc.get("first_name") or acc.get("phone") or f"ID {acc['id']}"
            try:
                res = await asyncio.wait_for(
                    account_manager.scan_owned_bots(acc["session_str"], _acc=acc),
                    timeout=90)
            except Exception as e:
                res = {"bots": [], "error": str(e)[:120]}
            if res.get("error"):
                dead += 1
                lines.append(f"⚠️ {label}: {res['error']}")
            bots = res.get("bots") or []
            found_total += len(bots)
            for uname in bots:
                try:
                    row = await pool.fetchrow(
                        """INSERT INTO discovered_bots(owner_id, acc_id, username)
                           VALUES($1,$2,$3)
                           ON CONFLICT (owner_id, username) DO UPDATE
                             SET last_seen=now(), acc_id=EXCLUDED.acc_id
                           RETURNING (xmax = 0) AS inserted""",
                        owner_id, int(acc["id"]), uname)
                    if row and row["inserted"]:
                        new_total += 1
                except Exception:
                    _w.log.warning("scan_owned_bots: не удалось записать @%s", uname)
            if bots:
                lines.append(f"✅ {label}: {len(bots)} — " + ", ".join("@" + b for b in bots[:8]))
            await _w._journal_account_outcome(
                pool, op_id, idx + 1, acc, ok=not res.get("error"),
                message=(f"BotFather не ответил: {res['error']}" if res.get("error")
                         else (f"найдено ботов: {len(bots)}" + (
                             " — " + ", ".join("@" + b for b in bots[:8]) if bots else ""))))
            await _w._safe_execute(pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
                                idx + 1, op_id)
            # BotFather не любит частых обращений подряд — разносим аккаунты.
            await asyncio.sleep(random.uniform(3.0, 7.0))
    finally:
        await _w.release_accounts([int(a["id"]) for a in accounts])

    # Отмечаем уже подключённых: найденный ≠ подключённый, и человек должен
    # видеть, что из найденного уже под управлением.
    try:
        await pool.execute(
            """UPDATE discovered_bots d SET linked_bot_id = mb.bot_id
                 FROM managed_bots mb
                WHERE d.owner_id=$1 AND mb.added_by=$1
                  AND lower(mb.username) = lower(d.username)""", owner_id)
    except Exception:
        _w.log.debug("scan_owned_bots: связывание с managed_bots пропущено")

    summary = (f"🤖 Скан ботов: найдено {found_total} на {len(accounts)} аккаунтах"
               + (f", новых {new_total}" if new_total else "")
               + (f"; {dead} аккаунтов не ответили" if dead else ""))
    if lines:
        summary += "\n" + "\n".join(lines[:20])
    if not found_total:
        summary += ("\nБотов не найдено. Если боты есть — они могли быть созданы "
                    "не с этих аккаунтов: скан спрашивает @BotFather от лица каждого.")
    return {"status": "done", "found": found_total, "new": new_total, "summary": summary}


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
